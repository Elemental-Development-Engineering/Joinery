from __future__ import annotations

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from joinery.auth import (
    SessionCookieConfig,
    agent_token_matches,
    generate_agent_token,
    parse_agent_token,
    require_human_actor,
    resolve_agent_actor,
    validate_agent_grants_within_sponsor,
)
from joinery.contracts.actor import Actor, ActorKind
from joinery.errors import AppError
from sqlalchemy import Engine, text

REF_SRC = Path(__file__).resolve().parent.parent / "examples" / "reference-app" / "src"
if str(REF_SRC) not in sys.path:
    sys.path.insert(0, str(REF_SRC))

from reference_app import auth as ref_auth  # noqa: E402
from reference_app.app import ROLE_SCOPES, create_app  # noqa: E402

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


def _add_viewer_session(engine: Engine, client: TestClient) -> str:
    from joinery.auth.passwords import hash_password

    pw_hash = hash_password("viewer-strong-password-1")
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO users (id, username, display_name, password_hash, role, disabled) "
                "VALUES ('viewer-1', 'viewer', 'Viewer', :h, 'viewer', 0)"
            ),
            {"h": pw_hash},
        )
    issued = ref_auth.create_session(engine, "viewer-1")
    client.cookies.set("reference_app_session", issued.raw_token)
    return issued.csrf_token


def test_agent_token_entropy_parsing_and_prefix_isolation() -> None:
    tok = generate_agent_token(prefix="ref")
    assert tok.raw_token.startswith("ref_")
    parsed = parse_agent_token(tok.raw_token, expected_prefix="ref")
    assert parsed is not None and parsed.credential_id == tok.credential_id
    assert agent_token_matches(tok.secret_sha256, parsed.secret)
    assert not agent_token_matches(tok.secret_sha256, "wrong-secret-value-0000000000000000")
    assert parse_agent_token(tok.raw_token, expected_prefix="other") is None
    assert parse_agent_token("ref_bad", expected_prefix="ref") is None
    assert parse_agent_token("x" * 300, expected_prefix="ref") is None


def test_effective_permission_intersection_and_human_only_guard() -> None:
    actor = resolve_agent_actor(
        agent_id="a1",
        credential_id="c1",
        sponsor_id="u1",
        agent_disabled=False,
        sponsor_disabled=False,
        sponsor_role="viewer",
        role_scopes=ROLE_SCOPES,
        agent_scopes=frozenset({"items:read", "items:write"}),
        credential_scopes=frozenset({"items:read", "items:write"}),
        agent_resources=frozenset({"col-a", "col-b"}),
        sponsor_resources=frozenset({"col-a"}),
    )
    assert actor.scopes == frozenset({"items:read"})
    assert actor.resource_grants == frozenset({"col-a"})
    assert actor.can_access_resource("col-a")
    assert not actor.can_access_resource("col-b")

    with pytest.raises(AppError) as exc:
        require_human_actor(
            Actor(
                id="a1",
                kind=ActorKind.AGENT,
                scopes=frozenset({"admin:all", "agents:manage"}),
                sponsor_id="u1",
            )
        )
    assert exc.value.status == 403
    assert exc.value.code == "HUMAN_REQUIRED"

    with pytest.raises(AppError) as exc2:
        validate_agent_grants_within_sponsor(
            requested_scopes=frozenset({"items:read", "items:write"}),
            requested_resources=frozenset({"col-a"}),
            sponsor_scopes=frozenset({"items:read"}),
            sponsor_resources=frozenset({"col-a"}),
        )
    assert exc2.value.status == 403


