"""Cryptographically secure bearer credentials for sponsored agent identities.

Format: ``<prefix>_<credential_id>_<secret>``
- ``secret`` has 256 bits of CSPRNG entropy (``secrets.token_urlsafe(32)``).
- Only the SHA-256 hex digest of ``secret`` is persisted.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import uuid
from dataclasses import dataclass

__all__ = [
    "MAX_TOKEN_LENGTH",
    "IssuedAgentToken",
    "ParsedAgentToken",
    "agent_token_matches",
    "generate_agent_token",
    "hash_agent_secret",
    "parse_agent_token",
]

MAX_TOKEN_LENGTH = 256
_PREFIX_RE = re.compile(r"^[a-z][a-z0-9]{1,15}$")
_CRED_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_SECRET_RE = re.compile(r"^[A-Za-z0-9_-]{32,128}$")
_DUMMY_DIGEST = hashlib.sha256(b"joinery-dummy-agent-secret").hexdigest()


@dataclass(frozen=True, slots=True)
class IssuedAgentToken:
    credential_id: str
    prefix: str
    raw_token: str
    secret_sha256: str


@dataclass(frozen=True, slots=True)
class ParsedAgentToken:
    prefix: str
    credential_id: str
    secret: str


def hash_agent_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode("ascii")).hexdigest()


def generate_agent_token(*, prefix: str = "jnr") -> IssuedAgentToken:
    """Issue a new bearer credential with >=256 bits of secret entropy."""
    if not _PREFIX_RE.fullmatch(prefix):
        raise ValueError(f"Invalid agent token prefix: {prefix!r}")
    cred_id = uuid.uuid4().hex
    secret = secrets.token_urlsafe(32)
    raw = f"{prefix}_{cred_id}_{secret}"
    return IssuedAgentToken(
        credential_id=cred_id,
        prefix=prefix,
        raw_token=raw,
        secret_sha256=hash_agent_secret(secret),
    )


def parse_agent_token(raw_token: str, *, expected_prefix: str) -> ParsedAgentToken | None:
    """Strictly parse and bound an agent bearer token; returns None on any mismatch."""
    if not raw_token or len(raw_token) > MAX_TOKEN_LENGTH:
        return None
    if not raw_token.isascii():
        return None
    parts = raw_token.split("_", 2)
    if len(parts) != 3:
        return None
    prefix, cred_id, secret = parts
    if prefix != expected_prefix:
        return None
    if not _CRED_ID_RE.fullmatch(cred_id) or not _SECRET_RE.fullmatch(secret):
        return None
    return ParsedAgentToken(prefix=prefix, credential_id=cred_id, secret=secret)


def agent_token_matches(stored_sha256: str | None, presented_secret: str) -> bool:
    """Constant-time verification of a presented secret against its stored SHA-256 digest."""
    if not presented_secret or not presented_secret.isascii():
        hmac.compare_digest(_DUMMY_DIGEST, _DUMMY_DIGEST)
        return False
    given = hash_agent_secret(presented_secret)
    expected = stored_sha256 if stored_sha256 is not None else _DUMMY_DIGEST
    return hmac.compare_digest(given, expected) and stored_sha256 is not None
