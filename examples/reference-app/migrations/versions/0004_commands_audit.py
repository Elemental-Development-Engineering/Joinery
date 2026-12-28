"""Add idempotency_records, audit_events, and revision columns for J2-C."""

from __future__ import annotations

from alembic import op

revision = "0004_commands_audit"
down_revision = "0003_agent_identity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE collections ADD COLUMN revision INTEGER NOT NULL DEFAULT 1")
    op.execute("ALTER TABLE items ADD COLUMN revision INTEGER NOT NULL DEFAULT 1")
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS idempotency_records (
            actor_kind TEXT NOT NULL,
            actor_id TEXT NOT NULL,
            operation TEXT NOT NULL,
            key_sha256 TEXT NOT NULL,
            fingerprint TEXT NOT NULL,
            entity_type TEXT NOT NULL,
            entity_id TEXT NOT NULL,
            entity_revision INTEGER,
            resource_id TEXT,
            result_json TEXT NOT NULL,
            expires_at REAL NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            PRIMARY KEY (actor_kind, actor_id, operation, key_sha256)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS audit_events (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id TEXT NOT NULL UNIQUE,
            occurred_at REAL NOT NULL,
            operation TEXT NOT NULL,
            actor_id TEXT NOT NULL,
            actor_kind TEXT NOT NULL,
            credential_id TEXT,
            sponsor_id TEXT,
            request_id TEXT NOT NULL,
            entity_type TEXT NOT NULL,
            entity_id TEXT NOT NULL,
            entity_revision INTEGER,
            summary_json TEXT NOT NULL,
            proposal_id TEXT
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_audit_events_entity ON audit_events(entity_type, entity_id)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_audit_events_entity")
    op.execute("DROP TABLE IF EXISTS audit_events")
    op.execute("DROP TABLE IF EXISTS idempotency_records")
