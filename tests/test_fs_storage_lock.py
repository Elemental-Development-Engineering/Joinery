from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from joinery.fs import atomic_write_bytes, read_small_file
from joinery.lock import InstanceLock
from joinery.storage import is_disk_full, preflight_data_dir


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


def test_preflight_creates_private_dirs(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    preflight_data_dir(data_dir)
    assert (data_dir / "db").is_dir()
    assert (data_dir / "locks").is_dir()
    assert (data_dir.stat().st_mode & 0o777) == 0o700
    assert not is_disk_full(ValueError("nope"))


def test_instance_lock_refuses_second_process(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    with InstanceLock(data_dir, holder="proc-1") as lock:
        assert lock.held
        code = (
            "from pathlib import Path; "
            "from joinery.lock import InstanceLock, InstanceInUse; "
            f'lock = InstanceLock(Path({str(data_dir)!r}), holder="proc-2"); '
            "lock.acquire()"
        )
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        assert proc.returncode != 0
        assert "InstanceInUse" in proc.stderr
    # After release, another acquire succeeds cleanly.
    with InstanceLock(data_dir, holder="proc-3") as lock2:
        assert lock2.held
