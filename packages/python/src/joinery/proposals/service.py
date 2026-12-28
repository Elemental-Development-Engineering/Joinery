"""Atomic transactional proposal submission, approval, rejection, and withdrawal."""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from typing import Any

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
from joinery.commands.pipeline import CommandContext, SearchIndexer
from joinery.contracts.actor import Actor, ActorKind
from joinery.db.engine import WRITE_OPTIONS
from joinery.errors import AppError, ErrorCode
from joinery.proposals.types import (
    MAX_RATIONALE_LENGTH,
    OperationRegistry,
    ProposalOperation,
    ProposalRecord,
    ProposalStatus,
    ProposalStore,
    serialize_operations,
)

__all__ = ["ProposalService"]

ActorRevalidator = Callable[[Connection, float], Actor]
SubmitterRevalidator = Callable[[Connection, ProposalRecord, float], Actor]


def _intersect_resources(
    a: frozenset[str] | None, b: frozenset[str] | None
) -> frozenset[str] | None:
    if a is None:
        return b
    if b is None:
        return a
    return a & b


def _effective_execution_actor(submitter: Actor, reviewer: Actor) -> Actor:
    """Conservative J2-D execution authority: submitter ∩ reviewer (never escalates)."""
    return Actor(
        id=submitter.id,
        kind=submitter.kind,
        scopes=submitter.scopes & reviewer.scopes,
        sponsor_id=submitter.sponsor_id,
        credential_id=submitter.credential_id,
        resource_grants=_intersect_resources(submitter.resource_grants, reviewer.resource_grants),
    )


