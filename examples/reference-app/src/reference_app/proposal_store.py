"""App-owned SQLite proposal persistence, strict schemas, and review policy."""

from __future__ import annotations

import json
import uuid
from typing import Any

from joinery.auth import resolve_agent_actor, resolve_human_actor
from joinery.commands import Command, CommandContext, CommandResult
from joinery.contracts.actor import Actor, ActorKind
from joinery.errors import AppError, ErrorCode
from joinery.proposals import (
    OperationRegistry,
    ProposalOperation,
    ProposalRecord,
    ProposalStatus,
    ReviewDecision,
    serialize_operations,
)
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import Connection, Engine, text

from . import commands


class CollectionUpdatePayload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    collection_id: str | None = Field(default=None, min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=200)


class ItemCreatePayload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    collection_id: str | None = Field(default=None, min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=200)
    note: str = Field(default="", max_length=2000)


class ItemUpdatePayload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    item_id: str = Field(min_length=1, max_length=64)
    collection_id: str | None = Field(default=None, min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=200)
    note: str = Field(default="", max_length=2000)


class ReferenceReviewPolicy:
    """Demonstration policy:
    - Humans: ALLOW_DIRECT for collections/items create & update.
    - Agents: ALLOW_DIRECT for items.create; REQUIRE_REVIEW for collections.update
      and items.update; DENY for collections.create or unknown ops.
    """

    def evaluate(
        self, actor: Actor, command: Command, _staged: CommandResult | None = None
    ) -> ReviewDecision:
        if actor.kind == ActorKind.USER:
            return ReviewDecision.ALLOW_DIRECT
        if actor.kind == ActorKind.AGENT:
            if command.operation == "items.create":
                return ReviewDecision.ALLOW_DIRECT
            if command.operation in ("collections.update", "items.update"):
                return ReviewDecision.REQUIRE_REVIEW
            return ReviewDecision.DENY
        return ReviewDecision.DENY


def _resolve_resource(op_rid: str | None, payload_cid: str | None) -> str:
    if op_rid is not None and payload_cid is not None and op_rid != payload_cid:
        raise AppError(
            422,
            ErrorCode.VALIDATION_FAILED,
            "Conflicting resource identifiers in proposal operation.",
        )
    resolved = op_rid or payload_cid
    if not resolved:
        raise AppError(
            422,
            ErrorCode.VALIDATION_FAILED,
            "A target resource identifier is required.",
        )
    return resolved


def _decode_ops(raw: str) -> tuple[ProposalOperation, ...]:
    items = json.loads(raw)
    return tuple(
        ProposalOperation(
            op_id=str(it["op_id"]),
            version=int(it["version"]),
            payload=dict(it["payload"]),
            resource_id=str(it["resource_id"]) if it.get("resource_id") is not None else None,
            expected_revision=(
                int(it["expected_revision"]) if it.get("expected_revision") is not None else None
            ),
        )
        for it in items
    )


def _row_to_record(row: Any) -> ProposalRecord:
    return ProposalRecord(
        id=str(row["id"]),
        status=ProposalStatus(str(row["status"])),
        submitter_id=str(row["submitter_id"]),
        submitter_kind=str(row["submitter_kind"]),
        credential_id=str(row["credential_id"]) if row["credential_id"] is not None else None,
        sponsor_id=str(row["sponsor_id"]) if row["sponsor_id"] is not None else None,
        operations=_decode_ops(str(row["operations_json"])),
        resource_ids=frozenset(str(x) for x in json.loads(str(row["resource_ids_json"]))),
        rationale=str(row["rationale"]),
        review_rationale=str(row["review_rationale"]),
        reviewer_id=str(row["reviewer_id"]) if row["reviewer_id"] is not None else None,
        created_at=float(row["created_at"]),
        reviewed_at=float(row["reviewed_at"]) if row["reviewed_at"] is not None else None,
    )


