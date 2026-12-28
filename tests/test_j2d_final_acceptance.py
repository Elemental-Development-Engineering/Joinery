from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from joinery.auth import SessionCookieConfig
from joinery.commands import CommandResult
from joinery.contracts.actor import Actor
from joinery.errors import AppError
from joinery.proposals import ProposalOperation, ProposalService, ReviewDecision

REF_SRC = Path(__file__).resolve().parent.parent / "examples" / "reference-app" / "src"
if str(REF_SRC) not in sys.path:
    sys.path.insert(0, str(REF_SRC))

from reference_app import command_store as ref_cmd_store  # noqa: E402
from reference_app import proposal_store as ref_proposals  # noqa: E402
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


def test_cross_identity_proposal_visibility_and_202_replay_and_reviewer_audit(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    app = create_app(data_dir, cookie_config=DEV_COOKIE)
    with TestClient(app) as owner:
        csrf = _claim(owner, data_dir)
        o_hdrs = {"Origin": ORIGIN, "X-CSRF-Token": csrf}
        col = owner.post("/api/v1/collections", headers=o_hdrs, json={"title": "Shared"}).json()[
            "id"
        ]

        # Two independent agents sharing the EXACT same collection grant
        a1 = owner.post(
            "/api/v1/agents",
            headers=o_hdrs,
            json={"name": "A1", "scopes": ["items:read", "items:write"], "resource_grants": [col]},
        ).json()["id"]
        a2 = owner.post(
            "/api/v1/agents",
            headers=o_hdrs,
            json={"name": "A2", "scopes": ["items:read", "items:write"], "resource_grants": [col]},
        ).json()["id"]
        t1 = owner.post(f"/api/v1/agents/{a1}/credentials", headers=o_hdrs, json={}).json()["token"]
        t2 = owner.post(f"/api/v1/agents/{a2}/credentials", headers=o_hdrs, json={}).json()["token"]
        c1, c2 = TestClient(app), TestClient(app)

        # Agent 1 triggers automatic proposal filing with Idempotency-Key -> 202
        r1 = c1.patch(
            f"/api/v1/collections/{col}",
            headers={"Authorization": f"Bearer {t1}", "Idempotency-Key": "auto-p1"},
            json={"title": "A1 Proposed", "expected_revision": 1},
        )
        assert r1.status_code == 202
        pid = r1.json()["proposal_id"]

        # Replaying MUST preserve 202 Accepted and identical receipt!
        r2 = c1.patch(
            f"/api/v1/collections/{col}",
            headers={"Authorization": f"Bearer {t1}", "Idempotency-Key": "auto-p1"},
            json={"title": "A1 Proposed", "expected_revision": 1},
        )
        assert r2.status_code == 202
        assert r2.json()["proposal_id"] == pid
        assert r2.headers.get("x-idempotent-replay") == "true"

        # Agent 2 (same collection grant, different identity) MUST get 403 on GET detail!
        assert (
            c2.get(
                f"/api/v1/proposals/{pid}", headers={"Authorization": f"Bearer {t2}"}
            ).status_code
            == 403
        )
        assert (
            c2.get("/api/v1/proposals", headers={"Authorization": f"Bearer {t2}"}).json()["items"]
            == []
        )

        # Owner approves; canonical mutation audit event includes BOTH proposal_id & reviewer_id
        app_res = owner.post(
            f"/api/v1/proposals/{pid}/approve",
            headers=o_hdrs,
            json={"rationale": "Looks good"},
        )
        assert app_res.status_code == 200
        evts = owner.get("/api/v1/audit?limit=20").json()["items"]
        mut = next(e for e in evts if e["operation"] == "collections.update")
        assert mut["proposal_id"] == pid
        assert "reviewer_id" in mut["summary"]


def test_staged_result_dependent_deny_policy_blocks_approval(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    app = create_app(data_dir, cookie_config=DEV_COOKIE)
    with TestClient(app) as owner:
        csrf = _claim(owner, data_dir)
        o_hdrs = {"Origin": ORIGIN, "X-CSRF-Token": csrf}
        col = owner.post("/api/v1/collections", headers=o_hdrs, json={"title": "Base"}).json()["id"]
        aid = owner.post(
            "/api/v1/agents",
            headers=o_hdrs,
            json={"name": "A", "scopes": ["items:read", "items:write"], "resource_grants": [col]},
        ).json()["id"]
        c = owner.post(f"/api/v1/agents/{aid}/credentials", headers=o_hdrs, json={}).json()
        owner_id = owner.get("/api/v1/auth/me").json()["user"]["id"]

        class StagedDenyPolicy:
            def evaluate(
                self, _actor: Actor, _cmd: Any, staged: CommandResult | None = None
            ) -> ReviewDecision:
                if staged is not None and staged.payload.get("title") == "FORBIDDEN_TITLE":
                    return ReviewDecision.DENY
                return ReviewDecision.ALLOW_DIRECT

        svc_allow = ProposalService(
            app.state.engine,
            store=ref_proposals.SqliteProposalStore(),
            registry=ref_proposals.build_registry(),
            audit_store=ref_cmd_store.SqliteAuditStore(),
        )
        svc = ProposalService(
            app.state.engine,
            store=ref_proposals.SqliteProposalStore(),
            registry=ref_proposals.build_registry(),
            audit_store=ref_cmd_store.SqliteAuditStore(),
            review_policy=StagedDenyPolicy(),
        )
        sub_res = svc_allow.submit(
            (
                ProposalOperation(
                    op_id="collections.update",
                    version=1,
                    resource_id=col,
                    expected_revision=1,
                    payload={"title": "FORBIDDEN_TITLE"},
                ),
            ),
            actor_revalidator=lambda _conn, _now: __import__(
                "joinery.auth", fromlist=["resolve_agent_actor"]
            ).resolve_agent_actor(
                agent_id=aid,
                credential_id=c["credential_id"],
                sponsor_id=owner_id,
                agent_disabled=False,
                sponsor_disabled=False,
                sponsor_role="owner",
                role_scopes=ROLE_SCOPES,
                agent_scopes=frozenset({"items:read", "items:write"}),
                credential_scopes=frozenset({"items:read", "items:write"}),
                agent_resources=frozenset({col}),
                sponsor_resources=None,
            ),
            request_id="req-staged-sub",
        )
        pid = sub_res["proposal_id"]

        with pytest.raises(AppError) as exc:
            svc.approve(
                pid,
                reviewer_revalidator=lambda _conn, _now: __import__(
                    "joinery.auth", fromlist=["resolve_human_actor"]
                ).resolve_human_actor(
                    user_id=owner_id, role="owner", disabled=False, role_scopes=ROLE_SCOPES
                ),
                submitter_revalidator=lambda conn, prop, now: (
                    ref_proposals.revalidate_submitter_on_conn(
                        conn, prop, now, role_scopes=ROLE_SCOPES
                    )
                ),
                request_id="req-staged-app",
            )
        assert exc.value.status == 403
        # Ensure canonical collection title was NOT changed
        assert owner.get("/api/v1/collections").json()["items"][0]["title"] == "Base"
