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

## Reference MCP and CLI (J3-C / J3-D)

Install the web extra using the pinned web lock. Set JOINERY_ENABLE_MCP=true to expose the stateless Streamable HTTP endpoint at /mcp. Leave it unset for 404. Deploy behind HTTPS with the same exact host and trusted proxy policy as REST. The app checks optional Origin, rejects cookies, and resolves a bearer per request before starting the SDK. The SDK's separate localhost filter is disabled because it cannot evaluate the app's trusted proxy policy.

Supply JOINERY_TOKEN through a private environment. Discover using
`python -m joinery.cli https://example.invalid/mcp`. Append a discovered tool name and supply one JSON object on stdin to invoke it. Exit codes are 0 on success, 1 for a tool error and 2 for transport or input failure. No local database configuration is required.

Version 1 tools use dotted operation names. Commands additionally accept dry_run and idempotency_key. Inspect review_required and result.proposal_id before assuming a write was applied. Only humans can review via REST. Page lists with limit (1–20) and offset. Request cap is 16 KiB and structured output cap is 64 KiB. Reduce page size on OUTPUT_TOO_LARGE.

The OpenAPI snapshot in docs/api is checked against create_app().openapi(). Regenerate TypeScript via
`npx openapi-typescript@7.10.1 docs/api/reference.json -o docs/api/reference.d.ts`.
The generated REST response types reflect the reference app's generic dictionary annotations. Use operation schemas for detailed payload types.