def test_viewer_denied_all_agent_admin_endpoints_and_redaction(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    app = create_app(data_dir, cookie_config=DEV_COOKIE, token_prefix="custom")
    with TestClient(app) as owner_client:
        o_csrf = _claim(owner_client, data_dir)
        o_hdrs = {"Origin": ORIGIN, "X-CSRF-Token": o_csrf}

        col_a = owner_client.post(
            "/api/v1/collections", headers=o_hdrs, json={"title": "Col A"}
        ).json()["id"]

        sentinel = "SECRET_SENTINEL_XYZ_777"
        bad_scope = owner_client.post(
            "/api/v1/agents",
            headers={**o_hdrs, "X-Request-Id": f"bad id {sentinel}"},
            json={"name": "A", "scopes": [sentinel], "resource_grants": [col_a]},
        )
        assert bad_scope.status_code == 422
        assert sentinel not in bad_scope.text

        bad_res = owner_client.post(
            "/api/v1/agents",
            headers=o_hdrs,
            json={"name": "A", "scopes": ["items:read"], "resource_grants": [sentinel]},
        )
        assert bad_res.status_code == 422
        assert sentinel not in bad_res.text

        reg = owner_client.post(
            "/api/v1/agents",
            headers=o_hdrs,
            json={"name": "Owner Agent", "scopes": ["items:read"], "resource_grants": [col_a]},
        )
        assert reg.status_code == 201
        agent_id = reg.json()["id"]
        issued = owner_client.post(
            f"/api/v1/agents/{agent_id}/credentials", headers=o_hdrs, json={}
        )
        assert issued.status_code == 201
        assert issued.json()["token"].startswith("custom_")
        cred_id = issued.json()["credential_id"]

        viewer_client = TestClient(app)
        v_csrf = _add_viewer_session(app.state.engine, viewer_client)
        v_hdrs = {"Origin": ORIGIN, "X-CSRF-Token": v_csrf}
        assert viewer_client.get("/api/v1/agents").status_code == 403
        assert (
            viewer_client.post(
                "/api/v1/agents", headers=v_hdrs, json={"name": "Rogue", "scopes": ["items:read"]}
            ).status_code
            == 403
        )
        assert (
            viewer_client.post(
                f"/api/v1/agents/{agent_id}/credentials", headers=v_hdrs, json={}
            ).status_code
            == 403
        )
        assert (
            viewer_client.post(
                f"/api/v1/agents/{agent_id}/credentials/{cred_id}/rotate", headers=v_hdrs
            ).status_code
            == 403
        )
        assert (
            viewer_client.post(
                f"/api/v1/agents/{agent_id}/credentials/{cred_id}/revoke", headers=v_hdrs
            ).status_code
            == 403
        )
        assert (
            viewer_client.post(f"/api/v1/agents/{agent_id}/disable", headers=v_hdrs).status_code
            == 403
        )
        assert (
            viewer_client.post(f"/api/v1/agents/{agent_id}/enable", headers=v_hdrs).status_code
            == 403
        )


def test_sponsor_resource_grants_rollback_rotation_and_bearer_limits(tmp_path: Path) -> None:
    wall = [1_700_000_000.0]
    data_dir = tmp_path / "data"
    app = create_app(data_dir, cookie_config=DEV_COOKIE, clock=lambda: wall[0], bearer_limit=40)
    with TestClient(app) as client:
        csrf = _claim(client, data_dir)
        hdrs = {"Origin": ORIGIN, "X-CSRF-Token": csrf}

        col_a = client.post("/api/v1/collections", headers=hdrs, json={"title": "Col A"}).json()[
            "id"
        ]
        col_b = client.post("/api/v1/collections", headers=hdrs, json={"title": "Col B"}).json()[
            "id"
        ]
        reg = client.post(
            "/api/v1/agents",
            headers=hdrs,
            json={
                "name": "Scoped",
                "scopes": ["items:read", "items:write"],
                "resource_grants": [col_a, col_b],
            },
        )
        assert reg.status_code == 201
        agent_id = reg.json()["id"]
        issued = client.post(f"/api/v1/agents/{agent_id}/credentials", headers=hdrs, json={})
        assert issued.status_code == 201
        cred_id = issued.json()["credential_id"]
        token = issued.json()["token"]

        agent_client = TestClient(app)
        a_hdrs = {"Authorization": f"Bearer {token}"}

        assert {
            c["id"] for c in agent_client.get("/api/v1/collections", headers=a_hdrs).json()["items"]
        } == {col_a, col_b}

        with app.state.engine.begin() as conn:
            conn.execute(
                text("UPDATE users SET resource_grants_json = :g"),
                {"g": json.dumps([col_a])},
            )
        assert [
            c["id"] for c in agent_client.get("/api/v1/collections", headers=a_hdrs).json()["items"]
        ] == [col_a]

        with app.state.engine.begin() as conn:
            conn.execute(text("UPDATE users SET resource_grants_json = '[]'"))
        assert agent_client.get("/api/v1/collections", headers=a_hdrs).json()["items"] == []

        with app.state.engine.begin() as conn:
            conn.execute(text("UPDATE users SET resource_grants_json = NULL"))
        assert {
            c["id"] for c in agent_client.get("/api/v1/collections", headers=a_hdrs).json()["items"]
        } == {col_a, col_b}

        assert agent_client.get("/api/v1/auth/me", headers=a_hdrs).status_code == 401

        with (
            patch(
                "reference_app.agents._insert_rotated_cred",
                side_effect=RuntimeError("simulated insert failure"),
            ),
            pytest.raises(RuntimeError, match="simulated insert failure"),
        ):
            client.post(f"/api/v1/agents/{agent_id}/credentials/{cred_id}/rotate", headers=hdrs)
        assert agent_client.get("/api/v1/collections", headers=a_hdrs).status_code == 200

        def try_rot(_: int) -> int:
            return client.post(
                f"/api/v1/agents/{agent_id}/credentials/{cred_id}/rotate", headers=hdrs
            ).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = sorted(pool.map(try_rot, range(2)))
        assert statuses == [201, 409]
        assert agent_client.get("/api/v1/collections", headers=a_hdrs).status_code == 401

        assert client.post(f"/api/v1/agents/{agent_id}/disable", headers=hdrs).status_code == 200
        assert (
            client.post(f"/api/v1/agents/{agent_id}/credentials", headers=hdrs, json={}).status_code
            == 409
        )
