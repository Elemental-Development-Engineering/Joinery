# Joinery Architecture

Joinery runs **embedded inside** each consumer application backend process (Python 3.12+, FastAPI, Pydantic v2, SQLAlchemy, Alembic, SQLite/FTS5) with optional frontend UI primitives (`@elemental-joinery/ui`, React/TypeScript/Vite/Tailwind).

## Core boundaries

See [J7 consumer contracts](consumer-contracts.md) for the subset exercised by pinned applications.

- `joinery.contracts` — actors, operation registry, pagination (no product enums or routes)
- `joinery.db` — SQLite WAL/FK pragmas, transaction helpers, app-owned Alembic integration, readiness, online pre-migration snapshot/verification
- `joinery.fs` / `joinery.storage` / `joinery.lock` — atomic writes, exclusive temp probes, filesystem preflight, disk-full detection, single-instance advisory locking
- `joinery.auth` (J2) — claim/setup, Argon2id passwords, sessions, tokens and scope intersection
- `joinery.commands` / `joinery.proposals` / `joinery.commands.audit` (J2) — transaction pipeline, idempotency, typed proposals, redacted audit
- `joinery.mcp` / `joinery.search` (J3) — FastAPI/MCP adapters, FTS5 helpers, OpenAPI/TS snapshots
- `joinery.jobs` / `joinery.assets` / `joinery.images` / `joinery.ingest` (J4) — durable leased queue, SHA-256 content-addressed blobs & attachment refs, bounded EXIF-stripped image masters/variants (JPEG/PNG/WebP, optional decode-only HEIC), policy-gated outbound HTTPS client (`links:fetch`, disabled by default)
- `joinery.backup` (J5) — maintenance gate, online SQLite snapshot, checksummed archive manifest, fresh isolated restore

## Trusted-directory & filesystem assumptions

- Each instance stores its SQLite DB, lock file, and assets on a **local POSIX durable filesystem** supporting `flock`, `O_NOFOLLOW`, `fsync`, and atomic `os.replace`.
- Never place SQLite WAL files or instance locks on NFS, SMB, or FUSE mounts.
- Data directories and lock directories are private (`0700` dirs, `0600` files) and owned by the single non-root runtime user; symlinks at lock, metadata, or probe paths are refused.

## First & future consumers

- **Slipcase** (first existing consumer): Work → Release → Holding catalog; adopted via compatibility-preserving adapters after J6.
- **Corkboard** (second consumer): private visual reference library driving content-addressed blobs, multi-board attachment refs, sanitized image variants, inert links, and reference curation/review.
- **Future (out of V1 scope):** **Docket** (documents/retention) and **Homestead** (household assets/projects/maintenance).

## Initial ADRs (approved)

| ADR | Decision |
|---|---|
| J-001 | Embedded toolkit, independent app lifecycle; no central service |
| J-002 | Python 3.12+ / FastAPI / SQLite / React-TS stack matching Slipcase baseline |
| J-003 | App-owned Alembic schemas/migrations and adapters; no forced rewrite or competing migration engine |
| J-004 | Single domain mutation boundary; review/sponsor rules |
| J-005 | Local immutable asset store; sanitized master by default; no raw original retention by default |
| J-006 | Deny-by-default outbound policies; explicit public fetch separate from private configured providers |
| J-007 | SQLite + FTS5 + bounded durable in-process jobs |
| J-008 | Versioned packages (`elemental-joinery`, `@elemental-joinery/ui`), separate app releases and compatibility matrix |
| J-009 | Snapshot + verified archive, secrets excluded, fresh isolated restore |
| J-010 | App ACLs and independent token issuance; explicit cross-app links deferred |
