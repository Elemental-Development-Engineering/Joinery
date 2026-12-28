from __future__ import annotations

import errno
import shutil
from pathlib import Path
from unittest.mock import patch

import pytest
from joinery.db.engine import WRITE_OPTIONS, create_db_engine
from joinery.db.migrations import (
    MigrationError,
    SchemaState,
    SnapshotError,
    UnsupportedRevisionError,
    restore_snapshot,
    schema_status,
    snapshot_sqlite_database,
    upgrade_database,
    verify_database_file,
)
from joinery.lock import InstanceInUse, InstanceLock
from sqlalchemy import text

REF_MIGRATIONS = (
    Path(__file__).resolve().parent.parent / "examples" / "reference-app" / "migrations"
)


def _copy_migrations(tmp_path: Path) -> Path:
    dest = tmp_path / "migrations"
    shutil.copytree(REF_MIGRATIONS, dest)
    return dest


def test_sqlite_pragmas_wal_and_fk(tmp_path: Path) -> None:
    db_path = tmp_path / "db" / "app.sqlite3"
    engine = create_db_engine(db_path)
    try:
        with engine.connect() as conn:
            assert conn.execute(text("PRAGMA foreign_keys")).scalar() == 1
            assert str(conn.execute(text("PRAGMA journal_mode")).scalar()).lower() == "wal"
            assert conn.execute(text("PRAGMA trusted_schema")).scalar() == 0
    finally:
        engine.dispose()


def test_alembic_upgrade_snapshot_and_preserve_rows(tmp_path: Path) -> None:
    mig = _copy_migrations(tmp_path)
    db_path = tmp_path / "db" / "app.sqlite3"
    engine = create_db_engine(db_path)
    try:
        assert schema_status(engine, mig).state == SchemaState.EMPTY
        res1 = upgrade_database(engine, db_path, mig, data_dir=db_path.parent.parent)
        assert res1.new_revisions == ("0001_initial",)
        assert res1.snapshot_path is None
        assert schema_status(engine, mig).up_to_date

        with engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
            conn.execute(
                text("INSERT INTO collections (id, title) VALUES (\x27c1\x27, \x27Alpha\x27)")
            )

        (mig / "versions" / "0002_add_note.py").write_text(
            "from alembic import op\n"
            "revision = \x270002_add_note\x27\n"
            "down_revision = \x270001_initial\x27\n"
            "branch_labels = None\n"
            "depends_on = None\n"
            "def upgrade():\n"
            "    op.execute(\x27ALTER TABLE collections ADD COLUMN desc TEXT\x27)\n"
            "def downgrade():\n"
            "    pass\n",
            encoding="utf-8",
        )
        assert schema_status(engine, mig).state == SchemaState.BEHIND
        res2 = upgrade_database(engine, db_path, mig, data_dir=db_path.parent.parent)
        assert res2.previous_revisions == ("0001_initial",)
        assert res2.new_revisions == ("0002_add_note",)
        assert res2.snapshot_path is not None and res2.snapshot_path.is_file()
        assert verify_database_file(res2.snapshot_path) == ("0001_initial",)

        with engine.connect() as conn:
            row = conn.execute(
                text("SELECT id, title, desc FROM collections WHERE id = \x27c1\x27")
            ).one()
            assert tuple(row) == ("c1", "Alpha", None)
    finally:
        engine.dispose()


