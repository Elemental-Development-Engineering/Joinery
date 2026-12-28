"""Synthetic collections/items schema and app-owned migrations."""

from __future__ import annotations

from joinery.db.migrations import MigrationStep
from sqlalchemy import Connection, text


def _m001_initial(conn: Connection) -> None:
    conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS collections ("
            "  id TEXT PRIMARY KEY NOT NULL,"
            "  title TEXT NOT NULL,"
            "  created_at TEXT NOT NULL DEFAULT (datetime(\x27now\x27))"
            ")"
        )
    )
    conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS items ("
            "  id TEXT PRIMARY KEY NOT NULL,"
            "  collection_id TEXT NOT NULL REFERENCES collections(id) ON DELETE CASCADE,"
            "  name TEXT NOT NULL,"
            "  note TEXT NOT NULL DEFAULT \x27\x27,"
            "  created_at TEXT NOT NULL DEFAULT (datetime(\x27now\x27))"
            ")"
        )
    )


MIGRATIONS: tuple[MigrationStep, ...] = (MigrationStep("0001_initial", _m001_initial),)
