from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from joinery.db.engine import WRITE_OPTIONS, create_db_engine
from joinery.db.migrations import (
    MigrationError,
    SchemaState,
    UnsupportedRevisionError,
    restore_snapshot,
    schema_status,
    upgrade_database,
)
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
        res1 = upgrade_database(engine, db_path, mig)
        assert res1.new_revisions == ("0001_initial",)
        assert res1.snapshot_path is None
        assert schema_status(engine, mig).up_to_date

        with engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
            conn.execute(
                text("INSERT INTO collections (id, title) VALUES (\x27c1\x27, \x27Alpha\x27)")
            )

        # Add a second revision and confirm pre-migration snapshot + row preservation.
        (mig / "versions" / "0002_add_note.py").write_text(
            "from alembic import op\n"
            "revision = \x270002_add_note\x27\n"
            "down_revision = \x270001_initial\x27\n"
            "branch_labels = None\n"
            "depends_on = None\n"
            "def upgrade():\n"
            "    op.execute('ALTER TABLE collections ADD COLUMN desc TEXT')\n"
            "def downgrade():\n"
            "    pass\n",
            encoding="utf-8",
        )
        assert schema_status(engine, mig).state == SchemaState.BEHIND
        res2 = upgrade_database(engine, db_path, mig)
        assert res2.previous_revisions == ("0001_initial",)
        assert res2.new_revisions == ("0002_add_note",)
        assert res2.snapshot_path is not None and res2.snapshot_path.is_file()

        with engine.connect() as conn:
            row = conn.execute(
                text("SELECT id, title, desc FROM collections WHERE id = \x27c1\x27")
            ).one()
            assert tuple(row) == ("c1", "Alpha", None)
    finally:
        engine.dispose()


def test_failed_upgrade_preserves_snapshot_and_restores(tmp_path: Path) -> None:
    mig = _copy_migrations(tmp_path)
    db_path = tmp_path / "db" / "app.sqlite3"
    engine = create_db_engine(db_path)
    try:
        upgrade_database(engine, db_path, mig)
        with engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
            conn.execute(
                text("INSERT INTO collections (id, title) VALUES (\x27c1\x27, \x27KeepMe\x27)")
            )

        (mig / "versions" / "0002_boom.py").write_text(
            "revision = \x270002_boom\x27\n"
            "down_revision = \x270001_initial\x27\n"
            "branch_labels = None\n"
            "depends_on = None\n"
            "def upgrade():\n"
            "    raise RuntimeError(\x27simulated migration failure\x27)\n"
            "def downgrade():\n"
            "    pass\n",
            encoding="utf-8",
        )
        with pytest.raises(MigrationError, match="pre-migration snapshot preserved"):
            upgrade_database(engine, db_path, mig)

        snaps = list((db_path.parent / "snapshots").glob("*.sqlite3"))
        assert len(snaps) == 1
        engine.dispose()
        restore_snapshot(snaps[0], db_path)
        engine = create_db_engine(db_path)
        with engine.connect() as conn:
            title = conn.execute(
                text("SELECT title FROM collections WHERE id = \x27c1\x27")
            ).scalar()
            assert title == "KeepMe"
    finally:
        engine.dispose()


def test_refuses_unknown_future_and_divergent_revisions(tmp_path: Path) -> None:
    mig = _copy_migrations(tmp_path)
    db_path = tmp_path / "db" / "app.sqlite3"
    engine = create_db_engine(db_path)
    try:
        upgrade_database(engine, db_path, mig)
        with engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
            conn.execute(text("UPDATE alembic_version SET version_num = \x279999_future\x27"))
        assert schema_status(engine, mig).state == SchemaState.UNSUPPORTED_FUTURE
        with pytest.raises(UnsupportedRevisionError):
            upgrade_database(engine, db_path, mig)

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
            upgrade_database(engine, db_path, mig)
    finally:
        engine.dispose()
