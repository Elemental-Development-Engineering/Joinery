from __future__ import annotations

from pathlib import Path

from joinery.db.engine import WRITE_OPTIONS, create_db_engine
from joinery.db.migrations import MigrationStep, apply_migrations, schema_status
from sqlalchemy import Connection, text


def _m1(conn: Connection) -> None:
    conn.execute(text("CREATE TABLE widgets (id INTEGER PRIMARY KEY, name TEXT NOT NULL)"))


def _m2(conn: Connection) -> None:
    conn.execute(text("ALTER TABLE widgets ADD COLUMN tag TEXT NOT NULL DEFAULT \x27default\x27"))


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


def test_fresh_and_nonempty_migrations_preserve_rows(tmp_path: Path) -> None:
    db_path = tmp_path / "db" / "app.sqlite3"
    engine = create_db_engine(db_path)
    try:
        assert apply_migrations(engine, [MigrationStep("001", _m1)]) == ["001"]
        with engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
            conn.execute(text("INSERT INTO widgets (id, name) VALUES (1, \x27alpha\x27)"))

        assert apply_migrations(engine, [MigrationStep("001", _m1), MigrationStep("002", _m2)]) == [
            "002"
        ]
        st = schema_status(engine, [MigrationStep("001", _m1), MigrationStep("002", _m2)])
        assert st.up_to_date
        assert st.current == "002"

        with engine.connect() as conn:
            row = conn.execute(text("SELECT id, name, tag FROM widgets WHERE id = 1")).one()
            assert tuple(row) == (1, "alpha", "default")
    finally:
        engine.dispose()
