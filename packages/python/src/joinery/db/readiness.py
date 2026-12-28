"""Database and storage readiness probes."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import Engine, text

__all__ = ["ReadinessReport", "check_database_ready", "check_storage_writable"]


@dataclass(frozen=True, slots=True)
class ReadinessReport:
    ready: bool
    checks: dict[str, str]

    def as_dict(self) -> dict[str, object]:
        return {"status": "ready" if self.ready else "not_ready", "checks": dict(self.checks)}


def check_database_ready(engine: Engine) -> bool:
    try:
        with engine.connect() as conn:
            val = conn.execute(text("SELECT 1")).scalar()
        return val == 1
    except Exception:
        return False


def check_storage_writable(directory: Path) -> bool:
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe = directory / ".ready-probe"
        probe.write_bytes(b"ok")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False
