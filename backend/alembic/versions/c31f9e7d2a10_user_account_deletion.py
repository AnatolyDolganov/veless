"""Mark removed accounts while retaining historical references."""
from alembic import op
import sqlalchemy as sa

revision = "c31f9e7d2a10"
down_revision = "b9478d2a4f20"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("is_deleted", sa.Boolean(), nullable=True))


def downgrade():
    # Restoring account access would require credentials that were erased.
    raise RuntimeError("Восстановите резервную копию для отката удаления учётных записей")
