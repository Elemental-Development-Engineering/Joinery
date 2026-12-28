"""Durable maintenance operation record for crash-safe migrations and restores."""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from joinery.fs import atomic_write_bytes, fsync_dir, read_small_file

__all__ = [
    "MAINTENANCE_FILENAME",
    "MaintenancePendingError",
    "MaintenanceRecord",
    "assert_no_pending_maintenance",
    "clear_maintenance_record",
    "maintenance_record_path",
    "read_maintenance_record",
    "write_maintenance_record",
]

MAINTENANCE_FILENAME = "maintenance.json"
MAX_RECORD_BYTES = 16 * 1024

OperationKind = Literal["migrate", "restore"]


class MaintenancePendingError(RuntimeError):
    """Raised on startup or migration when an interrupted maintenance record exists."""


@dataclass(frozen=True, slots=True)
class MaintenanceRecord:
    operation: OperationKind
    target_db: str
    previous_revisions: tuple[str, ...]
    target_revisions: tuple[str, ...]
    snapshot_path: str | None
    started_at: str
    pid: int

    @classmethod
    def new(
        cls,
        *,
        operation: OperationKind,
        target_db: Path,
        previous_revisions: tuple[str, ...],
        target_revisions: tuple[str, ...],
        snapshot_path: Path | None,
    ) -> MaintenanceRecord:
        return cls(
            operation=operation,
            target_db=str(target_db.resolve()),
            previous_revisions=previous_revisions,
            target_revisions=target_revisions,
            snapshot_path=str(snapshot_path.resolve()) if snapshot_path is not None else None,
            started_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            pid=os.getpid(),
        )

    def to_json_bytes(self) -> bytes:
        payload = {
            "status": "in_progress",
            "operation": self.operation,
            "target_db": self.target_db,
            "previous_revisions": list(self.previous_revisions),
            "target_revisions": list(self.target_revisions),
            "snapshot_path": self.snapshot_path,
            "started_at": self.started_at,
            "pid": self.pid,
        }
        return (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")

    @classmethod
    def from_json_bytes(cls, data: bytes) -> MaintenanceRecord:
        obj = json.loads(data.decode("utf-8"))
        op = obj["operation"]
        if op not in ("migrate", "restore"):
            raise ValueError(f"Unsupported maintenance operation: {op!r}")
        return cls(
            operation=op,
            target_db=str(obj["target_db"]),
            previous_revisions=tuple(str(r) for r in obj.get("previous_revisions", ())),
            target_revisions=tuple(str(r) for r in obj.get("target_revisions", ())),
            snapshot_path=str(obj["snapshot_path"]) if obj.get("snapshot_path") else None,
            started_at=str(obj.get("started_at", "")),
            pid=int(obj.get("pid", 0)),
        )


def maintenance_record_path(data_dir: Path) -> Path:
    return data_dir / "locks" / MAINTENANCE_FILENAME


def write_maintenance_record(data_dir: Path, record: MaintenanceRecord) -> Path:
    path = maintenance_record_path(data_dir)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    atomic_write_bytes(path, record.to_json_bytes(), mode=0o600, fsync_parent=True)
    return path


def read_maintenance_record(data_dir: Path) -> MaintenanceRecord | None:
    path = maintenance_record_path(data_dir)
    try:
        raw = read_small_file(path, MAX_RECORD_BYTES)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise MaintenancePendingError(
            f"Unreadable maintenance record at {path}: {exc}. "
            "Stop the application and inspect/recover offline from a verified snapshot."
        ) from exc
    try:
        return MaintenanceRecord.from_json_bytes(raw)
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise MaintenancePendingError(
            f"Corrupt maintenance record at {path}: {exc}. "
            "Stop the application and recover offline from a verified snapshot."
        ) from exc


def clear_maintenance_record(data_dir: Path) -> None:
    path = maintenance_record_path(data_dir)
    try:
        path.unlink()
    except FileNotFoundError:
        return
    fsync_dir(path.parent)


def assert_no_pending_maintenance(data_dir: Path) -> None:
    record = read_maintenance_record(data_dir)
    if record is None:
        return
    snap_hint = (
        f"Verify and restore from snapshot {record.snapshot_path}"
        if record.snapshot_path
        else "Verify the database and restore from a verified backup"
    )
    raise MaintenancePendingError(
        f"Unresolved {record.operation!r} maintenance operation started at {record.started_at} "
        f"(pid={record.pid}, db={record.target_db}). Refusing to start or retry automatically. "
        f"Offline recovery: {snap_hint} using joinery.db.migrations.restore_snapshot(..., "
        f"data_dir={data_dir!r}, force=True)."
    )
