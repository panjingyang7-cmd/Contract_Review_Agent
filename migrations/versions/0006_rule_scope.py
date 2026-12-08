"""Contract type, rule applicability and immutable finding rule references."""
from alembic import op
import sqlalchemy as sa

revision = "0006"
down_revision = "0005"
branch_labels = depends_on = None


def upgrade():
    op.add_column("contracts", sa.Column("contract_type", sa.String(20), nullable=False, server_default="general"))
    op.add_column("rules", sa.Column("contract_type", sa.String(20), nullable=False, server_default="general"))
    op.add_column("rules", sa.Column("party", sa.String(20), nullable=False, server_default="any"))
    op.add_column("findings", sa.Column("rule_refs", sa.JSON(), nullable=False, server_default="[]"))


def downgrade():
    for name, column in (("findings","rule_refs"),("rules","party"),("rules","contract_type"),("contracts","contract_type")):
        with op.batch_alter_table(name) as batch:
            batch.drop_column(column)
