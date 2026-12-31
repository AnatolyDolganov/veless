"""Add AI bridge draft proposals table."""
from alembic import op
import sqlalchemy as sa

revision = "a4e9c2d61b08"
down_revision = "c4d8e1f2a3b5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ai_bridge_proposals",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("kind", sa.String(32), nullable=False, server_default="tree_import"),
        sa.Column("album_id", sa.Integer(), nullable=False),
        sa.Column("revision_id", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="draft"),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("source_tag", sa.String(64), nullable=False, server_default="ИИ-агент"),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["album_id"], ["drawing_albums.id"], ondelete="CASCADE"),
    )
    op.create_index("ix_ai_bridge_proposals_album_id", "ai_bridge_proposals", ["album_id"])


def downgrade() -> None:
    op.drop_index("ix_ai_bridge_proposals_album_id", table_name="ai_bridge_proposals")
    op.drop_table("ai_bridge_proposals")
