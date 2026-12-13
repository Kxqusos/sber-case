"""Store the engineer's ordered draft with its selected equipment on the passport."""

from alembic import op

revision = "0009"
down_revision = "0008"


def upgrade():
    op.execute("ALTER TABLE cards ADD COLUMN plan_edit jsonb")


def downgrade():
    op.execute("ALTER TABLE cards DROP COLUMN plan_edit")
