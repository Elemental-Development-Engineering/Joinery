"""Safe, bounded literal FTS5 query compiler (blocks operator injection)."""

from __future__ import annotations

import re

from joinery.errors import AppError, ErrorCode
from joinery.search.contracts import (
    MAX_QUERY_LENGTH,
    MAX_QUERY_TOKENS,
    MAX_SNIPPET_LENGTH,
    MAX_TOKEN_LENGTH,
)

__all__ = ["compile_fts_query", "make_plain_snippet"]

_TOKEN_RE = re.compile(r"\w+", re.UNICODE)


def compile_fts_query(raw_query: str) -> str:
    """Compile untrusted query text into a safe, bounded literal FTS5 MATCH expression."""
    if len(raw_query) > MAX_QUERY_LENGTH:
        raise AppError(
            422,
            ErrorCode.VALIDATION_FAILED,
            "Search query exceeds maximum allowed length.",
        )
    tokens = _TOKEN_RE.findall(raw_query.strip())
    if not tokens:
        return ""
    if len(tokens) > MAX_QUERY_TOKENS:
        raise AppError(
            422,
            ErrorCode.VALIDATION_FAILED,
            "Search query contains too many terms.",
        )
    quoted: list[str] = []
    for tok in tokens:
        if len(tok) > MAX_TOKEN_LENGTH:
            raise AppError(
                422,
                ErrorCode.VALIDATION_FAILED,
                "Search query term exceeds maximum allowed length.",
            )
        escaped = tok.replace('"', '""')
        quoted.append(f'"{escaped}"')
    return " AND ".join(quoted)


def make_plain_snippet(text: str, *, max_length: int = MAX_SNIPPET_LENGTH) -> str:
    """Return a bounded plain-text excerpt (never unsanitized HTML)."""
    collapsed = " ".join(text.split())
    if len(collapsed) <= max_length:
        return collapsed
    return collapsed[: max_length - 1].rstrip() + "…"
