"""Add durable review and evaluation jobs.

Revision ID: 0002
Revises: 0001
"""

from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "work_jobs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("target_id", sa.String(36), nullable=False),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("worker_id", sa.String(36)),
        sa.Column("error", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("kind", "target_id"),
    )
    op.create_index("ix_work_jobs_status", "work_jobs", ["status"])
    op.create_index("ix_work_jobs_tenant_id", "work_jobs", ["tenant_id"])


def downgrade() -> None:
    op.drop_index("ix_work_jobs_tenant_id", table_name="work_jobs")
    op.drop_index("ix_work_jobs_status", table_name="work_jobs")
    op.drop_table("work_jobs")
