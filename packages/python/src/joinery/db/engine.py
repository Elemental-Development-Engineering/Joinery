"""SQLite engine configured with WAL, FK enforcement, and explicit BEGIN modes.

Adapted from Elemental-Development-Engineering/Slipcase (MIT License, b903a064e1e2).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from sqlalchemy import URL, Engine, create_engine, event

__all__ = [
    "BEGIN_OPTION",
    "BUSY_TIMEOUT_MS",
    "PRAGMAS",
    "WRITE_OPTIONS",
    "apply_pragmas",
    "create_db_engine",
    "make_private_dirs",
]

BEGIN_OPTION = "joinery_begin"
WRITE_OPTIONS: dict[str, Any] = {BEGIN_OPTION: "IMMEDIATE"}
BUSY_TIMEOUT_MS = 5000

PRAGMAS = (
    "PRAGMA trusted_schema = OFF",
    "PRAGMA foreign_keys=ON",
    "PRAGMA journal_mode=WAL",
    f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}",
    "PRAGMA synchronous=NORMAL",
)


def make_private_dirs(path: Path) -> None:
    """Create ``path`` and any missing parents with mode 0700."""
    missing: list[Path] = []
    current = path
    while not current.exists():
        missing.append(current)
        if current.parent == current:
            break
        current = current.parent
    for directory in reversed(missing):
        directory.mkdir(mode=0o700, exist_ok=True)


def apply_pragmas(dbapi_connection: sqlite3.Connection) -> None:
    """Apply Joinery SQLite safety PRAGMAs to a raw sqlite3 connection."""
    cursor = dbapi_connection.cursor()
    try:
        for pragma in PRAGMAS:
            cursor.execute(pragma)
    finally:
        cursor.close()


def create_db_engine(
    path: Path,
    *,
    create_dirs: bool = True,
    begin_option: str = BEGIN_OPTION,
) -> Engine:
    """Open a local SQLite engine with WAL, foreign keys, and explicit BEGIN handling."""
    if create_dirs:
        make_private_dirs(path.parent)
    url = URL.create("sqlite+pysqlite", database=str(path))
    engine = create_engine(
        url,
        connect_args={"check_same_thread": False, "timeout": BUSY_TIMEOUT_MS / 1000},
    )

    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_connection: sqlite3.Connection, _record: Any) -> None:
        dbapi_connection.isolation_level = None
        apply_pragmas(dbapi_connection)

    @event.listens_for(engine, "begin")
    def _on_begin(conn: Any) -> None:
        mode = conn.get_execution_options().get(begin_option, "DEFERRED")
        if mode not in ("DEFERRED", "IMMEDIATE", "EXCLUSIVE"):
            raise ValueError(f"unsupported begin mode {mode!r}")
        conn.exec_driver_sql(f"BEGIN {mode}")

    return engine
