"""Actor primitives for human sessions, sponsored agents, and system callers."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

__all__ = ["Actor", "ActorKind"]


class ActorKind(StrEnum):
    USER = "user"
    AGENT = "agent"
    SYSTEM = "system"


@dataclass(frozen=True, slots=True)
class Actor:
    id: str
    kind: ActorKind
    scopes: frozenset[str] = field(default_factory=frozenset)
    sponsor_id: str | None = None
    credential_id: str | None = None
    # None = unrestricted resource access (subject to app policy);
    # frozenset = explicit allowlist of accessible resource IDs.
    resource_grants: frozenset[str] | None = None

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes

    def can_access_resource(self, resource_id: str) -> bool:
        if self.resource_grants is None:
            return True
        return resource_id in self.resource_grants