def test_realistic_ddl_dml_failed_upgrade_recovers_via_snapshot(tmp_path: Path) -> None:
    mig = _copy_migrations(tmp_path)
    data_dir = tmp_path / "data"
    db_path = data_dir / "db" / "app.sqlite3"
    engine = create_db_engine(db_path)
    try:
        upgrade_database(engine, db_path, mig, data_dir=db_path.parent.parent)
        with engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
            conn.execute(
                text("INSERT INTO collections (id, title) VALUES (\x27c1\x27, \x27KeepMe\x27)")
            )

        # Realistic migration performing both DDL and DML before failing.
        (mig / "versions" / "0002_ddl_dml_boom.py").write_text(
            "from alembic import op\n"
            "revision = \x270002_ddl_dml_boom\x27\n"
            "down_revision = \x270001_initial\x27\n"
            "branch_labels = None\n"
            "depends_on = None\n"
            "def upgrade():\n"
            "    op.execute(\x27CREATE TABLE temp_mig (id TEXT PRIMARY KEY)\x27)\n"
            '    op.execute("INSERT INTO temp_mig (id) VALUES (\x27partial\x27)")\n'
            "    op.execute(\n"
            '        "UPDATE collections SET title = \x27Corrupted\x27 WHERE id = \x27c1\x27"\n'
            "    )\n"
            "    raise RuntimeError(\x27simulated mid-migration failure\x27)\n"
            "def downgrade():\n"
            "    pass\n",
            encoding="utf-8",
        )
        with pytest.raises(MigrationError, match="pre-migration snapshot preserved"):
            upgrade_database(engine, db_path, mig, data_dir=db_path.parent.parent)

        snaps = list((db_path.parent / "snapshots").glob("*.sqlite3"))
        assert len(snaps) == 1
        engine.dispose()

        restore_snapshot(snaps[0], db_path, data_dir=data_dir, script_location=mig, force=True)
        engine = create_db_engine(db_path)
        with engine.connect() as conn:
            title = conn.execute(
                text("SELECT title FROM collections WHERE id = \x27c1\x27")
            ).scalar()
            assert title == "KeepMe"
            tables = {
                str(r[0])
                for r in conn.exec_driver_sql(
                    "SELECT name FROM sqlite_master WHERE type = \x27table\x27"
                ).fetchall()
            }
            assert "temp_mig" not in tables
    finally:
        engine.dispose()


def test_refuses_unversioned_nonempty_future_and_divergent(tmp_path: Path) -> None:
    mig = _copy_migrations(tmp_path)

    # Unversioned nonempty database must be refused before any mutation.
    unv_path = tmp_path / "unv" / "app.sqlite3"
    unv_engine = create_db_engine(unv_path)
    try:
        with unv_engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
            conn.execute(text("CREATE TABLE legacy_data (id INTEGER PRIMARY KEY, val TEXT)"))
            conn.execute(text("INSERT INTO legacy_data (id, val) VALUES (1, \x27precious\x27)"))
        assert schema_status(unv_engine, mig).state == SchemaState.UNVERSIONED_NONEMPTY
        with pytest.raises(UnsupportedRevisionError):
            upgrade_database(unv_engine, unv_path, mig, data_dir=unv_path.parent.parent)
        with unv_engine.connect() as conn:
            assert conn.execute(text("SELECT val FROM legacy_data WHERE id = 1")).scalar() == (
                "precious"
            )
    finally:
        unv_engine.dispose()

    # Future and divergent DB revisions refused.
    db_path = tmp_path / "db" / "app.sqlite3"
    engine = create_db_engine(db_path)
    try:
        upgrade_database(engine, db_path, mig, data_dir=db_path.parent.parent)
        with engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
            conn.execute(text("UPDATE alembic_version SET version_num = \x279999_future\x27"))
        assert schema_status(engine, mig).state == SchemaState.UNSUPPORTED_FUTURE
        with pytest.raises(UnsupportedRevisionError):
            upgrade_database(engine, db_path, mig, data_dir=db_path.parent.parent)

        with engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
            conn.execute(text("DELETE FROM alembic_version"))
            conn.execute(
                text("INSERT INTO alembic_version (version_num) VALUES (\x27branch_a\x27)")
            )
            conn.execute(
                text("INSERT INTO alembic_version (version_num) VALUES (\x27branch_b\x27)")
            )
        assert schema_status(engine, mig).state == SchemaState.DIVERGENT
        with pytest.raises(UnsupportedRevisionError):
            upgrade_database(engine, db_path, mig, data_dir=db_path.parent.parent)

        # Divergent script directory (two heads) refused.
        (mig / "versions" / "0002_head_a.py").write_text(
            "revision = \x270002_head_a\x27\ndown_revision = \x270001_initial\x27\n"
            "def upgrade(): pass\ndef downgrade(): pass\n",
            encoding="utf-8",
        )
        (mig / "versions" / "0002_head_b.py").write_text(
            "revision = \x270002_head_b\x27\ndown_revision = \x270001_initial\x27\n"
            "def upgrade(): pass\ndef downgrade(): pass\n",
            encoding="utf-8",
        )
        assert schema_status(engine, mig).state == SchemaState.DIVERGENT
    finally:
        engine.dispose()


