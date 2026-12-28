"""App-owned SQLite proposal persistence and operation registry."""

from __future__ import annotations

import json
from typing import Any

from joinery.auth import resolve_agent_actor, resolve_human_actor
from joinery.commands import Command
from joinery.contracts.actor import Actor, ActorKind
from joinery.errors import AppError, ErrorCode
from joinery.proposals import (
    OperationRegistry,
    ProposalOperation,
    ProposalRecord,
    ProposalStatus,
)
from sqlalchemy import Connection, Engine, text

from . import commands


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
                "operations_json, resource_ids_json, rationale, reviewer_id, "
                "created_at, reviewed_at) "
                "VALUES (:id, :st, :sid, :sk, :cid, :spid, :ops, :res, :rat, :rid, :cat, :rat_ts)"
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
                    "operations_json, resource_ids_json, rationale, reviewer_id, "
                    "created_at, reviewed_at FROM proposals WHERE id = :id"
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
        rationale: str,
        reviewed_at: float,
    ) -> bool:
        res = conn.execute(
            text(
                "UPDATE proposals SET status = :nst, reviewer_id = :rid, "
                "rationale = CASE WHEN :rat != '' THEN :rat ELSE rationale END, "
                "reviewed_at = :ts WHERE id = :id AND status = :est"
            ),
            {
                "nst": new_status.value,
                "rid": reviewer_id,
                "rat": rationale,
                "ts": reviewed_at,
                "id": proposal_id,
                "est": expected_status.value,
            },
        )
        return bool(res.rowcount)


def list_authorized_proposals(
    engine: Engine, actor: Actor, *, status: str | None = None, limit: int = 50
) -> list[dict[str, Any]]:
    bounded = max(1, min(limit, 100))
    with engine.connect() as conn:
        if status:
            rows = (
                conn.execute(
                    text(
                        "SELECT id, status, submitter_id, submitter_kind, credential_id, "
                        "sponsor_id, operations_json, resource_ids_json, rationale, reviewer_id, "
                        "created_at, reviewed_at FROM proposals WHERE status = :st "
                        "ORDER BY created_at DESC LIMIT :lim"
                    ),
                    {"st": status, "lim": bounded},
                )
                .mappings()
                .all()
            )
        else:
            rows = (
                conn.execute(
                    text(
                        "SELECT id, status, submitter_id, submitter_kind, credential_id, "
                        "sponsor_id, operations_json, resource_ids_json, rationale, reviewer_id, "
                        "created_at, reviewed_at FROM proposals "
                        "ORDER BY created_at DESC LIMIT :lim"
                    ),
                    {"lim": bounded},
                )
                .mappings()
                .all()
            )
    out: list[dict[str, Any]] = []
    for r in rows:
        rec = _row_to_record(r)
        if all(actor.can_access_resource(rid) for rid in rec.resource_ids):
            out.append(format_proposal(rec))
    return out


def build_registry() -> OperationRegistry:
    reg = OperationRegistry()

    def _build_col_update(op: ProposalOperation) -> Command:
        cid = op.resource_id or str(op.payload.get("collection_id", ""))
        title = str(op.payload.get("title", ""))
        return commands.UpdateCollectionCmd(collection_id=cid, title=title)

    def _build_item_create(op: ProposalOperation) -> Command:
        cid = op.resource_id or str(op.payload.get("collection_id", ""))
        return commands.CreateItemCmd(
            collection_id=cid,
            name=str(op.payload.get("name", "")),
            note=str(op.payload.get("note", "")),
        )

    def _build_item_update(op: ProposalOperation) -> Command:
        cid = op.resource_id or str(op.payload.get("collection_id", ""))
        return commands.UpdateItemCmd(
            item_id=str(op.payload.get("item_id", "")),
            collection_id=cid,
            name=str(op.payload.get("name", "")),
            note=str(op.payload.get("note", "")),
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
    """Revalidate submitter on the approval write tx connection (never stores raw tokens)."""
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

    # Human submitter: revalidate active user record & current role/resources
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
