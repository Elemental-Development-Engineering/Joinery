from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from joinery.db.engine import create_db_engine
from joinery.db.migrations import upgrade_database
from joinery.lock import InstanceLock, InstanceLockError

REF_MIGRATIONS = (
    Path(__file__).resolve().parent.parent / "examples" / "reference-app" / "migrations"
)


def test_upgrade_refuses_unlocked_and_mismatched_instance_lock(tmp_path: Path) -> None:
    mig = tmp_path / "migrations"
    shutil.copytree(REF_MIGRATIONS, mig)
    data_dir = tmp_path / "data"
    other_dir = tmp_path / "other"
    db_path = data_dir / "db" / "app.sqlite3"
    engine = create_db_engine(db_path)
    try:
        unlocked = InstanceLock(data_dir, holder="unlocked")
        with pytest.raises(InstanceLockError, match="actively held"):
            upgrade_database(engine, db_path, mig, data_dir=data_dir, instance_lock=unlocked)

        with (
            InstanceLock(other_dir, holder="wrong-instance") as other_lock,
            pytest.raises(InstanceLockError, match="does not match"),
        ):
            upgrade_database(engine, db_path, mig, data_dir=data_dir, instance_lock=other_lock)

        # Matching actively held lock succeeds without nested flock.
        with InstanceLock(data_dir, holder="owner") as right_lock:
            res = upgrade_database(
                engine, db_path, mig, data_dir=data_dir, instance_lock=right_lock
            )
            assert res.new_revisions == ("0003_agent_identity",)
    finally:
        engine.dispose()
