"""Verify one private asset membership per lease. Schedule ticks inside the instance."""

import time
from collections.abc import Callable
from pathlib import Path

from joinery.assets import Assets
from joinery.auth import require_resource_access, require_scopes
from joinery.contracts.actor import Actor
from joinery.errors import AppError
from joinery.jobs import Job, Queue
from sqlalchemy import Connection, Engine, text

from .app import ROLE_SCOPES
from .proposal_store import resolve_principal


class AssetWorker:
    def __init__(self, engine: Engine, root: Path, *, clock: Callable[[], float] = time.time):
        self.assets = Assets(root)
        self.queue = Queue(engine, self.authorize, clock=clock)

    @staticmethod
    def authorize(c: Connection, job: Job, now: float) -> bool:
        kind, _, principal = job.principal.partition(":")
        if job.kind != "assets.verify" or not isinstance(job.payload.get("ref"), str):
            return False
        try:
            actor = resolve_principal(c, kind, principal, job.credential, now, ROLE_SCOPES)
            require_scopes(actor, ("items:read",))
            require_resource_access(actor, job.resource)
        except AppError:
            return False
        return bool(
            c.scalar(
                text("""SELECT 1 FROM joinery_assets WHERE resource=:resource
                                  AND ref=:ref AND variant='master'"""),
                dict(resource=job.resource, ref=job.payload["ref"]),
            )
        )

    def submit(self, c: Connection, actor: Actor, resource: str, ref: str) -> str:
        require_scopes(actor, ("items:read",))
        require_resource_access(actor, resource)
        return self.queue.enqueue(c, actor, resource, "assets.verify", {"ref": ref})

    def tick(self) -> bool:
        """Return true only for a successful authorized verification."""
        job = self.queue.claim()
        if job is None:
            return False
        with self.queue.engine.connect().execution_options(joinery_begin="DEFERRED") as c:
            digests = list(
                c.scalars(
                    text("""SELECT digest FROM joinery_assets
                    WHERE ref=:ref AND resource=:resource"""),
                    dict(ref=job.payload["ref"], resource=job.resource),
                )
            )
        try:
            for digest in digests:
                self.assets.read(digest)
        except (ValueError, OSError):
            return self.queue.complete(job, None)
        return self.queue.complete(job, (lambda c: None) if digests else None)
