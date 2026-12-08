"""Fence writes by a unique execution ID and retain attempt history."""
from alembic import op
import sqlalchemy as sa

revision = "0005"
down_revision = "0004"
branch_labels = depends_on = None


def upgrade():
    op.add_column("work_jobs", sa.Column("execution_id", sa.String(36)))
    op.create_table("job_attempts",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("job_id", sa.String(36), sa.ForeignKey("work_jobs.id"), nullable=False),
        sa.Column("worker_id", sa.String(36), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("error", sa.Text()))
    op.create_index("ix_job_attempts_job_id", "job_attempts", ["job_id"])


def downgrade():
    op.drop_index("ix_job_attempts_job_id", table_name="job_attempts")
    op.drop_table("job_attempts")
    with op.batch_alter_table("work_jobs") as batch:
        batch.drop_column("execution_id")
