# Compatibility Policy & Matrix

- Joinery `0.x` APIs may evolve with explicit changelogs and pinned consumer versions.
- Consumer apps pin exact tested releases/commits and lockfiles (never floating branches).
- Slipcase wire contracts (REST, CLI exit codes, MCP `catalog_*` tools) remain unchanged during extraction via adapters.

| Consumer | Version / SHA | Joinery target | Status |
|---|---|---|---|
| Slipcase | `1.0.0-rc.3` @ `b903a064e1e2` | `0.1.0` (planned J6) | Baseline inventoried (`docs/baseline/slipcase-inventory.md`) |
| Corkboard | TBD | `0.1.0` (planned after S2) | Not started |

## Local candidate matrix

| Surface | Candidate target | Boundary |
|---|---|---|
| Python | 0.1.0rc1, CPython 3.12, Linux amd64 | core lock, reference web + images lock |
| UI | 0.1.0-rc.1, React 19, TypeScript 5.9 | independent private npm tarball |
| MCP | SDK 2.3.0, stateless Streamable HTTP | /mcp disabled by default |
| Reference database | 0007_media | prior 0006_search_fts with app-owned upgrade and pre-upgrade snapshot |
| Backup | stored ZIP v1 | reference only, exact schema, restore into new directory |

No consumer compatibility is certified until its own acceptance. See [candidate gates](candidate.md).
