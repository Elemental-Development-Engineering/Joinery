# Slipcase Baseline Inventory for Joinery Extraction

- **Source repository:** `Elemental-Development-Engineering/Slipcase`
- **Default branch / commit:** `master` @ `b903a064e1e26749be7a617ae450414f7482ae6d`
- **Version:** `1.0.0-rc.3` · API `1` · Schema `db006_proposals`
- **Inspected:** 2026-12-28 (read-only via `elemental-dev`; working tree clean)
- **Prior baseline acceptance:** `20261216T203640Z-all` (exit 0 — PASS: 19, FAIL: 0, BLOCKED: 0, SKIPPED: 0, MANUAL_REQUIRED: 2)

## Classification legend
- **extract**: Pure / domain-agnostic code suitable to lift directly into `joinery.*` with minimal refactoring.
- **adapter**: Proven pattern coupled to `slipcase.db.models` or `slipcase.services.catalog`; extract generic core into Joinery and keep a thin Slipcase adapter.
- **app-only**: Slipcase-specific domain/UI/CLI logic; stays in Slipcase.
- **new**: Needed by Corkboard (or general toolkit) and not yet present in Slipcase.
- **defer**: Future consumer (Docket/Homestead) or optional feature not required for J1–J6.

## Module-by-module inventory

| Area | Slipcase source path(s) | Key symbols / coupling | Classification | Risk & notes |
|---|---|---|---|---|
| Stack / build | `backend/pyproject.toml`, `frontend/package.json`, `Dockerfile`, `compose.yaml` | Python >=3.12, FastAPI 0.162, SQLAlchemy 2.1, Alembic 1.20, Pydantic 2.14, `mcp==2.3.0`, Pillow 13, `pi-heif` 1.4, `argon2-cffi`, `httpx`; React 19, Vite 8, TS 6, Tailwind 4, `pnpm@12.18.0` | **extract** (pins/templates) | Preserve exact locked baseline compatibility; no speculative upgrades. `pi-heif` uses LGPL libheif/libde265 (no GPL x265). |
| Core contracts & fs | `errors.py` (131L), `fs.py` (72L), `storage.py` (262L), `catalog_lock.py` (222L) | `AppError`, `ErrorCode`, `atomic_write_bytes`, `fsync_dir`, `preflight_data_dir`, `CatalogLock` — zero domain coupling | **extract** | First vertical slice (J1). Rename `CatalogLock` → `InstanceLock` with alias in Slipcase. |
| Persistence | `db/engine.py` (87L), `db/migrations.py` (177L), `db/readiness.py`, `db/snapshot.py` (210L) | `apply_pragmas`, `create_db_engine`, `SchemaStatus`, `verify_database_file` — zero domain coupling | **extract** | App owns Alembic history and tables; never introduce a second migrator. |
| Identity & security | `security/{actor,host_origin,passwords,setup_code,tokens,origins,proxy,throttle,blocked_host_page}.py` | `Actor`, `ActorKind`, `ActorResolver`, `HostPolicy`, Argon2id `hash_password`/`verify_password`, `SetupCode`, `generate_token`/`parse_token` | **extract** (mechanisms) / **adapter** (`Role`, `Scope`, `ROLE_CAPABILITIES`) | Slipcase `Scope` enum (`catalog:*`, `activity:*`) stays in Slipcase; Joinery defines generic scope-intersection & ACL hooks. |
| Command pipeline | `services/pipeline.py` (535L) | `CommandContext`, `CommandResult`, `Command`, `ProposalFiler`, `SearchIndexer`, `Pipeline` — zero catalog coupling | **extract** | Already cleanly inverted via protocols (`ProposalFiler`, `SearchIndexer`). |
| Idempotency & audit | `services/idempotency.py` (163L), `services/audit.py` (119L) | `canonical_json`, `fingerprint`, `lookup`/`store`, `redact`, `write_audit_events` — coupled only to `slipcase.db.models` | **adapter** | Parameterize table/repository protocol so app owns tables. |
| Proposals | `services/proposals/registry.py` (347L), `service.py` (1353L) | Coupled to `db.models`, `domain.catalog_review`, `services.catalog.*` | **adapter** | Extract generic lifecycle state machine (`PENDING`/`APPROVED`/`REJECTED`/`WITHDRAWN`), revision & submitter checks; keep Slipcase break-glass exception & op specs in Slipcase adapter. |
| Transport / REST / MCP | `mcp/mount.py` (254L), `mcp/results.py`, `mcp/server.py` (737L), `mcp/route_tools.py` (677L), `api/{deps,errors,middleware,mutation,runtime,spa}.py` | `McpMount`, `install_mcp` decoupled; `server.py`/`route_tools.py` coupled to `db.models` + `catalog` | **extract** (`mount.py`, `results.py`, middleware) / **adapter** (`route_tools.py`, `server.py`) | Preserve `mcp==2.3.0`, stateless JSON HTTP `/mcp`, `RouteTool` `model_copy(update=...)`, and trusted-origin `ui_url` fallback. |
| Jobs | `jobs/model.py` (162L), `jobs/queue.py` (424L), `jobs/actors.py`, `jobs/handlers.py` | Coupled only to `slipcase.db.models` (`JobRecord`, leases, `redact_error`, `retry_delay`) | **adapter** | Extract lease/retry/recovery engine; app registers job handlers & table bindings. |
| Outbound HTTP | `providers/http.py` (735L) | `OutboundClient`, `PinnedTransport`, `PinnedBackend`, `DeadlineStream`, `_BoundedDecoder`, `EndpointPolicy`, `safe_url`, `host_allowed` — zero domain coupling | **extract** (client) / **new** (public HTTPS policy) | Slipcase keeps strict provider allowlist & LAN AI exception. Corkboard adds disabled-by-default public HTTPS HTML/image fetch policy (`links:fetch`). |
| Media / images | `images/codec.py` (289L), `images/limits.py` (70L), `images/store.py` (112L), `images/staging.py`, `images/views.py` | `sniff`, `decode`, `DecodeSlots`, `ImageStore` (`KEY_PATTERN`, atomic `0700`/`0600`) — zero domain coupling | **extract** (`codec`, `limits`, `store`) / **new** (content-addressed blob store + attachment refs + GC) | Slipcase images bind to one work/release/holding via `images` FK. Corkboard requires SHA-256 content-addressed blobs shared across many board memberships with independent provenance. Do not rewrite Slipcase schema. |
| Backup / restore | `services/portability/gate.py` (132L), `restore.py` (617L), `backups.py` (329L), `archive.py`, `export.py` | `MaintenanceGate`, `RestorePhase`, atomic swap, checksum checks; `backups.py` coupled to `db.models` | **extract** (`gate.py`) / **adapter** (`backups.py`, `restore.py`, `archive.py`) | Preserve existing Slipcase archive format compatibility via adapter; test restoring pre-extraction archive under candidate. |
| Clients / CLI / Rust | `clients/slipcasectl/` (Python REST + stdio bridge), `ops/slipcase/` (Rust host CLI) | Product-specific commands and exit codes | **app-only** (CLI commands) / **extract** (thin HTTP/stdio helpers later) | Keep Rust host CLI Slipcase-owned unless a second concrete consumer needs it. |
| Frontend UI | `frontend/src/components/ui/*`, `ErrorBoundary.tsx`, `ServerUnavailable.tsx`, `features/auth`, `features/setup`, `features/settings/AgentsAdmin.tsx`, `features/review/*` | Radix/Tailwind/Lucide primitives, auth/setup/review/token UI | **extract** (primitives in J5) / **app-only** (catalog, scanner, activity) | Do not reskin Slipcase during extraction. |
| Domain / Providers / AI | `domain/catalog*.py`, `domain/activity.py`, `providers/{openlibrary,tmdb,mock}.py`, `ai/*`, `services/ai_staging.py` | Slipcase catalog, barcode, reading/viewing activity, metadata providers | **app-only** | Stays strictly inside Slipcase. |

