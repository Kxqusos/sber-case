"""Hide superseded entries from the registry without rewriting card history."""

from alembic import op

revision = "0014"
down_revision = "0013"


def upgrade():
    op.execute("""
        CREATE TABLE registry_hidden_cards (
            project_id text NOT NULL,
            card_id text NOT NULL,
            hidden_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (project_id, card_id),
            FOREIGN KEY (project_id, card_id) REFERENCES cards(project_id, id) ON DELETE CASCADE
        );
        CREATE INDEX cards_by_drawing ON cards(project_id, drawing_version_id) INCLUDE (sample);
    """)


def downgrade():
    op.execute("""
        DROP INDEX cards_by_drawing;
        DROP TABLE registry_hidden_cards;
    """)
