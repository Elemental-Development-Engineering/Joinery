# Joinery J2-C — Transactional Command Pipeline and Audit Contract

## Execution order (`joinery.commands.Pipeline`)
All operations run inside a single SQLite `BEGIN IMMEDIATE` write transaction:
1. **Sample clock after acquiring the write lock** and **revalidate actor on the same `conn`** (zero separate read connections, zero double rate-limit consumption).
2. **Authorize** `human_only`, `required_scopes`, `target_resource_id()`, and **`command.authorize(ctx)`** (all operation-specific authorization executes **before** idempotency lookup).
3. **Authorized idempotency replay**: namespace is `(actor.kind, actor.id, operation, sha256(key))`. Before returning any stored outcome, re-check `require_resource_access(actor, existing.resource_id)`. Fingerprint mismatch returns `409 IDEMPOTENCY_MISMATCH`.
4. **Optimistic concurrency**: `expected_revision` → `428 PRECONDITION_REQUIRED` when required & missing, `409 REVISION_CONFLICT` when stale, `404 NOT_FOUND` when missing.
5. **Stage canonical changes inside a SAVEPOINT.**
6. **Evaluate review policy** (`ReviewPolicy`). Review-required dry-runs return `{"dry_run": true, "review_required": true, "preview": ...}`. Review-required mutations roll back the outer transaction and refuse with `409 REVIEW_REQUIRED` until J2-D `ProposalFiler` is attached.
7. **Dry-run:** explicitly roll back the **entire outer write transaction** with zero persistent writes, zero audit events, zero idempotency records, and zero search-index calls.
8. **Append mandatory fail-closed redacted audit event** (missing allowlist writes `{}`; bounded to `MAX_SUMMARY_KEYS=16`, `MAX_SUMMARY_STRING=120`; reference app logs only structural IDs and changed field names, never free-text titles/names/notes). Failure rolls back everything.
9. **Invoke transactional `SearchIndexer` hook** (J3 seam). Failure rolls back everything.
10. **Store explicit replay-safe idempotency metadata** (`entity_type`, `entity_id`, `entity_revision`, `resource_id`, `result`) atomically and commit.

## Audit visibility & privacy
- Audit reading requires explicit human-only **`audit:read`** capability (`owner` only) and unrestricted resource access.
- Canonical user content lives in application tables; audit summaries avoid duplicating free-text content.
- Audit events are **application-level append-only** (not tamper-proof against a trusted host operator with raw database access).

## Replay-safe receipt & retention (J2C-R07..R09)
- Idempotency records persist `CommandResult.replay_result` (defaulting to the minimal structural receipt `{entity_type, id, revision}`), never the full unfiltered command payload.
- Bounded expired-idempotency cleanup (`limit=25`) runs inside successful ordinary mutation transactions (never on dry-runs or replays).
- In J2-C, review-required non-dry-run operations always roll back and return `409 REVIEW_REQUIRED` even if a `ProposalFiler` is attached; full proposal filing is deferred to J2-D.
