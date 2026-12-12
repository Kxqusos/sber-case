"""Read-only, project-scoped tool snapshots, preserving physical Excel addresses."""

from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade():
    op.execute("""
        CREATE TABLE inventory_snapshots (
            project_id text NOT NULL, id text NOT NULL, sha256 text NOT NULL,
            as_of date NOT NULL, row_count int NOT NULL CHECK (row_count > 0),
            updated_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (project_id, id), UNIQUE (project_id, sha256)
        );
        CREATE TABLE inventory_rows (
            project_id text NOT NULL, snapshot_id text NOT NULL,
            row_number int NOT NULL CHECK (row_number > 0),
            raw_name text NOT NULL, normalized text NOT NULL,
            unit text NOT NULL, available numeric NOT NULL CHECK (available >= 0),
            attributes jsonb NOT NULL,
            PRIMARY KEY (project_id, snapshot_id, row_number),
            FOREIGN KEY (project_id,snapshot_id) REFERENCES inventory_snapshots(project_id,id)
        );
        CREATE INDEX inventory_taps ON inventory_rows (project_id, snapshot_id, row_number)
        WHERE attributes->>'kind' = 'tap';
    """)


def downgrade():
    op.execute("DROP TABLE inventory_rows, inventory_snapshots")
