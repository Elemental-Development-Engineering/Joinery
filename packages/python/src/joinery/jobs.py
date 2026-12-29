"""Durable queue. Consumers install SCHEMA in their migration and own authorization."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Connection, Engine, text

from joinery.contracts.actor import Actor
from joinery.db.engine import WRITE_OPTIONS

SCHEMA = """CREATE TABLE joinery_jobs(
 id TEXT PRIMARY KEY, kind TEXT NOT NULL, payload TEXT NOT NULL,
 principal TEXT NOT NULL, credential TEXT, resource TEXT NOT NULL,
 status TEXT NOT NULL, attempt INTEGER NOT NULL DEFAULT 0,
 due REAL NOT NULL, ticket TEXT)"""


@dataclass(frozen=True)
class Job:
    id: str
    kind: str
    payload: dict[str, Any]
    principal: str
    credential: str | None
    resource: str
    attempt: int
    ticket: str


Authorize = Callable[[Connection, Job, float], bool]


class Queue:
    """Handlers must tolerate duplicate work. Only publish through complete()."""

    def __init__(
        self,
        engine: Engine,
        authorize: Authorize,
        *,
        capacity: int = 256,
        lease: int = 60,
        attempts: int = 3,
        clock: Callable[[], float] = time.time,
    ):
        if min(capacity, lease, attempts) < 1:
            raise ValueError("Invalid queue limits")
        self.engine = engine.execution_options(**WRITE_OPTIONS)
        self.authorize = authorize
        self.capacity = capacity
        self.lease = lease
        self.attempts = attempts
        self.clock = clock

    def enqueue(
        self, conn: Connection, actor: Actor, resource: str, kind: str, payload: dict[str, Any]
    ) -> str:
        """Call inside the submitting command transaction, after authorization."""
        data = json.dumps(payload, allow_nan=False)
        if len(data) > 16384 or len(kind) > 64 or not actor.can_access_resource(resource):
            raise ValueError("Invalid job")
        jid = uuid.uuid4().hex
        row = conn.execute(
            text("""INSERT INTO joinery_jobs
        (id,kind,payload,principal,credential,resource,status,due)
        SELECT :id,:kind,:data,:owner,:credential,:resource,'queued',:due
        WHERE (SELECT count(*) FROM joinery_jobs WHERE status IN ('queued','running'))<:cap"""),
            dict(
                id=jid,
                kind=kind,
                data=data,
                owner=f"{actor.kind.value}:{actor.id}",
                credential=actor.credential_id,
                resource=resource,
                due=self.clock(),
                cap=self.capacity,
            ),
        )
        if not row.rowcount:
            raise OverflowError("Queue full")
        return jid

    def claim(self) -> Job | None:
        with self.engine.begin() as c:
            now = self.clock()
            c.execute(
                text("""UPDATE joinery_jobs SET status='failed',ticket=NULL
            WHERE status='running' AND due<=:now AND attempt>=:max"""),
                {"now": now, "max": self.attempts},
            )
            row = (
                c.execute(
                    text("""SELECT * FROM joinery_jobs WHERE status IN ('queued','running')
                AND due<=:now ORDER BY due,id LIMIT 1"""),
                    {"now": now},
                )
                .mappings()
                .first()
            )
            if row is None:
                return None
            job = Job(
                row["id"],
                row["kind"],
                json.loads(row["payload"]),
                row["principal"],
                row["credential"],
                row["resource"],
                row["attempt"] + 1,
                uuid.uuid4().hex,
            )
            approved = self.authorize(c, job, now)
            c.execute(
                text("""UPDATE joinery_jobs SET attempt=:attempt,ticket=:ticket,
                due=:due,status=:status WHERE id=:id"""),
                dict(
                    id=job.id,
                    attempt=job.attempt,
                    ticket=job.ticket if approved else None,
                    due=now + self.lease,
                    status="running" if approved else "cancelled",
                ),
            )
            return job if approved else None

    def cancel(self, conn: Connection, jid: str, actor: Actor) -> bool:
        """The submitting actor can cancel their own active job."""
        r = conn.execute(
            text("""UPDATE joinery_jobs SET status='cancelled',ticket=NULL
        WHERE id=:id AND principal=:owner AND credential IS :cred
        AND status IN ('queued','running')"""),
            dict(id=jid, owner=f"{actor.kind.value}:{actor.id}", cred=actor.credential_id),
        )
        return bool(r.rowcount)

    def complete(self, job: Job, publish: Callable[[Connection], None] | None) -> bool:
        """None indicates a retryable failure. Never store raw exception text."""
        with self.engine.begin() as c:
            now = self.clock()
            params = {"id": job.id, "ticket": job.ticket, "now": now}
            row = (
                c.execute(
                    text("""SELECT * FROM joinery_jobs WHERE id=:id AND ticket=:ticket
                    AND status='running' AND due>:now"""),
                    params,
                )
                .mappings()
                .first()
            )
            if row is None or (
                job.principal,
                job.credential,
                job.resource,
                job.kind,
                job.payload,
                job.attempt,
            ) != (
                row["principal"],
                row["credential"],
                row["resource"],
                row["kind"],
                json.loads(row["payload"]),
                row["attempt"],
            ):
                return False
            if not self.authorize(c, job, now):
                status = "cancelled"
            elif publish is not None:
                publish(c)
                status = "done"
            else:
                status = "failed" if job.attempt >= self.attempts else "queued"
            c.execute(
                text("""UPDATE joinery_jobs SET status=:status,ticket=NULL,due=:due
                WHERE id=:id"""),
                dict(status=status, due=now + 2 ** min(job.attempt, 10), id=job.id),
            )
            return status == "done"
