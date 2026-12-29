"""Reusable SQLite FTS5 search contracts and safe literal query compilation."""

from joinery.search.contracts import (
    MAX_PAGE_LIMIT,
    MAX_QUERY_LENGTH,
    MAX_QUERY_TOKENS,
    MAX_SNIPPET_LENGTH,
    MAX_TOKEN_LENGTH,
    SearchDocument,
    SearchHit,
    SearchResult,
)
from joinery.search.fts import compile_fts_query, make_plain_snippet

__all__ = [
    "MAX_PAGE_LIMIT",
    "MAX_QUERY_LENGTH",
    "MAX_QUERY_TOKENS",
    "MAX_SNIPPET_LENGTH",
    "MAX_TOKEN_LENGTH",
    "SearchDocument",
    "SearchHit",
    "SearchResult",
    "compile_fts_query",
    "make_plain_snippet",
]
