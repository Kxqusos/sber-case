"""Drawing evidence, versioned review events and an independent durable review queue."""

from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade():
    op.execute("""
    ALTER TABLE cards
       ADD COLUMN latest_job jsonb,
       ADD COLUMN findings jsonb NOT NULL DEFAULT '[]',
       ADD COLUMN check_run_id text,
       ADD COLUMN tool_request jsonb,
       ADD COLUMN selected_tool jsonb;
    ALTER TABLE card_versions
       ADD COLUMN event jsonb,
       ADD COLUMN check_run jsonb;
    CREATE TABLE evidence (
        project_id text NOT NULL, id text NOT NULL,
        document_version_id text NOT NULL, execution text, figure text,
        address jsonb NOT NULL, raw_text text, updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        PRIMARY KEY(project_id,id),
        FOREIGN KEY(project_id,document_version_id) REFERENCES documents(project_id,version_id)
    );
    CREATE INDEX evidence_by_source ON evidence(project_id,document_version_id,updated_at,id);
    CREATE TABLE review_jobs (
        project_id text NOT NULL, id text NOT NULL, card_id text NOT NULL,
        version int NOT NULL, input_version int NOT NULL, document_version_id text NOT NULL,
        kind text NOT NULL CHECK (kind IN ('extract','check')),
        status text NOT NULL DEFAULT 'queued',
        regions jsonb NOT NULL, result jsonb, error jsonb,
        attempt int NOT NULL DEFAULT 0, lease_until timestamptz, next_attempt_at timestamptz,
        updated_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY(project_id,id),
        FOREIGN KEY(project_id,card_id,version) REFERENCES card_versions(project_id,card_id,version),
        FOREIGN KEY(project_id,document_version_id) REFERENCES documents(project_id,version_id)
    );
    CREATE INDEX review_queue ON review_jobs(status, updated_at)
        WHERE status IN ('queued','running','retry_wait');
    CREATE UNIQUE INDEX active_review ON review_jobs(project_id,card_id)
        WHERE status IN ('queued','running','retry_wait');
    """)


def downgrade():
    op.execute("""
    DROP TABLE review_jobs, evidence;
    ALTER TABLE card_versions DROP COLUMN event, DROP COLUMN check_run;
    ALTER TABLE cards DROP COLUMN latest_job, DROP COLUMN findings,
        DROP COLUMN check_run_id, DROP COLUMN tool_request, DROP COLUMN selected_tool;
    """)
