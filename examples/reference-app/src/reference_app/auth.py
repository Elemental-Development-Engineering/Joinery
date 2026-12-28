"""App-owned human identity persistence using joinery.auth primitives."""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from typing import Any

from joinery.auth.passwords import hash_password
from joinery.auth.sessions import (
    IssuedSession,
    generate_session_tokens,
    hash_session_token,
    session_token_matches,
)
from joinery.db.engine import WRITE_OPTIONS
from joinery.errors import AppError, ErrorCode
from sqlalchemy import Engine, text

SESSION_TTL_SECONDS = 7 * 24 * 3600.0


@dataclass(frozen=True, slots=True)
class UserRow:
    id: str
    username: str
    display_name: str
    role: str
    disabled: bool
    resource_grants: frozenset[str] | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "username": self.username,
            "display_name": self.display_name,
            "role": self.role,
        }


@dataclass(frozen=True, slots=True)
class SessionInfo:
    session_id: str
    user: UserRow
    csrf_token: str
    expires_at: float


def has_any_user(engine: Engine) -> bool:
    with engine.connect() as conn:
        row = conn.execute(text("SELECT 1 FROM users LIMIT 1")).first()
        return row is not None


def claim_owner(
    engine: Engine,
    *,
    username: str,
    display_name: str,
    password: str,
    now: float | None = None,
) -> tuple[UserRow, IssuedSession]:
    """Atomically claim an unclaimed instance and issue the first owner session."""
    pw_hash = hash_password(password)
    uid = str(uuid.uuid4())
    sid = str(uuid.uuid4())
    issued = generate_session_tokens()
    ts = time.time() if now is None else now
    expires_at = ts + SESSION_TTL_SECONDS

    with engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
        existing = conn.execute(text("SELECT COUNT(*) FROM users")).scalar()
        if int(existing or 0) > 0:
            raise AppError(409, ErrorCode.FORBIDDEN, "Instance has already been claimed.")
        conn.execute(
            text(
                "INSERT INTO users (id, username, display_name, password_hash, role, disabled) "
                "VALUES (:id, :u, :d, :h, \x27owner\x27, 0)"
            ),
            {"id": uid, "u": username, "d": display_name, "h": pw_hash},
        )
        conn.execute(
            text(
                "INSERT INTO user_sessions "
                "(id, user_id, token_sha256, csrf_token, expires_at) "
                "VALUES (:sid, :uid, :tok, :csrf, :exp)"
            ),
            {
                "sid": sid,
                "uid": uid,
                "tok": issued.token_sha256,
                "csrf": issued.csrf_token,
                "exp": expires_at,
            },
        )
    return (
        UserRow(id=uid, username=username, display_name=display_name, role="owner", disabled=False),
        issued,
    )


def get_user_for_login(engine: Engine, username: str) -> tuple[UserRow, str] | None:
    with engine.connect() as conn:
        row = (
            conn.execute(
                text(
                    "SELECT id, username, display_name, password_hash, role, disabled "
                    "FROM users WHERE username = :u"
                ),
                {"u": username},
            )
            .mappings()
            .first()
        )
        if row is None:
            return None
        user = UserRow(
            id=str(row["id"]),
            username=str(row["username"]),
            display_name=str(row["display_name"]),
            role=str(row["role"]),
            disabled=bool(row["disabled"]),
        )
        return user, str(row["password_hash"])


def create_session(
    engine: Engine,
    user_id: str,
    *,
    ttl_seconds: float = SESSION_TTL_SECONDS,
    now: float | None = None,
) -> IssuedSession:
    sid = str(uuid.uuid4())
    issued = generate_session_tokens()
    ts = time.time() if now is None else now
    expires_at = ts + ttl_seconds
    with engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
        conn.execute(
            text(
                "INSERT INTO user_sessions "
                "(id, user_id, token_sha256, csrf_token, expires_at) "
                "VALUES (:sid, :uid, :tok, :csrf, :exp)"
            ),
            {
                "sid": sid,
                "uid": user_id,
                "tok": issued.token_sha256,
                "csrf": issued.csrf_token,
                "exp": expires_at,
            },
        )
    return issued


def lookup_session_on_conn(
    conn: Any, raw_token: str, *, now: float | None = None
) -> SessionInfo | None:
    if not raw_token or len(raw_token) > 256:
        return None
    try:
        digest = hash_session_token(raw_token)
    except UnicodeEncodeError:
        return None
    ts = time.time() if now is None else now
    if True:
        row = (
            conn.execute(
                text(
                    "SELECT s.id AS sid, s.token_sha256, s.csrf_token, s.expires_at, s.revoked_at, "
                    "u.id AS uid, u.username, u.display_name, u.role, u.disabled, "
                    "u.resource_grants_json "
                    "FROM user_sessions s JOIN users u ON u.id = s.user_id "
                    "WHERE s.token_sha256 = :tok"
                ),
                {"tok": digest},
            )
            .mappings()
            .first()
        )
    if row is None:
        return None
    if not session_token_matches(str(row["token_sha256"]), raw_token):
        return None
    if row["revoked_at"] is not None or float(row["expires_at"]) <= ts or bool(row["disabled"]):
        return None
    user = UserRow(
        id=str(row["uid"]),
        username=str(row["username"]),
        display_name=str(row["display_name"]),
        role=str(row["role"]),
        disabled=False,
        resource_grants=(
            frozenset(str(x) for x in json.loads(row["resource_grants_json"]))
            if row["resource_grants_json"] is not None
            else None
        ),
    )
    return SessionInfo(
        session_id=str(row["sid"]),
        user=user,
        csrf_token=str(row["csrf_token"]),
        expires_at=float(row["expires_at"]),
    )


def revoke_session(engine: Engine, session_id: str, *, now: float | None = None) -> None:
    ts = time.time() if now is None else now
    with engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
        conn.execute(
            text(
                "UPDATE user_sessions SET revoked_at = :ts WHERE id = :sid AND revoked_at IS NULL"
            ),
            {"ts": ts, "sid": session_id},
        )


def purge_expired_or_revoked_sessions(
    engine: Engine, *, now: float | None = None, limit: int = 200
) -> int:
    """Delete at most ``limit`` expired or revoked session rows."""
    ts = time.time() if now is None else now
    with engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
        result = conn.execute(
            text(
                "DELETE FROM user_sessions WHERE id IN ("
                "  SELECT id FROM user_sessions "
                "  WHERE revoked_at IS NOT NULL OR expires_at <= :ts "
                "  LIMIT :lim"
                ")"
            ),
            {"ts": ts, "lim": limit},
        )
        return int(result.rowcount or 0)


def lookup_session(
    engine: Engine, raw_token: str, *, now: float | None = None
) -> SessionInfo | None:
    with engine.connect() as conn:
        return lookup_session_on_conn(conn, raw_token, now=now)
