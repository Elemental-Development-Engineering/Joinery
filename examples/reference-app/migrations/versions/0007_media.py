"""Application-owned durable work and attachment records."""

from alembic import op

revision = "0007_media"
down_revision = "0006_search_fts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE joinery_assets (
    ref TEXT NOT NULL, variant TEXT NOT NULL, resource TEXT NOT NULL REFERENCES collections(id),
    digest TEXT NOT NULL, size INTEGER NOT NULL, provenance TEXT NOT NULL,
    PRIMARY KEY(ref,variant))""")
    op.execute("""CREATE TABLE joinery_jobs(
 id TEXT PRIMARY KEY, kind TEXT NOT NULL, payload TEXT NOT NULL,
 principal TEXT NOT NULL, credential TEXT, resource TEXT NOT NULL,
 status TEXT NOT NULL, attempt INTEGER NOT NULL DEFAULT 0,
 due REAL NOT NULL, ticket TEXT)""")


def downgrade() -> None:
    op.drop_table("joinery_jobs")
    op.drop_table("joinery_assets")
