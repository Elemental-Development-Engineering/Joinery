from __future__ import annotations

import json
import sys
from pathlib import Path

from fastapi.testclient import TestClient
from joinery.auth import SessionCookieConfig, parse_agent_token
from sqlalchemy import text

REF_SRC = Path(__file__).resolve().parent.parent / "examples" / "reference-app" / "src"
if str(REF_SRC) not in sys.path:
    sys.path.insert(0, str(REF_SRC))

from reference_app.app import create_app  # noqa: E402

ORIGIN = "http://testserver"
DEV_COOKIE = SessionCookieConfig(
    name="reference_app_session", secure=False, allow_insecure_http=True
)


def _claim(client: TestClient, data_dir: Path) -> str:
    code = (data_dir / "locks" / "setup-code.txt").read_text(encoding="ascii").strip()
    r = client.post(
        "/api/v1/setup",
        headers={"Origin": ORIGIN},
        json={
            "setup_code": code,
            "username": "owner",
            "display_name": "Site Owner",
            "password": "correct-horse-battery",
        },
    )
    assert r.status_code == 201, r.text
    return str(r.json()["csrf_token"])


def test_empty_and_readonly_credential_rotation_never_expands(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    app = create_app(data_dir, cookie_config=DEV_COOKIE)
    with TestClient(app) as client:
        csrf = _claim(client, data_dir)
        hdrs = {"Origin": ORIGIN, "X-CSRF-Token": csrf}
        col_a = client.post("/api/v1/collections", headers=hdrs, json={"title": "A"}).json()["id"]

        reg = client.post(
            "/api/v1/agents",
            headers=hdrs,
            json={
                "name": "Agent",
                "scopes": ["items:read", "items:write"],
                "resource_grants": [col_a],
            },
        )
        assert reg.status_code == 201
        agent_id = reg.json()["id"]

        # 1. Empty-scope credential stays empty after rotation.
        c_empty = client.post(
            f"/api/v1/agents/{agent_id}/credentials", headers=hdrs, json={"scopes": []}
        )
        assert c_empty.status_code == 201
        cid_empty = c_empty.json()["credential_id"]
        rot_empty = client.post(
            f"/api/v1/agents/{agent_id}/credentials/{cid_empty}/rotate", headers=hdrs
        )
        assert rot_empty.status_code == 201
        tok_empty = rot_empty.json()["token"]
        ac = TestClient(app)
        assert (
            ac.get(
                "/api/v1/collections", headers={"Authorization": f"Bearer {tok_empty}"}
            ).status_code
            == 403
        )

        # 2. Read-only credential stays read-only after rotation.
        c_ro = client.post(
            f"/api/v1/agents/{agent_id}/credentials",
            headers=hdrs,
            json={"scopes": ["items:read"]},
        )
        cid_ro = c_ro.json()["credential_id"]
        rot_ro = client.post(f"/api/v1/agents/{agent_id}/credentials/{cid_ro}/rotate", headers=hdrs)
        assert rot_ro.status_code == 201
        tok_ro = rot_ro.json()["token"]
        ro_hdrs = {"Authorization": f"Bearer {tok_ro}"}
        assert ac.get("/api/v1/collections", headers=ro_hdrs).status_code == 200
        assert (
            ac.post(
                "/api/v1/items", headers=ro_hdrs, json={"collection_id": col_a, "name": "No"}
            ).status_code
            == 403
        )


def test_resource_authority_checked_on_issue_rotate_and_lifecycle_regressions(
    tmp_path: Path,
) -> None:
    wall = [1_700_000_000.0]
    data_dir = tmp_path / "data"
    app = create_app(data_dir, cookie_config=DEV_COOKIE, clock=lambda: wall[0])
    with TestClient(app) as client:
        csrf = _claim(client, data_dir)
        hdrs = {"Origin": ORIGIN, "X-CSRF-Token": csrf}

        col_a = client.post("/api/v1/collections", headers=hdrs, json={"title": "A"}).json()["id"]
        col_b = client.post("/api/v1/collections", headers=hdrs, json={"title": "B"}).json()["id"]
        reg = client.post(
            "/api/v1/agents",
            headers=hdrs,
            json={
                "name": "Scoped",
                "scopes": ["items:read", "items:write"],
                "resource_grants": [col_a, col_b],
            },
        )
        agent_id = reg.json()["id"]
        issued = client.post(f"/api/v1/agents/{agent_id}/credentials", headers=hdrs, json={})
        cred_id = issued.json()["credential_id"]
        token = issued.json()["token"]
        ac = TestClient(app)
        a_hdrs = {"Authorization": f"Bearer {token}"}

        # Cross-instance prefix mismatch rejected.
        assert parse_agent_token(token, expected_prefix="other") is None

        # Scoped write allowed inside granted collection.
        assert (
            ac.post(
                "/api/v1/items", headers=a_hdrs, json={"collection_id": col_a, "name": "Ok"}
            ).status_code
            == 201
        )

        # Mixed cookie + bearer rejected.
        assert (
            client.get(
                "/api/v1/collections", headers={"Authorization": f"Bearer {token}"}
            ).status_code
            == 401
        )

        # Bearer rejected on /api/v1/auth/login and /api/v1/setup.
        assert (
            ac.post(
                "/api/v1/auth/login",
                headers={"Origin": ORIGIN, "Authorization": f"Bearer {token}"},
                json={"username": "owner", "password": "pw"},
            ).status_code
            == 401
        )
        assert (
            ac.post(
                "/api/v1/setup",
                headers={"Origin": ORIGIN, "Authorization": f"Bearer {token}"},
                json={
                    "setup_code": "0000-0000-0000",
                    "username": "x",
                    "display_name": "X",
                    "password": "password123456",
                },
            ).status_code
            == 401
        )

        # Caller-supplied X-Request-Id is never echoed.
        rid_sentinel = "CALLER_CRED_ID_123"
        r_rid = ac.get(
            "/api/v1/collections",
            headers={"Authorization": "Bearer ref_bad", "X-Request-Id": rid_sentinel},
        )
        assert r_rid.status_code == 401
        assert rid_sentinel not in r_rid.text

        # Sponsor loses col_b -> issuing/rotating refused (403) because agent grants exceed sponsor.
        with app.state.engine.begin() as conn:
            conn.execute(
                text("UPDATE users SET resource_grants_json = :g"),
                {"g": json.dumps([col_a])},
            )
        assert (
            client.post(f"/api/v1/agents/{agent_id}/credentials", headers=hdrs, json={}).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/agents/{agent_id}/credentials/{cred_id}/rotate", headers=hdrs
            ).status_code
            == 403
        )

        # Revocation and disablement STILL succeed even with reduced sponsor resources!
        assert (
            client.post(
                f"/api/v1/agents/{agent_id}/credentials/{cred_id}/revoke", headers=hdrs
            ).status_code
            == 200
        )
        assert ac.get("/api/v1/collections", headers=a_hdrs).status_code == 401

        # Restore sponsor resources, issue short-lived token, verify expiry & disabled sponsor.
        with app.state.engine.begin() as conn:
            conn.execute(text("UPDATE users SET resource_grants_json = NULL"))
        short = client.post(
            f"/api/v1/agents/{agent_id}/credentials", headers=hdrs, json={"ttl_seconds": 30}
        )
        assert short.status_code == 201
        s_hdrs = {"Authorization": f"Bearer {short.json()['token']}"}
        assert ac.get("/api/v1/collections", headers=s_hdrs).status_code == 200

        with app.state.engine.begin() as conn:
            conn.execute(text("UPDATE users SET disabled = 1"))
        assert ac.get("/api/v1/collections", headers=s_hdrs).status_code == 401
        with app.state.engine.begin() as conn:
            conn.execute(text("UPDATE users SET disabled = 0"))
        assert ac.get("/api/v1/collections", headers=s_hdrs).status_code == 200

        wall[0] += 60.0
        assert ac.get("/api/v1/collections", headers=s_hdrs).status_code == 401
