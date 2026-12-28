"""Durable atomic file publication and safe bounded reads.

Adapted from Elemental-Development-Engineering/Slipcase (MIT License, b903a064e1e2).

Trusted-directory assumptions:
- Callers pass directories on a local POSIX filesystem supporting ``O_NOFOLLOW``,
  ``fsync``, and atomic ``os.replace``.
- Runtime data and lock directories are private (0700) and owned by the single
  non-root application user.
"""

from __future__ import annotations

import os
import secrets
import stat
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import BinaryIO

PRIVATE_CREATE = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC

__all__ = [
    "PRIVATE_CREATE",
    "atomic_symlink_replace",
    "atomic_write_bytes",
    "fsync_dir",
    "probe_dir_writable",
    "publish_file",
    "read_small_file",
    "sibling_temp",
]


def read_small_file(path: Path, limit: int) -> bytes:
    """Read a bounded regular file without following symlinks or blocking on a FIFO."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as src:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"expected a regular file at {path}")
        data = src.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"file exceeds size limit at {path}")
    return data


def fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def publish_file(temp: Path, path: Path, *, fsync_parent: bool = True) -> None:
    """Publish a finished sibling temp file atomically."""
    os.replace(temp, path)
    if fsync_parent:
        fsync_dir(path.parent)


@contextmanager
def sibling_temp(path: Path, *, mode: int = 0o600) -> Iterator[tuple[Path, BinaryIO]]:
    """Create an exclusive sibling temp file, unlinked on exit unless published."""
    temp = path.with_name(f".{path.name}.{secrets.token_hex(12)}.tmp")
    fd = os.open(temp, PRIVATE_CREATE, mode)
    try:
        with os.fdopen(fd, "wb") as handle:
            yield temp, handle
    finally:
        temp.unlink(missing_ok=True)


def atomic_write_bytes(
    path: Path, data: bytes, *, mode: int = 0o600, fsync_parent: bool = True
) -> None:
    with sibling_temp(path, mode=mode) as (temp, handle):
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
        publish_file(temp, path, fsync_parent=fsync_parent)


def atomic_symlink_replace(link_path: Path, target: str, *, fsync_parent: bool = True) -> None:
    temp = link_path.with_name(f".{link_path.name}.{secrets.token_hex(12)}.tmp")
    temp.symlink_to(target)
    try:
        publish_file(temp, link_path, fsync_parent=fsync_parent)
    finally:
        temp.unlink(missing_ok=True)


def probe_dir_writable(directory: Path) -> None:
    """Verify ``directory`` is a real writable directory using an exclusive temp file.

    Refuses symlinks at ``directory`` and removes the unique temp probe file even on failure.
    """
    dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    probe_name = f".joinery-probe-{os.getpid()}-{secrets.token_hex(12)}.tmp"
    file_fd: int | None = None
    created = False
    try:
        file_fd = os.open(
            probe_name,
            PRIVATE_CREATE,
            0o600,
            dir_fd=dir_fd,
        )
        created = True
        if not stat.S_ISREG(os.fstat(file_fd).st_mode):
            raise OSError(f"probe file is not a regular file in {directory}")
        os.write(file_fd, b"ok")
        os.fsync(file_fd)
    finally:
        if file_fd is not None:
            os.close(file_fd)
        if created:
            with suppress(FileNotFoundError):
                os.unlink(probe_name, dir_fd=dir_fd)
        os.close(dir_fd)
