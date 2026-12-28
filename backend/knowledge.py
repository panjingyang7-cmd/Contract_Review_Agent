from functools import lru_cache
import json
from pathlib import Path
import numpy as np
from sqlalchemy import select
from .config import settings, PROJECT_ROOT
from .models import KnowledgeChunk, KnowledgeDocument
from .retrieval import lexical_overlap


@lru_cache
def embedder():
    path = Path(settings().embedding_model)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    if not (path / "model.safetensors").is_file():
        raise FileNotFoundError(f"本地嵌入模型缺失：{path}；请运行 python -m scripts.download_embedding_model")
    return BgeEncoder(path)


class BgeEncoder:
    """Run the local BGE model with its configured CLS pooling and normalization."""

    def __init__(self, path: Path):
        from transformers import AutoModel, AutoTokenizer

        self.tokenizer = AutoTokenizer.from_pretrained(str(path), local_files_only=True)
        self.model = AutoModel.from_pretrained(str(path), local_files_only=True,
                                               use_safetensors=True)
        self.model.eval()

    def encode(self, texts: list[str], normalize_embeddings: bool = True):
        import torch
        vectors = []
        for start in range(0, len(texts), 16):
            inputs = self.tokenizer(texts[start:start + 16], padding=True,
                                    truncation=True, max_length=512, return_tensors="pt")
            with torch.inference_mode():
                vector = self.model(**inputs).last_hidden_state[:, 0]
                if normalize_embeddings:
                    vector = torch.nn.functional.normalize(vector, p=2, dim=1)
            vectors.append(vector.cpu().numpy())
        return np.concatenate(vectors, axis=0)


def milvus():
    from pymilvus import MilvusClient
    client = MilvusClient(uri=settings().milvus_uri)
    collection = settings().milvus_collection
    if not client.has_collection(collection):
        client.create_collection(collection_name=collection, dimension=512,
                                 metric_type="COSINE", auto_id=False, id_type="string", max_length=36)
    return client


def index_chunks(chunks: list[KnowledgeChunk]) -> None:
    if not chunks:
        return
    vectors = embedder().encode([c.text for c in chunks], normalize_embeddings=True)
    rows = [{"id": c.id, "vector": vector.tolist(), "tenant_id": c.tenant_id,
             "document_id": c.document_id} for c, vector in zip(chunks, vectors)]
    milvus().upsert(collection_name=settings().milvus_collection, data=rows)


def retrieve(db, tenant_id: str, query: str, limit: int = 5) -> list[dict]:
    titles = db.scalars(select(KnowledgeDocument.title).where(
        KnowledgeDocument.tenant_id == tenant_id, KnowledgeDocument.active.is_(True))).all()
    search_query = query
    for title in sorted(titles, key=len, reverse=True):
        search_query = search_query.replace(title, " ")
    if not search_query.strip():
        search_query = query
    candidates = retrieve_many(db, tenant_id, [search_query], limit=max(30, limit * 6))[0]
    ranked = sorted(enumerate(candidates), key=lambda item: (
        -lexical_overlap(search_query, item[1]["text"]),
        -(2 if item[1]["title"] in query else 0), item[0]))
    return [item for _, item in ranked[:limit]]


def retrieve_many(db, tenant_id: str, queries: list[str], limit: int = 5) -> list[list[dict]]:
    if not queries:
        return []
    active = db.scalars(select(KnowledgeDocument.id).where(
        KnowledgeDocument.tenant_id == tenant_id, KnowledgeDocument.active.is_(True))).all()
    if not active:
        return [[] for _ in queries]
    vectors = embedder().encode(queries, normalize_embeddings=True)
    # Apply the active-document filter before Milvus selects its top matches.
    expression = f"tenant_id == {json.dumps(tenant_id)} and document_id in {json.dumps(active)}"
    hit_groups = milvus().search(collection_name=settings().milvus_collection,
                                 data=[vector.tolist() for vector in vectors],
                                 limit=min(30, limit * 5),
                                 filter=expression, consistency_level="Strong")
    ids = list({hit["id"] for hits in hit_groups for hit in hits})
    if not ids:
        return [[] for _ in queries]
    rows = db.execute(select(KnowledgeChunk, KnowledgeDocument)
                      .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeChunk.document_id)
                      .where(KnowledgeChunk.id.in_(ids), KnowledgeChunk.tenant_id == tenant_id,
                             KnowledgeDocument.tenant_id == tenant_id,
                             KnowledgeDocument.active.is_(True))).all()
    by_id = {chunk.id: {"chunk_id": chunk.id, "document_id": doc.id, "title": doc.title,
                        "version": doc.version, "locator": chunk.locator, "text": chunk.text}
             for chunk, doc in rows}
    return [[by_id[i]
             for i in (hit["id"] for hit in hits) if i in by_id][:limit]
            for hits in hit_groups]
