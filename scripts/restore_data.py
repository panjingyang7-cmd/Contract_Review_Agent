"""Restore a backup to separate PostgreSQL and Milvus namespaces, then verify it."""

import argparse
import json
import os
import secrets
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from sqlalchemy import create_engine, select, func
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from backend.config import PROJECT_ROOT, settings
from backend.models import Contract, Review, KnowledgeDocument
from scripts.backup_data import counts, digest


def checked_path(root: Path, relative: str) -> Path:
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()):
        raise RuntimeError("备份清单包含越界路径")
    return path


def verify_backup(backup: Path, manifest: dict) -> None:
    if manifest.get("format_version") != 1:
        raise RuntimeError("不支持的备份清单版本")
    for entry in [manifest["postgres_dump"], *manifest["contracts"],
                  *manifest["knowledge_source_files"]]:
        path = checked_path(backup, entry["path"])
        if not path.is_file() or path.stat().st_size != entry["size"] or digest(path) != entry["sha256"]:
            raise RuntimeError(f"备份文件校验失败：{entry['path']}")


def docker(*args: str, stdin: Path | None = None) -> None:
    command = ["docker", "compose", "exec", "-T", "postgres", *args]
    with stdin.open("rb") if stdin else open(os.devnull, "rb") as source:
        result = subprocess.run(command, cwd=PROJECT_ROOT, stdin=source,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                check=False)
    if result.returncode:
        raise RuntimeError(f"PostgreSQL 恢复命令失败：{result.stderr.decode(errors='replace')[:800]}")


def verify_restored_copy(restore: Path, info: dict) -> None:
    if not info["database"].startswith("contracts_restore_") or not info[
            "milvus_collection"].startswith("contract_knowledge_restore_"):
        raise RuntimeError("恢复副本的数据库或集合名称无效")
    if Path(info["restore"]).resolve() != restore.resolve():
        raise RuntimeError("恢复副本路径与记录不一致")
    suffix = info["database"].removeprefix("contracts_restore_")
    url = make_url(settings().database_url).set(database=info["database"])
    env = os.environ.copy()
    env.update({"DATABASE_URL": url.render_as_string(hide_password=False),
                "STORAGE_DIR": str(restore / "storage"),
                "MILVUS_COLLECTION": info["milvus_collection"],
                "BOOTSTRAP_ADMIN_EMAIL": f"restore-check-{suffix}-{secrets.token_hex(4)}@local.test",
                "BOOTSTRAP_ADMIN_PASSWORD": secrets.token_urlsafe(30),
                "RESTORE_CHECK_OUTPUT": str(restore / "verification.json")})
    migration = subprocess.run([sys.executable, "-m", "scripts.migrate_database"],
                               cwd=PROJECT_ROOT, env=env, capture_output=True, text=True)
    if migration.returncode:
        raise RuntimeError(f"恢复副本数据库迁移失败：{migration.stderr[-800:]}")
    result = subprocess.run([sys.executable, "-m", "scripts.verify_restored_instance"],
                            cwd=PROJECT_ROOT, env=env, check=False)
    if result.returncode:
        raise RuntimeError(f"真实接口验证失败；隔离副本位于 {restore}")
    verification = json.loads((restore / "verification.json").read_text(encoding="utf-8"))
    print(json.dumps({"backup": info["backup"], "restore": str(restore),
                      "database": info["database"],
                      "milvus_collection": info["milvus_collection"],
                      "published_reviews": info["published_reviews"],
                      "knowledge_sources": verification["knowledge_sources"],
                      "new_review_status": verification["new_review_status"]}, ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("backup", type=Path, nargs="?", help="包含 manifest.json 的备份目录")
    parser.add_argument("--resume", type=Path, help="继续验证已创建的隔离恢复副本")
    args = parser.parse_args()
    if args.resume:
        restore = args.resume.resolve(strict=True)
        if not restore.is_relative_to((PROJECT_ROOT / "restore_checks").resolve()):
            raise RuntimeError("只允许继续验证本项目的 restore_checks 副本")
        info = json.loads((restore / "restore_info.json").read_text(encoding="utf-8"))
        verify_restored_copy(restore, info)
        return
    if not args.backup:
        parser.error("请提供备份目录或 --resume")
    backup = args.backup.resolve(strict=True)
    manifest = json.loads((backup / "manifest.json").read_text(encoding="utf-8"))
    verify_backup(backup, manifest)
    suffix = uuid4().hex[:8]
    db_name = f"contracts_restore_{suffix}"
    collection = f"contract_knowledge_restore_{suffix}"
    restore = PROJECT_ROOT / "restore_checks" / f"restore-{suffix}"
    restore.mkdir(parents=True, exist_ok=False)
    for entry in [*manifest["contracts"], *manifest["knowledge_source_files"]]:
        source = checked_path(backup, entry["path"])
        target = checked_path(restore, entry["path"])
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        if digest(target) != entry["sha256"]:
            raise RuntimeError(f"恢复文件校验失败：{entry['path']}")
    docker("createdb", "-U", "contract", db_name)
    docker("pg_restore", "-U", "contract", "-d", db_name,
           "--exit-on-error", "--no-owner", "--no-acl",
           stdin=checked_path(backup, manifest["postgres_dump"]["path"]))
    url = make_url(settings().database_url).set(database=db_name)
    engine = create_engine(url, pool_pre_ping=True)
    files = {entry["contract_id"]: entry for entry in manifest["contracts"]}
    try:
        with Session(engine) as db:
            restored_counts = counts(db, manifest["counts"].keys())
            if restored_counts != manifest["counts"]:
                raise RuntimeError(f"恢复记录数不一致：{restored_counts}")
            contracts = db.scalars(select(Contract)).all()
            for contract in contracts:
                entry = files[contract.id]
                target = checked_path(restore, entry["path"])
                if digest(target) != contract.sha256:
                    raise RuntimeError(f"恢复合同 {contract.id} 的 SHA-256 不一致")
                contract.file_path = str(target)
            db.commit()
            published = db.scalar(select(func.count()).select_from(Review).where(
                Review.status == "published"))
            active_docs = db.scalar(select(func.count()).select_from(KnowledgeDocument).where(
                KnowledgeDocument.active.is_(True)))
            if not published or not active_docs:
                raise RuntimeError("恢复副本缺少已发布报告或有效知识材料")
    finally:
        engine.dispose()
    info = {"created_at": datetime.now(timezone.utc).isoformat(),
            "backup": str(backup), "restore": str(restore),
            "database": db_name, "milvus_collection": collection,
            "source_counts": manifest["counts"], "published_reviews": published,
            "active_knowledge_documents": active_docs}
    (restore / "restore_info.json").write_text(
        json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    verify_restored_copy(restore, info)


if __name__ == "__main__":
    main()
