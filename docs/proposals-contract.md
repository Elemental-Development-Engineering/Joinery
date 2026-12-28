# Joinery J2-D — Human Proposals and Review Contract

## State machine (`ProposalStatus`)
`PENDING` → `APPROVED` | `REJECTED` | `WITHDRAWN` | `STALE`
- Terminal states are immutable; changed proposals must be filed as new proposals.
- `APPROVED` means **every** canonical operation in the proposal committed atomically inside a single `BEGIN IMMEDIATE` transaction.

## Three distinct authority roles
1. **Proposing actor** (`submitter_id`, `submitter_kind`, `credential_id`, `sponsor_id`).
2. **Reviewing human** (human-only `ActorKind.USER` with explicit `proposals:review` capability and access to all target resources).
3. **Execution authority** (conservative J2-D intersection: `submitter ∩ reviewer`). Approval **never** lends a reviewer's broader permissions to an agent.

## Revalidation & credential lifecycle
- Raw bearer tokens are never persisted in proposals. Approval looks up the original credential by its nonsecret `credential_id`.
- Revocation, expiration, or rotation of the original agent credential blocks approval (`409`).
- Human self-review is denied by default in the reference app (`allow_human_self_review=False`).
- Agents can never approve or reject proposals (`403 HUMAN_REQUIRED`).

## Conflict & failure handling
- Stale `expected_revision` rolls back the savepoint (zero partial canonical writes), persists `STALE` + `proposals.stale` audit event, and returns `409 REVISION_CONFLICT`.
- Validation, audit, or search-hook failures roll back the entire outer transaction without incorrectly marking a proposal `STALE`.
- Rejection and administrative withdrawal remain possible even if the submitter is inactive.

## Audit attribution
Proposal lifecycle events (`proposals.submit`, `proposals.approve`, `proposals.reject`, `proposals.withdraw`, `proposals.stale`) and approved canonical mutations carry `proposal_id`, submitter/credential/sponsor attribution, reviewer ID, server-generated `request_id`, and allowlisted structural summaries (never free-text payloads or credentials).
