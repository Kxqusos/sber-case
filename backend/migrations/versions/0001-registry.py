"""Local project, drawing imports, draft registry and replay protection."""

from alembic import op

revision = "0001"
down_revision = None


def upgrade():
    op.execute("""
    CREATE TABLE sessions (
        token_hash text PRIMARY KEY, user_id text NOT NULL, expires_at timestamptz NOT NULL
    );
    CREATE TABLE documents (
        project_id text NOT NULL, id text NOT NULL, version_id text NOT NULL,
        filename text NOT NULL, sha256 text NOT NULL, size_bytes int NOT NULL,
        pages int, uploaded_by text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY(project_id, id), UNIQUE(project_id, version_id)
    );
    CREATE TABLE jobs (
        project_id text NOT NULL, id text NOT NULL, version_id text NOT NULL,
        status text NOT NULL DEFAULT 'queued', attempt int NOT NULL DEFAULT 0,
        updated_at timestamptz NOT NULL DEFAULT now(), lease_until timestamptz,
        error jsonb,
        PRIMARY KEY(project_id, id), UNIQUE(project_id, version_id),
        FOREIGN KEY(project_id, version_id) REFERENCES documents(project_id, version_id)
    );
    CREATE INDEX jobs_claim ON jobs(status, updated_at);
    CREATE SEQUENCE series_number START 24;
    CREATE TABLE cards (
        project_id text NOT NULL, id text NOT NULL, series_id text NOT NULL,
        revision int NOT NULL DEFAULT 1, version int NOT NULL DEFAULT 1,
        input_version int NOT NULL DEFAULT 1, stage text NOT NULL DEFAULT 'draft',
        name text NOT NULL, execution text NOT NULL, figure text NOT NULL,
        author_id text NOT NULL, assignee_id text, drawing_version_id text NOT NULL,
        catalog_snapshot_id text, fields jsonb NOT NULL DEFAULT '[]',
        updated_at timestamptz NOT NULL DEFAULT now(),
        open_findings int NOT NULL DEFAULT 0, sample boolean NOT NULL DEFAULT false,
        PRIMARY KEY(project_id, id), UNIQUE(project_id, series_id, revision),
        FOREIGN KEY(project_id, drawing_version_id) REFERENCES documents(project_id, version_id)
    );
    CREATE INDEX card_registry ON cards(project_id, updated_at DESC, id DESC);
    CREATE TABLE card_versions (
        project_id text NOT NULL, card_id text NOT NULL, version int NOT NULL,
        snapshot jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY(project_id, card_id, version),
        FOREIGN KEY(project_id, card_id) REFERENCES cards(project_id, id)
    );
    CREATE TABLE commands (
        scope text PRIMARY KEY, fingerprint text NOT NULL, status int NOT NULL,
        headers jsonb NOT NULL, body jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE TABLE audit_events (
        request_id text PRIMARY KEY, project_id text NOT NULL, user_id text NOT NULL,
        action text NOT NULL, object_id text NOT NULL, version int,
        created_at timestamptz NOT NULL DEFAULT now()
    );
    """)


def downgrade():
    op.execute("""
    DROP TABLE audit_events, commands, card_versions, cards, jobs, documents, sessions;
    DROP SEQUENCE series_number;
    """)
