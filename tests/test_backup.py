import io
import zipfile

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from reference_app.operator import archive
from test_j3b_final_acceptance import DEV_COOKIE, ORIGIN, _claim, create_app


def test_restore(tmp_path):
    root = tmp_path / "original"
    output = tmp_path / "private.zip"
    target = tmp_path / "new"
    app = create_app(root, cookie_config=DEV_COOKIE)
    with TestClient(app) as owner:
        h = {"Origin": ORIGIN, "X-CSRF-Token": _claim(owner, root)}
        cid = owner.post("/api/v1/collections", headers=h, json={"title": "Keep"}).json()["id"]
        agent = owner.post("/api/v1/agents", headers=h, json={"name": "Test"}).json()["id"]
        path = f"/api/v1/agents/{agent}/credentials"
        old = owner.post(path, headers=h, json={}).json()["token"]
        media = io.BytesIO()
        Image.new("RGB", (16, 16)).save(media, "PNG")
        ref = owner.post(
            f"/api/v1/collections/{cid}/images", headers=h, content=media.getvalue()
        ).json()["id"]
        archive.backup(app.state.engine, root, output)
        assert (
            TestClient(app)
            .get("/api/v1/items", headers={"Authorization": f"Bearer {old}"})
            .status_code
            == 200
        )
        session = owner.cookies.get("reference_app_session")
    assert old.encode() not in output.read_bytes()
    for key in ("../evil", "media/bad", "database"):
        bad = tmp_path / "bad.zip"
        with zipfile.ZipFile(output) as src, zipfile.ZipFile(bad, "w") as dst:
            for name in src.namelist():
                if name != key:
                    dst.writestr(name, src.read(name))
            dst.writestr(key, b"bad")
        with pytest.raises(ValueError):
            archive.restore(bad, target)
        assert not target.exists()
    for phase in ("before", "after"):

        def fail(stage):
            if stage == phase:
                raise RuntimeError("interrupted")

        with pytest.raises(RuntimeError, match="interrupted"):
            archive.restore(output, target, fault=fail)
        assert target.exists() == (phase == "after")
    with pytest.raises(FileExistsError):
        archive.restore(output, target)
    restored = create_app(target, cookie_config=DEV_COOKIE)
    with TestClient(restored) as owner:
        assert (
            owner.get(
                "/api/v1/auth/me", headers={"Cookie": f"reference_app_session={session}"}
            ).status_code
            == 401
        )
        assert (
            owner.get("/api/v1/items", headers={"Authorization": f"Bearer {old}"}).status_code
            == 401
        )
        login = owner.post(
            "/api/v1/auth/login",
            headers={"Origin": ORIGIN},
            json={"username": "owner", "password": "correct-horse-battery"},
        )
        h = {"Origin": ORIGIN, "X-CSRF-Token": login.json()["csrf_token"]}
        new = owner.post(path, headers=h, json={}).json()["token"]
        ac = TestClient(restored)
        auth = {"Authorization": f"Bearer {new}"}
        assert ac.get("/api/v1/search?q=Keep", headers=auth).json()["items"][0]["entity_id"] == cid
        assert ac.get(f"/api/v1/images/{ref}/master", headers=auth).status_code == 200


def test_snapshot_survives_collection_and_source_rollback(tmp_path, monkeypatch):
    import os

    from joinery.assets import Assets
    from joinery.backup import Archive
    from joinery.db.engine import WRITE_OPTIONS

    root = tmp_path / "active"
    app = create_app(root, cookie_config=DEV_COOKIE)
    store = Assets(root)
    out = tmp_path / "snapshot.zip"
    with TestClient(app) as owner:
        h = {"Origin": ORIGIN, "X-CSRF-Token": _claim(owner, root)}
        cid = owner.post("/api/v1/collections", headers=h, json={"title": "original"}).json()["id"]
        e = app.state.engine.execution_options(**WRITE_OPTIONS)
        with e.begin() as c:
            ref = store.attach(c, cid, {"master": b"preserved"}, "fixture")
        original = Archive._prepare

        def collect_after_pin(self, db):
            with e.begin() as c:
                c.exec_driver_sql("DELETE FROM joinery_assets")
                c.exec_driver_sql("UPDATE collections SET title='newer'")
            for p in store.directory.iterdir():
                os.utime(p, (0, 0))
            with e.begin() as c:
                assert len(store.collect(c, dry_run=False)) == 1
            return original(self, db)

        with monkeypatch.context() as mp:
            mp.setattr(Archive, "_prepare", collect_after_pin)
            archive.backup(e, root, out)
        archive.restore(out, tmp_path / "copy")
        assert owner.get("/api/v1/collections").json()["items"][0]["title"] == "newer"
    copy = create_app(tmp_path / "copy", cookie_config=DEV_COOKIE)
    with TestClient(copy) as restored:
        restored.post(
            "/api/v1/auth/login",
            headers={"Origin": ORIGIN},
            json={"username": "owner", "password": "correct-horse-battery"},
        ).raise_for_status()
        assert restored.get("/api/v1/collections").json()["items"][0]["title"] == "original"
        assert restored.get(f"/api/v1/images/{ref}/master").content == b"preserved"
    with TestClient(create_app(root, cookie_config=DEV_COOKIE)) as rolled_back:
        rolled_back.post(
            "/api/v1/auth/login",
            headers={"Origin": ORIGIN},
            json={"username": "owner", "password": "correct-horse-battery"},
        ).raise_for_status()
        assert rolled_back.get("/api/v1/collections").json()["items"][0]["title"] == "newer"


