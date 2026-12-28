# Joinery — Agent Engineering Guidelines

## Authority & boundaries

- Run all source edits, builds, tests, and Git operations as `elementaldev` inside `/usr/local/bin/elemental-dev`.
- Never access live services, production data, NAS mounts, or Slipcase Live (`127.0.0.1:8090`).
- Never merge PRs, create/mutate tags, publish packages, modify GitHub workflows/permissions, or deploy without explicit owner approval.
- Keep build artifacts and test logs outside the repository under `$HOME/artifacts/Joinery/` and `$HOME/testing/elemental-logs/`.

## Architecture rules

- `joinery.*` must never import consumer domain models (Slipcase, Corkboard, Docket, Homestead).
- Consumer apps own their Alembic migration history, table schemas, roles/scopes, and domain validation.
- Privacy by default: no telemetry, no third-party scripts, no automatic remote image loads, no outbound network traffic unless explicitly enabled by policy.
- Local-only durable SQLite volume per instance; never put SQLite WAL on NFS/SMB/FUSE.
- Separate pure contracts/helpers from adapter code; preserve Slipcase wire compatibility via adapters.

## PR discipline

- One cohesive vertical slice per PR branch (`malcador/<task>`).
- Run focused tests first, then the full affected suite (`make lint`, `make test`) before opening/updating a draft PR.
- No secrets, tokens, or real household data in commits, fixtures, or logs.
- Place proposed GitHub Actions workflows under `docs/ci-proposed.yml` unless `workflows` permission is explicitly granted.
