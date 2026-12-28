"""Transactional command execution pipeline shared by REST, CLI, MCP, and jobs."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from sqlalchemy import Connection, Engine

from joinery.auth.actor import require_human_actor, require_resource_access, require_scopes
from joinery.commands.audit import AuditStore, build_audit_event
from joinery.commands.idempotency import (
    DEFAULT_RETENTION_SECONDS,
    IdempotencyRecord,
    IdempotencyStore,
    hash_idempotency_key,
    request_fingerprint,
    validate_idempotency_key,
    validate_retention_seconds,
)
from joinery.contracts.actor import Actor
from joinery.db.engine import WRITE_OPTIONS
from joinery.errors import AppError, ErrorCode

__all__ = [
    "Command",
    "CommandContext",
    "CommandResult",
    "MutationOptions",
    "MutationOutcome",
    "Pipeline",
    "ProposalFiler",
    "ReviewPolicy",
    "SearchIndexer",
]


@dataclass(frozen=True, slots=True)
class CommandContext:
    conn: Connection
    actor: Actor
    request_id: str
    now: float


@dataclass(frozen=True, slots=True)
class CommandResult:
    entity_type: str
    entity_id: str
    revision: int | None
    payload: dict[str, Any]
    resource_id: str | None = None
    replay_result: dict[str, Any] | None = None
    audit_summary: dict[str, Any] = field(default_factory=dict)
    allowed_audit_keys: frozenset[str] = field(default_factory=frozenset)


@dataclass(frozen=True, slots=True)
class MutationOptions:
    idempotency_key: str | None = None
    expected_revision: int | None = None
    dry_run: bool = False
    idempotency_ttl_seconds: float = DEFAULT_RETENTION_SECONDS


@dataclass(frozen=True, slots=True)
class MutationOutcome:
    operation: str
    result: dict[str, Any]
    entity_type: str
    entity_id: str
    revision: int | None
    replayed: bool = False
    dry_run: bool = False
    review_required: bool = False


class Command(Protocol):
    @property
    def operation(self) -> str: ...

    @property
    def required_scopes(self) -> tuple[str, ...]: ...

    @property
    def human_only(self) -> bool: ...

    @property
    def requires_expected_revision(self) -> bool: ...

    def target_resource_id(self) -> str | None: ...

    def authorize(self, ctx: CommandContext) -> None: ...

    def fingerprint_payload(self) -> dict[str, Any]: ...

    def current_revision(self, ctx: CommandContext) -> int | None: ...

    def execute(self, ctx: CommandContext) -> CommandResult: ...


class ReviewPolicy(Protocol):
    def requires_review(self, actor: Actor, command: Command, staged: CommandResult) -> bool: ...


class ProposalFiler(Protocol):
    def file_proposal(
        self,
        ctx: CommandContext,
        command: Command,
        staged: CommandResult,
        *,
        expected_revision: int | None = None,
        operation_version: int = 1,
    ) -> dict[str, Any]: ...


class SearchIndexer(Protocol):
    def index_change(self, ctx: CommandContext, result: CommandResult) -> None: ...


ActorRevalidator = Callable[[Connection, float], Actor]


class Pipeline:
    """Authoritative transactional mutation boundary.

    Execution order inside a single ``BEGIN IMMEDIATE`` transaction:
      1. Sample clock after acquiring the write lock and revalidate actor on ``conn``.
      2. Enforce human-only, scope, target resource, AND ``command.authorize(ctx)``.
      3. Check authorized idempotency replay (re-checking stored ``resource_id`` access).
      4. Enforce optimistic concurrency ``expected_revision`` precondition.
      5. Stage domain changes inside a SAVEPOINT.
      6. Evaluate review policy (roll back outer tx if review required & no filer).
      7. On ``dry_run=True``, explicitly roll back the outer write transaction.
      8. Append mandatory fail-closed redacted audit event (failure rolls back everything).
      9. Invoke transactional search-index hook (failure rolls back everything).
     10. Store explicit replay-safe idempotency metadata atomically and commit.
    """

    def __init__(
        self,
        engine: Engine,
        *,
        audit_store: AuditStore,
        idempotency_store: IdempotencyStore | None = None,
        review_policy: ReviewPolicy | None = None,
        proposal_filer: ProposalFiler | None = None,
        search_indexer: SearchIndexer | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._engine = engine
        self._audit = audit_store
        self._idempotency = idempotency_store
        self._review = review_policy
        self._proposals = proposal_filer
        self._search = search_indexer
        self._clock = clock

    def run(
        self,
        command: Command,
        *,
        actor_revalidator: ActorRevalidator,
        request_id: str,
        options: MutationOptions | None = None,
        operation_version: int = 1,
    ) -> MutationOutcome:
        opts = options or MutationOptions()
        key_hash: str | None = None
        if opts.idempotency_key is not None:
            if self._idempotency is None:
                raise AppError(
                    400,
                    ErrorCode.VALIDATION_FAILED,
                    "Idempotency-Key is not supported on this endpoint.",
                )
            validate_retention_seconds(opts.idempotency_ttl_seconds)
            valid_key = validate_idempotency_key(opts.idempotency_key)
            key_hash = hash_idempotency_key(valid_key)

        fp = request_fingerprint(
            operation=command.operation,
            payload=command.fingerprint_payload(),
            expected_revision=opts.expected_revision,
            operation_version=operation_version,
        )

        with self._engine.connect().execution_options(**WRITE_OPTIONS) as conn:
            tx = conn.begin()
            try:
                # 1. Sample clock AFTER write lock and revalidate actor on same connection
                now = self._clock()
                actor = actor_revalidator(conn, now)

                # 2. Scope, human-only, resource, and operation-specific authorization
                if command.human_only:
                    require_human_actor(actor)
                require_scopes(actor, command.required_scopes)
                resource_id = command.target_resource_id()
                if resource_id is not None:
                    require_resource_access(actor, resource_id)

                ctx = CommandContext(conn=conn, actor=actor, request_id=request_id, now=now)
                command.authorize(ctx)

                # 3. Authorized idempotency replay (namespace = kind + stable actor_id + op + key)
                if not opts.dry_run and key_hash is not None and self._idempotency is not None:
                    existing = self._idempotency.lookup(
                        conn,
                        actor_kind=actor.kind.value,
                        actor_id=actor.id,
                        operation=command.operation,
                        key_sha256=key_hash,
                        now=now,
                    )
                    if existing is not None:
                        if existing.resource_id is not None:
                            require_resource_access(actor, existing.resource_id)
                        if existing.fingerprint != fp:
                            raise AppError(
                                409,
                                ErrorCode.IDEMPOTENCY_MISMATCH,
                                "Idempotency key was reused with a different request payload.",
                            )
                        tx.rollback()
                        return MutationOutcome(
                            operation=command.operation,
                            result=dict(existing.result),
                            entity_type=existing.entity_type,
                            entity_id=existing.entity_id,
                            revision=existing.entity_revision,
                            replayed=True,
                            review_required=(existing.entity_type == "proposal"),
                        )

                # 4. Optimistic concurrency precondition
                if command.requires_expected_revision and opts.expected_revision is None:
                    raise AppError(
                        428,
                        ErrorCode.PRECONDITION_REQUIRED,
                        "An expected revision precondition is required for this update.",
                    )
                if opts.expected_revision is not None:
                    current_rev = command.current_revision(ctx)
                    if current_rev is None:
                        raise AppError(404, ErrorCode.NOT_FOUND, "Target record not found.")
                    if current_rev != opts.expected_revision:
                        raise AppError(
                            409,
                            ErrorCode.REVISION_CONFLICT,
                            "Record revision does not match expected revision.",
                        )

                # 5. Stage canonical changes inside a savepoint
                savepoint = conn.begin_nested()
                try:
                    staged = command.execute(ctx)
                except Exception:
                    savepoint.rollback()
                    raise

                # 6. Review policy evaluation (evaluate() -> ReviewDecision or requires_review())
                needs_review = False
                if self._review is not None:
                    if hasattr(self._review, "evaluate"):
                        decision = self._review.evaluate(actor, command, staged)
                        dec_str = str(decision)
                        if dec_str == "ALLOW_DIRECT":
                            needs_review = False
                        elif dec_str == "REQUIRE_REVIEW":
                            needs_review = True
                        else:
                            savepoint.rollback()
                            tx.rollback()
                            raise AppError(
                                403,
                                ErrorCode.FORBIDDEN,
                                "Operation is denied by application policy.",
                            )
                    else:
                        needs_review = self._review.requires_review(actor, command, staged)
                if needs_review:
                    savepoint.rollback()
                    if opts.dry_run:
                        tx.rollback()
                        return MutationOutcome(
                            operation=command.operation,
                            result=dict(staged.payload),
                            entity_type=staged.entity_type,
                            entity_id=staged.entity_id,
                            revision=staged.revision,
                            dry_run=True,
                            review_required=True,
                        )
                    if self._proposals is None:
                        tx.rollback()
                        raise AppError(
                            409,
                            ErrorCode.REVIEW_REQUIRED,
                            "This operation requires human review before committing.",
                        )
                    filed = self._proposals.file_proposal(
                        ctx,
                        command,
                        staged,
                        expected_revision=opts.expected_revision,
                        operation_version=operation_version,
                    )
                    pid = str(filed.get("proposal_id", ""))
                    self._audit.append(
                        conn,
                        build_audit_event(
                            actor=actor,
                            operation="proposals.submit",
                            request_id=request_id,
                            entity_type="proposal",
                            entity_id=pid,
                            entity_revision=None,
                            summary={"status": "PENDING", "op_count": 1},
                            occurred_at=now,
                            allowed_summary_keys=frozenset({"status", "op_count"}),
                            proposal_id=pid or None,
                        ),
                    )
                    if key_hash is not None and self._idempotency is not None:
                        self._idempotency.purge_expired(conn, now=now, limit=25)
                        self._idempotency.store(
                            conn,
                            IdempotencyRecord(
                                actor_kind=actor.kind.value,
                                actor_id=actor.id,
                                operation=command.operation,
                                key_sha256=key_hash,
                                fingerprint=fp,
                                entity_type="proposal",
                                entity_id=pid,
                                entity_revision=None,
                                resource_id=staged.resource_id,
                                result=dict(filed),
                                expires_at=now + opts.idempotency_ttl_seconds,
                            ),
                        )
                    tx.commit()
                    return MutationOutcome(
                        operation=command.operation,
                        result=dict(filed),
                        entity_type="proposal",
                        entity_id=pid,
                        revision=None,
                        review_required=True,
                    )

                # 7. Dry-run explicitly rolls back the ENTIRE outer write transaction
                if opts.dry_run:
                    savepoint.rollback()
                    tx.rollback()
                    return MutationOutcome(
                        operation=command.operation,
                        result=dict(staged.payload),
                        entity_type=staged.entity_type,
                        entity_id=staged.entity_id,
                        revision=staged.revision,
                        dry_run=True,
                    )

                savepoint.commit()

                # 8. Mandatory fail-closed redacted audit event
                event = build_audit_event(
                    actor=actor,
                    operation=command.operation,
                    request_id=request_id,
                    entity_type=staged.entity_type,
                    entity_id=staged.entity_id,
                    entity_revision=staged.revision,
                    summary=staged.audit_summary,
                    occurred_at=now,
                    allowed_summary_keys=staged.allowed_audit_keys,
                )
                self._audit.append(conn, event)

                # 9. Transactional search-index hook
                if self._search is not None:
                    self._search.index_change(ctx, staged)

                # 10. Atomic replay-safe idempotency persistence + normal-operation bounded cleanup
                if self._idempotency is not None:
                    self._idempotency.purge_expired(conn, now=now, limit=25)
                if key_hash is not None and self._idempotency is not None:
                    replay_payload = (
                        dict(staged.replay_result)
                        if staged.replay_result is not None
                        else {
                            "entity_type": staged.entity_type,
                            "id": staged.entity_id,
                            "revision": staged.revision,
                        }
                    )
                    self._idempotency.store(
                        conn,
                        IdempotencyRecord(
                            actor_kind=actor.kind.value,
                            actor_id=actor.id,
                            operation=command.operation,
                            key_sha256=key_hash,
                            fingerprint=fp,
                            entity_type=staged.entity_type,
                            entity_id=staged.entity_id,
                            entity_revision=staged.revision,
                            resource_id=staged.resource_id,
                            result=replay_payload,
                            expires_at=now + opts.idempotency_ttl_seconds,
                        ),
                    )
                tx.commit()
            except Exception:
                if tx.is_active:
                    tx.rollback()
                raise

        final_result = (
            dict(replay_payload)
            if key_hash is not None and self._idempotency is not None
            else dict(staged.payload)
        )
        return MutationOutcome(
            operation=command.operation,
            result=final_result,
            entity_type=staged.entity_type,
            entity_id=staged.entity_id,
            revision=staged.revision,
        )
