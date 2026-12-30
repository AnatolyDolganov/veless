"""Add dedupe_key to quantity_sources for idempotent source recording."""
from alembic import op
import sqlalchemy as sa

revision = "b8d4e2f6c9a1"
down_revision = "a7c3e9f1b2d4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("quantity_sources") as batch:
        batch.add_column(sa.Column("dedupe_key", sa.String(255), nullable=True))
    op.create_index("uq_quantity_sources_dedupe_key", "quantity_sources", ["dedupe_key"], unique=True)


def downgrade() -> None:
    op.drop_index("uq_quantity_sources_dedupe_key", table_name="quantity_sources")
    with op.batch_alter_table("quantity_sources") as batch:
        batch.drop_column("dedupe_key")
