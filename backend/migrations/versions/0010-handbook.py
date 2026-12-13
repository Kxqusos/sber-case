"""An operator can publish one immutable copy of each DjVu handbook per project."""

from alembic import op

revision = "0010"
down_revision = "0009"


def upgrade():
    op.execute("""
        ALTER TABLE documents DROP CONSTRAINT documents_kind_check;
        ALTER TABLE documents ADD CONSTRAINT documents_kind_check
            CHECK (kind IN ('drawing','equipment','handbook'));
        CREATE UNIQUE INDEX handbook_by_content
            ON documents(project_id,sha256) WHERE kind='handbook';
    """)


def downgrade():
    # Refuse a downgrade with live books rather than relabelling them as PDFs.
    op.execute("""
        DROP INDEX handbook_by_content;
        ALTER TABLE documents DROP CONSTRAINT documents_kind_check;
        ALTER TABLE documents ADD CONSTRAINT documents_kind_check
            CHECK (kind IN ('drawing','equipment'));
    """)
