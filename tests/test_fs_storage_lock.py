from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pytest
from joinery.fs import atomic_write_bytes, probe_dir_writable, read_small_file
from joinery.lock import InstanceLock, InstanceLockError, instance_lock_path
from joinery.storage import DataDirError, is_disk_full, preflight_data_dir


def test_atomic_write_and_read_small_file(tmp_path: Path) -> None:
    target = tmp_path / "note.txt"
    atomic_write_bytes(target, b"hello joinery")
    assert read_small_file(target, 1024) == b"hello joinery"
    assert (target.stat().st_mode & 0o777) == 0o600
    with pytest.raises(ValueError):
        read_small_file(target, 4)


def test_read_small_file_refuses_symlink(tmp_path: Path) -> None:
    real = tmp_path / "real.txt"
    real.write_bytes(b"data")
    link = tmp_path / "link.txt"
    link.symlink_to(real)
    with pytest.raises(OSError):
        read_small_file(link, 1024)


def test_probe_dir_writable_concurrent_and_refuses_symlink(tmp_path: Path) -> None:
    real_dir = tmp_path / "real"
    real_dir.mkdir(mode=0o700)
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda _: probe_dir_writable(real_dir), range(24)))
    assert list(real_dir.iterdir()) == []

    sym_dir = tmp_path / "sym"
    sym_dir.symlink_to(real_dir)
    with pytest.raises(OSError):
        probe_dir_writable(sym_dir)


def test_preflight_creates_private_dirs_and_refuses_symlinks(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    preflight_data_dir(data_dir)
    assert (data_dir / "db").is_dir()
    assert (data_dir / "locks").is_dir()
    assert (data_dir.stat().st_mode & 0o777) == 0o700
    assert not is_disk_full(ValueError("nope"))

    sym_root = tmp_path / "sym_data"
    sym_root.symlink_to(data_dir)
    with pytest.raises(DataDirError):
        preflight_data_dir(sym_root)


def test_instance_lock_refuses_symlink_and_releases_on_metadata_error(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    lock_file = instance_lock_path(data_dir)
    lock_file.parent.mkdir(parents=True, mode=0o700)
    real = tmp_path / "real.lock"
    real.write_bytes(b"")
    lock_file.symlink_to(real)

    with pytest.raises(InstanceLockError):
        InstanceLock(data_dir, holder="sym").acquire()

    lock_file.unlink()
    lock = InstanceLock(data_dir, holder="meta-fail")
    with (
        patch.object(lock, "_write_metadata", side_effect=OSError("disk full")),
        pytest.raises(InstanceLockError),
    ):
        lock.acquire()
    assert not lock.held
    # Lock must have been released and FD closed so immediate reacquire succeeds.
    with InstanceLock(data_dir, holder="after-fail") as lock2:
        assert lock2.held


def test_instance_lock_refuses_second_process_and_recovers_after_kill(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    holder_code = (
        "import time; from pathlib import Path; "
        "from joinery.lock import InstanceLock; "
        f"lock = InstanceLock(Path({str(data_dir)!r}), holder=\x27proc-1\x27); "
        "lock.acquire(); print(\x27LOCKED\x27, flush=True); time.sleep(30)"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", holder_code],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None
        assert proc.stdout.readline().strip() == "LOCKED"
        contender_code = (
            "from pathlib import Path; from joinery.lock import InstanceLock; "
            f"InstanceLock(Path({str(data_dir)!r}), holder=\x27proc-2\x27).acquire()"
        )
        cont = subprocess.run(
            [sys.executable, "-c", contender_code], capture_output=True, text=True
        )
        assert cont.returncode != 0
        assert "InstanceInUse" in cont.stderr
        os.kill(proc.pid, signal.SIGKILL)
        proc.wait(timeout=5)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)

    # Brief retry for kernel lock teardown, then verify reacquisition succeeds.
    for _ in range(10):
        try:
            with InstanceLock(data_dir, holder="proc-3") as lock3:
                assert lock3.held
                return
        except Exception:
            time.sleep(0.05)
    raise AssertionError("Failed to reacquire InstanceLock after holder SIGKILL")


def test_preflight_tightens_permissive_dir(tmp_path: Path) -> None:
    data_dir = tmp_path / "perm_data"
    data_dir.mkdir(mode=0o755)
    preflight_data_dir(data_dir)
    assert (data_dir.stat().st_mode & 0o777) == 0o700
