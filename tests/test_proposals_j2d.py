from __future__ import annotations

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi.testclient import TestClient
from joinery.auth import SessionCookieConfig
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


def test_proposal_lifecycle_stale_cred_revocation_and_namespace_isolation(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    app = create_app(data_dir, cookie_config=DEV_COOKIE)
    with TestClient(app) as owner:
        csrf = _claim(owner, data_dir)
        o_hdrs = {"Origin": ORIGIN, "X-CSRF-Token": csrf}

        col_a = owner.post("/api/v1/collections", headers=o_hdrs, json={"title": "Col A"}).json()[
            "id"
        ]
        col_b = owner.post("/api/v1/collections", headers=o_hdrs, json={"title": "Col B"}).json()[
            "id"
        ]
        aid = owner.post(
            "/api/v1/agents",
            headers=o_hdrs,
            json={
                "name": "PropAgent",
                "scopes": ["items:read", "items:write"],
                "resource_grants": [col_a],
            },
        ).json()["id"]
        c1 = owner.post(f"/api/v1/agents/{aid}/credentials", headers=o_hdrs, json={}).json()
        tok = c1["token"]
        ac = TestClient(app)
        a_hdrs = {"Authorization": f"Bearer {tok}"}

        # 1. Direct agent item create succeeds (no review required).
        assert (
            ac.post(
                "/api/v1/items",
                headers={**a_hdrs, "Idempotency-Key": "shared-k"},
                json={"collection_id": col_a, "name": "Direct Item"},
            ).status_code
            == 201
        )
        # Same idempotency key used by OWNER (different actor kind/id) is isolated!
        assert (
            owner.post(
                "/api/v1/collections",
                headers={**o_hdrs, "Idempotency-Key": "shared-k"},
                json={"title": "Owner Col"},
            ).status_code
            == 201
        )

        # 2. Unsupported proposal operation rejected with 422.
        assert (
            ac.post(
                "/api/v1/proposals",
                headers=a_hdrs,
                json={"operations": [{"op_id": "sql.exec", "version": 1, "payload": {}}]},
            ).status_code
            == 422
        )

        # 3. Dry-run submission creates ZERO proposals.
        dr = ac.post(
            "/api/v1/proposals?dry_run=true",
            headers=a_hdrs,
            json={
                "operations": [
                    {
                        "op_id": "collections.update",
                        "version": 1,
                        "resource_id": col_a,
                        "expected_revision": 1,
                        "payload": {"title": "Dry Rename"},
                    }
                ]
            },
        )
        assert dr.status_code == 200
        assert dr.json()["dry_run"] is True
        with app.state.engine.connect() as conn:
            assert conn.execute(text("SELECT COUNT(*) FROM proposals")).scalar() == 0

        # 4. Concurrent identical proposal submissions create EXACTLY 1 proposal (202).
        prop_body = {
            "rationale": "Rename Col A + add item",
            "operations": [
                {
                    "op_id": "collections.update",
                    "version": 1,
                    "resource_id": col_a,
                    "expected_revision": 1,
                    "payload": {"title": "Approved Col A"},
                },
                {
                    "op_id": "items.create",
                    "version": 1,
                    "resource_id": col_a,
                    "payload": {"name": "Proposal Item", "note": "via proposal"},
                },
            ],
        }

        def submit_once(_: int) -> int:
            return ac.post(
                "/api/v1/proposals",
                headers={**a_hdrs, "Idempotency-Key": "prop-1"},
                json=prop_body,
            ).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            assert list(pool.map(submit_once, range(2))) == [202, 202]
        with app.state.engine.connect() as conn:
            assert conn.execute(text("SELECT COUNT(*) FROM proposals")).scalar() == 1
        pid = owner.get("/api/v1/proposals").json()["items"][0]["id"]

        # 5. Agent self-approval MUST be denied (403 HUMAN_REQUIRED).
        self_app = ac.post(f"/api/v1/proposals/{pid}/approve", headers=a_hdrs, json={})
        assert self_app.status_code == 403
        assert self_app.json()["error"]["code"] == "HUMAN_REQUIRED"

        # 6. Concurrent owner approvals apply EXACTLY once (one 200, one 409).
        def approve_once(_: int) -> int:
            return owner.post(
                f"/api/v1/proposals/{pid}/approve", headers=o_hdrs, json={"rationale": "LGTM"}
            ).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(approve_once, range(2))) == [200, 409]

        cols = {c["id"]: c for c in owner.get("/api/v1/collections").json()["items"]}
        assert cols[col_a]["title"] == "Approved Col A"
        assert cols[col_a]["revision"] == 2
        evts = owner.get("/api/v1/audit?limit=50").json()["items"]
        assert any(e["operation"] == "proposals.approve" and e["proposal_id"] == pid for e in evts)

        # 7. Submit VALID proposal at rev 2, THEN bump rev to 3 -> approve marks STALE (409).
        p_stale = ac.post(
            "/api/v1/proposals",
            headers=a_hdrs,
            json={
                "operations": [
                    {
                        "op_id": "collections.update",
                        "version": 1,
                        "resource_id": col_a,
                        "expected_revision": 2,
                        "payload": {"title": "Should Not Apply"},
                    }
                ]
            },
        )
        assert p_stale.status_code == 202
        spid = p_stale.json()["proposal_id"]
        # Owner updates col_a directly (rev 2 -> 3) making the pending proposal stale
        assert (
            owner.patch(
                f"/api/v1/collections/{col_a}",
                headers=o_hdrs,
                json={"title": "Concurrent Owner Edit", "expected_revision": 2},
            ).status_code
            == 200
        )
        assert (
            owner.post(f"/api/v1/proposals/{spid}/approve", headers=o_hdrs, json={}).status_code
            == 409
        )
        assert owner.get(f"/api/v1/proposals/{spid}").json()["status"] == "STALE"

        # 8. Cross-resource proposal visibility denied (agent lacks col_b).
        p_b = owner.post(
            "/api/v1/proposals",
            headers=o_hdrs,
            json={
                "operations": [
                    {
                        "op_id": "collections.update",
                        "version": 1,
                        "resource_id": col_b,
                        "expected_revision": 1,
                        "payload": {"title": "Owner Col B"},
                    }
                ]
            },
        )
        assert p_b.status_code == 202
        pb_id = p_b.json()["proposal_id"]
        assert ac.get(f"/api/v1/proposals/{pb_id}", headers=a_hdrs).status_code == 403

        # 9. Human independent self-review denied; rejection works cleanly.
        assert (
            owner.post(f"/api/v1/proposals/{pb_id}/approve", headers=o_hdrs, json={}).status_code
            == 403
        )
        assert (
            owner.post(f"/api/v1/proposals/{pb_id}/reject", headers=o_hdrs, json={}).status_code
            == 200
        )
        assert owner.get(f"/api/v1/proposals/{pb_id}").json()["status"] == "REJECTED"

        # 10. Original agent credential revocation blocks pending proposal approval!
        p_rev = ac.post(
            "/api/v1/proposals",
            headers=a_hdrs,
            json={
                "operations": [
                    {
                        "op_id": "collections.update",
                        "version": 1,
                        "resource_id": col_a,
                        "expected_revision": 3,
                        "payload": {"title": "After Revoke"},
                    }
                ]
            },
        )
        rpid = p_rev.json()["proposal_id"]
        owner.post(f"/api/v1/agents/{aid}/credentials/{c1['credential_id']}/revoke", headers=o_hdrs)
        assert (
            owner.post(f"/api/v1/proposals/{rpid}/approve", headers=o_hdrs, json={}).status_code
            == 409
        )
        # Rejection still succeeds after submitter credential is revoked!
        assert (
            owner.post(f"/api/v1/proposals/{rpid}/reject", headers=o_hdrs, json={}).status_code
            == 200
        )

        # Ensure raw token never leaked into proposals table
        with app.state.engine.connect() as conn:
            all_ops = json.dumps(
                [r[0] for r in conn.execute(text("SELECT operations_json FROM proposals"))]
            )
            assert tok not in all_ops


