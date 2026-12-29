# Joinery Implementation Roadmap

Follows the phased dependency gates from discovery (`J0`) through two-consumer stabilization (`J7`). See the [two-consumer matrix](compatibility.md) for current receipts and release gates. Default branch is **`main`**.

## J0 — Discovery & baseline (complete, PR #1)

- **Repository status:** `Elemental-Development-Engineering/Joinery` created (public, MIT `LICENSE`, default branch `main`). Repository-scoped app installation access is active.
- **Namespace availability check (2026-12-28, read-only, nothing published):**
  - PyPI `elemental-joinery`: HTTP 404 (currently unclaimed; not trademark clearance).
  - npm `@elemental-joinery/ui`: HTTP 404 (currently unclaimed; npm org page returned HTTP 403 — confirm org ownership before any future publish).
- **Slipcase baseline:** `master` @ `b903a064e1e26749be7a617ae450414f7482ae6d` (`1.0.0-rc.3`, API `1`, schema `db006_proposals`), documented in [`docs/baseline/slipcase-inventory.md`](baseline/slipcase-inventory.md).
- **Acceptance evidence distinction:** The recorded Slipcase acceptance report (`20261216T203640Z-all`: PASS 19, FAIL 0, BLOCKED 0, SKIPPED 0, MANUAL_REQUIRED 2) is **historical discovery evidence only** — **fresh acceptance execution is required before Slipcase adoption (`S0`/`S2`)**.
- **Architecture decisions:** ADRs `J-001`..`J-010` approved in [`docs/architecture.md`](architecture.md).

## Foundation gates (`J1`–`J6`)

### J1 — Skeleton, core primitives, and synthetic reference app (merged to `main` @ `3dfdb8c`)
- Pure domain-agnostic primitives (`errors`, `fs`, `storage`, `lock`, `db/{engine,migrations,readiness}`, `contracts/{actor,pagination}`).
- App-owned **Alembic** migration integration with pre-migration SQLite snapshot, schema readiness (`EMPTY`/`BEHIND`/`UP_TO_DATE`/`UNSUPPORTED_FUTURE`/`DIVERGENT`), and rollback tests.
- Exclusive non-predictable filesystem probes, symlink refusal, and `InstanceLock` regular-file verification + exception-safe release.
- Synthetic `examples/reference-app/` (typed collection/item commands & queries, REST API, fail-closed auth, minimal self-contained UI listing authenticated records, non-root container consuming installed wheel, local persistent volume, loopback-only bind, restart persistence, second-container lock refusal).
- Reproducible `make wheel-check` installing locked runtime deps into a unique temp venv outside the source tree, plus proposed CI (`docs/ci-proposed.yml`) covering lock check, lint, strict mypy, pytest, wheel install, container smoke, secret scan, and dependency/license check.

### J2 — Identity, command pipeline, proposals & audit (4 vertical slices)

- **J2-A — Human identity & authentication (merged to `main` @ `8bdf334`):** single-use expiring owner setup/claim, Argon2id password hashing, login/logout, server-side sessions with expiration/revocation/fixation prevention, cookie security, CSRF protection, trusted Host/Origin/proxy validation, bounded rate limiting, human `Actor` resolution; replaces J1 bearer token in reference app.
- **J2-B — Sponsored agent identity & authorization (merged to `main` @ `7b3dbf6`):** agent registration, human sponsorship, scoped bearer tokens (CSPRNG + SHA-256), expiration, rotation, revocation, effective permission intersection, app-owned resource ACLs.
- **J2-C — Transactional command pipeline (merged to `main` @ `f777aaf`):** shared command boundary, authz, idempotency, optimistic concurrency, domain validation, dry-run, rollback, review hooks, audit & search-index hooks.
- **J2-D — Human proposals & review (merged to `main` @ `e33781d` — Milestone J2 complete):** typed proposals, submission, approve/reject/withdraw, stale revision check, submitter revalidation, reviewer authz, atomic apply, no agent self-approval.
- Owner claim, private bootstrap, Argon2id sessions, CSRF, host/origin/proxy validation, rate limits, scoped agent tokens with sponsor intersection, `ActorResolver`.
- Transaction runner (idempotency, revisions, savepoint invariants, dry-run, review hook, audit + FTS hook).
- Generic proposal lifecycle (`PENDING`/`APPROVED`/`REJECTED`/`WITHDRAWN`), approval revalidation, atomic apply; Slipcase break-glass stays app-adapter only.

### J3 — Agent interoperability, client tooling & search
- J3-A shared application contracts merged at `984c7bc`. J3-B authorization-aware SQLite FTS5 search merged in #9. J3-C interoperable tools merged in #10.
- OpenAPI snapshots & TS types, thin CLI helpers, FTS5 query escaping/rebuild with ACL before pagination.
- MCP Streamable HTTP (`mcp==2.3.0`, disabled by default, bearer gate, bounded schemas/outputs) + fresh-client interop testing.

### J4 — Durable jobs, content-addressed assets, images & safe URL ingestion
- Persistent bounded queue with leases, retries, recovery, cancellation, and actor revalidation.
- **Asset storage (`joinery.assets`):** SHA-256 content-addressed immutable local blobs (`/data/assets/blobs/sha256/...`), attachment reference resolver (many memberships per blob, independent provenance, no cross-ACL existence oracle), quotas, dry-run GC with grace period.
- **Image processing (`joinery.images`):** bounded streaming uploads (default 15 MiB / 40 MP / 2 concurrent decodes), format sniff, JPEG/PNG/WebP + optional decode-only HEIC (`pi-heif`, LGPL), EXIF/GPS stripping, sanitized masters + versioned thumbnails (`~320px`, `~1200px`), no raw original retention by default, private authenticated serving.
- **Safe public URL ingestion (`joinery.ingest`):** strict separation between `save_link` (zero network) and explicit disabled-by-default `fetch_link_metadata` / `import_remote_image` (`links:fetch` scope); HTTPS/443 only, DNS IP pinning, no private/LAN/metadata/redirect downgrades, no cookies/proxy leakage, bounded decode, inert OpenGraph parse, untrusted data labeling.

### J5 — Backup, restore, shared UI & release tooling
- Maintenance gate, online SQLite snapshot + immutable media manifest + checksums (secrets excluded, restored agent tokens inert by default).
- Isolated fresh restore with zip/path/hash/schema checks and fault injection before/after promotion.
- Accessible `@elemental-joinery/ui` primitives (design tokens, shell, auth/setup, token wizard, review diff, job status, image uploader/lightbox, provenance chip) with zero third-party requests.
- Doctor/backup/restore/installer templates, multiarch builds, SBOM, license verification.

### J6 — Foundation `0.1` candidate gate
- Pin candidate commit/wheel/tarball digests, complete reference acceptance, threat-model review, perf benchmarks, compatibility matrix.

## Consumer gates after J6

- **S0–S2 · Slipcase** adopted Joinery in a single pre-release draft. Its team verified the existing wire contracts and restored a synthetic pre-adoption archive into both builds.
- **C0–C3 · Corkboard** exercised app-owned ACLs, private media, boards, review, export and recovery. Saving a link stays inert. Outbound retrieval remains gated.
- **J7** records the [frozen behavior and extension recipes](consumer-contracts.md) for the two pinned drafts. Keep both consumers and Joinery pre-release pending [qualification](compatibility.md#release-qualification). Docket and Homestead remain outside V1.