def format_proposal(rec: ProposalRecord) -> dict[str, Any]:
    return {
        "id": rec.id,
        "status": rec.status.value,
        "submitter_id": rec.submitter_id,
        "submitter_kind": rec.submitter_kind,
        "credential_id": rec.credential_id,
        "sponsor_id": rec.sponsor_id,
        "operations": [
            {
                "op_id": op.op_id,
                "version": op.version,
                "payload": op.payload,
                "resource_id": op.resource_id,
                "expected_revision": op.expected_revision,
            }
            for op in rec.operations
        ],
        "resource_ids": sorted(rec.resource_ids),
        "rationale": rec.rationale,
        "review_rationale": rec.review_rationale,
        "reviewer_id": rec.reviewer_id,
        "created_at": rec.created_at,
        "reviewed_at": rec.reviewed_at,
    }


class SqliteProposalStore:
    def insert(self, conn: Connection, record: ProposalRecord, ops_json: str) -> None:
        conn.execute(
            text(
                "INSERT INTO proposals "
                "(id, status, submitter_id, submitter_kind, credential_id, sponsor_id, "
                "operations_json, resource_ids_json, rationale, review_rationale, "
                "reviewer_id, created_at, reviewed_at) "
                "VALUES (:id, :st, :sid, :sk, :cid, :spid, :ops, :res, :rat, :rrat, "
                ":rid, :cat, :rat_ts)"
            ),
            {
                "id": record.id,
                "st": record.status.value,
                "sid": record.submitter_id,
                "sk": record.submitter_kind,
                "cid": record.credential_id,
                "spid": record.sponsor_id,
                "ops": ops_json,
                "res": json.dumps(sorted(record.resource_ids)),
                "rat": record.rationale,
                "rrat": record.review_rationale,
                "rid": record.reviewer_id,
                "cat": record.created_at,
                "rat_ts": record.reviewed_at,
            },
        )

    def get(self, conn: Connection, proposal_id: str) -> ProposalRecord | None:
        row = (
            conn.execute(
                text(
                    "SELECT id, status, submitter_id, submitter_kind, credential_id, sponsor_id, "
                    "operations_json, resource_ids_json, rationale, review_rationale, "
                    "reviewer_id, created_at, reviewed_at FROM proposals WHERE id = :id"
                ),
                {"id": proposal_id},
            )
            .mappings()
            .first()
        )
        return _row_to_record(row) if row is not None else None

    def transition(
        self,
        conn: Connection,
        *,
        proposal_id: str,
        expected_status: ProposalStatus,
        new_status: ProposalStatus,
        reviewer_id: str | None,
        review_rationale: str,
        reviewed_at: float,
    ) -> bool:
        res = conn.execute(
            text(
                "UPDATE proposals SET status = :nst, reviewer_id = :rid, "
                "review_rationale = :rrat, reviewed_at = :ts "
                "WHERE id = :id AND status = :est"
            ),
            {
                "nst": new_status.value,
                "rid": reviewer_id,
                "rrat": review_rationale,
                "ts": reviewed_at,
                "id": proposal_id,
                "est": expected_status.value,
            },
        )
        return bool(res.rowcount)


