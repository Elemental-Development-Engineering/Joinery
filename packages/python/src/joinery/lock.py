"""Single-instance advisory lock for an application data directory.

Adapted from Slipcase catalog_lock.py (MIT License, b903a064e1e2).
"""

from __future__ import annotations

import errno
import fcntl
import json
import os
import stat
import time
from pathlib import Path
from typing import TextIO

from joinery.db.engine import make_private_dirs

__all__ = [
    "InstanceInUse",
    "InstanceLock",
    "InstanceLockError",
    "instance_lock_path",
]

LOCK_FILENAME = "instance.lock"


class InstanceLockError(RuntimeError):
    """Base error for instance locking."""


class InstanceInUse(InstanceLockError):
    """Another process already holds the lock for this data directory."""


def instance_lock_path(data_dir: Path, *, filename: str = LOCK_FILENAME) -> Path:
    return data_dir / "locks" / filename


class InstanceLock:
    """Exclusive non-blocking flock bound to a single local data directory."""

    def __init__(
        self,
        data_dir: Path,
        *,
        holder: str = "app",
        filename: str = LOCK_FILENAME,
    ) -> None:
        self.data_dir = data_dir
        self.holder = holder
        self.path = instance_lock_path(data_dir, filename=filename)
        self._handle: TextIO | None = None

    @property
    def held(self) -> bool:
        return self._handle is not None

    def _write_metadata(self, handle: TextIO) -> None:
        meta = {"holder": self.holder, "pid": os.getpid(), "acquired_at": int(time.time())}
        handle.seek(0)
        handle.truncate()
        handle.write(json.dumps(meta) + "\n")
        handle.flush()
        os.fsync(handle.fileno())

    def acquire(self) -> None:
        if self._handle is not None:
            return
        if self.path.parent.is_symlink():
            raise InstanceLockError(f"Lock directory must not be a symlink: {self.path.parent}")
        make_private_dirs(self.path.parent)
        try:
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        except OSError as exc:
            raise InstanceLockError(f"Could not open lock file {self.path}: {exc}") from exc

        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise InstanceLockError(f"Lock path is not a regular file: {self.path}")
            handle = os.fdopen(fd, "r+", encoding="utf-8")
        except Exception:
            os.close(fd)
            raise

        locked = False
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
            self._write_metadata(handle)
        except BaseException as exc:
            try:
                if locked:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            finally:
                handle.close()
            if isinstance(exc, OSError) and exc.errno in (
                errno.EACCES,
                errno.EAGAIN,
                errno.EWOULDBLOCK,
            ):
                raise InstanceInUse(
                    f"Data directory is already locked by another process: {self.path}"
                ) from exc
            if isinstance(exc, InstanceLockError):
                raise
            raise InstanceLockError(f"Could not acquire lock {self.path}: {exc}") from exc

        self._handle = handle

    def release(self) -> None:
        handle = self._handle
        if handle is None:
            return
        self._handle = None
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()

    def __enter__(self) -> InstanceLock:
        self.acquire()
        return self

    def __exit__(self, _exc_type: object, _exc: object, _tb: object) -> None:
        self.release()
