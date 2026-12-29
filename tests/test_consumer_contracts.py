"""Small offline compatibility probes against pre-existing consumer formats."""

import json
import sqlite3
from dataclasses import asdict
from hashlib import sha256
from zipfile import ZipFile

from joinery import auth
from joinery.assets import Assets
from joinery.auth.agent_tokens import agent_token_matches, hash_agent_secret
from joinery.auth.sessions import generate_session_tokens
from joinery.backup import Archive
from joinery.commands import IdempotencyRecord
from joinery.commands.idempotency import hash_idempotency_key, request_fingerprint
from joinery.contracts.actor import Actor, ActorKind
from joinery.db.engine import WRITE_OPTIONS, create_db_engine
from joinery.jobs import Queue


def test_existing_credential_and_replay_values():
    # Direct module imports in embedded builds and package exports in installed builds.
    digest = "dfe7ed3dca6c04829b439d6eef708640eb84e7618700f5663f089926b1fb99fe"
    assert hash_agent_secret("synthetic-secret") == digest
    assert agent_token_matches(digest, "synthetic-secret")
    assert auth.hash_session_token("synthetic-secret") == digest
    session = generate_session_tokens()
    assert session.token_sha256 == auth.hash_session_token(session.raw_token)
    assert auth.csrf_matches(session.csrf_token, session.csrf_token)
    # The embedded caller validates its own visible-ASCII key before hashing.
    key = hash_idempotency_key("synthetic/key/1")
    assert key == "f5f3fa4a16fe8d15bf4cce8c6940881437e434d011b981c1b4ca344c9cd7af18"
    fingerprint = request_fingerprint(
        operation="synthetic.create", payload={"name": "Résumé", "count": 2}
    )
    assert fingerprint == "001bc28234f098931b000ee67c01d95f50165d50dc6271bc7082e29c6d4ad566"


def test_persisted_receipt_round_trip():
    # The installed consumer persists asdict(record) and later unpacks the JSON.
    stored = dict(
        actor_kind="agent",
        actor_id="a",
        operation="add",
        key_sha256="1" * 64,
        fingerprint="2" * 64,
        entity_type="item",
        entity_id="i",
        entity_revision=None,
        resource_id="r",
        result={"id": "i"},
        expires_at=1234.0,
    )
    assert asdict(IdempotencyRecord(**json.loads(json.dumps(stored)))) == stored


def test_consumer_owned_tables_and_archive(tmp_path):
    # Intentionally independent of Joinery SCHEMA constants and reference migrations.
    root = tmp_path / "data"
    engine = create_db_engine(root / "db/reference.sqlite3")
    assets = Assets(root)
    actor = Actor("a", ActorKind.AGENT, credential_id="c", resource_grants=frozenset({"p", "b"}))
    data = b"synthetic private content"
    digest = sha256(data).hexdigest()

    def authorized(conn, job, now):
        return (job.principal, job.credential, job.resource, job.payload) == (
            "agent:a",
            "c",
            "b",
            {"pin": "p"},
        )

    def clean(db):
        db.execute("DELETE FROM joinery_jobs")

    queue = Queue(engine, authorized)
    archive = Archive("fixture", "c001", clean)
    output = tmp_path / "snapshot.zip"
    try:
        with engine.execution_options(**WRITE_OPTIONS).begin() as c:
            c.exec_driver_sql("CREATE TABLE alembic_version(version_num TEXT PRIMARY KEY)")
            c.exec_driver_sql("INSERT INTO alembic_version VALUES ('c001')")
            c.exec_driver_sql("CREATE TABLE pins(id TEXT PRIMARY KEY)")
            c.exec_driver_sql("INSERT INTO pins VALUES ('p')")
            c.exec_driver_sql("""CREATE TABLE joinery_assets(
                ref TEXT, variant TEXT, resource TEXT REFERENCES pins, digest TEXT,
                size INTEGER, provenance TEXT, PRIMARY KEY(ref,variant))""")
            c.exec_driver_sql("""CREATE TABLE joinery_jobs(
                id TEXT PRIMARY KEY, kind TEXT NOT NULL, payload TEXT NOT NULL,
                principal TEXT NOT NULL, credential TEXT, resource TEXT NOT NULL,
                status TEXT NOT NULL, attempt INTEGER NOT NULL DEFAULT 0,
                due REAL NOT NULL, ticket TEXT)""")
            ref = assets.attach(c, "p", {"small-v1": data}, "upload")
            queue.enqueue(c, actor, "b", "verify", {"pin": "p"})
        job = queue.claim()
        assert job and job.kind == "verify"
        with engine.connect() as c:
            assert (
                c.exec_driver_sql(
                    "SELECT digest FROM joinery_assets WHERE resource=?", (job.payload["pin"],)
                ).scalar_one()
                == digest
            )
            assert assets.resolve(c, actor, ref, "small-v1") == (data, "upload")
        archive.backup(engine, root, output)
        assert queue.complete(job, lambda conn: None)
    finally:
        engine.dispose()

    with ZipFile(output) as z:
        assert set(z.namelist()) == {"manifest.json", "database", "media/" + digest}
        manifest = json.loads(z.read("manifest.json"))
        assert manifest["version"] == 1 and manifest["media"] == {digest: len(data)}
    dest = tmp_path / "restored"
    archive.restore(output, dest)
    dbpath = dest / "db/reference.sqlite3"
    archive.verify(dbpath, Assets(dest))
    assert (dest / "assets/blobs/sha256" / digest).read_bytes() == data
    db = sqlite3.connect(dbpath)
    try:
        assert db.execute("SELECT count(*) FROM joinery_jobs").fetchone() == (0,)
        assert db.execute("SELECT ref FROM joinery_assets").fetchone() == (ref,)
    finally:
        db.close()
