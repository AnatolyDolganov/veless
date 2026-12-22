"""Allow ITR staff without a position."""
from alembic import op
import sqlalchemy as sa

revision = "91f4a7c28010"
down_revision = "4a18ce6bd209"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("workers", sa.Column("staff_kind", sa.String(16), nullable=True))


def downgrade():
    op.drop_column("workers", "staff_kind")
