"""Exercise a restored database and isolated Milvus collection through real HTTP APIs."""

import hashlib
import json
import os
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
from sqlalchemy import select

from backend.config import PROJECT_ROOT, settings
from backend.db import SessionLocal
from backend.knowledge import index_chunks
from backend.models import Contract, KnowledgeChunk, KnowledgeDocument
from backend.worker import run_once


def require_ok(response: httpx.Response) -> dict:
    if response.status_code != 200:
        raise RuntimeError(f"接口 {response.request.method} {response.request.url.path} 返回 "
                           f"{response.status_code}：{response.text[:500]}")
    return response.json()


def available_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def main() -> None:
    with SessionLocal() as db:
        chunks = db.scalars(select(KnowledgeChunk).order_by(KnowledgeChunk.id)).all()
        if not chunks:
            raise RuntimeError("恢复数据库没有知识片段")
        for start in range(0, len(chunks), 100):
            index_chunks(chunks[start:start + 100])
    port = available_port()
    base = f"http://127.0.0.1:{port}"
    output = Path(os.environ["RESTORE_CHECK_OUTPUT"])
    log_path = output.parent / "backend.log"
    with log_path.open("wb") as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1",
             "--port", str(port)], cwd=PROJECT_ROOT, env=os.environ.copy(),
            stdout=log, stderr=subprocess.STDOUT)
        try:
            with httpx.Client(base_url=base, timeout=150) as client:
                for _ in range(100):
                    if process.poll() is not None:
                        raise RuntimeError("恢复版后端启动失败，请查看 backend.log")
                    try:
                        if client.get("/api/health").status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                    time.sleep(0.3)
                else:
                    raise RuntimeError("恢复版后端 30 秒内未就绪")
                login = require_ok(client.post("/api/auth/login", json={
                    "tenant_id": "default", "email": settings().bootstrap_admin_email,
                    "password": settings().bootstrap_admin_password}))
                headers = {"Authorization": "Bearer " + login["token"]}
                reviews = require_ok(client.get("/api/reviews", headers=headers))
                published = next((review for review in reviews
                                  if review["status"] == "published"), None)
                if not published:
                    raise RuntimeError("恢复版 API 未找到已发布报告")
                report = require_ok(client.get(f"/api/reviews/{published['id']}", headers=headers))
                if not report["findings"]:
                    raise RuntimeError("恢复版已发布报告没有风险条目")
                with SessionLocal() as db:
                    contract = db.get(Contract, report["contract_id"])
                    expected_hash = contract.sha256
                file_response = client.get(f"/api/contracts/{report['contract_id']}/file",
                                           headers=headers)
                if file_response.status_code != 200 or hashlib.sha256(
                        file_response.content).hexdigest() != expected_hash:
                    raise RuntimeError("恢复版 API 下载的合同文件校验失败")
                docs = require_ok(client.get("/api/knowledge", headers=headers))
                active = [doc for doc in docs if doc["active"]]
                if not active:
                    raise RuntimeError("恢复版 API 未找到有效知识材料")
                guide = next((doc for doc in active if "采购" in doc["title"]), active[0])
                question = f"{guide['title']}对付款条件要求核对什么？"
                chat = require_ok(client.post("/api/chat", headers=headers,
                                              json={"question": question}))
                if not chat["sources"] or not chat["answer"].strip():
                    raise RuntimeError(f"真实知识问答没有引用：{chat['answer']}")
                with SessionLocal() as db:
                    for source in chat["sources"]:
                        chunk = db.get(KnowledgeChunk, source["chunk_id"])
                        doc = db.get(KnowledgeDocument, source["document_id"])
                        if not chunk or not doc or chunk.document_id != doc.id or (
                                source["text"], source["locator"], source["version"]) != (
                                chunk.text, chunk.locator, doc.version):
                            raise RuntimeError("问答引用无法追溯到恢复数据库中的知识版本")
                legal_password = secrets.token_urlsafe(20)
                legal = require_ok(client.post("/api/users", headers=headers, json={
                    "email": f"restore-legal-{secrets.token_hex(4)}@local.test",
                    "password": legal_password, "role": "legal"}))
                sample = PROJECT_ROOT / "samples" / "采购设备合同_测试样本.docx"
                upload = require_ok(client.post("/api/contracts", headers=headers,
                    data={"title": "恢复验证采购合同", "party": "采购方",
                          "reviewer_id": legal["id"]},
                    files={"file": (sample.name, sample.read_bytes(),
                                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document")}))
                if not run_once():
                    raise RuntimeError("恢复副本工作进程未领取新审阅任务")
                draft = None
                for _ in range(150):
                    draft = require_ok(client.get(f"/api/reviews/{upload['review_id']}",
                                                  headers=headers))
                    if draft["status"] in ("pending_legal", "failed"):
                        break
                    time.sleep(2)
                if draft["status"] != "pending_legal" or not draft["findings"]:
                    raise RuntimeError(f"真实模型审阅未形成草稿：{draft['status']} {draft['error']}")
                with SessionLocal() as db:
                    for finding in draft["findings"]:
                        for evidence in finding["evidence"]:
                            chunk = db.get(KnowledgeChunk, evidence["chunk_id"])
                            if not chunk or chunk.document_id != evidence["document_id"]:
                                raise RuntimeError("审阅风险的知识引用无法追溯")
                verification = {
                    "real_http": True, "real_chat_model": settings().model_name,
                    "restored_published_report": published["id"],
                    "restored_report_findings": len(report["findings"]),
                    "contract_download_sha256_verified": True,
                    "knowledge_answer": chat["answer"],
                    "knowledge_sources": [{"title": source["title"],
                                           "version": source["version"],
                                           "locator": source["locator"]}
                                          for source in chat["sources"]],
                    "new_review_status": draft["status"],
                    "new_review_findings": len(draft["findings"]),
                    "new_review_cited_findings": sum(bool(f["evidence"])
                                                     for f in draft["findings"]),
                }
                output.write_text(json.dumps(verification, ensure_ascii=False, indent=2),
                                  encoding="utf-8")
                print(json.dumps(verification, ensure_ascii=True))
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)


if __name__ == "__main__":
    main()
