"""Execution telemetry and explicit legal review timing intervals."""
from alembic import op
import sqlalchemy as sa

revision = "0007"
down_revision = "0006"
branch_labels = depends_on = None


def upgrade():
    op.add_column("job_attempts", sa.Column("telemetry", sa.JSON()))
    op.create_table("legal_review_sessions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("review_id", sa.String(36), sa.ForeignKey("reviews.id"), nullable=False),
        sa.Column("actor_id", sa.String(36), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
        sa.Column("close_reason", sa.String(20)))
    op.create_index("ix_legal_sessions_tenant_review", "legal_review_sessions", ["tenant_id", "review_id"])
    op.create_index("uq_legal_sessions_active", "legal_review_sessions", ["review_id"], unique=True,
                    postgresql_where=sa.text("ended_at IS NULL"), sqlite_where=sa.text("ended_at IS NULL"))


def downgrade():
    op.drop_index("uq_legal_sessions_active", table_name="legal_review_sessions")
    op.drop_index("ix_legal_sessions_tenant_review", table_name="legal_review_sessions")
    op.drop_table("legal_review_sessions")
    with op.batch_alter_table("job_attempts") as batch:
        batch.drop_column("telemetry")
