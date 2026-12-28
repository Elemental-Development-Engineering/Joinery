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
    audit_summary: dict[str, Any] = field(default_factory=dict)
    allowed_audit_keys: frozenset[str] | None = None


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
    ) -> dict[str, Any]: ...


class SearchIndexer(Protocol):
    def index_change(self, ctx: CommandContext, result: CommandResult) -> None: ...


ActorRevalidator = Callable[[Connection], Actor]


class Pipeline:
    """Authoritative transactional mutation boundary.

    Execution order inside a single ``BEGIN IMMEDIATE`` transaction:
      1. Revalidate current actor authority inside the transaction.
      2. Enforce human-only, scope, and resource permissions.
      3. Check authorized idempotency replay (revalidating access first).
      4. Enforce optimistic concurrency ``expected_revision`` precondition.
      5. Stage domain changes inside a SAVEPOINT.
      6. Evaluate review policy (roll back savepoint if review required).
      7. On ``dry_run=True``, roll back savepoint and return preview only.
      8. Append mandatory redacted audit event (failure rolls back everything).
      9. Invoke transactional search-index hook (failure rolls back everything).
     10. Store idempotency record atomically and commit.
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
    ) -> MutationOutcome:
        opts = options or MutationOptions()
        key_hash: str | None = None
        if opts.idempotency_key is not None:
            valid_key = validate_idempotency_key(opts.idempotency_key)
            key_hash = hash_idempotency_key(valid_key)

        fp = request_fingerprint(
            operation=command.operation,
            payload=command.fingerprint_payload(),
            expected_revision=opts.expected_revision,
        )
        now = self._clock()

        with self._engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
            # 1. Transactional actor revalidation
            actor = actor_revalidator(conn)

            # 2. Scope, human-only, and resource authorization
            if command.human_only:
                require_human_actor(actor)
            require_scopes(actor, command.required_scopes)
            resource_id = command.target_resource_id()
            if resource_id is not None:
                require_resource_access(actor, resource_id)

            ctx = CommandContext(conn=conn, actor=actor, request_id=request_id, now=now)

            # 3. Authorized idempotency replay (namespace = stable actor_id + operation + key)
            if not opts.dry_run and key_hash is not None and self._idempotency is not None:
                existing = self._idempotency.lookup(
                    conn,
                    actor_id=actor.id,
                    operation=command.operation,
                    key_sha256=key_hash,
                    now=now,
                )
                if existing is not None:
                    if existing.fingerprint != fp:
                        raise AppError(
                            409,
                            ErrorCode.IDEMPOTENCY_MISMATCH,
                            "Idempotency key was reused with a different request payload.",
                        )
                    return MutationOutcome(
                        operation=command.operation,
                        result=dict(existing.result),
                        entity_type=str(existing.result.get("_entity_type", "")),
                        entity_id=str(existing.result.get("id", "")),
                        revision=(
                            int(existing.result["revision"])
                            if isinstance(existing.result.get("revision"), int)
                            else None
                        ),
                        replayed=True,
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

            # 6. Review policy evaluation
            needs_review = (
                self._review.requires_review(actor, command, staged)
                if self._review is not None
                else False
            )
            if needs_review:
                savepoint.rollback()
                if opts.dry_run:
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
                    raise AppError(
                        409,
                        ErrorCode.REVIEW_REQUIRED,
                        "This operation requires human review before committing.",
                    )
                filed = self._proposals.file_proposal(ctx, command, staged)
                return MutationOutcome(
                    operation=command.operation,
                    result=filed,
                    entity_type=staged.entity_type,
                    entity_id=staged.entity_id,
                    revision=staged.revision,
                    review_required=True,
                )

            # 7. Dry-run rolls back savepoint cleanly with zero persistent side effects
            if opts.dry_run:
                savepoint.rollback()
                return MutationOutcome(
                    operation=command.operation,
                    result=dict(staged.payload),
                    entity_type=staged.entity_type,
                    entity_id=staged.entity_id,
                    revision=staged.revision,
                    dry_run=True,
                )

            # Release savepoint into outer BEGIN IMMEDIATE transaction
            savepoint.commit()

            # 8. Mandatory redacted audit event (failure rolls back canonical write)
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

            # 9. Transactional search-index hook (failure rolls back canonical write)
            if self._search is not None:
                self._search.index_change(ctx, staged)

            # 10. Atomic idempotency record persistence
            if key_hash is not None and self._idempotency is not None:
                self._idempotency.store(
                    conn,
                    IdempotencyRecord(
                        actor_id=actor.id,
                        operation=command.operation,
                        key_sha256=key_hash,
                        fingerprint=fp,
                        result=dict(staged.payload),
                        expires_at=now + opts.idempotency_ttl_seconds,
                    ),
                )

        return MutationOutcome(
            operation=command.operation,
            result=dict(staged.payload),
            entity_type=staged.entity_type,
            entity_id=staged.entity_id,
            revision=staged.revision,
        )
