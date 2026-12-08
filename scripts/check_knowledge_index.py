"""Write and remove one disposable vector to verify local Milvus indexing."""

from types import SimpleNamespace
from uuid import uuid4

from backend.knowledge import index_chunks, milvus


def main() -> None:
    chunk_id = str(uuid4())
    chunk = SimpleNamespace(id=chunk_id, tenant_id="index-smoke-test",
                            document_id=str(uuid4()),
                            text="付款条件：验收后按约定期限支付合同价款。")
    try:
        index_chunks([chunk])
        print("indexed 1 temporary vector in contract_knowledge")
    finally:
        client = milvus()
        client.delete(collection_name="contract_knowledge", ids=[chunk_id])
        print("removed temporary vector")


if __name__ == "__main__":
    main()
