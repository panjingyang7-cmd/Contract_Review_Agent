"""Open an isolated restored copy on a separate local API port."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from sqlalchemy.engine import make_url

from backend.config import PROJECT_ROOT, settings


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("restore", type=Path)
    parser.add_argument("--port", type=int, default=8001)
    args = parser.parse_args()
    restore = args.restore.resolve(strict=True)
    if not restore.is_relative_to((PROJECT_ROOT / "restore_checks").resolve()):
        raise RuntimeError("只允许打开本项目的 restore_checks 副本")
    info = json.loads((restore / "restore_info.json").read_text(encoding="utf-8"))
    database, collection = info["database"], info["milvus_collection"]
    if not database.startswith("contracts_restore_") or not collection.startswith(
            "contract_knowledge_restore_"):
        raise RuntimeError("恢复副本的数据库或集合名称无效")
    url = make_url(settings().database_url).set(database=database)
    env = os.environ.copy()
    env.update({"DATABASE_URL": url.render_as_string(hide_password=False),
                "STORAGE_DIR": str(restore / "storage"),
                "MILVUS_COLLECTION": collection,
                "BOOTSTRAP_ADMIN_PASSWORD": ""})
    print(f"恢复副本接口文档：http://127.0.0.1:{args.port}/docs")
    try:
        subprocess.run([sys.executable, "-m", "uvicorn", "backend.main:app",
                        "--host", "127.0.0.1", "--port", str(args.port)],
                       cwd=PROJECT_ROOT, env=env, check=True)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
