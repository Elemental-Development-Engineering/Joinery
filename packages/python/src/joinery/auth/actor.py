"""Actor resolution and operation authorization boundary (J2-A foundation for J2-B)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from joinery.contracts.actor import Actor, ActorKind
from joinery.errors import AppError, ErrorCode

__all__ = [
    "require_scopes",
    "resolve_human_actor",
]


def resolve_human_actor(
    *,
    user_id: str,
    role: str,
    disabled: bool,
    role_scopes: Mapping[str, frozenset[str]],
) -> Actor:
    """Resolve an authenticated human actor strictly from app-owned role policy.

    Rejects disabled identities and unsupported roles. Effective scopes never come
    from the requested operation.
    """
    if disabled or not user_id:
        raise AppError(401, ErrorCode.UNAUTHENTICATED, "Authentication required.")
    scopes = role_scopes.get(role)
    if scopes is None:
        raise AppError(403, ErrorCode.FORBIDDEN, "Account role is not permitted.")
    return Actor(id=user_id, kind=ActorKind.USER, scopes=frozenset(scopes))


def require_scopes(actor: Actor, required: Iterable[str]) -> None:
    """Fail closed with 403 INSUFFICIENT_SCOPE when any required scope is missing."""
    missing = sorted(s for s in required if s not in actor.scopes)
    if missing:
        raise AppError(
            403,
            ErrorCode.INSUFFICIENT_SCOPE,
            "Insufficient permissions for this operation.",
            details={"missing_scopes": missing},
        )
