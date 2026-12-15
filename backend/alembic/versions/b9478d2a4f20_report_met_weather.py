"""Save MET Norway observation alongside the shift report."""

from alembic import op
import sqlalchemy as sa

revision = "b9478d2a4f20"
down_revision = "ea58faf1076b"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("shift_reports", sa.Column("met_weather", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("shift_reports", "met_weather")