def test_mandatory_review_on_patch_and_strict_schemas(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    app = create_app(data_dir, cookie_config=DEV_COOKIE)
    with TestClient(app) as owner:
        csrf = _claim(owner, data_dir)
        o_hdrs = {"Origin": ORIGIN, "X-CSRF-Token": csrf}
        col = owner.post("/api/v1/collections", headers=o_hdrs, json={"title": "C"}).json()["id"]
        aid = owner.post(
            "/api/v1/agents",
            headers=o_hdrs,
            json={"name": "A", "scopes": ["items:read", "items:write"], "resource_grants": [col]},
        ).json()["id"]
        tok = owner.post(f"/api/v1/agents/{aid}/credentials", headers=o_hdrs, json={}).json()[
            "token"
        ]
        ac = TestClient(app)
        a_hdrs = {"Authorization": f"Bearer {tok}"}

        # Ordinary PATCH by agent MUST return 202 PENDING proposal (zero bypass!)
        r = ac.patch(
            f"/api/v1/collections/{col}",
            headers=a_hdrs,
            json={"title": "Proposed", "expected_revision": 1},
        )
        assert r.status_code == 202
        assert r.json()["status"] == "PENDING"
        assert owner.get("/api/v1/collections").json()["items"][0]["title"] == "C"

        # Extra unknown field in proposal payload rejected (422)
        bad_extra = ac.post(
            "/api/v1/proposals",
            headers=a_hdrs,
            json={
                "operations": [
                    {
                        "op_id": "collections.update",
                        "version": 1,
                        "resource_id": col,
                        "expected_revision": 1,
                        "payload": {"title": "X", "evil": 1},
                    }
                ]
            },
        )
        assert bad_extra.status_code == 422

        # Conflicting resource_id vs payload.collection_id rejected (422)
        bad_rid = ac.post(
            "/api/v1/proposals",
            headers=a_hdrs,
            json={
                "operations": [
                    {
                        "op_id": "collections.update",
                        "version": 1,
                        "resource_id": col,
                        "expected_revision": 1,
                        "payload": {"title": "X", "collection_id": "other"},
                    }
                ]
            },
        )
        assert bad_rid.status_code == 422
