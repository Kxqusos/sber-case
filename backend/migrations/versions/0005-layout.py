"""Persist the public first-sheet layout alongside the immutable document version."""

from alembic import op

revision = "0005"
down_revision = "0004"


def upgrade():
    op.execute("ALTER TABLE documents ADD COLUMN drawing_layout jsonb")


def downgrade():
    op.execute("ALTER TABLE documents DROP COLUMN drawing_layout")
