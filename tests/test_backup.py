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
