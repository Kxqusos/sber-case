"""Separate local demo sessions from authenticated project users."""

from alembic import op

revision = "0013"
down_revision = "0012"


def upgrade():
    # Earlier sessions have no authentication method. They cannot authorize a request.
    op.execute("""
        CREATE TABLE accounts (
            id text PRIMARY KEY, username text UNIQUE NOT NULL,
            display_name text NOT NULL, password_hash text NOT NULL,
            active boolean NOT NULL DEFAULT true,
            updated_at timestamptz NOT NULL DEFAULT now()
        );
        ALTER TABLE sessions ADD COLUMN auth_kind text CHECK (auth_kind IN ('local', 'password')),
            ADD COLUMN idle_until timestamptz;
        CREATE INDEX sessions_by_user ON sessions(user_id);
        CREATE TABLE login_attempts (
            bucket text PRIMARY KEY, failures int NOT NULL,
            expires_at timestamptz NOT NULL
        );
        CREATE INDEX attempts_expiry ON login_attempts(expires_at);
    """)


def downgrade():
    op.execute("""
        DELETE FROM sessions WHERE auth_kind IS NOT NULL;
        DROP INDEX sessions_by_user;
        ALTER TABLE sessions DROP COLUMN idle_until, DROP COLUMN auth_kind;
        DROP TABLE login_attempts, accounts;
    """)
