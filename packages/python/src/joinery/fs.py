"""Durable atomic file publication and safe bounded reads.

Adapted from Elemental-Development-Engineering/Slipcase (MIT License, b903a064e1e2).
"""

from __future__ import annotations

import os
import secrets
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO

PRIVATE_CREATE = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC

__all__ = [
    "PRIVATE_CREATE",
    "atomic_symlink_replace",
    "atomic_write_bytes",
    "fsync_dir",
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
