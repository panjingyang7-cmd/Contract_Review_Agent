"""Smoke test the knowledge upload route with temporary SQLite data and live Milvus."""

import os
import tempfile
from pathlib import Path
from uuid import uuid4


SAMPLE = Path(__file__).resolve().parents[1] / "samples" / "采购设备合同_测试样本.docx"


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="knowledge-upload-") as temp:
        os.environ["DATABASE_URL"] = f"sqlite:///{(Path(temp) / 'check.db').as_posix()}"
        os.environ["JWT_SECRET"] = "test-secret-12345678901234567890123456789012"
        os.environ["BOOTSTRAP_ADMIN_EMAIL"] = "admin@example.com"
        os.environ["BOOTSTRAP_ADMIN_PASSWORD"] = "TestAdminPassword123!"
        os.environ["STORAGE_DIR"] = str(Path(temp) / "storage")
        collection = f"knowledge_check_{uuid4().hex}"
        os.environ["MILVUS_COLLECTION"] = collection

        from fastapi.testclient import TestClient
        from pymilvus import MilvusClient
        from backend.config import settings
        from backend.db import SessionLocal, engine
        from backend.knowledge import retrieve
        from backend.main import app
        from backend.schema import migrate_database

        migrate_database()
        vectors = MilvusClient(uri=settings().milvus_uri)
        try:
            with TestClient(app) as client:
                login = client.post("/api/auth/login", json={"email": "admin@example.com",
                                                               "password": "TestAdminPassword123!"})
                assert login.status_code == 200, login.text
                headers = {"Authorization": f"Bearer {login.json()['token']}"}
                documents = []
                for version in ("v1", "v2"):
                    response = client.post("/api/knowledge", headers=headers,
                                           data={"title": "索引连通测试", "kind": "policy", "version": version},
                                           files={"file": (SAMPLE.name, SAMPLE.read_bytes())})
                    assert response.status_code == 200, response.text
                    documents.append(response.json())
                assert all(doc["chunks"] > 0 for doc in documents)

                response = client.post(f"/api/knowledge/{documents[0]['id']}/deactivate", headers=headers)
                assert response.status_code == 200, response.text
                with SessionLocal() as db:
                    results = retrieve(db, "default", "付款条件与预付款")
                    assert retrieve(db, "other-tenant", "付款条件与预付款") == []
                assert any("付款" in result["text"] for result in results), results
                assert {result["document_id"] for result in results} == {documents[1]["id"]}
                assert all(result["version"] == "v2" for result in results)
                print(f"Knowledge smoke test passed: {len(results)} active-version sources")
        finally:
            try:
                if vectors.has_collection(collection):
                    vectors.drop_collection(collection)
            finally:
                vectors.close()
                engine.dispose()


if __name__ == "__main__":
    main()
