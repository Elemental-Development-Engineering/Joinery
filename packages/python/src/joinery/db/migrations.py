"""App-owned Alembic migration integration, verified snapshots, and crash-safe restore.

Adapted from Elemental-Development-Engineering/Slipcase db/snapshot.py (MIT License, b903a064e1e2).
Joinery does NOT impose a global schema or competing migration engine.
Each consumer application owns its Alembic script directory and linear single-head history.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import sqlite3
import stat
import time
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import URL, Engine

if TYPE_CHECKING:
    from joinery.lock import InstanceLock

from joinery.db.engine import make_private_dirs
from joinery.db.maintenance import (
    MaintenanceRecord,
    assert_no_pending_maintenance,
    clear_maintenance_record,
    write_maintenance_record,
)
from joinery.fs import publish_file, sibling_temp

__all__ = [
    "MigrationError",
    "MigrationResult",
    "RestoreResult",
    "SchemaState",
    "SchemaStatus",
    "SnapshotError",
    "SnapshotResult",
    "UnsupportedRevisionError",
    "alembic_config",
    "current_revisions",
    "head_revisions",
    "restore_snapshot",
    "schema_status",
    "snapshot_sqlite_database",
    "upgrade_database",
    "verify_database_file",
]

SIDE_FILES = ("-wal", "-shm", "-journal")


class SnapshotError(RuntimeError):
    """Raised when a SQLite snapshot fails integrity, safety, or restore checks."""


class MigrationError(RuntimeError):
    """Base error raised when schema inspection or migration fails."""


class UnsupportedRevisionError(MigrationError):
    """Raised when the database is unversioned-nonempty, unknown, newer, or divergent."""


class SchemaState(StrEnum):
    EMPTY = "empty"
    UNVERSIONED_NONEMPTY = "unversioned_nonempty"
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
class SnapshotResult:
    path: Path
    size_bytes: int
    sha256: str
    revisions: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class RestoreResult:
    path: Path
    revisions: tuple[str, ...]
    pre_restore_backup: Path | None


@dataclass(frozen=True, slots=True)
class MigrationResult:
    previous_revisions: tuple[str, ...]
    new_revisions: tuple[str, ...]
    snapshot_path: Path | None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = \x27table\x27 "
        "AND name NOT LIKE \x27sqlite_%\x27"
    ).fetchall()
    return {str(r[0]) for r in rows}


def _revisions_from_conn(conn: sqlite3.Connection, tables: set[str]) -> tuple[str, ...]:
    if "alembic_version" not in tables:
        return ()
    rows = conn.execute("SELECT version_num FROM alembic_version").fetchall()
    return tuple(sorted(str(r[0]) for r in rows))


def _integrity_check(conn: sqlite3.Connection) -> None:
    res = [str(r[0]) for r in conn.execute("PRAGMA integrity_check").fetchall()]
    if res != ["ok"]:
        summary = "; ".join(res[:5])
        raise SnapshotError(f"integrity_check failed: {summary}")
    fk = conn.execute("PRAGMA foreign_key_check").fetchall()
    if fk:
        raise SnapshotError(f"foreign_key_check reported {len(fk)} violation(s)")


def _connect_rw(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=5.0, isolation_level=None)
    conn.execute("PRAGMA trusted_schema = OFF")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def _assert_regular_no_symlink(path: Path) -> None:
    try:
        st = os.lstat(path)
    except FileNotFoundError as exc:
        raise SnapshotError(f"{path} does not exist") from exc
    if stat.S_ISLNK(st.st_mode):
        raise SnapshotError(f"{path} must not be a symlink")
    if not stat.S_ISREG(st.st_mode):
        raise SnapshotError(f"{path} is not a regular file")


def verify_database_file(path: Path) -> tuple[str, ...]:
    """Open ``path`` read-only, verify integrity and FKs, and return Alembic revisions."""
    _assert_regular_no_symlink(path)
    if path.stat().st_size == 0:
        raise SnapshotError(f"{path} is empty")
    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, isolation_level=None)
    except sqlite3.Error as exc:
        raise SnapshotError(f"Could not open {path}: {exc}") from exc
    try:
        try:
            conn.execute("PRAGMA trusted_schema = OFF")
            tables = _tables(conn)
        except sqlite3.DatabaseError as exc:
            raise SnapshotError(f"{path} is not a valid SQLite database: {exc}") from exc
        _integrity_check(conn)
        return _revisions_from_conn(conn, tables)
    finally:
        conn.close()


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


def _user_tables(engine: Engine) -> set[str]:
    with engine.connect() as conn:
        rows = conn.exec_driver_sql(
            "SELECT name FROM sqlite_master WHERE type = \x27table\x27 "
            "AND name NOT LIKE \x27sqlite_%\x27"
        ).fetchall()
        return {str(r[0]) for r in rows}


def schema_status(engine: Engine, script_location: Path) -> SchemaStatus:
    heads = head_revisions(script_location)
    if len(heads) > 1:
        return SchemaStatus(
            state=SchemaState.DIVERGENT, current=current_revisions(engine), heads=heads
        )
    known = _known_revisions(script_location)
    tables = _user_tables(engine)
    current = current_revisions(engine)

    if not current:
        non_alembic = {t for t in tables if t != "alembic_version"}
        if non_alembic:
            return SchemaStatus(state=SchemaState.UNVERSIONED_NONEMPTY, current=(), heads=heads)
        return SchemaStatus(state=SchemaState.EMPTY, current=(), heads=heads)
    if len(current) > 1:
        return SchemaStatus(state=SchemaState.DIVERGENT, current=current, heads=heads)
    if any(rev not in known for rev in current):
        return SchemaStatus(state=SchemaState.UNSUPPORTED_FUTURE, current=current, heads=heads)
    if current == heads:
        return SchemaStatus(state=SchemaState.UP_TO_DATE, current=current, heads=heads)
    return SchemaStatus(state=SchemaState.BEHIND, current=current, heads=heads)


def snapshot_sqlite_database(db_path: Path, snapshot_dir: Path) -> Path:
    """Create a verified, atomic, private online SQLite backup before migrating."""
    _assert_regular_no_symlink(db_path)
    make_private_dirs(snapshot_dir)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    dest = snapshot_dir / f"{db_path.stem}.pre-migrate.{stamp}.{time.time_ns() % 1000000}.sqlite3"
    with sibling_temp(dest) as (tmp, handle), contextlib.closing(_connect_rw(db_path)) as src:
        dst = _connect_rw(tmp)
        try:
            src.backup(dst)
            dst.execute("PRAGMA journal_mode=DELETE")
            _integrity_check(dst)
        finally:
            dst.close()
        handle.flush()
        os.fsync(handle.fileno())
        publish_file(tmp, dest)
    verify_database_file(dest)
    return dest


def upgrade_database(
    engine: Engine,
    db_path: Path,
    script_location: Path,
    *,
    data_dir: Path,
    instance_lock: InstanceLock,
    snapshot_dir: Path | None = None,
    target: str = "head",
) -> MigrationResult:
    """Safely upgrade an app-owned linear single-head Alembic database.

    - Refuses unversioned-nonempty, unknown, newer, or divergent revisions before changing data.
    - Creates and verifies a private online SQLite snapshot before upgrading a non-empty DB.
    - Preserves the snapshot on failure so the operator can restore cleanly.
    """
    from joinery.lock import InstanceLockError

    if not instance_lock.held:
        raise InstanceLockError(
            f"upgrade_database requires an actively held InstanceLock for {data_dir}"
        )
    if instance_lock.data_dir.resolve() != data_dir.resolve():
        raise InstanceLockError(
            f"Held InstanceLock ({instance_lock.data_dir}) does not match data_dir ({data_dir})"
        )
    assert_no_pending_maintenance(data_dir)
    status = schema_status(engine, script_location)
    if status.state in (
        SchemaState.UNVERSIONED_NONEMPTY,
        SchemaState.UNSUPPORTED_FUTURE,
        SchemaState.DIVERGENT,
    ):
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

    write_maintenance_record(
        data_dir,
        MaintenanceRecord.new(
            operation="migrate",
            target_db=db_path,
            previous_revisions=status.current,
            target_revisions=status.heads,
            snapshot_path=snap,
        ),
    )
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
    verify_database_file(db_path)
    if target == "head" and new_revs != status.heads:
        raise MigrationError(
            f"Post-migration revision mismatch: expected {status.heads}, got {new_revs}; "
            "maintenance record retained for inspection"
        )
    clear_maintenance_record(data_dir)
    return MigrationResult(
        previous_revisions=status.current,
        new_revisions=new_revs,
        snapshot_path=snap,
    )


def restore_snapshot(
    snapshot_path: Path,
    db_path: Path,
    *,
    data_dir: Path,
    script_location: Path | None = None,
    force: bool = False,
) -> RestoreResult:
    """Crash-safe offline restore using exclusive locking, staged verification, and atomic swap.

    - Acquires ``InstanceLock`` when ``data_dir`` is provided (must be stopped/offline).
    - Verifies snapshot integrity, foreign keys, and optional Alembic revision compatibility.
    - Stages into an exclusive sibling temp file and verifies it before touching ``db_path``.
    - Preserves a recoverable pre-restore copy of any existing database before promotion.
    - Restores the pre-restore copy if final promotion fails.
    """
    from joinery.lock import InstanceLock

    with InstanceLock(data_dir, holder="restore"):
        revs = verify_database_file(snapshot_path)
        if script_location is not None:
            known = _known_revisions(script_location)
            heads = head_revisions(script_location)
            if len(heads) > 1 or len(revs) > 1 or any(r not in known for r in revs):
                raise UnsupportedRevisionError(
                    f"Snapshot revisions {revs} are incompatible with {script_location}"
                )

        sidecars = [Path(f"{db_path}{s}") for s in SIDE_FILES if Path(f"{db_path}{s}").exists()]
        target_exists = db_path.exists()
        if (target_exists or sidecars) and not force:
            raise SnapshotError(
                f"{db_path} already exists; pass force=True to replace an existing database"
            )

        make_private_dirs(db_path.parent)
        pre_restore: Path | None = None

        with sibling_temp(db_path) as (tmp, handle):
            src = sqlite3.connect(
                f"{snapshot_path.resolve().as_uri()}?mode=ro", uri=True, isolation_level=None
            )
            try:
                src.execute("PRAGMA trusted_schema = OFF")
                dst = _connect_rw(tmp)
                try:
                    src.backup(dst)
                    dst.execute("PRAGMA journal_mode=DELETE")
                    _integrity_check(dst)
                finally:
                    dst.close()
            finally:
                src.close()
            handle.flush()
            os.fsync(handle.fileno())

            # Preserve recoverable pre-restore state before removing sidecars or promoting.
            if target_exists:
                stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
                pre_restore = (
                    db_path.parent
                    / f"{db_path.stem}.pre-restore.{stamp}.{time.time_ns() % 1000000}.sqlite3"
                )
                with (
                    sibling_temp(pre_restore) as (ptmp, phandle),
                    contextlib.closing(_connect_rw(db_path)) as cur_src,
                ):
                    cur_dst = _connect_rw(ptmp)
                    try:
                        cur_src.backup(cur_dst)
                        cur_dst.execute("PRAGMA journal_mode=DELETE")
                        _integrity_check(cur_dst)
                    finally:
                        cur_dst.close()
                    phandle.flush()
                    os.fsync(phandle.fileno())
                    publish_file(ptmp, pre_restore)

            write_maintenance_record(
                data_dir,
                MaintenanceRecord.new(
                    operation="restore",
                    target_db=db_path,
                    previous_revisions=(),
                    target_revisions=revs,
                    snapshot_path=pre_restore or snapshot_path,
                ),
            )
            try:
                for sc in sidecars:
                    sc.unlink(missing_ok=True)
                publish_file(tmp, db_path)
            except Exception:
                # Roll back to pre-restore backup if promotion failed partway.
                if pre_restore is not None and pre_restore.is_file():
                    with contextlib.suppress(OSError), sibling_temp(db_path) as (rtmp, rhandle):
                        rtmp.write_bytes(pre_restore.read_bytes())
                        rhandle.flush()
                        os.fsync(rhandle.fileno())
                        publish_file(rtmp, db_path)
                raise

        verify_database_file(db_path)
        clear_maintenance_record(data_dir)
        return RestoreResult(path=db_path, revisions=revs, pre_restore_backup=pre_restore)
