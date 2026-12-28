# Joinery J3-A — Shared Application Contracts and Operation Registry

## Overview
`joinery.contracts.registry` provides one authoritative, consumer-domain-independent metadata registry (`ApplicationRegistry` / `OperationSpec`) consumed by REST, CLI (J3-D), and MCP (J3-C).

- Each operation has a stable `(operation, version)` key; duplicates and non-positive versions are rejected at registration time.
- Input and output schemas are exported deterministically from strict Pydantic v2 models (`canonical_schema_json`), suitable for MCP `tools/list`.
- Discovery (`GET /api/v1/capabilities`) filters out `human_only=True` capabilities for agents and scopes output to the caller's current permissions.
- Every actual invocation independently enforces server-side authorization; advertised metadata is never a substitute for enforcement.

## Planned J3-B / J3-C / J3-D integration
- **J3-B (Search):** App-owned SQLite FTS5 adapter implementing `joinery.commands.SearchIndexer`. Queries enforce resource grants **before** ranking, pagination, and counts.
- **J3-C (MCP):** Official MCP SDK Streamable HTTP endpoint reusing J2-B bearer auth, `ApplicationRegistry.export_catalog()`, `Pipeline`, and `ProposalService`. Human-only operations are excluded from `tools/list` and refused at invocation.
- **J3-D (CLI & acceptance):** Thin CLI consuming registered capabilities over authenticated REST/MCP with zero direct database mutation path, plus live end-to-end Malcador acceptance against an isolated disposable reference app.
