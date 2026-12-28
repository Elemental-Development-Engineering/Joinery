from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from joinery.db.engine import WRITE_OPTIONS, create_db_engine
from joinery.db.maintenance import (
    MaintenancePendingError,
    maintenance_record_path,
    read_maintenance_record,
)
from joinery.db.migrations import (
    MigrationError,
    restore_snapshot,
    snapshot_sqlite_database,
    upgrade_database,
    verify_database_file,
)
from joinery.lock import InstanceLock
from sqlalchemy import text

REF_SRC = Path(__file__).resolve().parent.parent / "examples" / "reference-app" / "src"
REF_MIGRATIONS = (
    Path(__file__).resolve().parent.parent / "examples" / "reference-app" / "migrations"
)
if str(REF_SRC) not in sys.path:
    sys.path.insert(0, str(REF_SRC))

from reference_app.app import create_app  # noqa: E402


def _copy_migrations(tmp_path: Path) -> Path:
    dest = tmp_path / "migrations"
    shutil.copytree(REF_MIGRATIONS, dest)
    return dest


def _up(engine, db_path, mig, *, data_dir=None):
    dd = data_dir or db_path.parent.parent
    with InstanceLock(dd, holder="test") as _lk:
        return upgrade_database(engine, db_path, mig, data_dir=dd, instance_lock=_lk)


def test_successful_migration_and_restore_clear_maintenance_record(tmp_path: Path) -> None:
    mig = _copy_migrations(tmp_path)
    data_dir = tmp_path / "data"
    db_path = data_dir / "db" / "app.sqlite3"
    engine = create_db_engine(db_path)
    try:
        _up(engine, db_path, mig, data_dir=data_dir)
        assert read_maintenance_record(data_dir) is None
        assert not maintenance_record_path(data_dir).exists()

        with engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
            conn.execute(
                text("INSERT INTO collections (id, title) VALUES (\x27c1\x27, \x27Good\x27)")
            )
        snap = snapshot_sqlite_database(db_path, tmp_path / "snaps")
    finally:
        engine.dispose()

    restore_snapshot(snap, db_path, data_dir=data_dir, script_location=mig, force=True)
    assert read_maintenance_record(data_dir) is None
    assert not maintenance_record_path(data_dir).exists()
    assert verify_database_file(db_path) == ("0001_initial",)


def test_interrupted_migration_blocks_startup_and_recovers_offline(tmp_path: Path) -> None:
    mig = _copy_migrations(tmp_path)
    data_dir = tmp_path / "data"
    db_path = data_dir / "db" / "reference.sqlite3"
    engine = create_db_engine(db_path)
    try:
        _up(engine, db_path, mig, data_dir=data_dir)
        with engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
            conn.execute(
                text("INSERT INTO collections (id, title) VALUES (\x27c1\x27, \x27Safe\x27)")
            )
        (mig / "versions" / "0002_fail.py").write_text(
            "revision = \x270002_fail\x27\ndown_revision = \x270001_initial\x27\n"
            "def upgrade():\n    raise RuntimeError(\x27mid-migration error\x27)\n"
            "def downgrade():\n    pass\n",
            encoding="utf-8",
        )
        with pytest.raises(MigrationError):
            _up(engine, db_path, mig, data_dir=data_dir)
    finally:
        engine.dispose()

    rec = read_maintenance_record(data_dir)
    assert rec is not None
    assert rec.operation == "migrate"
    assert rec.snapshot_path is not None

    # Normal startup must fail closed while maintenance record is pending.
    app_blocked = create_app(data_dir, api_token="tok", migrations_dir=mig)
    with pytest.raises(MaintenancePendingError, match="Offline recovery"), TestClient(app_blocked):
        pass

    # Offline recovery succeeds even while maintenance record exists, then clears it.
    (mig / "versions" / "0002_fail.py").unlink()
    restore_snapshot(
        Path(rec.snapshot_path), db_path, data_dir=data_dir, script_location=mig, force=True
    )
    assert read_maintenance_record(data_dir) is None

    app_ok = create_app(data_dir, api_token="tok", migrations_dir=mig)
    with TestClient(app_ok) as client:
        assert client.get("/readyz").status_code == 200
        cols = client.get("/api/v1/collections", headers={"Authorization": "Bearer tok"}).json()[
            "items"
        ]
        assert [c["title"] for c in cols] == ["Safe"]