def test_restore_fault_injection_and_safety(tmp_path: Path) -> None:
    mig = _copy_migrations(tmp_path)
    data_dir = tmp_path / "data"
    db_path = data_dir / "db" / "app.sqlite3"
    engine = create_db_engine(db_path)
    upgrade_database(engine, db_path, mig, data_dir=db_path.parent.parent)
    with engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
        conn.execute(
            text("INSERT INTO collections (id, title) VALUES (\x27orig\x27, \x27Original\x27)")
        )
    engine.dispose()

    snap = snapshot_sqlite_database(db_path, tmp_path / "snaps")
    assert verify_database_file(snap) == ("0001_initial",)

    # Missing, corrupt, and symlink snapshots refused.
    with pytest.raises(SnapshotError):
        restore_snapshot(tmp_path / "missing.sqlite3", db_path, data_dir=data_dir, force=True)

    corrupt = tmp_path / "corrupt.sqlite3"
    corrupt.write_bytes(b"not a sqlite database at all")
    with pytest.raises(SnapshotError):
        restore_snapshot(corrupt, db_path, data_dir=data_dir, force=True)

    sym = tmp_path / "sym.sqlite3"
    sym.symlink_to(snap)
    with pytest.raises(SnapshotError):
        restore_snapshot(sym, db_path, data_dir=data_dir, force=True)

    # Refuse overwrite without force=True.
    with pytest.raises(SnapshotError):
        restore_snapshot(snap, db_path, data_dir=data_dir, force=False)

    # Refuse restore while InstanceLock is held.
    with InstanceLock(data_dir, holder="running-app"), pytest.raises(InstanceInUse):
        restore_snapshot(snap, db_path, data_dir=data_dir, force=True)

    # Disk-full during staging temp creation leaves original database intact.
    with (
        patch(
            "joinery.db.migrations.sibling_temp",
            side_effect=OSError(errno.ENOSPC, "No space left on device"),
        ),
        pytest.raises(OSError),
    ):
        restore_snapshot(snap, db_path, data_dir=data_dir, force=True)
    assert verify_database_file(db_path) == ("0001_initial",)

    # Failure during promotion rolls back to pre-restore backup cleanly.
    call_count = {"n": 0}
    real_publish = __import__("joinery.db.migrations", fromlist=["publish_file"]).publish_file

    def flaky_publish(tmp: Path, dest: Path, *, fsync_parent: bool = True) -> None:
        call_count["n"] += 1
        if dest == db_path and call_count["n"] == 2:
            raise OSError("simulated promotion failure")
        real_publish(tmp, dest, fsync_parent=fsync_parent)

    with (
        patch("joinery.db.migrations.publish_file", side_effect=flaky_publish),
        pytest.raises(OSError, match="simulated promotion failure"),
    ):
        restore_snapshot(snap, db_path, data_dir=data_dir, force=True)

    # Original data must still be intact and readable.
    chk = create_db_engine(db_path)
    try:
        with chk.connect() as conn:
            assert (
                conn.execute(text("SELECT title FROM collections WHERE id = \x27orig\x27")).scalar()
                == "Original"
            )
    finally:
        chk.dispose()
