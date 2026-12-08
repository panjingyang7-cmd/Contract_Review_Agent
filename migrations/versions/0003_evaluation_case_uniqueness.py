"""Enforce one fixed evaluation case per reviewed report.

Revision ID: 0003
Revises: 0002
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("evaluation_cases") as batch:
        batch.create_unique_constraint("uq_evaluation_cases_tenant_source_review",
                                       ["tenant_id", "source_review_id"])


def downgrade() -> None:
    with op.batch_alter_table("evaluation_cases") as batch:
        batch.drop_constraint("uq_evaluation_cases_tenant_source_review", type_="unique")
