"""Minimal actor primitives (expanded with resolvers and scopes in J2)."""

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

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes
