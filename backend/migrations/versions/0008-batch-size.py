"""Optional number of parts in the batch, independent of tool quantities."""

from alembic import op

revision = "0008"
down_revision = "0007"


def upgrade():
    op.execute(
        "ALTER TABLE cards ADD COLUMN batch_size integer CHECK (batch_size BETWEEN 1 AND 1000000)"
    )


def downgrade():
    op.execute("ALTER TABLE cards DROP COLUMN batch_size")
