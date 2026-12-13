"""Append-only versions of a project's operation time rules."""

from alembic import op

revision = "0011"
down_revision = "0010"


def upgrade():
    op.execute("""
        CREATE TABLE time_standards (
            project_id text NOT NULL,
            id text NOT NULL,
            series_id text NOT NULL,
            version integer NOT NULL CHECK (version > 0),
            kind text CHECK (kind IN ('preparation', 'casting', 'turning', 'milling',
                                      'drilling', 'threading', 'finishing', 'inspection')),
            rule jsonb NOT NULL CHECK (jsonb_typeof(rule) = 'object'),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (project_id, id),
            UNIQUE (project_id, series_id, version),
            CHECK ((version = 1) = (id = series_id)),
            FOREIGN KEY (project_id, series_id) REFERENCES time_standards(project_id, id)
        );
        CREATE INDEX time_standards_by_project
            ON time_standards(project_id, created_at DESC, version DESC, id DESC);
    """)


def downgrade():
    op.execute("DROP TABLE time_standards")
