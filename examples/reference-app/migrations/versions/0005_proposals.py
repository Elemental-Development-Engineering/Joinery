"""Add app-owned proposals table for J2-D (separate submission and review rationale)."""

from __future__ import annotations

from alembic import op

revision = "0005_proposals"
down_revision = "0004_commands_audit"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS proposals (
            id TEXT PRIMARY KEY NOT NULL,
            status TEXT NOT NULL,
            submitter_id TEXT NOT NULL,
            submitter_kind TEXT NOT NULL,
            credential_id TEXT,
            sponsor_id TEXT,
            operations_json TEXT NOT NULL,
            resource_ids_json TEXT NOT NULL,
            rationale TEXT NOT NULL DEFAULT '',
            review_rationale TEXT NOT NULL DEFAULT '',
            reviewer_id TEXT,
            created_at REAL NOT NULL,
            reviewed_at REAL
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_proposals_status ON proposals(status, created_at)")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_proposals_status")
    op.execute("DROP TABLE IF EXISTS proposals")
