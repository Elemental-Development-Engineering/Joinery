"""App-owned sponsored agent identity and credential persistence (transactional)."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from joinery.auth.actor import validate_agent_grants_within_sponsor
from joinery.auth.agent_tokens import (
    IssuedAgentToken,
    agent_token_matches,
    generate_agent_token,
    parse_agent_token,
)
from joinery.db.engine import WRITE_OPTIONS
from joinery.errors import AppError, ErrorCode
from sqlalchemy import Connection, Engine, text

TOKEN_PREFIX = "ref"  # noqa: S105
DEFAULT_CRED_TTL_SECONDS = 30 * 24 * 3600.0


@dataclass(frozen=True, slots=True)
class AgentLookupResult:
    agent_id: str
    credential_id: str
    sponsor_id: str
    agent_disabled: bool
    sponsor_disabled: bool
    sponsor_role: str
    agent_scopes: frozenset[str]
    credential_scopes: frozenset[str] | None
    agent_resources: frozenset[str] | None
    sponsor_resources: frozenset[str] | None


def _encode_set(values: frozenset[str] | None) -> str | None:
    if values is None:
        return None
    return json.dumps(sorted(values))


def _decode_set(raw: str | None) -> frozenset[str] | None:
    if raw is None:
        return None
    return frozenset(str(x) for x in json.loads(raw))


def _require_manager_in_tx(
    conn: Connection, actor_id: str, role_scopes: Mapping[str, frozenset[str]]
) -> tuple[frozenset[str], frozenset[str] | None]:
    row = (
        conn.execute(
            text("SELECT role, disabled, resource_grants_json FROM users WHERE id = :id"),
            {"id": actor_id},
        )
        .mappings()
        .first()
    )
    if row is None or bool(row["disabled"]):
        raise AppError(401, ErrorCode.UNAUTHENTICATED, "Authentication required.")
    scopes = role_scopes.get(str(row["role"]))
    if scopes is None or "agents:manage" not in scopes:
        raise AppError(403, ErrorCode.INSUFFICIENT_SCOPE, "Agent management permission required.")
    return scopes, _decode_set(row["resource_grants_json"])


def _verify_collections_exist_in_tx(
    conn: Connection, resource_grants: frozenset[str] | None
) -> None:
    if resource_grants is None or not resource_grants:
        return
    existing = {str(r[0]) for r in conn.execute(text("SELECT id FROM collections")).fetchall()}
    if not resource_grants.issubset(existing):
        raise AppError(
            422,
            ErrorCode.VALIDATION_FAILED,
            "One or more requested resource grants do not exist.",
        )


def register_agent(
    engine: Engine,
    *,
    actor_id: str,
    role_scopes: Mapping[str, frozenset[str]],
    name: str,
    description: str,
    scopes: frozenset[str],
    resource_grants: frozenset[str] | None,
) -> dict[str, Any]:
    aid = str(uuid.uuid4())
    with engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
        sponsor_scopes, sponsor_resources = _require_manager_in_tx(conn, actor_id, role_scopes)
        validate_agent_grants_within_sponsor(
            requested_scopes=scopes,
            requested_resources=resource_grants,
            sponsor_scopes=sponsor_scopes,
            sponsor_resources=sponsor_resources,
        )
        _verify_collections_exist_in_tx(conn, resource_grants)
        conn.execute(
            text(
                "INSERT INTO agents "
                "(id, name, description, sponsor_id, disabled, scopes_json, resource_grants_json) "
                "VALUES (:id, :name, :desc, :sid, 0, :scopes, :res)"
            ),
            {
                "id": aid,
                "name": name,
                "desc": description,
                "sid": actor_id,
                "scopes": _encode_set(scopes),
                "res": _encode_set(resource_grants),
            },
        )
        row = (
            conn.execute(
                text(
                    "SELECT id, name, description, sponsor_id, disabled, scopes_json, "
                    "resource_grants_json, created_at, updated_at FROM agents WHERE id = :id"
                ),
                {"id": aid},
            )
            .mappings()
            .one()
        )
    return _format_agent(row, [])


def _format_agent(row: Any, creds: list[dict[str, Any]]) -> dict[str, Any]:
    res = _decode_set(row["resource_grants_json"])
    scopes = _decode_set(row["scopes_json"]) or frozenset()
    return {
        "id": str(row["id"]),
        "name": str(row["name"]),
        "description": str(row["description"]),
        "sponsor_id": str(row["sponsor_id"]),
        "disabled": bool(row["disabled"]),
        "scopes": sorted(scopes),
        "resource_grants": sorted(res) if res is not None else None,
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
        "credentials": creds,
    }


def list_agents(engine: Engine) -> list[dict[str, Any]]:
    with engine.connect() as conn:
        agent_rows = (
            conn.execute(
                text(
                    "SELECT id, name, description, sponsor_id, disabled, scopes_json, "
                    "resource_grants_json, created_at, updated_at "
                    "FROM agents ORDER BY created_at, id"
                )
            )
            .mappings()
            .all()
        )
        cred_rows = (
            conn.execute(
                text(
                    "SELECT id, agent_id, prefix, scopes_json, expires_at, revoked_at, created_at "
                    "FROM agent_credentials ORDER BY created_at, id"
                )
            )
            .mappings()
            .all()
        )
    by_agent: dict[str, list[dict[str, Any]]] = {}
    for c in cred_rows:
        aid = str(c["agent_id"])
        cs = _decode_set(c["scopes_json"])
        by_agent.setdefault(aid, []).append(
            {
                "id": str(c["id"]),
                "prefix": str(c["prefix"]),
                "scopes": sorted(cs) if cs is not None else None,
                "expires_at": float(c["expires_at"]),
                "revoked_at": float(c["revoked_at"]) if c["revoked_at"] is not None else None,
                "created_at": str(c["created_at"]),
            }
        )
    return [_format_agent(r, by_agent.get(str(r["id"]), [])) for r in agent_rows]


def set_agent_disabled(
    engine: Engine,
    agent_id: str,
    *,
    actor_id: str,
    role_scopes: Mapping[str, frozenset[str]],
    disabled: bool,
) -> None:
    with engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
        _require_manager_in_tx(conn, actor_id, role_scopes)
        row = (
            conn.execute(
                text(
                    "SELECT a.id, u.disabled AS sponsor_disabled "
                    "FROM agents a JOIN users u ON u.id = a.sponsor_id WHERE a.id = :id"
                ),
                {"id": agent_id},
            )
            .mappings()
            .first()
        )
        if row is None:
            raise AppError(404, ErrorCode.NOT_FOUND, "Agent not found.")
        if not disabled and bool(row["sponsor_disabled"]):
            raise AppError(
                409, ErrorCode.FORBIDDEN, "Cannot enable an agent whose sponsor is disabled."
            )
        conn.execute(
            text(
                "UPDATE agents SET disabled = :d, updated_at = datetime(\x27now\x27) WHERE id = :id"
            ),
            {"d": 1 if disabled else 0, "id": agent_id},
        )


def issue_credential(
    engine: Engine,
    agent_id: str,
    *,
    actor_id: str,
    role_scopes: Mapping[str, frozenset[str]],
    prefix: str = TOKEN_PREFIX,
    scopes: frozenset[str] | None = None,
    ttl_seconds: float = DEFAULT_CRED_TTL_SECONDS,
    now: float | None = None,
) -> tuple[IssuedAgentToken, float]:
    tok = generate_agent_token(prefix=prefix)
    ts = time.time() if now is None else now
    expires_at = ts + ttl_seconds
    with engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
        _mgr_scopes, manager_resources = _require_manager_in_tx(conn, actor_id, role_scopes)
        row = (
            conn.execute(
                text(
                    "SELECT a.disabled AS agent_disabled, a.scopes_json AS agent_scopes, "
                    "a.resource_grants_json AS agent_resources, "
                    "u.disabled AS sponsor_disabled, u.role AS sponsor_role, "
                    "u.resource_grants_json AS sponsor_resources "
                    "FROM agents a JOIN users u ON u.id = a.sponsor_id WHERE a.id = :id"
                ),
                {"id": agent_id},
            )
            .mappings()
            .first()
        )
        if row is None:
            raise AppError(404, ErrorCode.NOT_FOUND, "Agent not found.")
        if bool(row["agent_disabled"]) or bool(row["sponsor_disabled"]):
            raise AppError(
                409, ErrorCode.FORBIDDEN, "Cannot issue credentials for an inactive agent/sponsor."
            )
        sponsor_scopes = role_scopes.get(str(row["sponsor_role"])) or frozenset()
        agent_scopes = _decode_set(row["agent_scopes"]) or frozenset()
        agent_resources = _decode_set(row["agent_resources"])
        sponsor_resources = _decode_set(row["sponsor_resources"])
        validate_agent_grants_within_sponsor(
            requested_scopes=agent_scopes,
            requested_resources=agent_resources,
            sponsor_scopes=sponsor_scopes,
            sponsor_resources=sponsor_resources,
        )
        validate_agent_grants_within_sponsor(
            requested_scopes=agent_scopes,
            requested_resources=agent_resources,
            sponsor_scopes=_mgr_scopes,
            sponsor_resources=manager_resources,
        )
        max_allowed = agent_scopes & sponsor_scopes
        if scopes is None:
            effective_cred_scopes = max_allowed
        else:
            if not scopes.issubset(max_allowed):
                raise AppError(
                    403,
                    ErrorCode.INSUFFICIENT_SCOPE,
                    "Requested credential scopes exceed agent or sponsor authority.",
                )
            effective_cred_scopes = scopes
        conn.execute(
            text(
                "INSERT INTO agent_credentials "
                "(id, agent_id, prefix, secret_sha256, scopes_json, expires_at) "
                "VALUES (:cid, :aid, :pfx, :hash, :scopes, :exp)"
            ),
            {
                "cid": tok.credential_id,
                "aid": agent_id,
                "pfx": tok.prefix,
                "hash": tok.secret_sha256,
                "scopes": _encode_set(effective_cred_scopes),
                "exp": expires_at,
            },
        )
    return tok, expires_at


def _insert_rotated_cred(
    conn: Connection,
    *,
    tok: IssuedAgentToken,
    agent_id: str,
    scopes_json: str | None,
    expires_at: float,
) -> None:
    conn.execute(
        text(
            "INSERT INTO agent_credentials "
            "(id, agent_id, prefix, secret_sha256, scopes_json, expires_at) "
            "VALUES (:cid, :aid, :pfx, :hash, :scopes, :exp)"
        ),
        {
            "cid": tok.credential_id,
            "aid": agent_id,
            "pfx": tok.prefix,
            "hash": tok.secret_sha256,
            "scopes": scopes_json,
            "exp": expires_at,
        },
    )


def rotate_credential(
    engine: Engine,
    agent_id: str,
    old_credential_id: str,
    *,
    actor_id: str,
    role_scopes: Mapping[str, frozenset[str]],
    prefix: str = TOKEN_PREFIX,
    ttl_seconds: float = DEFAULT_CRED_TTL_SECONDS,
    now: float | None = None,
) -> tuple[IssuedAgentToken, float]:
    """Atomically revoke ``old_credential_id`` and issue a replacement credential."""
    tok = generate_agent_token(prefix=prefix)
    ts = time.time() if now is None else now
    expires_at = ts + ttl_seconds
    with engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
        _mgr_scopes, manager_resources = _require_manager_in_tx(conn, actor_id, role_scopes)
        old = (
            conn.execute(
                text(
                    "SELECT c.scopes_json, c.revoked_at, "
                    "a.disabled AS agent_disabled, a.scopes_json AS agent_scopes, "
                    "a.resource_grants_json AS agent_resources, "
                    "u.disabled AS sponsor_disabled, u.role AS sponsor_role, "
                    "u.resource_grants_json AS sponsor_resources "
                    "FROM agent_credentials c "
                    "JOIN agents a ON a.id = c.agent_id "
                    "JOIN users u ON u.id = a.sponsor_id "
                    "WHERE c.id = :cid AND c.agent_id = :aid"
                ),
                {"cid": old_credential_id, "aid": agent_id},
            )
            .mappings()
            .first()
        )
        if old is None:
            raise AppError(404, ErrorCode.NOT_FOUND, "Credential not found.")
        if old["revoked_at"] is not None:
            raise AppError(409, ErrorCode.REVISION_CONFLICT, "Credential is already revoked.")
        if bool(old["agent_disabled"]) or bool(old["sponsor_disabled"]):
            raise AppError(
                409, ErrorCode.FORBIDDEN, "Cannot rotate credentials for an inactive agent/sponsor."
            )
        sponsor_scopes = role_scopes.get(str(old["sponsor_role"])) or frozenset()
        agent_scopes = _decode_set(old["agent_scopes"]) or frozenset()
        agent_resources = _decode_set(old["agent_resources"])
        sponsor_resources = _decode_set(old["sponsor_resources"])
        validate_agent_grants_within_sponsor(
            requested_scopes=agent_scopes,
            requested_resources=agent_resources,
            sponsor_scopes=sponsor_scopes,
            sponsor_resources=sponsor_resources,
        )
        validate_agent_grants_within_sponsor(
            requested_scopes=agent_scopes,
            requested_resources=agent_resources,
            sponsor_scopes=_mgr_scopes,
            sponsor_resources=manager_resources,
        )
        decoded_old = _decode_set(old["scopes_json"])
        old_scopes = agent_scopes if decoded_old is None else decoded_old
        bounded = old_scopes & agent_scopes & sponsor_scopes
        conn.execute(
            text("UPDATE agent_credentials SET revoked_at = :ts WHERE id = :cid"),
            {"ts": ts, "cid": old_credential_id},
        )
        _insert_rotated_cred(
            conn,
            tok=tok,
            agent_id=agent_id,
            scopes_json=_encode_set(bounded),
            expires_at=expires_at,
        )
    return tok, expires_at


def revoke_credential(
    engine: Engine,
    agent_id: str,
    credential_id: str,
    *,
    actor_id: str,
    role_scopes: Mapping[str, frozenset[str]],
    now: float | None = None,
) -> None:
    ts = time.time() if now is None else now
    with engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
        _require_manager_in_tx(conn, actor_id, role_scopes)
        res = conn.execute(
            text(
                "UPDATE agent_credentials SET revoked_at = :ts "
                "WHERE id = :cid AND agent_id = :aid AND revoked_at IS NULL"
            ),
            {"ts": ts, "cid": credential_id, "aid": agent_id},
        )
        if not res.rowcount:
            raise AppError(404, ErrorCode.NOT_FOUND, "Active credential not found.")


def lookup_credential_on_conn(
    conn: Connection,
    raw_token: str,
    *,
    expected_prefix: str = TOKEN_PREFIX,
    now: float | None = None,
) -> AgentLookupResult | None:
    parsed = parse_agent_token(raw_token, expected_prefix=expected_prefix)
    if parsed is None:
        return None
    ts = time.time() if now is None else now
    if True:
        row = (
            conn.execute(
                text(
                    "SELECT c.id AS cid, c.secret_sha256, c.scopes_json AS cred_scopes, "
                    "c.expires_at, c.revoked_at, "
                    "a.id AS aid, a.disabled AS agent_disabled, a.scopes_json AS agent_scopes, "
                    "a.resource_grants_json AS agent_resources, "
                    "u.id AS uid, u.disabled AS sponsor_disabled, u.role AS sponsor_role, "
                    "u.resource_grants_json AS sponsor_resources "
                    "FROM agent_credentials c "
                    "JOIN agents a ON a.id = c.agent_id "
                    "JOIN users u ON u.id = a.sponsor_id "
                    "WHERE c.id = :cid AND c.prefix = :pfx"
                ),
                {"cid": parsed.credential_id, "pfx": parsed.prefix},
            )
            .mappings()
            .first()
        )
    if row is None:
        agent_token_matches(None, parsed.secret)
        return None
    if not agent_token_matches(str(row["secret_sha256"]), parsed.secret):
        return None
    if row["revoked_at"] is not None or float(row["expires_at"]) <= ts:
        return None
    return AgentLookupResult(
        agent_id=str(row["aid"]),
        credential_id=str(row["cid"]),
        sponsor_id=str(row["uid"]),
        agent_disabled=bool(row["agent_disabled"]),
        sponsor_disabled=bool(row["sponsor_disabled"]),
        sponsor_role=str(row["sponsor_role"]),
        agent_scopes=_decode_set(row["agent_scopes"]) or frozenset(),
        credential_scopes=_decode_set(row["cred_scopes"]),
        agent_resources=_decode_set(row["agent_resources"]),
        sponsor_resources=_decode_set(row["sponsor_resources"]),
    )


def lookup_credential(
    engine: Engine,
    raw_token: str,
    *,
    expected_prefix: str = TOKEN_PREFIX,
    now: float | None = None,
) -> AgentLookupResult | None:
    with engine.connect() as conn:
        return lookup_credential_on_conn(conn, raw_token, expected_prefix=expected_prefix, now=now)
