"""Database version checks and safe adoption of pre-Alembic installations."""

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import MetaData, UniqueConstraint, inspect

from .config import PROJECT_ROOT
from .db import Base, engine
from . import models  # noqa: F401 - register mapped tables


def alembic_config() -> Config:
    return Config(str(PROJECT_ROOT / "alembic.ini"))


def head_revision() -> str:
    return ScriptDirectory.from_config(alembic_config()).get_current_head()


def current_revision() -> str | None:
    with engine.connect() as connection:
        return MigrationContext.configure(connection).get_current_revision()


def require_current_schema() -> None:
    actual, expected = current_revision(), head_revision()
    if actual != expected:
        raise RuntimeError(
            f"数据库版本为 {actual or '未建立'}，项目要求 {expected}；"
            "请先在项目根目录运行 python -m scripts.migrate_database")


def _existing_matches(connection, include_jobs: bool) -> None:
    expected = MetaData()
    for table in Base.metadata.sorted_tables:
        if table.name in ("audit_events", "login_guards", "job_attempts", "legal_review_sessions"):
            continue
        if include_jobs or table.name != "work_jobs":
            table.to_metadata(expected)
    expected.tables["users"]._columns.remove(expected.tables["users"].c.auth_version)
    if include_jobs:
        expected.tables["work_jobs"]._columns.remove(expected.tables["work_jobs"].c.execution_id)
    for table, column in (("contracts", "contract_type"), ("rules", "contract_type"),
                          ("rules", "party"), ("findings", "rule_refs")):
        expected.tables[table]._columns.remove(expected.tables[table].c[column])
    cases = expected.tables["evaluation_cases"]
    for constraint in list(cases.constraints):
        if isinstance(constraint, UniqueConstraint) and set(constraint.columns.keys()) == {
                "tenant_id", "source_review_id"}:
            cases.constraints.remove(constraint)
    existing = set(inspect(connection).get_table_names()) - {"alembic_version"}
    if existing != set(expected.tables):
        raise RuntimeError("旧数据库表清单与已知版本不符，拒绝自动建立迁移基线")
    differences = compare_metadata(MigrationContext.configure(
        connection, opts={"compare_type": True}), expected)
    if differences:
        raise RuntimeError(f"旧数据库结构与已知版本不符，拒绝自动建立迁移基线：{differences[:3]}")


def migrate_database() -> dict:
    config = alembic_config()
    before_revision = current_revision()
    adopted = None
    with engine.connect() as connection:
        existing = set(inspect(connection).get_table_names()) - {"alembic_version"}
        if before_revision is None and existing:
            include_jobs = "work_jobs" in existing
            _existing_matches(connection, include_jobs)
            adopted = "0002" if include_jobs else "0001"
    if adopted:
        command.stamp(config, adopted)
    command.upgrade(config, "head")
    require_current_schema()
    with engine.connect() as connection:
        differences = compare_metadata(MigrationContext.configure(
            connection, opts={"compare_type": True}), Base.metadata)
        if differences:
            raise RuntimeError(f"升级后数据库结构与模型不一致：{differences[:3]}")
    return {"previous_revision": before_revision, "adopted_revision": adopted,
            "current_revision": current_revision()}
