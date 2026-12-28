"""Single-use, expiring first-run setup code with private 0600 file handoff.

Adapted from Elemental-Development-Engineering/Slipcase (MIT License, b903a064e1e2).
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from collections.abc import Callable
from enum import StrEnum
from pathlib import Path

from joinery.fs import atomic_write_bytes, fsync_dir

__all__ = [
    "CROCKFORD_ALPHABET",
    "DEFAULT_TTL_SECONDS",
    "SetupCode",
    "SetupCodeState",
    "format_code",
    "normalize_code",
]

CROCKFORD_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
DEFAULT_TTL_SECONDS = 3600.0
_SYMBOLS = 12
_CONFUSABLE = str.maketrans({"O": "0", "I": "1", "L": "1"})
_ALLOWED = frozenset(CROCKFORD_ALPHABET)


class SetupCodeState(StrEnum):
    UNISSUED = "UNISSUED"
    ISSUED = "ISSUED"
    CONSUMED = "CONSUMED"


def format_code(symbols: str) -> str:
    return f"{symbols[0:4]}-{symbols[4:8]}-{symbols[8:12]}"


def normalize_code(value: str) -> str | None:
    raw = "".join(value.split()).replace("-", "").upper().translate(_CONFUSABLE)
    if len(raw) != _SYMBOLS or not set(raw) <= _ALLOWED:
        return None
    return format_code(raw)


def _digest(code: str) -> bytes:
    return hashlib.sha256(code.encode("ascii")).digest()


class SetupCode:
    """Thread-safe single-use expiring setup code (stores SHA-256 digest only)."""

    def __init__(
        self,
        *,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        handoff_path: Path | None = None,
    ) -> None:
        self._ttl_seconds = ttl_seconds
        self._clock = clock
        self._handoff_path = handoff_path
        self._digest: bytes | None = None
        self._expires_at: float | None = None
        self._state = SetupCodeState.UNISSUED
        self._lock = threading.Lock()

    @property
    def state(self) -> SetupCodeState:
        return self._state

    @property
    def active(self) -> bool:
        with self._lock:
            return (
                self._digest is not None
                and self._expires_at is not None
                and self._clock() < self._expires_at
            )

    def issue(self) -> str:
        symbols = "".join(secrets.choice(CROCKFORD_ALPHABET) for _ in range(_SYMBOLS))
        code = format_code(symbols)
        with self._lock:
            if self._state is SetupCodeState.CONSUMED:
                raise RuntimeError("Setup code already consumed.")
            self._state = SetupCodeState.ISSUED
            self._digest = _digest(code)
            self._expires_at = self._clock() + self._ttl_seconds
            if self._handoff_path is not None:
                self._handoff_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                atomic_write_bytes(
                    self._handoff_path,
                    (code + "\n").encode("ascii"),
                    mode=0o600,
                    fsync_parent=True,
                )
        return code

    def verify(self, candidate: str) -> bool:
        normalized = normalize_code(candidate) or "0000-0000-0000-invalid"
        given = _digest(normalized)
        with self._lock:
            expected = self._digest
            expires_at = self._expires_at
            now = self._clock()
        not_expired = expires_at is not None and now < expires_at
        reference = expected if expected is not None else _digest("no-active-setup-code")
        return hmac.compare_digest(given, reference) and expected is not None and not_expired

    def discard(self) -> None:
        with self._lock:
            self._state = SetupCodeState.CONSUMED
            self._digest = None
            self._expires_at = None
            if self._handoff_path is not None:
                try:
                    self._handoff_path.unlink()
                except FileNotFoundError:
                    return
                fsync_dir(self._handoff_path.parent)
