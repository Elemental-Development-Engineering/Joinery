from __future__ import annotations

import sys
from pathlib import Path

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
from sqlalchemy import text

REF_SRC = Path(__file__).resolve().parent.parent / "examples" / "reference-app" / "src"
if str(REF_SRC) not in sys.path:
    sys.path.insert(0, str(REF_SRC))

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


def test_agent_token_entropy_parsing_and_prefix_isolation() -> None:
    tok = generate_agent_token(prefix="ref")
    assert tok.raw_token.startswith("ref_")
    parsed = parse_agent_token(tok.raw_token, expected_prefix="ref")
    assert parsed is not None and parsed.credential_id == tok.credential_id
    assert agent_token_matches(tok.secret_sha256, parsed.secret)
    assert not agent_token_matches(tok.secret_sha256, "wrong-secret-value-0000000000000000")
    # Cross-application prefix mismatch rejected.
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
    # Sponsor downgrade (viewer) removes items:write immediately; resources intersected.
    assert actor.scopes == frozenset({"items:read"})
    assert actor.resource_grants == frozenset({"col-a"})
    assert actor.can_access_resource("col-a")
    assert not actor.can_access_resource("col-b")

    # Human-only guard blocks agents regardless of scopes.
    with pytest.raises(AppError) as exc:
        require_human_actor(
            Actor(
                id="a1",
                kind=ActorKind.AGENT,
                scopes=frozenset({"admin:all", "items:write"}),
                sponsor_id="u1",
            )
        )
    assert exc.value.status == 403
    assert exc.value.code == "HUMAN_REQUIRED"

    # Excessive grants rejected at issuance time.
    with pytest.raises(AppError) as exc2:
        validate_agent_grants_within_sponsor(
            requested_scopes=frozenset({"items:read", "items:write"}),
            requested_resources=frozenset({"col-a"}),
            sponsor_scopes=frozenset({"items:read"}),
            sponsor_resources=frozenset({"col-a"}),
        )
    assert exc2.value.status == 403


