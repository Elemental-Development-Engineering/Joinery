# Joinery J2-B — Sponsored Agent Identity and Authorization

## Model
- **Agent identity** (`agents`): stable ID, name, description, `sponsor_id` (active human user), `disabled`, explicit `scopes`, and optional `resource_grants` (`null` = unrestricted subject to sponsor policy, `[]` = zero resources).
- **Human resource grants** (`users.resource_grants_json`): persisted per-user collection allowlist (`null` = unrestricted, `[]` = no resources).
- **Agent credential** (`agent_credentials`): nonsecret `id` (32-hex), `prefix`, `secret_sha256` (SHA-256 hex digest of 256-bit CSPRNG secret), explicit `scopes` (never latent unauthorized grants), `expires_at`, `revoked_at`.
- **Bearer format:** `<prefix>_<credential_id>_<secret>` (reference app default prefix `ref`, consistent across issuance, rotation, and lookup). Raw tokens are returned **once** at issuance or atomic rotation and never persisted, logged, or echoed in errors.

## Administrative and sponsorship boundaries
- Agent administration requires **both** `ActorKind.USER` (`require_human_actor`, `403 HUMAN_REQUIRED`) **and** explicit administrative capability (`agents:read` or `agents:manage`). Agents never receive administrative capabilities.
- Every agent management mutation (`register`, `disable`, `enable`, `issue`, `rotate`, `revoke`) **revalidates** the caller's active role, sponsor status, agent state, and grant subsets inside the `BEGIN IMMEDIATE` transaction.
- Omitted credential scopes are stored explicitly as `agent_scopes intersect sponsor_role_scopes`.
- Issuance/rotation for disabled agents or disabled sponsors is refused (`409`).
- Re-enabling an agent whose sponsor is disabled is refused (`409`).
- Nonexistent collection IDs in `resource_grants` are refused (`422`) without echoing untrusted identifiers.

## Effective permission intersection (recomputed per request)
- `effective_scopes = agent_scopes intersect credential_scopes intersect sponsor_role_scopes`
- `effective_resources = agent_resources intersect sponsor_resources` (`None` = unrestricted; `frozenset()` = zero resources)
- Collection and item reads are filtered at the **SQL query boundary** (`WHERE id IN (...)` / `WHERE collection_id IN (...)`).
- Sponsor downgrade or resource-grant removal takes effect immediately on the next request. If a sponsor later regains access, the agent regains only what remains in its own explicit grants.

## Credential handling and auth boundaries
- Human session endpoints (`/api/v1/auth/me`, `/api/v1/auth/logout`) reject bearer tokens (`401`).
- Requests carrying **both** cookie and bearer credentials are rejected (`401`). Invalid bearer tokens never fall back to a human session.
- Credentials in URL query parameters (`token`, `access_token`, `api_key`) are rejected (`401`); the container runs with `--no-access-log` so query secrets cannot leak into access logs.
- `X-Request-Id` is strictly validated (`^[A-Za-z0-9._-]{1,64}$`), otherwise replaced with a fresh UUID hex.
- Global and per-client `SlidingWindowLimiter` bounds apply to bearer authentication attempts as well as human auth.
- `AUTH_BODY_MAX_BYTES=8192` bounded streaming reader applies to `/api/v1/agents*` mutations.
