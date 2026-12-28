# Joinery J2-B — Sponsored Agent Identity & Authorization

## Model
- **Agent identity** (`agents`): stable ID, name, description, `sponsor_id` (active human user), `disabled`, explicit `scopes`, and optional `resource_grants` (`null` = unrestricted subject to sponsor policy).
- **Agent credential** (`agent_credentials`): nonsecret `id` (32-hex), `prefix`, `secret_sha256` (SHA-256 hex digest of 256-bit CSPRNG secret), optional narrower `scopes`, `expires_at`, `revoked_at`.
- **Bearer format:** `<prefix>_<credential_id>_<secret>` (reference app uses prefix `ref`). Raw tokens are returned **once** at issuance or atomic rotation and never persisted, logged, or echoed in errors.

## Effective permission intersection (recomputed per request)
- `effective_scopes = agent_scopes ∩ credential_scopes ∩ sponsor_role_scopes`
- `effective_resources = agent_resources ∩ sponsor_resources` (`None` = unrestricted)
- If the agent or sponsor is disabled, the request fails with `401 UNAUTHENTICATED`.
- If a sponsor is downgraded and later restored, the agent automatically reflects the sponsor's **current** authority on each subsequent request without requiring credential rotation; grants never exceed what was explicitly granted to the agent.

## Authentication separation
- Human endpoints use session cookies (+ `Origin` + `X-CSRF-Token` for mutations).
- Agent endpoints use `Authorization: Bearer <token>` only (never query params, never cookies/CSRF).
- Requests carrying **both** cookie and bearer credentials are rejected (`401 UNAUTHENTICATED`).
- Invalid bearer tokens **never** fall back to a human session.

## Human-only boundary
`require_human_actor()` rejects `ActorKind.AGENT` with `403 HUMAN_REQUIRED` regardless of scopes. Agents cannot claim instances, manage human accounts, issue/rotate/revoke credentials, widen their own grants, or approve/reject proposals (reserved for J2-D).

## Example REST calls (fictional placeholder token)
```bash
# List visible collections as a scoped agent
curl -H "Authorization: Bearer ref_0123456789abcdef0123456789abcdef_FICTIONAL_SECRET_PLACEHOLDER" \
  https://app.example/api/v1/collections

# Create an item inside an authorized collection
curl -X POST https://app.example/api/v1/items \
  -H "Authorization: Bearer ref_0123456789abcdef0123456789abcdef_FICTIONAL_SECRET_PLACEHOLDER" \
  -H "Content-Type: application/json" \
  -d "{\"collection_id\":\"<allowed-collection-id>\",\"name\":\"Sample\"}"
```