def test_agent_lifecycle_resource_isolation_rotation_and_auth_separation(tmp_path: Path) -> None:
    wall = [1_700_000_000.0]
    data_dir = tmp_path / "data"
    app = create_app(data_dir, cookie_config=DEV_COOKIE, clock=lambda: wall[0])
    with TestClient(app) as client:
        csrf = _claim(client, data_dir)
        hdrs = {"Origin": ORIGIN, "X-CSRF-Token": csrf}

        col_a = client.post("/api/v1/collections", headers=hdrs, json={"title": "Col A"}).json()[
            "id"
        ]
        col_b = client.post("/api/v1/collections", headers=hdrs, json={"title": "Col B"}).json()[
            "id"
        ]
        assert (
            client.post(
                "/api/v1/items", headers=hdrs, json={"collection_id": col_a, "name": "Item A"}
            ).status_code
            == 201
        )
        assert (
            client.post(
                "/api/v1/items", headers=hdrs, json={"collection_id": col_b, "name": "Item B"}
            ).status_code
            == 201
        )

        # Register agent scoped to Col A only with read + write.
        reg = client.post(
            "/api/v1/agents",
            headers=hdrs,
            json={
                "name": "Lab Helper",
                "description": "Synthetic test agent",
                "scopes": ["items:read", "items:write"],
                "resource_grants": [col_a],
            },
        )
        assert reg.status_code == 201, reg.text
        agent_id = reg.json()["id"]

        # Issue credential; raw token returned once and never stored in DB.
        issued = client.post(
            f"/api/v1/agents/{agent_id}/credentials",
            headers=hdrs,
            json={"ttl_seconds": 3600},
        )
        assert issued.status_code == 201
        assert issued.headers.get("cache-control") == "no-store"
        cred_id = issued.json()["credential_id"]
        raw_token = issued.json()["token"]

        with app.state.engine.connect() as conn:
            dump = str(conn.execute(text("SELECT secret_sha256 FROM agent_credentials")).all())
        assert raw_token not in dump

        # List agents returns nonsecret metadata only.
        listed = client.get("/api/v1/agents").text
        assert raw_token not in listed

        # Mixed cookie + bearer MUST be rejected explicitly.
        mixed = client.get("/api/v1/collections", headers={"Authorization": f"Bearer {raw_token}"})
        assert mixed.status_code == 401
        assert "ambiguous" in mixed.json()["error"]["message"].lower()

        # Use a clean client without cookies for agent calls.
        agent_client = TestClient(app)
        agent_hdrs = {"Authorization": f"Bearer {raw_token}"}

        # Agent sees ONLY Col A and Item A (Col B completely hidden).
        cols = agent_client.get("/api/v1/collections", headers=agent_hdrs).json()["items"]
        assert [c["id"] for c in cols] == [col_a]
        items = agent_client.get("/api/v1/items", headers=agent_hdrs).json()["items"]
        assert [i["name"] for i in items] == ["Item A"]

        # Agent can write inside Col A, denied in Col B, denied creating collections.
        assert (
            agent_client.post(
                "/api/v1/items",
                headers=agent_hdrs,
                json={"collection_id": col_a, "name": "Agent Item"},
            ).status_code
            == 201
        )
        assert (
            agent_client.post(
                "/api/v1/items",
                headers=agent_hdrs,
                json={"collection_id": col_b, "name": "Denied"},
            ).status_code
            == 403
        )
        assert (
            agent_client.post(
                "/api/v1/collections", headers=agent_hdrs, json={"title": "Denied"}
            ).status_code
            == 403
        )

        # Query-parameter token is ignored/rejected.
        assert agent_client.get(f"/api/v1/collections?token={raw_token}").status_code == 401

        # Human-only admin endpoint denied to agent regardless of scopes.
        hu_denied = agent_client.post(
            "/api/v1/agents", headers=agent_hdrs, json={"name": "Self Escalate"}
        )
        assert hu_denied.status_code == 403
        assert hu_denied.json()["error"]["code"] == "HUMAN_REQUIRED"

        # Invalid bearer NEVER falls back to human session cookie.
        bad_mixed = client.get(
            "/api/v1/collections", headers={"Authorization": "Bearer ref_invalid_token"}
        )
        assert bad_mixed.status_code == 401

        # Sponsor role downgrade removes agent write scope immediately; restore regains it.
        with app.state.engine.begin() as conn:
            conn.execute(text("UPDATE users SET role = \x27viewer\x27"))
        assert (
            agent_client.post(
                "/api/v1/items",
                headers=agent_hdrs,
                json={"collection_id": col_a, "name": "BlockedByDowngrade"},
            ).status_code
            == 403
        )
        with app.state.engine.begin() as conn:
            conn.execute(text("UPDATE users SET role = \x27owner\x27"))
        assert (
            agent_client.post(
                "/api/v1/items",
                headers=agent_hdrs,
                json={"collection_id": col_a, "name": "AllowedAgain"},
            ).status_code
            == 201
        )

        # Atomic rotation invalidates old credential and activates new credential.
        rot = client.post(f"/api/v1/agents/{agent_id}/credentials/{cred_id}/rotate", headers=hdrs)
        assert rot.status_code == 201
        new_cred_id = rot.json()["credential_id"]
        new_token = rot.json()["token"]
        assert new_token != raw_token
        assert agent_client.get("/api/v1/collections", headers=agent_hdrs).status_code == 401
        new_hdrs = {"Authorization": f"Bearer {new_token}"}
        assert agent_client.get("/api/v1/collections", headers=new_hdrs).status_code == 200

        # Disable agent -> immediate 401; re-enable -> works again.
        assert client.post(f"/api/v1/agents/{agent_id}/disable", headers=hdrs).status_code == 200
        assert agent_client.get("/api/v1/collections", headers=new_hdrs).status_code == 401
        assert client.post(f"/api/v1/agents/{agent_id}/enable", headers=hdrs).status_code == 200
        assert agent_client.get("/api/v1/collections", headers=new_hdrs).status_code == 200

        # Revoke new credential -> immediate 401.
        assert (
            client.post(
                f"/api/v1/agents/{agent_id}/credentials/{new_cred_id}/revoke", headers=hdrs
            ).status_code
            == 200
        )
        assert agent_client.get("/api/v1/collections", headers=new_hdrs).status_code == 401

        # Issue short-lived credential and verify expiration.
        exp_c = client.post(
            f"/api/v1/agents/{agent_id}/credentials",
            headers=hdrs,
            json={"ttl_seconds": 30},
        )
        exp_token = exp_c.json()["token"]
        exp_hdrs = {"Authorization": f"Bearer {exp_token}"}
        assert agent_client.get("/api/v1/collections", headers=exp_hdrs).status_code == 200
        wall[0] += 60.0
        assert agent_client.get("/api/v1/collections", headers=exp_hdrs).status_code == 401
