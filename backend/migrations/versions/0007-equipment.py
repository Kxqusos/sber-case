"""Distinguish operator-imported equipment references from drawings."""

from alembic import op

revision = "0007"
down_revision = "0006"


def upgrade():
    op.execute("""
        ALTER TABLE documents ADD COLUMN kind text NOT NULL DEFAULT 'drawing'
            CHECK (kind IN ('drawing','equipment'));
        CREATE UNIQUE INDEX equipment_by_content
            ON documents(project_id, sha256) WHERE kind='equipment';
    """)


def downgrade():
    op.execute("DROP INDEX equipment_by_content; ALTER TABLE documents DROP COLUMN kind")