def test_interrupted_restore_promotion_keeps_record_and_pre_restore_state(tmp_path: Path) -> None:
    mig = _copy_migrations(tmp_path)
    data_dir = tmp_path / "data"
    db_path = data_dir / "db" / "reference.sqlite3"
    engine = create_db_engine(db_path)
    _up(engine, db_path, mig, data_dir=data_dir)
    with engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
        conn.execute(
            text("INSERT INTO collections (id, title) VALUES (\x27c1\x27, \x27KeepOrig\x27)")
        )
    engine.dispose()
    snap = snapshot_sqlite_database(db_path, tmp_path / "snaps")

    real_publish = __import__("joinery.db.migrations", fromlist=["publish_file"]).publish_file
    calls = {"n": 0}

    def fail_on_promote(tmp: Path, dest: Path, *, fsync_parent: bool = True) -> None:
        calls["n"] += 1
        if dest == db_path and calls["n"] == 2:
            raise OSError("simulated power loss during promotion")
        real_publish(tmp, dest, fsync_parent=fsync_parent)

    with (
        patch("joinery.db.migrations.publish_file", side_effect=fail_on_promote),
        pytest.raises(OSError, match="simulated power loss"),
    ):
        restore_snapshot(snap, db_path, data_dir=data_dir, script_location=mig, force=True)

    # Record remains pending; startup fails closed; original DB recoverable.
    rec = read_maintenance_record(data_dir)
    assert rec is not None and rec.operation == "restore"
    assert rec.snapshot_path is not None and Path(rec.snapshot_path).is_file()

    app = create_app(data_dir, api_token="tok", migrations_dir=mig)
    with pytest.raises(MaintenancePendingError), TestClient(app):
        pass

    # Recover cleanly using the preserved snapshot.
    restore_snapshot(
        Path(rec.snapshot_path), db_path, data_dir=data_dir, script_location=mig, force=True
    )
    assert read_maintenance_record(data_dir) is None


def test_sigkill_during_migration_bypasses_exceptions_and_recovers(tmp_path: Path) -> None:
    mig = _copy_migrations(tmp_path)
    data_dir = tmp_path / "data"
    db_path = data_dir / "db" / "reference.sqlite3"
    engine = create_db_engine(db_path)
    _up(engine, db_path, mig, data_dir=data_dir)
    with engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
        conn.execute(
            text("INSERT INTO collections (id, title) VALUES (\x27c1\x27, \x27SurvivesKill\x27)")
        )
    engine.dispose()

    (mig / "versions" / "0002_hang.py").write_text(
        "import time\n"
        "revision = \x270002_hang\x27\n"
        "down_revision = \x270001_initial\x27\n"
        "def upgrade():\n"
        "    print(\x27MIGRATING\x27, flush=True)\n"
        "    time.sleep(30)\n"
        "def downgrade():\n"
        "    pass\n",
        encoding="utf-8",
    )

    code = (
        "from pathlib import Path; "
        "from joinery.db.engine import create_db_engine; "
        "from joinery.db.migrations import upgrade_database; "
        "from joinery.lock import InstanceLock; "
        f"dd = Path({str(data_dir)!r}); db = Path({str(db_path)!r}); mig = Path({str(mig)!r}); "
        "eng = create_db_engine(db); "
        "lk = InstanceLock(dd, holder=\x27sigkill-test\x27); lk.acquire(); "
        "upgrade_database(eng, db, mig, data_dir=dd, instance_lock=lk)"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    try:
        assert proc.stdout is not None
        line = proc.stdout.readline().strip()
        assert line == "MIGRATING"
        os.kill(proc.pid, signal.SIGKILL)
        proc.wait(timeout=5)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)

    # Record must exist on disk even though SIGKILL bypassed all Python exception handlers.
    rec = read_maintenance_record(data_dir)
    assert rec is not None and rec.operation == "migrate"
    assert rec.snapshot_path is not None and Path(rec.snapshot_path).is_file()

    # Startup fails closed.
    app = create_app(data_dir, api_token="tok", migrations_dir=mig)
    with pytest.raises(MaintenancePendingError), TestClient(app):
        pass

    # Wait briefly for kernel flock release, then perform verified offline recovery.
    (mig / "versions" / "0002_hang.py").unlink()
    for _ in range(10):
        try:
            restore_snapshot(
                Path(rec.snapshot_path), db_path, data_dir=data_dir, script_location=mig, force=True
            )
            break
        except Exception:
            time.sleep(0.05)

    assert read_maintenance_record(data_dir) is None
    app_ok = create_app(data_dir, api_token="tok", migrations_dir=mig)
    with TestClient(app_ok) as client:
        assert client.get("/readyz").status_code == 200
        cols = client.get("/api/v1/collections", headers={"Authorization": "Bearer tok"}).json()[
            "items"
        ]
        assert [c["title"] for c in cols] == ["SurvivesKill"]
