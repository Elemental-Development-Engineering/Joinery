from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from joinery.auth import SessionCookieConfig
from joinery.commands import CommandResult
from joinery.contracts.actor import Actor
from joinery.contracts.registry import (
    ApplicationRegistry,
    OperationSpec,
    canonical_schema_json,
)
from joinery.errors import AppError
from joinery.proposals import ProposalOperation, ProposalService, ReviewDecision
from pydantic import BaseModel

REF_SRC = Path(__file__).resolve().parent.parent / "examples" / "reference-app" / "src"
if str(REF_SRC) not in sys.path:
    sys.path.insert(0, str(REF_SRC))

from reference_app import command_store as ref_cmd_store  # noqa: E402
from reference_app import proposal_store as ref_proposals  # noqa: E402
from reference_app.app import ROLE_SCOPES, create_app  # noqa: E402
from reference_app.capabilities import build_application_registry  # noqa: E402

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


def test_registry_deterministic_export_and_duplicate_rejection() -> None:
    r1 = build_application_registry()
    r2 = build_application_registry()
    c1 = canonical_schema_json(r1.export_catalog(include_human_only=True))
    c2 = canonical_schema_json(r2.export_catalog(include_human_only=True))
    assert c1 == c2

    with pytest.raises(AppError) as exc:
        r1.get("collections.update", version=99)
    assert exc.value.status == 422

    class M(BaseModel):
        x: int

    dup = ApplicationRegistry()
    spec = OperationSpec(
        operation="demo.op", version=1, title="T", description="D", input_model=M, output_model=M
    )
    dup.register(spec)
    with pytest.raises(ValueError, match="Duplicate"):
        dup.register(spec)


def test_capabilities_endpoint_hides_human_only_from_agents(tmp_path: Path) -> None:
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

        owner_ops = {
            op["operation"] for op in owner.get("/api/v1/capabilities").json()["operations"]
        }
        assert "proposals.approve" in owner_ops
        assert "collections.create" in owner_ops

        ac = TestClient(app)
        agent_resp = ac.get("/api/v1/capabilities", headers={"Authorization": f"Bearer {tok}"})
        assert agent_resp.status_code == 200
        assert tok not in agent_resp.text
        agent_ops = {op["operation"] for op in agent_resp.json()["operations"]}
        assert "proposals.approve" not in agent_ops
        assert "collections.create" not in agent_ops
        assert "items.create" in agent_ops
        assert "collections.update" in agent_ops


def test_staged_result_deny_blocks_submission_and_preserves_expected_revision(
    tmp_path: Path,
) -> None:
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

        class StagedDenyOnSubmit:
            def evaluate(
                self, _actor: Actor, _cmd: Any, staged: CommandResult | None = None
            ) -> ReviewDecision:
                if staged is not None and staged.payload.get("title") == "BLOCK_ON_SUBMIT":
                    return ReviewDecision.DENY
                return ReviewDecision.REQUIRE_REVIEW

        svc = ProposalService(
            app.state.engine,
            store=ref_proposals.SqliteProposalStore(),
            registry=ref_proposals.build_registry(),
            audit_store=ref_cmd_store.SqliteAuditStore(),
            review_policy=StagedDenyOnSubmit(),
        )
        with pytest.raises(AppError) as exc:
            svc.submit(
                (
                    ProposalOperation(
                        op_id="collections.update",
                        version=1,
                        resource_id=col,
                        expected_revision=1,
                        payload={"title": "BLOCK_ON_SUBMIT"},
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
                request_id="req-sub-deny",
            )
        assert exc.value.status == 403

        # Automatic proposal filing records the exact validated expected_revision
        ac = TestClient(app)
        auto = ac.patch(
            f"/api/v1/collections/{col}",
            headers={"Authorization": f"Bearer {c['token']}"},
            json={"title": "Auto", "expected_revision": 1},
        )
        assert auto.status_code == 202
        pid = auto.json()["proposal_id"]
        prop = owner.get(f"/api/v1/proposals/{pid}").json()
        assert prop["operations"][0]["expected_revision"] == 1