def test_backup_failures_preserve_source(tmp_path, monkeypatch):
    from joinery import backup
    from joinery.assets import Assets

    root = tmp_path / "live"
    out = tmp_path / "copy.zip"
    app = create_app(root, cookie_config=DEV_COOKIE)
    with TestClient(app) as owner:
        h = {"Origin": ORIGIN, "X-CSRF-Token": _claim(owner, root)}
        cid = owner.post("/api/v1/collections", headers=h, json={"title": "keep"}).json()["id"]
        with monkeypatch.context() as mp:

            def fail(*args):
                raise OSError(28, "disk full")

            mp.setattr(backup, "snapshot_sqlite_database", fail)
            with pytest.raises(OSError):
                archive.backup(app.state.engine, root, out)
        assert not out.exists()
        store = Assets(root)
        with app.state.engine.begin() as c:
            store.attach(c, cid, {"master": b"original"}, "test")
            c.exec_driver_sql("UPDATE joinery_assets SET size=1")
        with pytest.raises(ValueError):
            archive.verify(root / "db" / "reference.sqlite3", store)
        with pytest.raises(ValueError):
            archive.backup(app.state.engine, root, out)
        assert not out.exists()
        assert owner.get("/api/v1/collections").json()["items"][0]["id"] == cid


@pytest.mark.parametrize(
    "damage",
    [
        "wrong-app",
        "wrong-schema",
        "missing-blob",
        "bad-blob",
        "bad-size",
        "compressed",
        "truncated",
    ],
)
def test_restore_manifest(tmp_path, damage):
    import json

    from joinery.assets import Assets

    root = tmp_path / "live"
    target = tmp_path / "new"
    out = tmp_path / "valid.zip"
    bad = tmp_path / "bad.zip"
    app = create_app(root, cookie_config=DEV_COOKIE)
    with TestClient(app):
        with app.state.engine.begin() as c:
            c.exec_driver_sql("INSERT INTO collections(id,title) VALUES ('c','keep')")
            Assets(root).attach(c, "c", {"master": b"original"}, "test")
        archive.backup(app.state.engine, root, out)
    with zipfile.ZipFile(out) as z:
        entries = {k: z.read(k) for k in z.namelist()}
    manifest = json.loads(entries["manifest.json"])
    digest = next(iter(manifest["media"]))
    key = "media/" + digest
    if damage == "wrong-app":
        manifest["app"] = "other"
    if damage == "wrong-schema":
        manifest["revision"] = "future"
    if damage == "missing-blob":
        del entries[key]
    if damage == "bad-blob":
        entries[key] = b"tampered"
    if damage == "bad-size":
        manifest["media"][digest] = 1
    entries["manifest.json"] = json.dumps(manifest).encode()
    if damage == "truncated":
        del entries["database"]
    with zipfile.ZipFile(
        bad, "w", compression=zipfile.ZIP_DEFLATED if damage == "compressed" else zipfile.ZIP_STORED
    ) as z:
        for name, data in entries.items():
            z.writestr(name, data)
    with pytest.raises(ValueError):
        archive.restore(bad, target)
    assert not target.exists()
    archive.restore(out, target)
    archive.verify(target / "db" / "reference.sqlite3", Assets(target))
