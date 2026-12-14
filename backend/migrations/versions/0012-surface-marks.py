"""Keep geometry proposals separate from the single-value passport fields."""

from alembic import op

revision = "0012"
down_revision = "0011"


def upgrade():
    op.execute("ALTER TABLE cards ADD COLUMN surface_marks jsonb")


def downgrade():
    op.execute("ALTER TABLE cards DROP COLUMN surface_marks")
