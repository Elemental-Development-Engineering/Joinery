"""Data-directory safety helpers and disk/database error classification.

Adapted from Elemental-Development-Engineering/Slipcase (MIT License, b903a064e1e2).
"""

from __future__ import annotations

import errno
import sqlite3
from pathlib import Path

from joinery.db.engine import make_private_dirs
from joinery.errors import AppError, ErrorCode
from joinery.fs import probe_dir_writable

__all__ = [
    "DataDirError",
    "disk_full",
    "is_database_busy",
    "is_disk_full",
    "preflight_data_dir",
]


class DataDirError(RuntimeError):
    """Raised when an application data directory is unusable or unsafe."""


def preflight_data_dir(data_dir: Path, *, min_subdirs: tuple[str, ...] = ("db", "locks")) -> None:
    """Create required private subdirectories and verify writeability via exclusive probe."""
    try:
        if data_dir.is_symlink():
            raise DataDirError(f"Data directory must not be a symlink: {data_dir}")
        make_private_dirs(data_dir)
        for sub in min_subdirs:
            sub_path = data_dir / sub
            if sub_path.is_symlink():
                raise DataDirError(f"Subdirectory must not be a symlink: {sub_path}")
            make_private_dirs(sub_path)
            probe_dir_writable(sub_path)
    except DataDirError:
        raise
    except OSError as exc:
        raise DataDirError(f"Data directory {data_dir} is not writable: {exc}") from exc


def is_disk_full(exc: BaseException) -> bool:
    return isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, errno.EDQUOT)


def disk_full(message: str = "Storage volume is full.") -> AppError:
    return AppError(503, ErrorCode.STORAGE_UNAVAILABLE, message, details={"reason": "disk_full"})


def is_database_busy(exc: BaseException) -> bool:
    if isinstance(exc, sqlite3.OperationalError):
        return "locked" in str(exc).lower() or "busy" in str(exc).lower()
    return False
