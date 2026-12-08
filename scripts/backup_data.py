"""Back up the live PostgreSQL database and contract files without copying secrets."""

import hashlib
import json
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from sqlalchemy import func, select

from backend.config import PROJECT_ROOT, settings
from backend.db import SessionLocal
from backend.models import (Contract, EvaluationCase, EvaluationRun, Finding,
                            FindingFeedback, KnowledgeChunk, KnowledgeDocument,
                            Passage, Review, ReviewRun, Rule, User, WorkJob,
                            AuditEvent, LoginGuard, FindingRevision, JobAttempt, LegalReviewSession)


TABLES = (User, Contract, Review, Passage, Finding, FindingFeedback, ReviewRun,
          Rule, KnowledgeDocument, KnowledgeChunk, EvaluationCase, EvaluationRun, WorkJob,
          AuditEvent, LoginGuard, FindingRevision, JobAttempt, LegalReviewSession)


def digest(path: Path) -> str:
    checksum = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            checksum.update(block)
    return checksum.hexdigest()


def counts(db, table_names=None) -> dict[str, int]:
    return {table.__tablename__: db.scalar(select(func.count()).select_from(table))
            for table in TABLES if table_names is None or table.__tablename__ in table_names}


def _copy_file(source: Path, target: Path) -> dict:
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    source_hash = digest(source)
    if digest(target) != source_hash:
        raise RuntimeError(f"备份文件校验失败：{source.name}")
    return {"path": target.as_posix(), "size": target.stat().st_size,
            "sha256": source_hash}


def main() -> None:
    with SessionLocal() as db:
        active_reviews = db.scalar(select(func.count()).select_from(Review).where(
            Review.status.in_(["queued", "processing"])))
        active_evaluations = db.scalar(select(func.count()).select_from(EvaluationRun).where(
            EvaluationRun.status.in_(["queued", "processing"])))
        if active_reviews or active_evaluations:
            raise RuntimeError("仍有审阅或评测任务运行中，请待其结束后再备份")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = PROJECT_ROOT / "backups" / f"backup-{stamp}-{uuid4().hex[:6]}"
    backup.mkdir(parents=True, exist_ok=False)
    dump_path = backup / "postgres.dump"
    command = ["docker", "compose", "exec", "-T", "postgres", "pg_dump",
               "-U", "contract", "-d", "contracts", "-Fc", "--no-owner", "--no-acl"]
    with dump_path.open("wb") as output:
        result = subprocess.run(command, cwd=PROJECT_ROOT, stdout=output,
                                stderr=subprocess.PIPE, check=False)
    if result.returncode:
        raise RuntimeError(f"pg_dump 失败：{result.stderr.decode(errors='replace')[:500]}")
    storage_root = settings().storage_path.resolve()
    with SessionLocal() as db:
        before = counts(db)
        contracts = db.scalars(select(Contract)).all()
        files = []
        for contract in contracts:
            source = Path(contract.file_path).resolve(strict=True)
            if not source.is_relative_to(storage_root) or not source.is_file():
                raise RuntimeError(f"合同 {contract.id} 的文件不在配置的 storage 目录中")
            relative = source.relative_to(storage_root)
            if digest(source) != contract.sha256:
                raise RuntimeError(f"合同 {contract.id} 的文件与数据库 SHA-256 不一致")
            entry = _copy_file(source, backup / "storage" / relative)
            files.append({"contract_id": contract.id,
                          "path": (Path("storage") / relative).as_posix(),
                          "size": entry["size"], "sha256": entry["sha256"]})
        if counts(db) != before:
            raise RuntimeError("备份期间数据库记录数发生变化，请在没有上传或审阅任务时重试")
    guides = []
    guide_root = PROJECT_ROOT / "knowledge_uploads"
    if guide_root.exists():
        for source in sorted(guide_root.rglob("*")):
            if source.is_symlink():
                raise RuntimeError("知识材料目录包含符号链接，无法安全备份")
            if source.is_file():
                relative = source.relative_to(guide_root)
                entry = _copy_file(source, backup / "knowledge_uploads" / relative)
                guides.append({"path": (Path("knowledge_uploads") / relative).as_posix(),
                               "size": entry["size"], "sha256": entry["sha256"]})
    manifest = {"format_version": 1, "created_at": datetime.now(timezone.utc).isoformat(),
                "postgres_dump": {"path": dump_path.name, "size": dump_path.stat().st_size,
                                  "sha256": digest(dump_path)},
                "counts": before, "contracts": files, "knowledge_source_files": guides,
                "notes": "密钥和 .env 不在备份内；Milvus 索引由知识片段重新建立。"}
    (backup / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"backup": str(backup), "contracts": len(files),
                      "knowledge_chunks": before["knowledge_chunks"],
                      "dump_bytes": dump_path.stat().st_size}, ensure_ascii=False))


if __name__ == "__main__":
    main()
