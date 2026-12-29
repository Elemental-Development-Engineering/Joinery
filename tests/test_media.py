import io
import os

import pytest
from fastapi.testclient import TestClient
from joinery.assets import Assets
from joinery.db.engine import WRITE_OPTIONS
from joinery.images import normalize
from PIL import Image
from sqlalchemy import text
from test_j3b_final_acceptance import DEV_COOKIE, ORIGIN, _claim, create_app


def test_media(tmp_path):
    src = io.BytesIO()
    meta = Image.Exif()
    meta[270] = "private"
    Image.new("RGB", (1500, 400), "blue").save(src, "JPEG", exif=meta)
    raw = src.getvalue()
    app = create_app(tmp_path, cookie_config=DEV_COOKIE)
    with TestClient(app) as owner:
        h = {"Origin": ORIGIN, "X-CSRF-Token": _claim(owner, tmp_path)}
        refs = []
        for title in ("first", "second"):
            cid = owner.post("/api/v1/collections", headers=h, json={"title": title}).json()["id"]
            path = f"/api/v1/collections/{cid}/images"
            r = owner.post(path, headers=h, content=raw)
            assert r.status_code == 201, r.text
            refs.append(r.json()["id"])
        assert refs[0] != refs[1]
        assert owner.post(path, headers=h, content=b"invalid").status_code == 422
        store = Assets(tmp_path)
        assert len(list(store.directory.iterdir())) == 3
        agent = owner.post(
            "/api/v1/agents",
            headers=h,
            json={"name": "Agent", "scopes": ["items:read"], "resource_grants": [cid]},
        ).json()["id"]
        token = owner.post(f"/api/v1/agents/{agent}/credentials", headers=h, json={}).json()[
            "token"
        ]
        ac = TestClient(app)
        auth = {"Authorization": f"Bearer {token}"}
        for ref in [refs[0], "unknown"]:
            assert ac.get(f"/api/v1/images/{ref}/master", headers=auth).status_code == 404
        for variant, width in [("master", 1500), ("small-v1", 320), ("large-v1", 1200)]:
            r = ac.get(f"/api/v1/images/{refs[1]}/{variant}", headers=auth)
            assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
            with Image.open(io.BytesIO(r.content)) as img:
                assert img.width == width and not img.getexif()
        e = app.state.engine.execution_options(**WRITE_OPTIONS)
        with e.begin() as c:
            with pytest.raises(OverflowError):
                Assets(tmp_path, 1).attach(c, cid, normalize([raw]), "upload")
            c.execute(text("DELETE FROM joinery_assets"))
        with e.begin() as c:
            assert not store.collect(c)
            for p in store.directory.iterdir():
                os.utime(p, (0, 0))
            assert len(store.collect(c)) == 3
            assert len(store.collect(c, dry_run=False)) == 3


@pytest.mark.parametrize("chunk", [b"VP8 ", b"VP8L", b"VP8X"])
def test_webp_size_checked_before_decoder(monkeypatch, chunk):
    from PIL import _webp

    def unexpected(*args):
        pytest.fail("WebP decoder ran before dimension check")

    monkeypatch.setattr(_webp, "WebPAnimDecoder", unexpected)
    if chunk == b"VP8 ":
        frame = bytes(3) + b"\x9d\x01\x2a" + (8000).to_bytes(2, "little") * 2
    elif chunk == b"VP8L":
        frame = b"\x2f" + (7999 | (7999 << 14)).to_bytes(4, "little")
    else:
        frame = bytes(4) + (7999).to_bytes(3, "little") * 2
    data = b"WEBP" + chunk + len(frame).to_bytes(4, "little") + frame
    with pytest.raises(ValueError, match="Unsupported dimensions"):
        normalize([b"RIFF" + len(data).to_bytes(4, "little") + data])


@pytest.mark.parametrize("options", [{}, {"lossless": True}, {"exif": b"Exif\x00\x00"}])
def test_webp_in_bounds(options):
    file = io.BytesIO()
    Image.new("RGB", (16, 16), "red").save(file, "WEBP", **options)
    assert normalize([file.getvalue()])["master"]


def test_overlong_edge_rejected_before_decode(monkeypatch):
    from PIL import ImageOps

    out = io.BytesIO()
    Image.new("RGB", (17000, 1)).save(out, "PNG")
    monkeypatch.setattr(
        ImageOps, "exif_transpose", lambda im: pytest.fail("Decoded overlong image")
    )
    with pytest.raises(ValueError, match="Unsupported dimensions"):
        normalize([out.getvalue()])


def test_upload_admission_precedes_buffering(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier, Event

    from reference_app import app as module

    app = create_app(tmp_path, cookie_config=DEV_COOKIE)
    with TestClient(app) as owner, ThreadPoolExecutor(max_workers=2) as pool:
        h = {"Origin": ORIGIN, "X-CSRF-Token": _claim(owner, tmp_path)}
        cid = owner.post("/api/v1/collections", headers=h, json={"title": "Allowed"}).json()["id"]
        path = f"/api/v1/collections/{cid}/images"
        started = Barrier(3, timeout=20)
        release = Event()
        reads = []
        read = module.read_bounded_body

        async def counted(receive, limit):
            if limit == module.MAX_UPLOAD:
                reads.append(limit)
            return await read(receive, limit)

        def block(chunks):
            started.wait()
            assert release.wait(20)
            raise ValueError("synthetic failure")

        monkeypatch.setattr(module, "read_bounded_body", counted)
        monkeypatch.setattr(module, "normalize", block)
        pending = [pool.submit(owner.post, path, headers=h, content=b"pending") for _ in range(2)]
        try:
            started.wait()
            assert owner.post(path, headers=h, content=b"excess").status_code == 429
            assert len(reads) == 2
            assert owner.get("/healthz").status_code == 200
        finally:
            release.set()
        assert [f.result().status_code for f in pending] == [422, 422]
        monkeypatch.setattr(module, "normalize", normalize)
        assert owner.post(path, headers=h, content=b"invalid").status_code == 422
