# Joinery Architecture

Joinery runs **embedded inside** each consumer application backend process (Python 3.12+, FastAPI, Pydantic v2, SQLAlchemy, Alembic, SQLite/FTS5) with optional frontend UI primitives (`@elemental-joinery/ui`, React/TypeScript/Vite/Tailwind).

## Core boundaries

- `joinery.contracts` — typed errors, request IDs, actor/provenance primitives, pagination (no product enums or routes)
- `joinery.db` — SQLite WAL/FK pragmas, transaction helpers, app-owned migration integration, readiness, snapshot/verification
- `joinery.fs` / `joinery.storage` / `joinery.lock` — atomic writes, filesystem preflight, disk-full detection, single-instance locking
- `joinery.auth` (J2) — claim/setup, Argon2id sessions, tokens, scope intersection, `ActorResolver`
- `joinery.commands` / `joinery.review` / `joinery.audit` (J2) — transaction pipeline, idempotency, typed proposals, redacted audit
- `joinery.web` / `joinery.mcp` / `joinery.search` (J3) — FastAPI/MCP adapters, FTS5 helpers
- `joinery.jobs` / `joinery.assets` / `joinery.images` / `joinery.ingest` (J4) — durable queue, content-addressed blobs, sanitized image variants, policy-gated outbound client
- `joinery.backup` (J5) — snapshot gate, verified archives, fresh restore

## Initial ADRs (approved 2026-12-28)

| ADR | Decision |
|---|---|
| J-001 | Embedded toolkit, independent app lifecycle; no central service |
| J-002 | Python 3.12+ / FastAPI / SQLite / React-TS stack matching Slipcase baseline |
| J-003 | App-owned schemas/migrations and adapters; no forced rewrite |
| J-004 | Single domain mutation boundary; review/sponsor rules |
| J-005 | Local immutable asset store; sanitized master by default |
| J-006 | Deny-by-default outbound policies; explicit public fetch separate from private configured providers |
| J-007 | SQLite + FTS5 + bounded durable in-process jobs |
| J-008 | Versioned packages (`elemental-joinery`, `@elemental-joinery/ui`), separate app releases and compatibility matrix |
| J-009 | Snapshot + verified archive, secrets excluded, fresh isolated restore |
| J-010 | App ACLs and independent token issuance; explicit cross-app links deferred |
