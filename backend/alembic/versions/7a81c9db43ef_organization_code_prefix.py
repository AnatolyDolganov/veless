"""Add optional organization code prefix."""
from alembic import op
import sqlalchemy as sa

revision = "7a81c9db43ef"
down_revision = "91f4a7c28010"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("organizations", sa.Column("code_prefix", sa.String(24), nullable=True))
    op.add_column("users", sa.Column("is_shop_foreman", sa.Boolean(), nullable=True))
    op.create_table("user_code_sequences",
                    sa.Column("code_prefix", sa.String(24), primary_key=True),
                    sa.Column("series", sa.Integer(), primary_key=True),
                    sa.Column("last_number", sa.Integer(), nullable=False))


def downgrade():
    op.drop_table("user_code_sequences")
    op.drop_column("users", "is_shop_foreman")
    op.drop_column("organizations", "code_prefix")
