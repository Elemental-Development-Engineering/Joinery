# Joinery J2-C — Transactional Command Pipeline and Audit Contract

## Execution order (`joinery.commands.Pipeline`)
All operations run inside a single SQLite `BEGIN IMMEDIATE` write transaction:
1. **Revalidate actor inside transaction** (live session/credential/agent/sponsor status and role).
2. **Authorize** `human_only`, `required_scopes`, and `target_resource_id()`.
3. **Check authorized idempotency replay** (only after step 2; namespace = `(actor.id, operation, sha256(key))`). Using stable `actor.id` keeps replay continuity across agent credential rotation while still enforcing current credential validity.
4. **Enforce optimistic concurrency** (`expected_revision` → `428 PRECONDITION_REQUIRED` when required & missing, `409 REVISION_CONFLICT` when stale, `404 NOT_FOUND` when target missing).
5. **Stage canonical changes inside a SAVEPOINT.**
6. **Evaluate review policy** (`ReviewPolicy`). If review is required, roll back savepoint and refuse with `409 REVIEW_REQUIRED` until J2-D `ProposalFiler` is attached.
7. **Dry-run:** roll back savepoint and return preview with zero persistent writes, zero audit events, zero idempotency records, and zero search-index calls.
8. **Append mandatory redacted audit event** (allowlisted keys + secret-marker redaction). Failure rolls back the entire transaction.
9. **Invoke transactional `SearchIndexer` hook** (J3 seam). Failure rolls back the entire transaction.
10. **Store idempotency record** atomically and commit.

## In-flight authorization semantics
Revocation and a competing mutation are serialized by SQLite's `BEGIN IMMEDIATE` boundary. A mutation committed before revocation cannot be retroactively undone; a mutation beginning after committed revocation is denied with `401`.

## Audit guarantees
Audit events are **application-level append-only** (not tamper-proof against a trusted host operator with raw database access). Secrets (passwords, tokens, cookies, CSRF values, setup codes) are never persisted in audit summaries or idempotency records.

## Agent management transactions
Credential issuance, rotation, revocation, and agent enable/disable continue to use dedicated `BEGIN IMMEDIATE` transactions (`reference_app/agents.py`) enforcing J2-B's manager + sponsor authority invariants.
