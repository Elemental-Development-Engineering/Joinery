# Consumer contracts during stabilization

Use the [J7 matrix](compatibility.md) for source pins, artifacts, test evidence and release gates. This inventory covers the two observed applications. A **frozen** row means changes must preserve the behavior these versions depend on or include an explicit consumer transition. This does not stabilize every symbol in the module.

## Frozen in both applications

Slipcase uses direct submodule imports. Corkboard often uses re-exports from `joinery.auth`. Keep both spellings where used. The application owns the policy even when both use the same primitive.

| Surface | Observable contract |
|---|---|
| `db.engine.create_db_engine`, `WRITE_OPTIONS` | A local SQLite file with foreign keys, WAL and explicit transactions. Passing `**WRITE_OPTIONS` to SQLAlchemy execution options reserves the writer with BEGIN IMMEDIATE. Preserve the `create_dirs=False` path used by Slipcase. |
| `auth.passwords` | `normalize_username`, `username_errors`, `password_errors`, `hash_password`, `dummy_verify` and `verify_password`. Existing Argon2 hashes remain readable. Callers use `.ok` and Slipcase also uses `.needs_rehash`. |
| `auth.sessions`, `auth.agent_tokens` | `generate_session_tokens()` returns `raw_token`, `token_sha256` and `csrf_token`. Preserve `hash_session_token`, `csrf_matches`, `hash_agent_secret` and `agent_token_matches(stored_digest, presented_secret)`. Session tokens and high-entropy agent secrets persist as SHA-256 hex. Each app issues and revokes its own credentials. |
| `auth.actor.resolve_agent_actor` | Intersect delegated scopes with current sponsor capabilities. Return an actor with effective scopes, identity and credential. Apps resolve live rows and resource permissions. An empty grant set denies all resources. `None` leaves the resource boundary to application policy. |
| `errors.AppError` | Carries HTTP status and string code. Slipcase uses the richer field-error envelope. Corkboard renders its own error object. |
| `commands.idempotency` | `hash_idempotency_key` hashes the caller's ASCII key. `request_fingerprint` hashes compact sorted ASCII-escaped JSON encoded as UTF-8 with operation, operation_version (default 1), expected_revision (default null) and payload. Slipcase calls directly. Corkboard reaches these through Pipeline. Preserve v1 replay values across an upgrade. |
| `@elemental-joinery/ui` | Named React export `Provenance({source})` renders a string as text. Apps choose the provenance label and keep their own layouts and permissions. |

## Frozen for Slipcase

