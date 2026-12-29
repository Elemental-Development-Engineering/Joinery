"""Immutable blobs and opaque, independently authorized attachment references."""

from __future__ import annotations

import hashlib
import os
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import Connection, text

from joinery.contracts.actor import Actor
from joinery.db.engine import make_private_dirs
from joinery.fs import fsync_dir, read_small_file, sibling_temp

SCHEMA = """CREATE TABLE joinery_assets (
    ref TEXT NOT NULL, variant TEXT NOT NULL, resource TEXT NOT NULL,
    digest TEXT NOT NULL, size INTEGER NOT NULL, provenance TEXT NOT NULL,
    PRIMARY KEY(ref,variant))"""
MAX_BLOB = 32 * 1024**2


@dataclass(frozen=True)
class Assets:
    root: Path
    quota: int = 1024**3

    @property
    def directory(self) -> Path:
        path = self.root
        for name in ("assets", "blobs", "sha256"):
            path = path / name
            if path.is_symlink():
                raise ValueError("Invalid asset directory")
        return path

    def path(self, digest: str) -> Path:
        if not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError("Invalid digest")
        return self.directory / digest

    def read(self, digest: str) -> bytes:
        data = read_small_file(self.path(digest), MAX_BLOB)
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("Corrupt blob")
        return data

    def attach(
        self, c: Connection, resource: str, variants: dict[str, bytes], provenance: str
    ) -> str:
        """Caller owns WRITE_OPTIONS transaction and resource policy. Charge logical bytes."""
        if not variants or len(variants) > 8 or len(provenance) > 1024:
            raise ValueError("Invalid asset")
        used = c.scalar(text("SELECT coalesce(sum(size),0) FROM joinery_assets"))
        if used + sum(map(len, variants.values())) > self.quota:
            raise OverflowError("Asset quota reached")
        ref = uuid.uuid4().hex
        make_private_dirs(self.directory)
        for name, data in variants.items():
            if not data or len(data) > MAX_BLOB or len(name) > 32:
                raise ValueError("Invalid variant")
            digest = hashlib.sha256(data).hexdigest()
            path = self.path(digest)
            if path.exists():
                self.read(digest)
            else:
                with sibling_temp(path) as (tmp, file):
                    file.write(data)
                    file.flush()
                    os.fsync(file.fileno())
                    os.link(tmp, path)
                    fsync_dir(path.parent)
            c.execute(
                text("""INSERT INTO joinery_assets(ref,variant,resource,digest,size,provenance)
              VALUES (:ref,:variant,:resource,:digest,:size,:source)"""),
                dict(
                    ref=ref,
                    variant=name,
                    resource=resource,
                    digest=digest,
                    size=len(data),
                    source=provenance,
                ),
            )
        return ref

    def resolve(self, c: Connection, actor: Actor, ref: str, variant: str) -> tuple[bytes, str]:
        """After scope enforcement, hide unknown and inaccessible memberships equally."""
        row = c.execute(
            text("""SELECT resource,digest,provenance FROM joinery_assets
          WHERE ref=:ref AND variant=:v"""),
            dict(ref=ref, v=variant),
        ).first()
        if not row or not actor.can_access_resource(row.resource):
            raise FileNotFoundError
        return self.read(row.digest), row.provenance

    def collect(self, c: Connection, *, grace: int = 86400, dry_run: bool = True) -> list[str]:
        """Run under BEGIN IMMEDIATE, separately from membership deletion."""
        if grace < 1 or c.get_execution_options().get("joinery_begin") != "IMMEDIATE":
            raise ValueError("GC needs grace period and writer lock")
        live = set(c.scalars(text("SELECT digest FROM joinery_assets")))
        cutoff = time.time() - grace
        found = []
        for p in self.directory.glob("*"):
            if p.name in live or not re.fullmatch("[0-9a-f]{64}", p.name):
                continue
            if not p.is_symlink() and p.is_file() and p.stat().st_mtime < cutoff:
                found.append(p.name)
                if not dry_run:
                    p.unlink()
        return sorted(found)
