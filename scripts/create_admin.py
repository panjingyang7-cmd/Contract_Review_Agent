"""Provision another tenant administrator without exposing tenant creation over HTTP."""
import argparse
from getpass import getpass
from sqlalchemy import select
from backend.db import SessionLocal
from backend.schema import require_current_schema
from backend.models import User, Rule
from backend.auth import hasher
from backend.agent import DEFAULT_CATEGORIES


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--email", required=True)
    args = parser.parse_args()
    password = getpass("Initial password (at least 10 characters): ")
    if len(password) < 10:
        raise SystemExit("密码至少 10 位")
    require_current_schema()
    with SessionLocal.begin() as db:
        if db.scalar(select(User.id).where(User.tenant_id == args.tenant, User.email == args.email)):
            raise SystemExit("用户已存在")
        db.add(User(tenant_id=args.tenant, email=args.email, password_hash=hasher.hash(password), role="admin"))
        if not db.scalar(select(Rule.id).where(Rule.tenant_id == args.tenant)):
            db.add_all([Rule(tenant_id=args.tenant, category=c, instruction=f"核对{c}条款是否清晰、完整且符合我方立场。")
                        for c in DEFAULT_CATEGORIES])
    print("管理员已创建")


if __name__ == "__main__":
    main()
