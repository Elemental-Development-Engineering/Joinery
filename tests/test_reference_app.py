from __future__ import annotations

import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from joinery.auth import SessionCookieConfig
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

ORIGIN = "http://testserver"


def _claim(client: TestClient, data_dir: Path) -> str:
    code = (data_dir / "locks" / "setup-code.txt").read_text(encoding="ascii").strip()
    r = client.post(
        "/api/v1/setup",
        headers={"Origin": ORIGIN},
        json={
            "setup_code": code,
            "username": "owner",
            "display_name": "Owner",
            "password": "correct-horse-battery",
        },
    )
    assert r.status_code == 201, r.text
    return str(r.json()["csrf_token"])


def test_health_ready_and_unauthenticated_denied(tmp_path: Path) -> None:
    app = create_app(
        tmp_path / "data",
        cookie_config=SessionCookieConfig(
            name="reference_app_session", secure=False, allow_insecure_http=True
        ),
    )
    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 200
        ready = client.get("/readyz")
        assert ready.status_code == 200
        assert ready.json()["status"] == "ready"
        assert client.get("/").status_code == 200

        with ThreadPoolExecutor(max_workers=6) as pool:
            statuses = list(pool.map(lambda _: client.get("/readyz").status_code, range(12)))
        assert statuses == [200] * 12

        for path in ("/api/v1/collections", "/api/v1/items", "/api/v1/auth/me"):
            r = client.get(path)
            assert r.status_code == 401
            assert r.json()["error"]["code"] == "UNAUTHENTICATED"


def test_readiness_controlled_failures(tmp_path: Path) -> None:
    mig = tmp_path / "migrations"
    shutil.copytree(REF_MIGRATIONS, mig)
    app = create_app(
        tmp_path / "data",
        migrations_dir=mig,
        cookie_config=SessionCookieConfig(
            name="reference_app_session", secure=False, allow_insecure_http=True
        ),
    )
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
    app1 = create_app(
        data_dir,
        cookie_config=SessionCookieConfig(
            name="reference_app_session", secure=False, allow_insecure_http=True
        ),
    )
    with TestClient(app1) as client1:
        csrf = _claim(client1, data_dir)
        col = client1.post(
            "/api/v1/collections",
            json={"title": "Books"},
            headers={"Origin": ORIGIN, "X-CSRF-Token": csrf},
        )
        assert col.status_code == 201
        cid = col.json()["id"]

        item = client1.post(
            "/api/v1/items",
            json={"collection_id": cid, "name": "Dune", "note": "Synthetic fixture"},
            headers={"Origin": ORIGIN, "X-CSRF-Token": csrf},
        )
        assert item.status_code == 201
        iid = item.json()["id"]

        app_dup = create_app(
            data_dir,
            cookie_config=SessionCookieConfig(
                name="reference_app_session", secure=False, allow_insecure_http=True
            ),
        )
        try:
            with TestClient(app_dup):
                raise AssertionError("Second instance should have raised InstanceInUse")
        except InstanceInUse:
            pass

    app2 = create_app(
        data_dir,
        cookie_config=SessionCookieConfig(
            name="reference_app_session", secure=False, allow_insecure_http=True
        ),
    )
    with TestClient(app2) as client2:
        assert client2.get("/api/v1/setup").json() == {"setup_required": False}
        r_login = client2.post(
            "/api/v1/auth/login",
            headers={"Origin": ORIGIN},
            json={"username": "owner", "password": "correct-horse-battery"},
        )
        assert r_login.status_code == 200
        cols = client2.get("/api/v1/collections").json()["items"]
        items = client2.get("/api/v1/items").json()["items"]
        assert [c["id"] for c in cols] == [cid]
        assert [i["id"] for i in items] == [iid]
        assert items[0]["name"] == "Dune"
