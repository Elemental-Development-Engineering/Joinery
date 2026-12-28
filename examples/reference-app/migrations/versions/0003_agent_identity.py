"""Add app-owned agent identity tables and human resource grants."""

from __future__ import annotations

from alembic import op

revision = "0003_agent_identity"
down_revision = "0002_human_identity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE users ADD COLUMN resource_grants_json TEXT")
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS agents (
            id TEXT PRIMARY KEY NOT NULL,
            name TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT \x27\x27,
            sponsor_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            disabled INTEGER NOT NULL DEFAULT 0,
            scopes_json TEXT NOT NULL,
            resource_grants_json TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime(\x27now\x27)),
            updated_at TEXT NOT NULL DEFAULT (datetime(\x27now\x27))
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_credentials (
            id TEXT PRIMARY KEY NOT NULL,
            agent_id TEXT NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
            prefix TEXT NOT NULL,
            secret_sha256 TEXT NOT NULL,
            scopes_json TEXT,
            expires_at REAL NOT NULL,
            revoked_at REAL,
            created_at TEXT NOT NULL DEFAULT (datetime(\x27now\x27))
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_agents_sponsor_id ON agents(sponsor_id)")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_agent_credentials_agent_id ON agent_credentials(agent_id)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_agent_credentials_agent_id")
    op.execute("DROP INDEX IF EXISTS ix_agents_sponsor_id")
    op.execute("DROP TABLE IF EXISTS agent_credentials")
    op.execute("DROP TABLE IF EXISTS agents")
