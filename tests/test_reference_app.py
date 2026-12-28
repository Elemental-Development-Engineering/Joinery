from __future__ import annotations

import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from joinery.db.engine import WRITE_OPTIONS
from joinery.lock import InstanceInUse
from sqlalchemy import text

REF_SRC = Path(__file__).resolve().parent.parent / "examples" / "reference-app" / "src"
REF_MIGRATIONS = (
    Path(__file__).resolve().parent.parent / "examples" / "reference-app" / "migrations"
)
if str(REF_SRC) not in sys.path:
    sys.path.insert(0, str(REF_SRC))

from reference_app.app import create_app  # noqa: E402


def test_health_ready_and_auth_negative_matrix(tmp_path: Path) -> None:
    # Missing token config fails closed.
    app_no_tok = create_app(tmp_path / "notok", api_token=None)
    with TestClient(app_no_tok) as client:
        r = client.get("/api/v1/collections", headers={"Authorization": "Bearer anything"})
        assert r.status_code == 401
        assert r.json()["error"]["code"] == "UNAUTHENTICATED"

    app = create_app(tmp_path / "data", api_token="secret-test-token")
    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 200
        ready = client.get("/readyz")
        assert ready.status_code == 200
        assert ready.json()["status"] == "ready"
        assert client.get("/").status_code == 200

        # Concurrent readiness probes remain healthy.
        with ThreadPoolExecutor(max_workers=6) as pool:
            statuses = list(pool.map(lambda _: client.get("/readyz").status_code, range(12)))
        assert statuses == [200] * 12

        # Anonymous GET and POST mutations fail closed.
        for path in ("/api/v1/collections", "/api/v1/items"):
            assert client.get(path).status_code == 401
        assert client.post("/api/v1/collections", json={"title": "x"}).status_code == 401
        assert (
            client.post("/api/v1/items", json={"collection_id": "c", "name": "n"}).status_code
            == 401
        )

        # Malformed headers & Unicode credentials rejected cleanly (no 500).
        bad_headers = [
            "Basic abc",
            "Bearer",
            "Bearer ",
            "Bearer a b",
            "Bearer wrong",
            "Bearer p\u00e9t\u00e9-\u2603",
        ]
        for hdr in bad_headers:
            try:
                res = client.get("/api/v1/collections", headers={"Authorization": hdr})
                assert res.status_code == 401
            except UnicodeEncodeError:
                # Some HTTP clients reject non-latin1 headers before reaching the app;
                # app-level _safe_bearer_match is also tested directly below.
                pass

        from reference_app.app import _safe_bearer_match

        assert not _safe_bearer_match("t\u00f3k\u00e9n", "secret-test-token")
        assert not _safe_bearer_match("\ud800", "secret-test-token")


def test_readiness_controlled_failures(tmp_path: Path) -> None:
    mig = tmp_path / "migrations"
    shutil.copytree(REF_MIGRATIONS, mig)
    app = create_app(tmp_path / "data", api_token="tok", migrations_dir=mig)
    with TestClient(app) as client:
        with patch("reference_app.app.check_storage_writable", return_value=False):
            r = client.get("/readyz")
            assert r.status_code == 503
            assert r.json()["checks"]["storage"] == "fail"

        with patch("reference_app.app.check_database_ready", return_value=False):
            r = client.get("/readyz")
            assert r.status_code == 503
            assert r.json()["checks"]["database"] == "fail"

        with app.state.engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
            conn.execute(text("UPDATE alembic_version SET version_num = \x279999_future\x27"))
        r = client.get("/readyz")
        assert r.status_code == 503
        assert r.json()["checks"]["schema"] == "unsupported_future"


def test_persistence_across_restart_and_instance_lock(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    headers = {"Authorization": "Bearer test-token-123"}

    app1 = create_app(data_dir, api_token="test-token-123")
    with TestClient(app1) as client1:
        col = client1.post("/api/v1/collections", json={"title": "Books"}, headers=headers)
        assert col.status_code == 201
        cid = col.json()["id"]

        item = client1.post(
            "/api/v1/items",
            json={"collection_id": cid, "name": "Dune", "note": "Synthetic fixture"},
            headers=headers,
        )
        assert item.status_code == 201
        iid = item.json()["id"]

        app_dup = create_app(data_dir, api_token="test-token-123")
        try:
            with TestClient(app_dup):
                raise AssertionError("Second instance should have raised InstanceInUse")
        except InstanceInUse:
            pass

    app2 = create_app(data_dir, api_token="test-token-123")
    with TestClient(app2) as client2:
        cols = client2.get("/api/v1/collections", headers=headers).json()["items"]
        items = client2.get("/api/v1/items", headers=headers).json()["items"]
        assert [c["id"] for c in cols] == [cid]
        assert [i["id"] for i in items] == [iid]
        assert items[0]["name"] == "Dune"
