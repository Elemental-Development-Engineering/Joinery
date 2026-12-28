"""App-owned sponsored agent identity and credential persistence."""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from typing import Any

from joinery.auth.agent_tokens import (
    IssuedAgentToken,
    agent_token_matches,
    generate_agent_token,
    parse_agent_token,
)
from joinery.db.engine import WRITE_OPTIONS
from joinery.errors import AppError, ErrorCode
from sqlalchemy import Engine, text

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


def _encode_set(values: frozenset[str] | None) -> str | None:
    if values is None:
        return None
    return json.dumps(sorted(values))


def _decode_set(raw: str | None) -> frozenset[str] | None:
    if raw is None:
        return None
    items = json.loads(raw)
    return frozenset(str(x) for x in items)


def register_agent(
    engine: Engine,
    *,
    sponsor_id: str,
    name: str,
    description: str,
    scopes: frozenset[str],
    resource_grants: frozenset[str] | None,
) -> dict[str, Any]:
    aid = str(uuid.uuid4())
    with engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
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
                "sid": sponsor_id,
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


def set_agent_disabled(engine: Engine, agent_id: str, *, disabled: bool) -> None:
    with engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
        res = conn.execute(
            text(
                "UPDATE agents SET disabled = :d, updated_at = datetime(\x27now\x27) WHERE id = :id"
            ),
            {"d": 1 if disabled else 0, "id": agent_id},
        )
        if not res.rowcount:
            raise AppError(404, ErrorCode.NOT_FOUND, "Agent not found.")


def issue_credential(
    engine: Engine,
    agent_id: str,
    *,
    scopes: frozenset[str] | None = None,
    ttl_seconds: float = DEFAULT_CRED_TTL_SECONDS,
    now: float | None = None,
) -> tuple[IssuedAgentToken, float]:
    tok = generate_agent_token(prefix=TOKEN_PREFIX)
    ts = time.time() if now is None else now
    expires_at = ts + ttl_seconds
    with engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
        exists = conn.execute(text("SELECT 1 FROM agents WHERE id = :id"), {"id": agent_id}).first()
        if exists is None:
            raise AppError(404, ErrorCode.NOT_FOUND, "Agent not found.")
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
                "scopes": _encode_set(scopes),
                "exp": expires_at,
            },
        )
    return tok, expires_at


def rotate_credential(
    engine: Engine,
    agent_id: str,
    old_credential_id: str,
    *,
    ttl_seconds: float = DEFAULT_CRED_TTL_SECONDS,
    now: float | None = None,
) -> tuple[IssuedAgentToken, float]:
    """Atomically revoke ``old_credential_id`` and issue a replacement credential."""
    tok = generate_agent_token(prefix=TOKEN_PREFIX)
    ts = time.time() if now is None else now
    expires_at = ts + ttl_seconds
    with engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
        old = (
            conn.execute(
                text(
                    "SELECT scopes_json, revoked_at FROM agent_credentials "
                    "WHERE id = :cid AND agent_id = :aid"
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
        conn.execute(
            text("UPDATE agent_credentials SET revoked_at = :ts WHERE id = :cid"),
            {"ts": ts, "cid": old_credential_id},
        )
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
                "scopes": old["scopes_json"],
                "exp": expires_at,
            },
        )
    return tok, expires_at


def revoke_credential(
    engine: Engine, agent_id: str, credential_id: str, *, now: float | None = None
) -> None:
    ts = time.time() if now is None else now
    with engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
        res = conn.execute(
            text(
                "UPDATE agent_credentials SET revoked_at = :ts "
                "WHERE id = :cid AND agent_id = :aid AND revoked_at IS NULL"
            ),
            {"ts": ts, "cid": credential_id, "aid": agent_id},
        )
        if not res.rowcount:
            raise AppError(404, ErrorCode.NOT_FOUND, "Active credential not found.")


def lookup_credential(
    engine: Engine,
    raw_token: str,
    *,
    expected_prefix: str = TOKEN_PREFIX,
    now: float | None = None,
) -> AgentLookupResult | None:
    parsed = parse_agent_token(raw_token, expected_prefix=expected_prefix)
    if parsed is None:
        return None
    ts = time.time() if now is None else now
    with engine.connect() as conn:
        row = (
            conn.execute(
                text(
                    "SELECT c.id AS cid, c.secret_sha256, c.scopes_json AS cred_scopes, "
                    "c.expires_at, c.revoked_at, "
                    "a.id AS aid, a.disabled AS agent_disabled, a.scopes_json AS agent_scopes, "
                    "a.resource_grants_json AS agent_resources, "
                    "u.id AS uid, u.disabled AS sponsor_disabled, u.role AS sponsor_role "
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
    )
