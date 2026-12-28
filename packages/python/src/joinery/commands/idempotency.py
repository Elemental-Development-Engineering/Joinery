"""Bounded idempotency keys, canonical request fingerprinting, and store protocol."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy import Connection

from joinery.errors import AppError, ErrorCode

__all__ = [
    "DEFAULT_RETENTION_SECONDS",
    "MAX_KEY_LENGTH",
    "MAX_RETENTION_SECONDS",
    "IdempotencyRecord",
    "IdempotencyStore",
    "canonical_json",
    "hash_idempotency_key",
    "request_fingerprint",
    "validate_idempotency_key",
    "validate_retention_seconds",
]

MAX_KEY_LENGTH = 128
DEFAULT_RETENTION_SECONDS = 24 * 3600.0
MAX_RETENTION_SECONDS = 30 * 24 * 3600.0
_KEY_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


@dataclass(frozen=True, slots=True)
class IdempotencyRecord:
    actor_kind: str
    actor_id: str
    operation: str
    key_sha256: str
    fingerprint: str
    entity_type: str
    entity_id: str
    entity_revision: int | None
    resource_id: str | None
    result: dict[str, Any]
    expires_at: float


class IdempotencyStore(Protocol):
    def lookup(
        self,
        conn: Connection,
        *,
        actor_kind: str,
        actor_id: str,
        operation: str,
        key_sha256: str,
        now: float,
    ) -> IdempotencyRecord | None: ...

    def store(self, conn: Connection, record: IdempotencyRecord) -> None: ...

    def purge_expired(self, conn: Connection, *, now: float, limit: int = 25) -> int: ...


def validate_idempotency_key(raw_key: str) -> str:
    key = raw_key.strip()
    if not key or len(key) > MAX_KEY_LENGTH or not _KEY_RE.fullmatch(key):
        raise AppError(
            422,
            ErrorCode.VALIDATION_FAILED,
            "Invalid Idempotency-Key header format.",
        )
    return key


def validate_retention_seconds(ttl_seconds: float) -> float:
    if ttl_seconds <= 0 or ttl_seconds > MAX_RETENTION_SECONDS:
        raise AppError(
            422,
            ErrorCode.VALIDATION_FAILED,
            "Idempotency retention duration is out of bounds.",
        )
    return ttl_seconds


def hash_idempotency_key(key: str) -> str:
    return hashlib.sha256(key.encode("ascii")).hexdigest()


def canonical_json(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def request_fingerprint(
    *,
    operation: str,
    payload: dict[str, Any],
    expected_revision: int | None = None,
    operation_version: int = 1,
) -> str:
    blob = canonical_json(
        {
            "operation": operation,
            "operation_version": operation_version,
            "expected_revision": expected_revision,
            "payload": payload,
        }
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()
