"""A separate queue prevents a rolling upgrade's old workers from claiming draft jobs."""

from alembic import op

revision = "0004"
down_revision = "0003"


def upgrade():
    op.execute("""
    CREATE TABLE report_jobs (
        LIKE review_jobs INCLUDING DEFAULTS,
        report_id text, report jsonb,
        PRIMARY KEY(project_id,id),
        UNIQUE(project_id,report_id),
        CHECK (kind='report'),
        CHECK ((status='succeeded') = (report_id IS NOT NULL AND report IS NOT NULL)),
        FOREIGN KEY(project_id,card_id,version) REFERENCES card_versions(project_id,card_id,version),
        FOREIGN KEY(project_id,document_version_id) REFERENCES documents(project_id,version_id)
    );
    CREATE INDEX report_queue ON report_jobs(status, updated_at)
        WHERE status IN ('queued','running','retry_wait');
    CREATE INDEX published_drafts ON report_jobs(project_id,card_id,updated_at,report_id)
        WHERE status='succeeded';
    """)


def downgrade():
    op.execute("DROP TABLE report_jobs")
