# Joinery J3-B — Authorization-Aware SQLite FTS5 Search Contract

## Architecture
- `joinery.search` (`contracts.py`, `fts.py`): consumer-independent search document/hit contracts, safe literal FTS5 query compiler (`compile_fts_query`), and bounded plain-text snippet helper (`make_plain_snippet`).
- `search_index` is **derived data** owned by the consumer application (`0006_search_fts.py`). Canonical tables remain the source of truth.
- No passwords, tokens, session records, proposal rationales, or audit payloads are indexed.

## Transactional indexing
- `SqliteFtsSearchIndexer` implements `joinery.commands.SearchIndexer` and runs on the **exact same `conn`** inside both `Pipeline` (direct mutations) and `ProposalService.approve()` (approved proposals).
- Indexing failures roll back canonical writes, audit events, and idempotency records.
- Dry-runs, pending proposals, rejected/withdrawn proposals, failed approvals, and idempotent replays leave `search_index` untouched.

## Authorization & ranking isolation
- `search_documents()` requires `items:read` and enforces `resource_id IN (...)` in SQL **before** `LIMIT`/`OFFSET`.
- Empty resource allowlist `[]` returns zero results immediately.
- **Restricted actors** receive deterministic ordering (`entity_type ASC, entity_id ASC`) with `score: null` — corpus-wide BM25 statistics are not exposed to restricted callers.
- **Unrestricted actors** receive `bm25(search_index)` ordering with deterministic tie-breakers.
- Caveat: timing side channels are outside the scope of this single-node embedded SQLite index.

## Rebuild & migration
- `0006_search_fts.py` backfills existing `collections` and `items`.
- `rebuild_search_index(engine)` (exposed via owner-only `POST /api/v1/search/rebuild`) atomically replaces `search_index` from canonical records inside `BEGIN IMMEDIATE`.

## Planned J3-C (MCP) integration
- Official MCP SDK Streamable HTTP endpoint reusing J2-B bearer auth, `ApplicationRegistry.export_catalog()`, `search.query`, `Pipeline`, and `ProposalService`.

### J3-C prerequisite

Match title and body against the canonical row before pagination. Stale documents fail closed until reindexed. The canonical collection determines access even if an indexed resource ID is obsolete. Rebuild resolves the session again on the write connection after BEGIN IMMEDIATE.
