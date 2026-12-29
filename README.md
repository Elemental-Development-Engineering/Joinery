# Joinery

**Elemental Joinery** is the shared, MIT-licensed development toolkit for private, self-hosted, agent-ready applications built by Elemental Development.

> Build the common parts of private, self-hosted, agent-ready applications once, without requiring their owners to run a platform.

## Status

**Private [0.1.0rc1 candidate](docs/candidate.md) under review.** No stable library release yet. See [`docs/roadmap.md`](docs/roadmap.md) and [`docs/baseline/slipcase-inventory.md`](docs/baseline/slipcase-inventory.md).

## Naming and packaging (owner-approved)

- **Repository:** `Elemental-Development-Engineering/Joinery`
- **Python distribution:** `elemental-joinery`
- **Python import:** `joinery`
- **Frontend package:** `@elemental-joinery/ui`
- **License:** MIT

## First consumers

1. **Slipcase** (existing — `1.0.0-rc.3` @ `b903a064e1e2`) — compatibility-preserving adoption after J6.
2. **Corkboard** (new) — private visual reference library, second real consumer proving asset/media/public-fetch capabilities.
3. **Future:** Docket, Homestead (not in V1 scope).

## What Joinery is not

- Not a hosted platform, central database, identity server, or orchestrator.
- Not a dynamic plugin system or mandatory runtime service.
- Each consumer app ships independently as a single container with its own SQLite database, migrations, credentials, and local data volume.

## Documentation

- [`docs/architecture.md`](docs/architecture.md) — module boundaries and ADRs J-001..J-010
- [`docs/security.md`](docs/security.md) — threat model and negative-test expectations
- [`docs/compatibility.md`](docs/compatibility.md) — versioning and compatibility matrix
- [`docs/roadmap.md`](docs/roadmap.md) — phased gates J0–J7, S0–S2, C0–C3
- [`docs/baseline/slipcase-inventory.md`](docs/baseline/slipcase-inventory.md) — Slipcase extraction inventory
- [`AGENTS.md`](AGENTS.md) — engineering workflow and boundaries
