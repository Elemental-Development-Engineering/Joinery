"""App-owned Alembic migration integration and pre-migration snapshot helpers.

Joinery does NOT impose a global schema or competing migration engine.
Each consumer application owns its Alembic script directory and revision history.
"""

from __future__ import annotations

import shutil
import sqlite3
import time
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import URL, Engine

from joinery.db.engine import make_private_dirs

__all__ = [
    "MigrationError",
    "MigrationResult",
    "SchemaState",
    "SchemaStatus",
    "UnsupportedRevisionError",
    "alembic_config",
    "current_revisions",
    "head_revisions",
    "schema_status",
    "snapshot_sqlite_database",
    "upgrade_database",
]


class MigrationError(RuntimeError):
    """Base error raised when schema inspection or migration fails."""


class UnsupportedRevisionError(MigrationError):
    """Raised when the database is at an unknown, newer, or divergent Alembic revision."""


class SchemaState(StrEnum):
    EMPTY = "empty"
    BEHIND = "behind"
    UP_TO_DATE = "up_to_date"
    UNSUPPORTED_FUTURE = "unsupported_future"
    DIVERGENT = "divergent"


@dataclass(frozen=True, slots=True)
class SchemaStatus:
    state: SchemaState
    current: tuple[str, ...]
    heads: tuple[str, ...]

    @property
    def up_to_date(self) -> bool:
        return self.state == SchemaState.UP_TO_DATE


@dataclass(frozen=True, slots=True)
class MigrationResult:
    previous_revisions: tuple[str, ...]
    new_revisions: tuple[str, ...]
    snapshot_path: Path | None


def alembic_config(db_path: Path, script_location: Path) -> Config:
    """Build an Alembic Config bound to ``db_path`` and the app-owned ``script_location``."""
    cfg = Config()
    cfg.set_main_option("script_location", str(script_location))
    url = URL.create("sqlite+pysqlite", database=str(db_path))
    cfg.set_main_option("sqlalchemy.url", url.render_as_string(hide_password=False))
    return cfg


def head_revisions(script_location: Path) -> tuple[str, ...]:
    scripts = ScriptDirectory(str(script_location))
    return tuple(sorted(scripts.get_heads()))


def _known_revisions(script_location: Path) -> frozenset[str]:
    scripts = ScriptDirectory(str(script_location))
    return frozenset(rev.revision for rev in scripts.walk_revisions())


def current_revisions(engine: Engine) -> tuple[str, ...]:
    with engine.connect() as conn:
        ctx = MigrationContext.configure(conn)
        return tuple(sorted(ctx.get_current_heads()))


def schema_status(engine: Engine, script_location: Path) -> SchemaStatus:
    heads = head_revisions(script_location)
    known = _known_revisions(script_location)
    current = current_revisions(engine)

    if not current:
        return SchemaStatus(state=SchemaState.EMPTY, current=(), heads=heads)
    if len(current) > 1 and len(heads) <= 1:
        return SchemaStatus(state=SchemaState.DIVERGENT, current=current, heads=heads)
    if any(rev not in known for rev in current):
        return SchemaStatus(state=SchemaState.UNSUPPORTED_FUTURE, current=current, heads=heads)
    if current == heads:
        return SchemaStatus(state=SchemaState.UP_TO_DATE, current=current, heads=heads)
    return SchemaStatus(state=SchemaState.BEHIND, current=current, heads=heads)


def snapshot_sqlite_database(db_path: Path, snapshot_dir: Path) -> Path:
    """Take a consistent online SQLite backup before migrating an existing database."""
    make_private_dirs(snapshot_dir)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    dest = snapshot_dir / f"{db_path.stem}.pre-migrate.{stamp}.{time.time_ns() % 1000000}.sqlite3"
    src = sqlite3.connect(str(db_path), timeout=5.0)
    dst = sqlite3.connect(str(dest))
    try:
        src.backup(dst)
        dst.execute("PRAGMA wal_checkpoint(FULL)")
    except Exception:
        dst.close()
        dest.unlink(missing_ok=True)
        raise
    finally:
        src.close()
    dst.close()
    dest.chmod(0o600)
    return dest


def upgrade_database(
    engine: Engine,
    db_path: Path,
    script_location: Path,
    *,
    snapshot_dir: Path | None = None,
    target: str = "head",
) -> MigrationResult:
    """Safely upgrade an app-owned Alembic database.

    - Refuses unknown, newer, or divergent revisions before making any change.
    - Creates a consistent pre-migration SQLite snapshot when upgrading a non-empty DB.
    - Leaves the snapshot intact if the upgrade fails so the operator can restore cleanly.
    """
    status = schema_status(engine, script_location)
    if status.state in (SchemaState.UNSUPPORTED_FUTURE, SchemaState.DIVERGENT):
        raise UnsupportedRevisionError(
            f"Refusing to migrate database in state {status.state.value!r}: "
            f"current={status.current}, heads={status.heads}"
        )
    if status.state == SchemaState.UP_TO_DATE and target == "head":
        return MigrationResult(
            previous_revisions=status.current,
            new_revisions=status.current,
            snapshot_path=None,
        )

    snap: Path | None = None
    if db_path.exists() and db_path.stat().st_size > 0 and status.current:
        dest_dir = snapshot_dir or (db_path.parent / "snapshots")
        snap = snapshot_sqlite_database(db_path, dest_dir)

    cfg = alembic_config(db_path, script_location)
    try:
        command.upgrade(cfg, target)
    except Exception as exc:
        if snap is not None and snap.exists():
            raise MigrationError(
                f"Migration failed ({exc}); pre-migration snapshot preserved at {snap}"
            ) from exc
        raise MigrationError(f"Migration failed: {exc}") from exc

    new_revs = current_revisions(engine)
    return MigrationResult(
        previous_revisions=status.current,
        new_revisions=new_revs,
        snapshot_path=snap,
    )


def restore_snapshot(snapshot_path: Path, db_path: Path) -> None:
    """Restore a pre-migration snapshot over ``db_path`` (caller must hold InstanceLock)."""
    for suffix in ("-wal", "-shm"):
        Path(f"{db_path}{suffix}").unlink(missing_ok=True)
    shutil.copy2(snapshot_path, db_path)
    db_path.chmod(0o600)
