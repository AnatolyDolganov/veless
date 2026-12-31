"""Add TOTP two-factor authentication columns to users."""
from alembic import op
import sqlalchemy as sa

revision = "c4d8e1f2a3b5"
down_revision = "b8d4e2f6c9a1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("users") as batch:
        batch.add_column(sa.Column("totp_secret", sa.String(64), nullable=True))
        batch.add_column(sa.Column("totp_enabled", sa.Boolean(), nullable=True))
        batch.add_column(sa.Column("totp_recovery_codes", sa.Text(), nullable=True))
        batch.add_column(sa.Column("totp_last_step", sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("users") as batch:
        batch.drop_column("totp_last_step")
        batch.drop_column("totp_recovery_codes")
        batch.drop_column("totp_enabled")
        batch.drop_column("totp_secret")
