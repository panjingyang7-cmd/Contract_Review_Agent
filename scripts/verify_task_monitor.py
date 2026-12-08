"""Verify monitoring against real HTTP, PostgreSQL and model in a restored copy.

Run with DATABASE_URL and MILVUS_COLLECTION set to isolated restore namespaces.
"""

import hashlib
import json
import secrets
import socket
import subprocess
import sys
import time

import httpx
from sqlalchemy.engine import make_url

from backend.auth import hasher
from backend.config import PROJECT_ROOT, settings
from backend.db import SessionLocal
from backend.models import User
from backend.schema import require_current_schema
from backend.worker import run_once


def main():
    cfg = settings()
    if not (make_url(cfg.database_url).database or "").startswith("contracts_restore_"):
        raise RuntimeError("仅允许在隔离恢复数据库验证")
    if not cfg.milvus_collection.startswith("contract_knowledge_restore_"):
        raise RuntimeError("仅允许使用隔离向量集合")
    require_current_schema()
    tenant = "monitor-check-" + secrets.token_hex(4)
    password = secrets.token_urlsafe(24)
    with SessionLocal.begin() as db:
        users = [User(tenant_id=tenant, email=f"{role}@monitor.local", role=role,
                      password_hash=hasher.hash(password)) for role in ("admin", "legal", "business")]
        db.add_all(users)
        db.flush()
        reviewer_id = users[1].id
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    output = PROJECT_ROOT / "restore_checks" / f"{tenant}.json"
    with output.with_suffix(".log").open("wb") as log:
        process = subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.main:app",
            "--host", "127.0.0.1", "--port", str(port)], cwd=PROJECT_ROOT, stdout=log, stderr=log)
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=150) as client:
                for _ in range(100):
                    if process.poll() is not None:
                        raise RuntimeError("验证 API 退出，请查看日志")
                    try:
                        if client.get("/api/health").status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                    time.sleep(0.3)
                else:
                    raise RuntimeError("验证 API 启动超时")
                headers = {}
                for role in ("admin", "legal", "business"):
                    response = client.post("/api/auth/login", json={"tenant_id": tenant,
                        "email": f"{role}@monitor.local", "password": password})
                    response.raise_for_status()
                    headers[role] = {"Authorization": "Bearer " + response.json()["token"]}
                for role in ("legal", "business"):
                    assert client.get("/api/operations/jobs", headers=headers[role]).status_code == 403
                initial = client.get("/api/operations/jobs", headers=headers["admin"])
                initial.raise_for_status()
                assert initial.json()["total"] == 0
                sample = PROJECT_ROOT / "samples" / "采购设备合同_测试样本.docx"
                data = sample.read_bytes()
                upload = client.post("/api/contracts", headers=headers["business"],
                    data={"title": "任务监控真实验证", "party": "采购方", "reviewer_id": reviewer_id},
                    files={"file": (sample.name, data)})
                upload.raise_for_status()
                review_id = upload.json()["review_id"]
                queued = client.get("/api/operations/jobs", headers=headers["admin"])
                queued.raise_for_status()
                assert queued.json()["total"] == 1
                job = queued.json()["items"][0]
                assert job["status"] == "queued" and job["target_id"] == review_id
                assert job["title"] == "任务监控真实验证"
                assert run_once()
                completed = client.get("/api/operations/jobs", headers=headers["admin"])
                completed.raise_for_status()
                final = completed.json()["items"][0]
                assert final["status"] == "completed", final
                report = client.get(f"/api/reviews/{review_id}", headers=headers["legal"])
                report.raise_for_status()
                assert report.json()["status"] == "pending_legal"
                result = {"real_http": True, "real_postgresql": True, "real_model": cfg.model_name,
                    "tenant": tenant, "review_id": review_id, "sample_sha256": hashlib.sha256(data).hexdigest(),
                    "queued_status": job["status"], "final_status": final["status"],
                    "attempts": final["attempts"], "findings": len(report.json()["findings"]),
                    "business_legal_denied": True, "initial_tenant_jobs": 0}
                output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
                print(json.dumps(result, ensure_ascii=False))
                print("audit:", output)
        finally:
            process.terminate()
            process.wait(timeout=15)


if __name__ == "__main__":
    main()
