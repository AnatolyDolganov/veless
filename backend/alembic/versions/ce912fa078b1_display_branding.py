"""Store application display names independently of site records."""
from alembic import op
import sqlalchemy as sa

revision = 'ce912fa078b1'
down_revision = '7a81c9db43ef'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('display_branding',
                    sa.Column('id', sa.Integer(), primary_key=True),
                    sa.Column('title', sa.String(255), nullable=False),
                    sa.Column('short_title', sa.String(255), nullable=False),
                    sa.Column('revision', sa.Integer(), nullable=False),
                    sa.CheckConstraint('id = 1', name='ck_display_branding_singleton'))


def downgrade():
    op.drop_table('display_branding')
