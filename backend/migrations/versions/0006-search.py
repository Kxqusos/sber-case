"""Private, versioned lexical index and optional pgvector collection."""

from alembic import op

revision = "0006"
down_revision = "0005"


def upgrade():
    op.execute("""
    CREATE TABLE search_documents (
        project_id text NOT NULL, document_version_id text NOT NULL, revision text NOT NULL,
        state text NOT NULL CHECK (state IN ('running','ready','failed')),
        attempt integer NOT NULL DEFAULT 1, lease_until timestamptz,
        updated_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY(project_id, document_version_id, revision),
        FOREIGN KEY(project_id,document_version_id)
            REFERENCES documents(project_id,version_id) ON DELETE CASCADE
    );
    CREATE TABLE search_fragments (
        project_id text NOT NULL, document_version_id text NOT NULL, revision text NOT NULL,
        evidence_id text NOT NULL, kind text NOT NULL, metadata jsonb NOT NULL,
        terms tsvector NOT NULL,
        PRIMARY KEY(project_id,evidence_id),
        FOREIGN KEY(project_id,document_version_id,revision)
            REFERENCES search_documents(project_id,document_version_id,revision) ON DELETE CASCADE,
        FOREIGN KEY(project_id,evidence_id) REFERENCES evidence(project_id,id) ON DELETE CASCADE
    );
    CREATE INDEX search_source ON search_fragments(project_id,document_version_id,revision);
    CREATE INDEX search_terms ON search_fragments USING gin(terms);
    CREATE TABLE search_vectors (
        project_id text NOT NULL, evidence_id text NOT NULL, profile text NOT NULL,
        state text NOT NULL CHECK (state IN ('running','ready','failed')),
        attempt integer NOT NULL DEFAULT 1, lease_until timestamptz,
        updated_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY(project_id,evidence_id,profile),
        FOREIGN KEY(project_id,evidence_id) REFERENCES search_fragments(project_id,evidence_id)
            ON DELETE CASCADE
    );
    """)
    # Keep PostgreSQL without the optional extension usable. A tenant's search_path
    # need not include public, and an existing extension can live in another schema.
    op.execute("""
    DO $$
    DECLARE ext_schema text;
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_available_extensions WHERE name='vector') THEN
            BEGIN
                CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;
            EXCEPTION WHEN insufficient_privilege THEN
                RAISE NOTICE 'Vector extension not installed: insufficient permission';
            END;
        END IF;
        SELECT n.nspname INTO ext_schema
        FROM pg_extension e JOIN pg_namespace n ON e.extnamespace=n.oid
        WHERE e.extname='vector' AND has_schema_privilege(n.oid,'USAGE');
        IF ext_schema IS NOT NULL THEN
            EXECUTE format('ALTER TABLE search_vectors ADD COLUMN embedding %I.vector(1024)', ext_schema);
        END IF;
    END $$;
    """)


def downgrade():
    # The extension can be shared by other applications in the same database.
    op.execute("DROP TABLE search_vectors, search_fragments, search_documents")
