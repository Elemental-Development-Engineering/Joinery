"""App-owned SQLite schema version helpers.

Joinery never imposes a global migration history; each consumer app passes its
own ordered list of versioned migration functions.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from sqlalchemy import Connection, Engine, text

from joinery.db.engine import WRITE_OPTIONS

__all__ = ["MigrationStep", "SchemaStatus", "apply_migrations", "current_revision", "schema_status"]

MigrationFn = Callable[[Connection], None]


@dataclass(frozen=True, slots=True)
class MigrationStep:
    revision: str
    upgrade: MigrationFn


@dataclass(frozen=True, slots=True)
class SchemaStatus:
    current: str | None
    head: str | None
    up_to_date: bool


def _ensure_table(conn: Connection) -> None:
    conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS _joinery_schema_version ("
            "  revision TEXT PRIMARY KEY NOT NULL,"
            "  applied_at TEXT NOT NULL DEFAULT (datetime(\x27now\x27))"
            ")"
        )
    )


def current_revision(engine: Engine) -> str | None:
    with engine.connect() as conn:
        exists = conn.execute(
            text(
                "SELECT 1 FROM sqlite_master WHERE type=\x27table\x27 "
                "AND name=\x27_joinery_schema_version\x27"
            )
        ).first()
        if exists is None:
            return None
        row = conn.execute(
            text("SELECT revision FROM _joinery_schema_version ORDER BY rowid DESC LIMIT 1")
        ).first()
        return str(row[0]) if row is not None else None


def schema_status(engine: Engine, steps: Sequence[MigrationStep]) -> SchemaStatus:
    head = steps[-1].revision if steps else None
    cur = current_revision(engine)
    return SchemaStatus(current=cur, head=head, up_to_date=(cur == head))


def apply_migrations(engine: Engine, steps: Sequence[MigrationStep]) -> list[str]:
    """Apply pending app-owned migrations atomically, preserving existing rows."""
    applied: list[str] = []
    with engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
        _ensure_table(conn)
        done = {
            str(r[0])
            for r in conn.execute(text("SELECT revision FROM _joinery_schema_version")).all()
        }
        for step in steps:
            if step.revision in done:
                continue
            step.upgrade(conn)
            conn.execute(
                text("INSERT INTO _joinery_schema_version (revision) VALUES (:rev)"),
                {"rev": step.revision},
            )
            applied.append(step.revision)
    return applied
