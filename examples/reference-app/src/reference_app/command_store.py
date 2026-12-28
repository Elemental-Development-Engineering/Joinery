"""App-owned SQLite stores for Joinery idempotency records and audit events."""

from __future__ import annotations

import json
import time
from typing import Any

from joinery.commands import AuditEvent, IdempotencyRecord
from joinery.db.engine import WRITE_OPTIONS
from sqlalchemy import Connection, Engine, text


class SqliteIdempotencyStore:
    def lookup(
        self,
        conn: Connection,
        *,
        actor_kind: str,
        actor_id: str,
        operation: str,
        key_sha256: str,
        now: float,
    ) -> IdempotencyRecord | None:
        row = (
            conn.execute(
                text(
                    "SELECT actor_kind, actor_id, operation, key_sha256, fingerprint, "
                    "entity_type, entity_id, entity_revision, resource_id, "
                    "result_json, expires_at FROM idempotency_records "
                    "WHERE actor_kind = :ak AND actor_id = :aid "
                    "AND operation = :op AND key_sha256 = :kh"
                ),
                {"ak": actor_kind, "aid": actor_id, "op": operation, "kh": key_sha256},
            )
            .mappings()
            .first()
        )
        if row is None or float(row["expires_at"]) <= now:
            return None
        return IdempotencyRecord(
            actor_kind=str(row["actor_kind"]),
            actor_id=str(row["actor_id"]),
            operation=str(row["operation"]),
            key_sha256=str(row["key_sha256"]),
            fingerprint=str(row["fingerprint"]),
            entity_type=str(row["entity_type"]),
            entity_id=str(row["entity_id"]),
            entity_revision=(
                int(row["entity_revision"]) if row["entity_revision"] is not None else None
            ),
            resource_id=str(row["resource_id"]) if row["resource_id"] is not None else None,
            result=dict(json.loads(str(row["result_json"]))),
            expires_at=float(row["expires_at"]),
        )

    def store(self, conn: Connection, record: IdempotencyRecord) -> None:
        conn.execute(
            text(
                "INSERT INTO idempotency_records "
                "(actor_kind, actor_id, operation, key_sha256, fingerprint, "
                "entity_type, entity_id, entity_revision, resource_id, result_json, expires_at) "
                "VALUES (:ak, :aid, :op, :kh, :fp, :etype, :eid, :erev, :rid, :res, :exp) "
                "ON CONFLICT(actor_kind, actor_id, operation, key_sha256) DO UPDATE SET "
                "fingerprint = excluded.fingerprint, "
                "entity_type = excluded.entity_type, "
                "entity_id = excluded.entity_id, "
                "entity_revision = excluded.entity_revision, "
                "resource_id = excluded.resource_id, "
                "result_json = excluded.result_json, "
                "expires_at = excluded.expires_at"
            ),
            {
                "ak": record.actor_kind,
                "aid": record.actor_id,
                "op": record.operation,
                "kh": record.key_sha256,
                "fp": record.fingerprint,
                "etype": record.entity_type,
                "eid": record.entity_id,
                "erev": record.entity_revision,
                "rid": record.resource_id,
                "res": json.dumps(record.result),
                "exp": record.expires_at,
            },
        )

    def purge_expired(self, conn: Connection, *, now: float, limit: int = 25) -> int:
        res = conn.execute(
            text(
                "DELETE FROM idempotency_records WHERE rowid IN ("
                "  SELECT rowid FROM idempotency_records WHERE expires_at <= :ts LIMIT :lim"
                ")"
            ),
            {"ts": now, "lim": limit},
        )
        return int(res.rowcount or 0)


class SqliteAuditStore:
    def append(self, conn: Connection, event: AuditEvent) -> None:
        conn.execute(
            text(
                "INSERT INTO audit_events "
                "(event_id, occurred_at, operation, actor_id, actor_kind, credential_id, "
                "sponsor_id, request_id, entity_type, entity_id, entity_revision, "
                "summary_json, proposal_id) "
                "VALUES (:eid, :ts, :op, :aid, :akind, :cid, :sid, :rid, :etype, :entity, "
                ":rev, :summary, :pid)"
            ),
            {
                "eid": event.event_id,
                "ts": event.occurred_at,
                "op": event.operation,
                "aid": event.actor_id,
                "akind": event.actor_kind,
                "cid": event.credential_id,
                "sid": event.sponsor_id,
                "rid": event.request_id,
                "etype": event.entity_type,
                "entity": event.entity_id,
                "rev": event.entity_revision,
                "summary": json.dumps(event.summary),
                "pid": event.proposal_id,
            },
        )


def list_audit_events(engine: Engine, *, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
    bounded_limit = max(1, min(limit, 100))
    bounded_offset = max(0, offset)
    with engine.connect() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT seq, event_id, occurred_at, operation, actor_id, actor_kind, "
                    "credential_id, sponsor_id, request_id, entity_type, entity_id, "
                    "entity_revision, summary_json, proposal_id "
                    "FROM audit_events ORDER BY seq DESC LIMIT :lim OFFSET :off"
                ),
                {"lim": bounded_limit, "off": bounded_offset},
            )
            .mappings()
            .all()
        )
    return [
        {
            "seq": int(r["seq"]),
            "event_id": str(r["event_id"]),
            "occurred_at": float(r["occurred_at"]),
            "operation": str(r["operation"]),
            "actor_id": str(r["actor_id"]),
            "actor_kind": str(r["actor_kind"]),
            "credential_id": r["credential_id"],
            "sponsor_id": r["sponsor_id"],
            "request_id": str(r["request_id"]),
            "entity_type": str(r["entity_type"]),
            "entity_id": str(r["entity_id"]),
            "entity_revision": r["entity_revision"],
            "summary": json.loads(str(r["summary_json"])),
            "proposal_id": r["proposal_id"],
        }
        for r in rows
    ]


def purge_expired_idempotency(engine: Engine, *, now: float | None = None, limit: int = 200) -> int:
    ts = time.time() if now is None else now
    with engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
        res = conn.execute(
            text(
                "DELETE FROM idempotency_records WHERE rowid IN ("
                "  SELECT rowid FROM idempotency_records WHERE expires_at <= :ts LIMIT :lim"
                ")"
            ),
            {"ts": ts, "lim": limit},
        )
        return int(res.rowcount or 0)
