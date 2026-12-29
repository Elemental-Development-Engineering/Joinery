"""Private, stored ZIP snapshots. Only restore trusted operator backups."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import time
import zipfile
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import Engine

from joinery.assets import MAX_BLOB, Assets
from joinery.db.engine import WRITE_OPTIONS, make_private_dirs
from joinery.db.maintenance import assert_no_pending_maintenance
from joinery.db.migrations import snapshot_sqlite_database, verify_database_file
from joinery.fs import atomic_write_bytes, fsync_dir, sibling_temp
from joinery.lock import InstanceLock

MAX_DB = 512 * 1024**2
MAX_TOTAL = 2 * 1024**3


@dataclass(frozen=True)
class Archive:
    app: str
    revision: str
    clean: Callable[[sqlite3.Connection], None]

    def verify(self, db: Path, assets: Assets) -> None:
        """Check schema, SQLite integrity, membership sizes and each referenced blob."""
        assert_no_pending_maintenance(assets.root)
        if verify_database_file(db) != (self.revision,):
            raise ValueError("Unsupported schema")
        with closing(sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)) as c:
            c.execute("PRAGMA trusted_schema=OFF")
            for digest, size in c.execute("SELECT DISTINCT digest,size FROM joinery_assets"):
                if len(assets.read(digest)) != size:
                    raise ValueError("Asset length mismatch")

    def _prepare(self, db: Path) -> dict[str, int]:
        if verify_database_file(db) != (self.revision,):
            raise ValueError("Unsupported schema")
        with closing(sqlite3.connect(db)) as c:
            c.execute("PRAGMA trusted_schema=OFF")
            c.execute("PRAGMA secure_delete=ON")
            c.execute("PRAGMA foreign_keys=ON")
            c.execute("PRAGMA journal_mode=DELETE")
            self.clean(c)
            c.commit()
            c.execute("VACUUM")
            blobs: dict[str, int] = {}
            for digest, size in c.execute("SELECT DISTINCT digest,size FROM joinery_assets"):
                if (
                    not isinstance(size, int)
                    or not 0 < size <= MAX_BLOB
                    or blobs.setdefault(digest, size) != size
                ):
                    raise ValueError("Inconsistent media sizes")
        if verify_database_file(db) != (self.revision,):
            raise ValueError("Invalid snapshot")
        return blobs

    def backup(self, engine: Engine, root: Path, output: Path) -> None:
        """Reserve the application writer, then pin immutable blobs for the snapshot."""
        assert_no_pending_maintenance(root)
        source = Assets(root)
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            stage = Path(tmp)
            with engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
                if engine.url.database is None:
                    raise ValueError("Expected SQLite file")
                db = snapshot_sqlite_database(Path(engine.url.database), stage)
                for digest in conn.exec_driver_sql(
                    "SELECT DISTINCT digest FROM joinery_assets"
                ).scalars():
                    path = source.path(digest)
                    if path.is_symlink() or not path.is_file():
                        raise ValueError("Missing asset")
                    os.link(path, stage / digest, follow_symlinks=False)
            blobs = self._prepare(db)
            if db.stat().st_size > MAX_DB or len(blobs) > 20000:
                raise ValueError("Snapshot too large")
            with sibling_temp(output) as (temp, handle):
                with zipfile.ZipFile(handle, "w", strict_timestamps=False) as z:
                    total = db.stat().st_size
                    z.write(db, "database")
                    for digest in sorted(blobs):
                        path = stage / digest
                        total += path.stat().st_size
                        if (
                            total > MAX_TOTAL
                            or path.stat().st_size != blobs[digest]
                            or _hash(path) != digest
                        ):
                            raise ValueError("Invalid or oversized media")
                        z.write(path, "media/" + digest)
                    z.writestr(
                        "manifest.json",
                        json.dumps(
                            dict(
                                version=1,
                                app=self.app,
                                revision=self.revision,
                                created=int(time.time()),
                                database=_hash(db),
                                media=dict(sorted(blobs.items())),
                            )
                        ),
                    )
                handle.flush()
                os.fsync(handle.fileno())
                os.link(temp, output)
                fsync_dir(output.parent)

    def restore(
        self, archive: Path, destination: Path, *, fault: Callable[[str], None] = lambda _: None
    ) -> None:
        parent = destination.parent
        with (
            InstanceLock(parent, holder="restore", filename="restore.lock"),
            tempfile.TemporaryDirectory(dir=parent) as tmp,
        ):
            stage = Path(tmp)
            if destination.exists() or destination.is_symlink():
                raise FileExistsError(destination)
            db = stage / "db" / "reference.sqlite3"
            make_private_dirs(db.parent)
            with zipfile.ZipFile(archive) as z:
                infos = z.infolist()
                names = set(z.namelist())
                if (
                    not {"database", "manifest.json"} <= names
                    or len(names) != len(infos)
                    or len(names) > 20002
                    or sum(i.file_size for i in infos) > MAX_TOTAL + 2**21
                    or any(
                        i.compress_type != zipfile.ZIP_STORED
                        or i.flag_bits & 1
                        or i.file_size != i.compress_size
                        for i in infos
                    )
                ):
                    raise ValueError("Unsafe archive")
                if (
                    z.getinfo("manifest.json").file_size > 2**21
                    or z.getinfo("database").file_size > MAX_DB
                ):
                    raise ValueError("Oversized archive")
                m = json.loads(z.read("manifest.json"))
                if (
                    not isinstance(m, dict)
                    or not isinstance(m.get("media"), dict)
                    or not {"version", "app", "revision", "database"} <= m.keys()
                    or m["version"] != 1
                    or m["app"] != self.app
                    or m["revision"] != self.revision
                    or names != {"database", "manifest.json", *("media/" + d for d in m["media"])}
                ):
                    raise ValueError("Unexpected archive contents")
                atomic_write_bytes(db, z.read("database"))
                if _hash(db) != m["database"] or self._prepare(db) != m["media"]:
                    raise ValueError("Invalid database or media manifest")
                assets = Assets(stage)
                make_private_dirs(assets.directory)
                for digest, size in m["media"].items():
                    path = assets.path(digest)
                    name = "media/" + digest
                    if size != z.getinfo(name).file_size or size > MAX_BLOB:
                        raise ValueError("Invalid asset size")
                    atomic_write_bytes(path, z.read(name))
                    assets.read(digest)
            with db.open("rb") as f:
                os.fsync(f.fileno())
            fsync_dir(db.parent)
            fsync_dir(stage)
            fault("before")
            if destination.exists() or destination.is_symlink():
                raise FileExistsError(destination)
            os.rename(stage, destination)
            fsync_dir(parent)
            fault("after")


def _hash(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()
