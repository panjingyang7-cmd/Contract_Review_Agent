"""Smoke test the knowledge upload route with temporary SQLite data and live Milvus."""

import os
import tempfile
from pathlib import Path


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="knowledge-upload-") as temp:
        os.environ["DATABASE_URL"] = f"sqlite:///{(Path(temp) / 'check.db').as_posix()}"
        os.environ["JWT_SECRET"] = "test-secret-12345678901234567890123456789012"
        os.environ["BOOTSTRAP_ADMIN_PASSWORD"] = "TestAdminPassword123!"
        os.environ["STORAGE_DIR"] = str(Path(temp) / "storage")
        os.environ["EMBEDDING_MODEL"] = "models/bge-small-zh-v1.5"

        from fastapi.testclient import TestClient
        from sqlalchemy import select
        from backend.db import SessionLocal, engine
        from backend.knowledge import milvus, retrieve
        from backend.main import app
        from backend.models import KnowledgeChunk

        ids = []
        try:
            with TestClient(app) as client:
                login = client.post("/api/auth/login", json={"email": "admin@example.com",
                                                               "password": "TestAdminPassword123!"})
                assert login.status_code == 200, login.text
                token = login.json()["token"]
                sample = next((Path(__file__).resolve().parents[1] / "knowledge_uploads").glob("采购*.docx"))
                response = client.post("/api/knowledge", headers={"Authorization": f"Bearer {token}"},
                                       data={"title": "索引连通测试", "kind": "policy", "version": "v0.1"},
                                       files={"file": (sample.name, sample.read_bytes())})
                assert response.status_code == 200, response.text
                with SessionLocal() as db:
                    ids = db.scalars(select(KnowledgeChunk.id)).all()
                    results = retrieve(db, "default", "付款条件与预付款")
                assert ids and any("付款" in result["text"] for result in results)
                print(f"upload succeeded: {len(ids)} indexed paragraphs, {len(results)} retrieved sources")
        finally:
            if ids:
                milvus().delete(collection_name="contract_knowledge", ids=ids)
                print("removed temporary vectors")
            engine.dispose()


if __name__ == "__main__":
    main()