Inspect [backend](https://github.com/Elemental-Development-Engineering/Slipcase/tree/0b208cfe8280c9729b9b766ac8b9325a5e21d31b/backend) and [metadata UI](https://github.com/Elemental-Development-Engineering/Slipcase/tree/0b208cfe8280c9729b9b766ac8b9325a5e21d31b/frontend/src/features/metadata) at the pinned revision.

- **Distribution.** `backend/hatch_build.py` verifies the local wheel, extracts `joinery/*.py` recursively and bundles the MIT license into Slipcase. Keep core imports usable without Joinery distribution metadata, data files or optional web/image extras. Check any new runtime requirement against Slipcase's direct Alembic, argon2-cffi, Pydantic and SQLAlchemy pins and its audited lock. Run `backend/tests/unit/test_joinery_packages.py` on the embedded build.
- **Identity.** `security/actor.py` consumes `contracts.actor.ActorKind` and uses one token ID as both agent and credential ID. It excludes nondelegable scopes and separately intersects person-level view/edit grants. `security/tokens.py` owns the `slp_` parser, 12-character public ID and 43-character secret. Do not replace it with Joinery's credential-ID parser. Setup uses `auth.setup_code` constants, `SetupCodeState`, `format_code` and `normalize_code` with a local lifecycle. Account checks use `display_name_errors`. Preserve `FieldError`, `validation_failed` and `error_body` through the app's error adapter.
- **Persistence.** `main.py` opens `current/db/catalog.sqlite3`. Slipcase owns its generation symlink, Alembic history, lock, maintenance gate, image layout, journal and promotion of database and media together. Preserve `db.engine.make_private_dirs`, `db.readiness.check_storage_writable` and the `fs` primitives `PRIVATE_CREATE`, `sibling_temp`, `publish_file`, `atomic_write_bytes`, `atomic_symlink_replace`, `read_small_file` and `fsync_dir`. Publication order and private file modes matter during recovery.
- **Wire and replay.** `services/idempotency.py` accepts its own 1–200 visible ASCII key policy. Its fingerprint uses the route as operation and method, route, path params, body and mutation-relevant query without dry_run as payload. Its own pipeline stores committed responses. Preserve REST/OpenAPI, `catalog_*` MCP tools, CLI and bridge behavior, per-person access, proposal review, media, search and archive semantics in Slipcase. No shared catalog schema or generic proposal store is required.
- **UI.** `CandidatesPanel.tsx` uses `JobStatus({state})` with a string and status role. `ProvenanceNote.tsx` maps provider and inferred metadata into `Provenance`.

## Frozen for Corkboard

Inspect [application and migrations](https://github.com/Elemental-Development-Engineering/Corkboard/tree/2884b29fdda8fd2e13716d822d482019a65c3419/corkboard), [build](https://github.com/Elemental-Development-Engineering/Corkboard/blob/2884b29fdda8fd2e13716d822d482019a65c3419/Dockerfile) and [UI](https://github.com/Elemental-Development-Engineering/Corkboard/blob/2884b29fdda8fd2e13716d822d482019a65c3419/ui.jsx). These are live dependencies even though Slipcase does not use them.

- **Installation.** The app declares `elemental-joinery[web,images]==0.1.0rc2` from a local wheel. Docker installs locked dependencies and both wheels separately, runs pip check and verifies installed bytes with `verify.py`. The npm build bundles the private React tarball. Preserve the wheel import tree and extras.
- **Request boundary.** `security.py` and `server.py` use `auth.SetupCode` with a private handoff, `SlidingWindowLimiter`, `parse_host_header`, `read_bounded_body`, `BodyTooLarge`, `replay_receive`, `extract_bearer_token`, `generate_agent_token` and `parse_agent_token` with prefix `cb` and a 32-hex credential ID. Preserve issued raw token, credential ID and secret digest, and parsed ID and secret. Cookie plus bearer is refused here. `resolve_human_actor`, `require_human_actor` and `require_scopes` support the app's roles. `store.py` builds current grants for a space and its boards. Membership, curation and personal favorites remain product policy.
- **Execution.** Preserve `contracts.registry.ApplicationRegistry` and `OperationSpec` v1 registration, `get`, `export_catalog`, `build_command`, query handlers and factories. `catalog.Change` depends on a context with `conn` and `actor`, staged `CommandResult` fields and the positional entity type, ID, revision, payload and resource. `commands.Pipeline.run` takes an actor revalidator in the write transaction, request ID and `MutationOptions` with dry run and idempotency key. The app supplies Store for audit, replay, review policy and proposal filing. Agent removal files a proposal using the staged entity ID. The local reviewer rechecks authority.
- **Wire.** REST exposes the returned mutation outcome including `result.id`, `replayed`, `dry_run` and `review_required`. `mcp.ToolEndpoint(registry, engine, identify, execute)` reuses commands and scoped queries when explicitly enabled. `corkctl` calls `joinery.cli:main` with URL, optional tool, JSON stdin and JOINERY_TOKEN. Preserve JSON output and exits 0 success, 1 tool error, 2 request failure. `search.compile_fts_query` compiles input. The app owns FTS terms and authorization. `ingest.save_link` stores an inert link without retrieval.
- **UI.** Preserve `ImageUpload({upload})` delivering a File, `ReviewDiff({before, after, decide})` with string values and a boolean decision, and `Provenance`. The app owns same-origin media access and review submission.

### Persistent dependencies beyond imports

Corkboard runs `preflight_data_dir`, takes `InstanceLock` and passes its own migration directory and lock to `db.migrations.upgrade_database`. Its `c001` migration already created the following tables. Editing a Joinery schema constant cannot upgrade them.

| Stored surface | Dependency and failure boundary |
|---|---|
| `joinery_assets(ref, variant, resource, digest, size, provenance)` | Key (ref, variant), resource references a pin. `images.MAX_UPLOAD` and `normalize` feed `Assets.attach`. Preserve WebP keys master, small-v1 and large-v1. The command fingerprints the normalized master, so codec changes can affect retries. Check board and pin membership before `Assets.resolve` returns (bytes, provenance). Worker SQL selects digest by pin resource for `Assets.read`. Blobs live under `assets/blobs/sha256/<digest>`. The digest alone grants no access. |
| `joinery_jobs(id, kind, payload, principal, credential, resource, status, attempt, due, ticket)` | ID primary key, attempt defaults to zero. `Queue.enqueue` uses the board as resource and the pin ID in JSON payload. The worker reads principal as kind:id and checks credential, current scope and visibility on claim and completion. Preserve ticket fencing and the callback/None completion convention. |
| `receipts` and `audit` | `Store` serializes dataclasses with asdict. Receipts are keyed by kind, actor, operation and key digest, expire by timestamp and are unpacked as `IdempotencyRecord(**data)`. Renaming fields or adding required keys breaks existing rows. Audit event fields persist in JSON even though the app never imports the event class. |
| Archive v1 | `Archive("corkboard", "c001", clean)` needs the app revision, manifest.json, database and media/<digest> entries, digest and size verification, and a fresh destination. The cleaner runs on a copy and again during restore. It deletes sessions, agents, joinery_jobs and receipts and rebuilds terms. The worker verifies blobs. Queue deletion belongs to the cleaner. Restore stages and promotes **db/reference.sqlite3**, which serve and doctor reopen. This path is a consumer contract despite its name. Portable board export is separate. |

## Reference-only and experimental surfaces

Keep the reference routes, roles, collection/item models, Alembic chain through `0007_media`, OpenAPI/TypeScript snapshots, browser shell and operator scripts internal to the example. Its SQLite layout demonstrates one arrangement. Do not import its migrations or infer that every file named reference.sqlite3 is disposable.

Treat the generic proposal service, optional indexing hooks, extra registry versions, shared UI Shell, IdentityForm, TokenWizard, Lightbox and standalone stylesheet as provisional. Keep their exports intact. Neither pinned consumer requires these as a product contract. Remote metadata and image retrieval remain experimental and disabled pending the [egress gates](compatibility.md#release-qualification). Underscore helpers are private. Before retiring any surface, search call sites, entry points, SQL, persisted JSON, archives, tests and package contents in both consumers.

## Extension recipes

- **Docket.** Start with one app-owned migration and a view scoped to an authorized resource. Choose a local actor mapping and a single registered change. Check current grants inside the write transaction, store a replay receipt and submit a sensitive action for human review. Test cross-resource denial, revocation between filing and approval, and one successful replay. Add an MCP endpoint only if that application needs it.
- **Homestead.** Start with a local data root, instance lock and an app-owned attachment membership. Normalize a synthetic image, commit membership and a verification job together, then recheck access before publishing. Test two memberships of the same bytes, loss of one grant, a stopped-instance restore and old credential rejection. Decide explicitly whether to adopt the fixed archive path. Leave network retrieval off.

These are design exercises for future applications. Neither product is part of J7.
