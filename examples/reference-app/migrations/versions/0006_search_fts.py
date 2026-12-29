"""Add app-owned FTS5 search_index virtual table and backfill canonical rows."""

from __future__ import annotations

from alembic import op

revision = "0006_search_fts"
down_revision = "0005_proposals"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS search_index USING fts5(
            entity_type UNINDEXED,
            entity_id UNINDEXED,
            resource_id UNINDEXED,
            title,
            body,
            tokenize='unicode61'
        )
        """
    )
    op.execute(
        """
        INSERT INTO search_index (entity_type, entity_id, resource_id, title, body)
        SELECT 'collection', id, id, title, '' FROM collections
        """
    )
    op.execute(
        """
        INSERT INTO search_index (entity_type, entity_id, resource_id, title, body)
        SELECT 'item', id, collection_id, name, note FROM items
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS search_index")
