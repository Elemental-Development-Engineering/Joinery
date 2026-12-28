"""Allowlisted, redacted append-only application audit events."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy import Connection

from joinery.contracts.actor import Actor

__all__ = [
    "AuditEvent",
    "AuditStore",
    "build_audit_event",
    "redact_summary",
]

_SECRET_MARKERS = (
    "password",
    "secret",
    "token",
    "cookie",
    "csrf",
    "authorization",
    "setup_code",
    "credential",
    "api_key",
)


@dataclass(frozen=True, slots=True)
class AuditEvent:
    event_id: str
    occurred_at: float
    operation: str
    actor_id: str
    actor_kind: str
    credential_id: str | None
    sponsor_id: str | None
    request_id: str
    entity_type: str
    entity_id: str
    entity_revision: int | None
    summary: dict[str, Any]
    proposal_id: str | None = None


class AuditStore(Protocol):
    def append(self, conn: Connection, event: AuditEvent) -> None: ...


def redact_summary(
    summary: dict[str, Any],
    *,
    allowed_keys: frozenset[str] | None = None,
) -> dict[str, Any]:
    """Return a sanitized audit summary (allowlist + secret-marker defense)."""
    cleaned: dict[str, Any] = {}
    for key, value in summary.items():
        if allowed_keys is not None and key not in allowed_keys:
            continue
        low = key.lower()
        if any(m in low for m in _SECRET_MARKERS):
            cleaned[key] = "<redacted>"
        elif isinstance(value, (str, int, float, bool)) or value is None:
            cleaned[key] = value
        elif isinstance(value, list):
            cleaned[key] = [
                v if isinstance(v, (str, int, float, bool)) or v is None else "<redacted>"
                for v in value
            ]
        else:
            cleaned[key] = "<redacted>"
    return cleaned


def build_audit_event(
    *,
    actor: Actor,
    operation: str,
    request_id: str,
    entity_type: str,
    entity_id: str,
    entity_revision: int | None,
    summary: dict[str, Any],
    occurred_at: float,
    allowed_summary_keys: frozenset[str] | None = None,
    proposal_id: str | None = None,
) -> AuditEvent:
    return AuditEvent(
        event_id=uuid.uuid4().hex,
        occurred_at=occurred_at,
        operation=operation,
        actor_id=actor.id,
        actor_kind=actor.kind.value,
        credential_id=actor.credential_id,
        sponsor_id=actor.sponsor_id,
        request_id=request_id,
        entity_type=entity_type,
        entity_id=entity_id,
        entity_revision=entity_revision,
        summary=redact_summary(summary, allowed_keys=allowed_summary_keys),
        proposal_id=proposal_id,
    )
