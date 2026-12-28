"""Actor resolution and operation authorization boundary (human sessions + sponsored agents)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence

from joinery.auth.agent_tokens import MAX_TOKEN_LENGTH
from joinery.contracts.actor import Actor, ActorKind
from joinery.errors import AppError, ErrorCode

__all__ = [
    "extract_bearer_token",
    "require_human_actor",
    "require_resource_access",
    "require_scopes",
    "resolve_agent_actor",
    "resolve_human_actor",
    "validate_agent_grants_within_sponsor",
]


def extract_bearer_token(raw_headers: Sequence[tuple[bytes, bytes]]) -> tuple[bool, str | None]:
    """Extract a single Bearer token from raw ASGI headers.

    Returns ``(present, token)``:
    - ``(False, None)`` when no Authorization header is present.
    - ``(True, token)`` when exactly one valid ``Bearer <token>`` header is present.
    - Raises ``AppError(401, UNAUTHENTICATED)`` on duplicate, malformed, or oversized headers.
    """
    auth_values = [
        v.decode("latin-1").strip() for k, v in raw_headers if k.lower() == b"authorization"
    ]
    if not auth_values:
        return False, None
    if len(auth_values) > 1:
        raise AppError(401, ErrorCode.UNAUTHENTICATED, "Duplicate Authorization header.")
    header = auth_values[0]
    parts = header.split(" ")
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1]:
        raise AppError(401, ErrorCode.UNAUTHENTICATED, "Malformed Authorization header.")
    token = parts[1]
    if len(token) > MAX_TOKEN_LENGTH or not token.isascii():
        raise AppError(401, ErrorCode.UNAUTHENTICATED, "Invalid bearer credential.")
    return True, token


def resolve_human_actor(
    *,
    user_id: str,
    role: str,
    disabled: bool,
    role_scopes: Mapping[str, frozenset[str]],
    resource_grants: frozenset[str] | None = None,
) -> Actor:
    """Resolve an authenticated human actor strictly from app-owned role policy."""
    if disabled or not user_id:
        raise AppError(401, ErrorCode.UNAUTHENTICATED, "Authentication required.")
    scopes = role_scopes.get(role)
    if scopes is None:
        raise AppError(403, ErrorCode.FORBIDDEN, "Account role is not permitted.")
    return Actor(
        id=user_id,
        kind=ActorKind.USER,
        scopes=frozenset(scopes),
        resource_grants=resource_grants,
    )


def resolve_agent_actor(
    *,
    agent_id: str,
    credential_id: str,
    sponsor_id: str,
    agent_disabled: bool,
    sponsor_disabled: bool,
    sponsor_role: str,
    role_scopes: Mapping[str, frozenset[str]],
    agent_scopes: frozenset[str],
    credential_scopes: frozenset[str] | None = None,
    agent_resources: frozenset[str] | None = None,
    sponsor_resources: frozenset[str] | None = None,
) -> Actor:
    """Recompute effective agent authorization on every request.

    Effective scopes = agent_scopes ∩ credential_scopes ∩ sponsor_role_scopes.
    Effective resources = agent_resources ∩ sponsor_resources (where None = unrestricted).
    """
    if agent_disabled or sponsor_disabled or not agent_id or not sponsor_id:
        raise AppError(401, ErrorCode.UNAUTHENTICATED, "Agent or sponsor is inactive.")
    sponsor_scopes = role_scopes.get(sponsor_role)
    if sponsor_scopes is None:
        raise AppError(403, ErrorCode.FORBIDDEN, "Sponsor role is not permitted.")

    cred_cap = agent_scopes if credential_scopes is None else credential_scopes
    effective_scopes = agent_scopes & cred_cap & sponsor_scopes

    if agent_resources is None and sponsor_resources is None:
        effective_resources: frozenset[str] | None = None
    elif agent_resources is None:
        effective_resources = sponsor_resources
    elif sponsor_resources is None:
        effective_resources = agent_resources
    else:
        effective_resources = agent_resources & sponsor_resources

    return Actor(
        id=agent_id,
        kind=ActorKind.AGENT,
        scopes=frozenset(effective_scopes),
        sponsor_id=sponsor_id,
        credential_id=credential_id,
        resource_grants=effective_resources,
    )


def validate_agent_grants_within_sponsor(
    *,
    requested_scopes: frozenset[str],
    requested_resources: frozenset[str] | None,
    sponsor_scopes: frozenset[str],
    sponsor_resources: frozenset[str] | None,
) -> None:
    """Reject agent or credential grants that exceed the sponsoring human authority."""
    excess_scopes = sorted(requested_scopes - sponsor_scopes)
    if excess_scopes:
        raise AppError(
            403,
            ErrorCode.INSUFFICIENT_SCOPE,
            "Requested agent scopes exceed sponsor authority.",
            details={"excess_scopes": excess_scopes},
        )
    if sponsor_resources is not None:
        if requested_resources is None:
            raise AppError(
                403,
                ErrorCode.FORBIDDEN,
                "Requested unrestricted resource access exceeds sponsor authority.",
            )
        excess_res = sorted(requested_resources - sponsor_resources)
        if excess_res:
            raise AppError(
                403,
                ErrorCode.FORBIDDEN,
                "Requested resource grants exceed sponsor authority.",
                details={"excess_resources": excess_res},
            )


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


def require_human_actor(actor: Actor) -> None:
    """Human-only authorization guard independent of granted scope strings."""
    if actor.kind is not ActorKind.USER:
        raise AppError(
            403,
            ErrorCode.HUMAN_REQUIRED,
            "This operation requires an authenticated human account.",
        )


def require_resource_access(actor: Actor, resource_id: str) -> None:
    """Fail closed with 403 FORBIDDEN when the actor cannot access ``resource_id``."""
    if not actor.can_access_resource(resource_id):
        raise AppError(
            403,
            ErrorCode.FORBIDDEN,
            "Access to the requested resource is denied.",
        )
