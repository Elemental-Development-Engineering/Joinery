# Compatibility Policy & Matrix

- Joinery `0.x` APIs may evolve with explicit changelogs and pinned consumer versions.
- Consumer apps pin exact tested releases/commits and lockfiles (never floating branches).
- Slipcase wire contracts (REST, CLI exit codes, MCP `catalog_*` tools) remain unchanged during extraction via adapters.

| Consumer | Version / SHA | Joinery target | Status |
|---|---|---|---|
| Slipcase | `1.0.0-rc.3` @ `b903a064e1e2` | `0.1.0` (planned J6) | Baseline inventoried (`docs/baseline/slipcase-inventory.md`) |
| Corkboard | TBD | `0.1.0` (planned after S2) | Not started |