class ProposalService:
    def __init__(
        self,
        engine: Engine,
        *,
        store: ProposalStore,
        registry: OperationRegistry,
        audit_store: AuditStore,
        idempotency_store: IdempotencyStore | None = None,
        search_indexer: SearchIndexer | None = None,
        allow_human_self_review: bool = False,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._engine = engine
        self._store = store
        self._registry = registry
        self._audit = audit_store
        self._idempotency = idempotency_store
        self._search = search_indexer
        self._allow_self_review = allow_human_self_review
        self._clock = clock

    def submit(
        self,
        operations: tuple[ProposalOperation, ...],
        *,
        actor_revalidator: ActorRevalidator,
        request_id: str,
        rationale: str = "",
        idempotency_key: str | None = None,
        dry_run: bool = False,
        ttl_seconds: float = DEFAULT_RETENTION_SECONDS,
    ) -> dict[str, Any]:
        ops_json = serialize_operations(operations)
        clean_rationale = rationale.strip()[:MAX_RATIONALE_LENGTH]
        # Validate every operation is registered before opening a write tx
        built = [(op, self._registry.build(op)) for op in operations]

        key_hash: str | None = None
        if idempotency_key is not None:
            if self._idempotency is None:
                raise AppError(
                    400, ErrorCode.VALIDATION_FAILED, "Idempotency-Key is not supported."
                )
            validate_retention_seconds(ttl_seconds)
            key_hash = hash_idempotency_key(validate_idempotency_key(idempotency_key))

        fp = request_fingerprint(
            operation="proposals.submit",
            payload={"ops": ops_json, "rationale": clean_rationale},
        )
        pid = str(uuid.uuid4())
        resource_ids = frozenset(op.resource_id for op in operations if op.resource_id is not None)

        with self._engine.connect().execution_options(**WRITE_OPTIONS) as conn:
            tx = conn.begin()
            try:
                now = self._clock()
                actor = actor_revalidator(conn, now)
                ctx = CommandContext(conn=conn, actor=actor, request_id=request_id, now=now)

                # Authorize every proposed operation under the submitter's current authority
                for op, cmd in built:
                    if cmd.human_only:
                        require_human_actor(actor)
                    require_scopes(actor, cmd.required_scopes)
                    rid = cmd.target_resource_id()
                    if rid is not None:
                        require_resource_access(actor, rid)
                    if op.resource_id is not None:
                        require_resource_access(actor, op.resource_id)
                    cmd.authorize(ctx)

                # Idempotency replay (namespace = kind + stable actor_id + proposals.submit + key)
                if not dry_run and key_hash is not None and self._idempotency is not None:
                    existing = self._idempotency.lookup(
                        conn,
                        actor_kind=actor.kind.value,
                        actor_id=actor.id,
                        operation="proposals.submit",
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
                                "Idempotency key was reused with a different proposal payload.",
                            )
                        tx.rollback()
                        return {**existing.result, "replayed": True}

                if dry_run:
                    tx.rollback()
                    return {
                        "dry_run": True,
                        "status": ProposalStatus.PENDING.value,
                        "operation_count": len(operations),
                    }

                rec = ProposalRecord(
                    id=pid,
                    status=ProposalStatus.PENDING,
                    submitter_id=actor.id,
                    submitter_kind=actor.kind.value,
                    credential_id=actor.credential_id,
                    sponsor_id=actor.sponsor_id,
                    operations=operations,
                    resource_ids=resource_ids,
                    rationale=clean_rationale,
                    reviewer_id=None,
                    created_at=now,
                    reviewed_at=None,
                )
                self._store.insert(conn, rec, ops_json)
                self._audit.append(
                    conn,
                    build_audit_event(
                        actor=actor,
                        operation="proposals.submit",
                        request_id=request_id,
                        entity_type="proposal",
                        entity_id=pid,
                        entity_revision=None,
                        summary={
                            "status": ProposalStatus.PENDING.value,
                            "op_count": len(operations),
                        },
                        occurred_at=now,
                        allowed_summary_keys=frozenset({"status", "op_count"}),
                        proposal_id=pid,
                    ),
                )
                receipt = {"proposal_id": pid, "status": ProposalStatus.PENDING.value}
                if key_hash is not None and self._idempotency is not None:
                    self._idempotency.store(
                        conn,
                        IdempotencyRecord(
                            actor_kind=actor.kind.value,
                            actor_id=actor.id,
                            operation="proposals.submit",
                            key_sha256=key_hash,
                            fingerprint=fp,
                            entity_type="proposal",
                            entity_id=pid,
                            entity_revision=None,
                            resource_id=next(iter(resource_ids), None),
                            result=receipt,
                            expires_at=now + ttl_seconds,
                        ),
                    )
                tx.commit()
                return receipt
            except Exception:
                if tx.is_active:
                    tx.rollback()
                raise

    def approve(
        self,
        proposal_id: str,
        *,
        reviewer_revalidator: ActorRevalidator,
        submitter_revalidator: SubmitterRevalidator,
        request_id: str,
        rationale: str = "",
    ) -> dict[str, Any]:
        clean_rationale = rationale.strip()[:MAX_RATIONALE_LENGTH]
        with self._engine.connect().execution_options(**WRITE_OPTIONS) as conn:
            tx = conn.begin()
            try:
                now = self._clock()
                reviewer = reviewer_revalidator(conn, now)
                require_human_actor(reviewer)
                require_scopes(reviewer, ("proposals:review",))

                prop = self._store.get(conn, proposal_id)
                if prop is None:
                    raise AppError(404, ErrorCode.NOT_FOUND, "Proposal not found.")
                for rid in prop.resource_ids:
                    require_resource_access(reviewer, rid)
                if prop.status != ProposalStatus.PENDING:
                    raise AppError(
                        409,
                        ErrorCode.REVISION_CONFLICT,
                        "Proposal is no longer pending.",
                    )
                if (
                    not self._allow_self_review
                    and prop.submitter_kind == ActorKind.USER.value
                    and prop.submitter_id == reviewer.id
                ):
                    raise AppError(
                        403,
                        ErrorCode.FORBIDDEN,
                        "Independent human review is required for this proposal.",
                    )

                # Revalidate submitter (incl. original agent credential & sponsor)
                submitter = submitter_revalidator(conn, prop, now)
                exec_actor = _effective_execution_actor(submitter, reviewer)
                exec_ctx = CommandContext(
                    conn=conn, actor=exec_actor, request_id=request_id, now=now
                )

                # Stage ALL operations inside a savepoint so STALE can persist cleanly
                savepoint = conn.begin_nested()
                results: list[dict[str, Any]] = []
                stale_conflict = False
                try:
                    for op in prop.operations:
                        cmd = self._registry.build(op)
                        if cmd.human_only:
                            require_human_actor(exec_actor)
                        require_scopes(exec_actor, cmd.required_scopes)
                        target_rid = cmd.target_resource_id()
                        if target_rid is not None:
                            require_resource_access(exec_actor, target_rid)
                        cmd.authorize(exec_ctx)

                        if op.expected_revision is not None:
                            cur_rev = cmd.current_revision(exec_ctx)
                            if cur_rev is None or cur_rev != op.expected_revision:
                                stale_conflict = True
                                raise AppError(
                                    409,
                                    ErrorCode.REVISION_CONFLICT,
                                    "Proposal revision precondition is stale.",
                                )
                        staged = cmd.execute(exec_ctx)
                        self._audit.append(
                            conn,
                            build_audit_event(
                                actor=exec_actor,
                                operation=cmd.operation,
                                request_id=request_id,
                                entity_type=staged.entity_type,
                                entity_id=staged.entity_id,
                                entity_revision=staged.revision,
                                summary=staged.audit_summary,
                                occurred_at=now,
                                allowed_summary_keys=staged.allowed_audit_keys,
                                proposal_id=proposal_id,
                            ),
                        )
                        if self._search is not None:
                            self._search.index_change(exec_ctx, staged)
                        results.append(
                            {
                                "entity_type": staged.entity_type,
                                "id": staged.entity_id,
                                "revision": staged.revision,
                            }
                        )
                except AppError:
                    savepoint.rollback()
                    if stale_conflict:
                        self._store.transition(
                            conn,
                            proposal_id=proposal_id,
                            expected_status=ProposalStatus.PENDING,
                            new_status=ProposalStatus.STALE,
                            reviewer_id=reviewer.id,
                            rationale=clean_rationale,
                            reviewed_at=now,
                        )
                        self._audit.append(
                            conn,
                            build_audit_event(
                                actor=reviewer,
                                operation="proposals.stale",
                                request_id=request_id,
                                entity_type="proposal",
                                entity_id=proposal_id,
                                entity_revision=None,
                                summary={"status": ProposalStatus.STALE.value},
                                occurred_at=now,
                                allowed_summary_keys=frozenset({"status"}),
                                proposal_id=proposal_id,
                            ),
                        )
                        tx.commit()
                    raise
                except Exception:
                    savepoint.rollback()
                    raise

                savepoint.commit()
                changed = self._store.transition(
                    conn,
                    proposal_id=proposal_id,
                    expected_status=ProposalStatus.PENDING,
                    new_status=ProposalStatus.APPROVED,
                    reviewer_id=reviewer.id,
                    rationale=clean_rationale,
                    reviewed_at=now,
                )
                if not changed:
                    raise AppError(
                        409,
                        ErrorCode.REVISION_CONFLICT,
                        "Proposal was transitioned concurrently.",
                    )
                self._audit.append(
                    conn,
                    build_audit_event(
                        actor=reviewer,
                        operation="proposals.approve",
                        request_id=request_id,
                        entity_type="proposal",
                        entity_id=proposal_id,
                        entity_revision=None,
                        summary={
                            "status": ProposalStatus.APPROVED.value,
                            "op_count": len(results),
                        },
                        occurred_at=now,
                        allowed_summary_keys=frozenset({"status", "op_count"}),
                        proposal_id=proposal_id,
                    ),
                )
                tx.commit()
                return {
                    "proposal_id": proposal_id,
                    "status": ProposalStatus.APPROVED.value,
                    "results": results,
                }
            except Exception:
                if tx.is_active:
                    tx.rollback()
                raise

    def reject(
        self,
        proposal_id: str,
        *,
        reviewer_revalidator: ActorRevalidator,
        request_id: str,
        rationale: str = "",
    ) -> dict[str, Any]:
        clean_rationale = rationale.strip()[:MAX_RATIONALE_LENGTH]
        with self._engine.connect().execution_options(**WRITE_OPTIONS) as conn:
            tx = conn.begin()
            try:
                now = self._clock()
                reviewer = reviewer_revalidator(conn, now)
                require_human_actor(reviewer)
                require_scopes(reviewer, ("proposals:review",))
                prop = self._store.get(conn, proposal_id)
                if prop is None:
                    raise AppError(404, ErrorCode.NOT_FOUND, "Proposal not found.")
                for rid in prop.resource_ids:
                    require_resource_access(reviewer, rid)
                changed = self._store.transition(
                    conn,
                    proposal_id=proposal_id,
                    expected_status=ProposalStatus.PENDING,
                    new_status=ProposalStatus.REJECTED,
                    reviewer_id=reviewer.id,
                    rationale=clean_rationale,
                    reviewed_at=now,
                )
                if not changed:
                    raise AppError(
                        409,
                        ErrorCode.REVISION_CONFLICT,
                        "Proposal is no longer pending.",
                    )
                self._audit.append(
                    conn,
                    build_audit_event(
                        actor=reviewer,
                        operation="proposals.reject",
                        request_id=request_id,
                        entity_type="proposal",
                        entity_id=proposal_id,
                        entity_revision=None,
                        summary={"status": ProposalStatus.REJECTED.value},
                        occurred_at=now,
                        allowed_summary_keys=frozenset({"status"}),
                        proposal_id=proposal_id,
                    ),
                )
                tx.commit()
                return {"proposal_id": proposal_id, "status": ProposalStatus.REJECTED.value}
            except Exception:
                if tx.is_active:
                    tx.rollback()
                raise

    def withdraw(
        self,
        proposal_id: str,
        *,
        actor_revalidator: ActorRevalidator,
        request_id: str,
        rationale: str = "",
    ) -> dict[str, Any]:
        clean_rationale = rationale.strip()[:MAX_RATIONALE_LENGTH]
        with self._engine.connect().execution_options(**WRITE_OPTIONS) as conn:
            tx = conn.begin()
            try:
                now = self._clock()
                actor = actor_revalidator(conn, now)
                prop = self._store.get(conn, proposal_id)
                if prop is None:
                    raise AppError(404, ErrorCode.NOT_FOUND, "Proposal not found.")
                is_submitter = (
                    actor.kind.value == prop.submitter_kind and actor.id == prop.submitter_id
                )
                is_admin = actor.kind == ActorKind.USER and "proposals:review" in actor.scopes
                if not (is_submitter or is_admin):
                    raise AppError(
                        403,
                        ErrorCode.FORBIDDEN,
                        "Only the submitter or an authorized reviewer may withdraw this proposal.",
                    )
                for rid in prop.resource_ids:
                    require_resource_access(actor, rid)
                changed = self._store.transition(
                    conn,
                    proposal_id=proposal_id,
                    expected_status=ProposalStatus.PENDING,
                    new_status=ProposalStatus.WITHDRAWN,
                    reviewer_id=actor.id if is_admin else None,
                    rationale=clean_rationale,
                    reviewed_at=now,
                )
                if not changed:
                    raise AppError(
                        409,
                        ErrorCode.REVISION_CONFLICT,
                        "Proposal is no longer pending.",
                    )
                self._audit.append(
                    conn,
                    build_audit_event(
                        actor=actor,
                        operation="proposals.withdraw",
                        request_id=request_id,
                        entity_type="proposal",
                        entity_id=proposal_id,
                        entity_revision=None,
                        summary={"status": ProposalStatus.WITHDRAWN.value},
                        occurred_at=now,
                        allowed_summary_keys=frozenset({"status"}),
                        proposal_id=proposal_id,
                    ),
                )
                tx.commit()
                return {"proposal_id": proposal_id, "status": ProposalStatus.WITHDRAWN.value}
            except Exception:
                if tx.is_active:
                    tx.rollback()
                raise
