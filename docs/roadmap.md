# Joinery J0 → J1 Roadmap & First PR Proposal

Follows `02-joinery-implementation-roadmap.md`. No code edits to Slipcase until J6.

## J0 status (2026-12-28)
- `J0-01`: Repo `Elemental-Development-Engineering/Joinery` confirmed public & empty (`size: 0`, default branch `main`), **NOT YET** in `gh-malcador` GitHub App installation. Owner action required before pushing.
- `J0-02`: Slipcase `master` @ `b903a064e1e26749be7a617ae450414f7482ae6d` inspected; inventory written to `docs/baseline/slipcase-inventory.md`.
- `J0-03`: Prior clean-commit full acceptance report `20261216T203640Z-all` verified (PASS 19, FAIL 0, BLOCKED 0, SKIPPED 0, MANUAL_REQUIRED 2). Lab healthy at `127.0.0.1:18100`.
- `J0-04`: Architecture ADRs J-001..J-010 confirmed from `01-joinery-technical-design.md` (no material deviations found in baseline code).
- `J0-05`: First J1 vertical slice defined below.

## Proposed first implementation PR (J1 — standalone skeleton & synthetic reference slice)
- **Branch:** `malcador/j1-skeleton-reference-app` (base `main`, draft PR)
- **Scope:**
  - Initialize MIT repository skeleton (`README.md`, `LICENSE`, `SECURITY.md`, `CONTRIBUTING.md`, `AGENTS.md`, `pyproject.toml`, `uv.lock`, `Makefile`).
  - Note: Proposed CI workflow placed under `docs/ci-proposed.yml` if `gh-malcador` lacks `workflows` permission.
  - Extract pure zero-coupling primitives from Slipcase (`errors.py`, `fs.py`, `storage.py`, `catalog_lock.py` → `InstanceLock`, `db/engine.py`, `db/migrations.py`, `db/readiness.py`) into `packages/python/src/joinery/`.
  - Add tiny synthetic `examples/reference-app/` (`collection` + `item` domain, REST API, minimal SPA, single-instance lock, `/healthz` + `/readyz`).
  - Add wheel build & install-from-wheel verification test.
- **Exit gate:**
  - `make lint`, `make test` pass;
  - Synthetic item persists across container restart on local volume;
  - Fresh DB & non-empty DB migration checks pass;
  - Second server process refuses the same data directory (`InstanceLock`);
  - Auth-required routes are not anonymously accessible;
  - Wheel installs cleanly into a separate venv with import boundary check (no domain imports in `joinery.*`).
