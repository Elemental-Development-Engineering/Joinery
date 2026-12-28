"""Server-side session token and CSRF primitives."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from typing import Literal

__all__ = [
    "IssuedSession",
    "SessionCookieConfig",
    "csrf_matches",
    "generate_session_tokens",
    "hash_session_token",
    "session_token_matches",
]

SESSION_COOKIE_DEFAULT = "joinery_session"


@dataclass(frozen=True, slots=True)
class IssuedSession:
    raw_token: str
    token_sha256: str
    csrf_token: str


@dataclass(frozen=True, slots=True)
class SessionCookieConfig:
    name: str = SESSION_COOKIE_DEFAULT
    secure: bool = True
    samesite: Literal["lax", "strict", "none"] = "lax"
    max_age: int = 7 * 24 * 3600
    path: str = "/"


def hash_session_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def generate_session_tokens() -> IssuedSession:
    raw = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(32)
    return IssuedSession(raw_token=raw, token_sha256=hash_session_token(raw), csrf_token=csrf)


def session_token_matches(stored_sha256: str | None, candidate: str) -> bool:
    digest = hash_session_token(candidate)
    dummy = hashlib.sha256(b"joinery-dummy-session-token").hexdigest()
    expected = stored_sha256 if stored_sha256 is not None else dummy
    return hmac.compare_digest(digest, expected) and stored_sha256 is not None


def csrf_matches(expected: str | None, presented: str | None) -> bool:
    if not expected or not presented:
        return False
    return hmac.compare_digest(expected.encode("utf-8"), presented.encode("utf-8"))
