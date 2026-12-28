from __future__ import annotations

import sys
from pathlib import Path

from fastapi.testclient import TestClient
from joinery.lock import InstanceInUse

REF_SRC = Path(__file__).resolve().parent.parent / "examples" / "reference-app" / "src"
if str(REF_SRC) not in sys.path:
    sys.path.insert(0, str(REF_SRC))

from reference_app.app import create_app  # noqa: E402


def test_health_ready_and_anonymous_routes_denied(tmp_path: Path) -> None:
    app = create_app(tmp_path / "data", api_token="secret-test-token")
    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 200
        ready = client.get("/readyz")
        assert ready.status_code == 200
        assert ready.json()["status"] == "ready"
        assert client.get("/").status_code == 200

        # Anonymous requests MUST fail closed (401 UNAUTHENTICATED).
        for path in ("/api/v1/collections", "/api/v1/items"):
            r = client.get(path)
            assert r.status_code == 401
            assert r.json()["error"]["code"] == "UNAUTHENTICATED"

        # Wrong token also fails closed.
        r_bad = client.get("/api/v1/collections", headers={"Authorization": "Bearer wrong"})
        assert r_bad.status_code == 401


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

        # Second instance against same data directory must fail lock acquisition.
        app_dup = create_app(data_dir, api_token="test-token-123")
        try:
            with TestClient(app_dup):
                raise AssertionError("Second instance should have raised InstanceInUse")
        except InstanceInUse:
            pass

    # After clean shutdown, restart sees the persisted collection and item.
    app2 = create_app(data_dir, api_token="test-token-123")
    with TestClient(app2) as client2:
        cols = client2.get("/api/v1/collections", headers=headers).json()["items"]
        items = client2.get("/api/v1/items", headers=headers).json()["items"]
        assert [c["id"] for c in cols] == [cid]
        assert [i["id"] for i in items] == [iid]
        assert items[0]["name"] == "Dune"