## First 5 extraction slices (after J0 approval)
1. **J1 (Foundation skeleton + reference app):** `errors.py`, `fs.py`, `storage.py`, `catalog_lock.py` → `InstanceLock`, `db/engine.py`, `db/migrations.py`, `db/readiness.py` + synthetic `collection`/`item` app + wheel install check.
2. **J2 (Security + pipeline + review):** `security/{actor,passwords,setup_code,tokens,host_origin,origins,proxy,throttle}.py`, `services/pipeline.py`, repository-backed `idempotency`, `audit`, generic proposal state machine.
3. **J3 (REST/CLI/MCP + search):** OpenAPI/TS generation, FTS5 helpers, `mcp/mount.py`, `mcp/results.py`, generic `RouteTool` helper, fresh-client interop test.
4. **J4 (Jobs + assets + outbound):** `jobs/queue.py` adapter, `images/{codec,limits,store}.py`, `providers/http.py` + new content-addressed blob/attachment layer and disabled-by-default public HTTPS metadata/image fetch (`links:fetch`).
5. **J5 (Backup + shared UI + ops):** `portability/gate.py`, snapshot/restore adapter, accessible UI primitives (`@elemental-joinery/ui`), installer/doctor templates, multiarch/SBOM/license tooling.

## Unresolved / compatibility notes
- **Incompatible image assumption:** Slipcase ties each image row to a single Work/Release/Holding; Corkboard needs content-addressed blobs referenced by multiple Pins/Boards with separate provenance and ACLs. Solution: keep Slipcase layout untouched and build content-addressed attachment store as a new `joinery.assets` module.
- **Role/scope coupling:** Slipcase `Role` (`admin`/`editor`/`viewer`), `can_review`, and `Scope` (`catalog:*`, `activity:*`) stay app-owned; Joinery provides generic capability intersection + `ActorResolver`.
- **Break-glass approval:** Slipcase admin break-glass remains a Slipcase adapter policy, not default behavior for new apps.