class PipelineProposalFiler:
    """In-transaction filer invoked by Pipeline when ReviewDecision.REQUIRE_REVIEW."""

    def __init__(self, store: SqliteProposalStore) -> None:
        self._store = store

    def file_proposal(
        self,
        ctx: CommandContext,
        command: Command,
        staged: CommandResult,
        *,
        expected_revision: int | None = None,
        operation_version: int = 1,
    ) -> dict[str, Any]:
        payload = command.fingerprint_payload()
        expected_rev = (
            expected_revision
            if expected_revision is not None
            else (
                staged.revision - 1
                if command.requires_expected_revision and staged.revision is not None
                else None
            )
        )
        op = ProposalOperation(
            op_id=command.operation,
            version=operation_version,
            payload=payload,
            resource_id=staged.resource_id or command.target_resource_id(),
            expected_revision=expected_rev,
        )
        ops_json = serialize_operations((op,))
        pid = str(uuid.uuid4())
        rids = frozenset({op.resource_id}) if op.resource_id is not None else frozenset()
        rec = ProposalRecord(
            id=pid,
            status=ProposalStatus.PENDING,
            submitter_id=ctx.actor.id,
            submitter_kind=ctx.actor.kind.value,
            credential_id=ctx.actor.credential_id,
            sponsor_id=ctx.actor.sponsor_id,
            operations=(op,),
            resource_ids=rids,
            rationale="Filed automatically by mandatory review policy.",
            review_rationale="",
            reviewer_id=None,
            created_at=ctx.now,
            reviewed_at=None,
        )
        self._store.insert(ctx.conn, rec, ops_json)
        return {
            "proposal_id": pid,
            "status": ProposalStatus.PENDING.value,
        }


def can_view_proposal(actor: Actor, rec: ProposalRecord) -> bool:
    is_reviewer = actor.kind == ActorKind.USER and "proposals:review" in actor.scopes
    is_submitter = actor.kind.value == rec.submitter_kind and actor.id == rec.submitter_id
    if not (is_reviewer or is_submitter):
        return False
    return all(actor.can_access_resource(rid) for rid in rec.resource_ids)


def list_authorized_proposals(
    engine: Engine, actor: Actor, *, status: str | None = None, limit: int = 50
) -> list[dict[str, Any]]:
    bounded = max(1, min(limit, 100))
    is_reviewer = actor.kind == ActorKind.USER and "proposals:review" in actor.scopes
    clauses: list[str] = []
    params: dict[str, Any] = {}
    if status:
        clauses.append("status = :st")
        params["st"] = status
    if not is_reviewer:
        clauses.append("submitter_id = :sid AND submitter_kind = :sk")
        params["sid"] = actor.id
        params["sk"] = actor.kind.value
    if actor.resource_grants is not None:
        if not actor.resource_grants:
            return []
        rids = sorted(actor.resource_grants)
        phs = ", ".join(f":rg{i}" for i in range(len(rids)))
        for i, rv in enumerate(rids):
            params[f"rg{i}"] = rv
        clauses.append(
            f"NOT EXISTS (SELECT 1 FROM json_each(proposals.resource_ids_json) "  # noqa: S608
            f"WHERE value NOT IN ({phs}))"
        )
    where = f"WHERE {' AND '.join(clauses)} " if clauses else ""
    with engine.connect() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT id, status, submitter_id, submitter_kind, credential_id, "  # noqa: S608
                    "sponsor_id, operations_json, resource_ids_json, rationale, "
                    "review_rationale, reviewer_id, created_at, reviewed_at "
                    f"FROM proposals {where}ORDER BY created_at DESC LIMIT :lim"
                ),
                {**params, "lim": bounded},
            )
            .mappings()
            .all()
        )
    out: list[dict[str, Any]] = []
    for r in rows:
        rec = _row_to_record(r)
        if not can_view_proposal(actor, rec):
            continue
        out.append(format_proposal(rec))
        if len(out) >= bounded:
            break
    return out


