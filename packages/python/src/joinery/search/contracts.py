"""Consumer-independent SQLite FTS5 search contracts."""

from __future__ import annotations

from dataclasses import dataclass

__all__ = [
    "MAX_PAGE_LIMIT",
    "MAX_QUERY_LENGTH",
    "MAX_QUERY_TOKENS",
    "MAX_SNIPPET_LENGTH",
    "MAX_TOKEN_LENGTH",
    "SearchDocument",
    "SearchHit",
    "SearchResult",
]

MAX_QUERY_LENGTH = 256
MAX_QUERY_TOKENS = 16
MAX_TOKEN_LENGTH = 64
MAX_PAGE_LIMIT = 100
MAX_SNIPPET_LENGTH = 140


@dataclass(frozen=True, slots=True)
class SearchDocument:
    entity_type: str
    entity_id: str
    resource_id: str
    title: str
    body: str = ""


@dataclass(frozen=True, slots=True)
class SearchHit:
    entity_type: str
    entity_id: str
    resource_id: str
    title: str
    snippet: str
    score: float | None = None


@dataclass(frozen=True, slots=True)
class SearchResult:
    query: str
    items: tuple[SearchHit, ...]
    limit: int
    offset: int
