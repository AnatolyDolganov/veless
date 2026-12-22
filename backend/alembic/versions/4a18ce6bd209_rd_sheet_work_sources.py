"""Keep sources for work volumes entered from RD sheets."""
import sqlalchemy as sa
from alembic import op

revision = "4a18ce6bd209"
down_revision = "c31f9e7d2a10"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("album_work_items", sa.Column("rd_sheet_sources", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("album_work_items", "rd_sheet_sources")