def build_registry() -> OperationRegistry:
    reg = OperationRegistry()

    def _build_col_update(op: ProposalOperation) -> Command:
        try:
            data = CollectionUpdatePayload.model_validate(op.payload)
        except ValidationError as exc:
            raise AppError(
                422, ErrorCode.VALIDATION_FAILED, "Invalid collections.update payload."
            ) from exc
        cid = _resolve_resource(op.resource_id, data.collection_id)
        return commands.UpdateCollectionCmd(collection_id=cid, title=data.title)

    def _build_item_create(op: ProposalOperation) -> Command:
        try:
            data = ItemCreatePayload.model_validate(op.payload)
        except ValidationError as exc:
            raise AppError(
                422, ErrorCode.VALIDATION_FAILED, "Invalid items.create payload."
            ) from exc
        cid = _resolve_resource(op.resource_id, data.collection_id)
        return commands.CreateItemCmd(collection_id=cid, name=data.name, note=data.note)

    def _build_item_update(op: ProposalOperation) -> Command:
        try:
            data = ItemUpdatePayload.model_validate(op.payload)
        except ValidationError as exc:
            raise AppError(
                422, ErrorCode.VALIDATION_FAILED, "Invalid items.update payload."
            ) from exc
        cid = _resolve_resource(op.resource_id, data.collection_id)
        return commands.UpdateItemCmd(
            item_id=data.item_id, collection_id=cid, name=data.name, note=data.note
        )

    reg.register("collections.update", 1, _build_col_update)
    reg.register("items.create", 1, _build_item_create)
    reg.register("items.update", 1, _build_item_update)
    return reg


def revalidate_submitter_on_conn(
    conn: Connection,
    prop: ProposalRecord,
    now: float,
    *,
    role_scopes: dict[str, frozenset[str]],
) -> Actor:
    if prop.submitter_kind == ActorKind.AGENT.value:
        if not prop.credential_id:
            raise AppError(401, ErrorCode.UNAUTHENTICATED, "Original agent credential missing.")
        row = (
            conn.execute(
                text(
                    "SELECT c.id AS cid, c.scopes_json AS cred_scopes, c.expires_at, c.revoked_at, "
                    "a.id AS aid, a.disabled AS agent_disabled, a.scopes_json AS agent_scopes, "
                    "a.resource_grants_json AS agent_resources, "
                    "u.id AS uid, u.disabled AS sponsor_disabled, u.role AS sponsor_role, "
                    "u.resource_grants_json AS sponsor_resources "
                    "FROM agent_credentials c "
                    "JOIN agents a ON a.id = c.agent_id "
                    "JOIN users u ON u.id = a.sponsor_id "
                    "WHERE c.id = :cid AND a.id = :aid"
                ),
                {"cid": prop.credential_id, "aid": prop.submitter_id},
            )
            .mappings()
            .first()
        )
        if row is None or row["revoked_at"] is not None or float(row["expires_at"]) <= now:
            raise AppError(
                409,
                ErrorCode.FORBIDDEN,
                "Original agent credential is no longer valid.",
            )
        return resolve_agent_actor(
            agent_id=str(row["aid"]),
            credential_id=str(row["cid"]),
            sponsor_id=str(row["uid"]),
            agent_disabled=bool(row["agent_disabled"]),
            sponsor_disabled=bool(row["sponsor_disabled"]),
            sponsor_role=str(row["sponsor_role"]),
            role_scopes=role_scopes,
            agent_scopes=frozenset(str(x) for x in json.loads(str(row["agent_scopes"]))),
            credential_scopes=(
                frozenset(str(x) for x in json.loads(str(row["cred_scopes"])))
                if row["cred_scopes"] is not None
                else None
            ),
            agent_resources=(
                frozenset(str(x) for x in json.loads(str(row["agent_resources"])))
                if row["agent_resources"] is not None
                else None
            ),
            sponsor_resources=(
                frozenset(str(x) for x in json.loads(str(row["sponsor_resources"])))
                if row["sponsor_resources"] is not None
                else None
            ),
        )

    row = (
        conn.execute(
            text("SELECT id, role, disabled, resource_grants_json FROM users WHERE id = :id"),
            {"id": prop.submitter_id},
        )
        .mappings()
        .first()
    )
    if row is None or bool(row["disabled"]):
        raise AppError(409, ErrorCode.FORBIDDEN, "Submitter account is no longer active.")
    return resolve_human_actor(
        user_id=str(row["id"]),
        role=str(row["role"]),
        disabled=False,
        role_scopes=role_scopes,
        resource_grants=(
            frozenset(str(x) for x in json.loads(str(row["resource_grants_json"])))
            if row["resource_grants_json"] is not None
            else None
        ),
    )
