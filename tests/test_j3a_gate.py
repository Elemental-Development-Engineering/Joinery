from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from joinery.auth import SessionCookieConfig, resolve_human_actor
from joinery.commands import CommandResult, MutationOptions, Pipeline, request_fingerprint
from joinery.contracts.actor import Actor
from joinery.contracts.registry import OperationSpec
from joinery.proposals import OperationRegistry, ProposalService, ReviewDecision
from pydantic import BaseModel, ConfigDict, Field

REF_SRC = Path(__file__).resolve().parent.parent / "examples" / "reference-app" / "src"
if str(REF_SRC) not in sys.path:
    sys.path.insert(0, str(REF_SRC))

from reference_app import command_store as ref_cmd_store  # noqa: E402
from reference_app import commands as ref_commands  # noqa: E402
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


def test_missing_revision_returns_428_not_422(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    app = create_app(data_dir, cookie_config=DEV_COOKIE)
    with TestClient(app) as owner:
        csrf = _claim(owner, data_dir)
        o_hdrs = {"Origin": ORIGIN, "X-CSRF-Token": csrf}
        col = owner.post("/api/v1/collections", headers=o_hdrs, json={"title": "C"}).json()["id"]
        res = owner.patch(f"/api/v1/collections/{col}", headers=o_hdrs, json={"title": "NoRev"})
        assert res.status_code == 428
        assert res.json()["error"]["code"] == "PRECONDITION_REQUIRED"


def test_scoped_query_handlers_enforce_authz_directly(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    app = create_app(data_dir, cookie_config=DEV_COOKIE)
    with TestClient(app) as owner:
        csrf = _claim(owner, data_dir)
        o_hdrs = {"Origin": ORIGIN, "X-CSRF-Token": csrf}
        col_a = owner.post("/api/v1/collections", headers=o_hdrs, json={"title": "A"}).json()["id"]
        owner.post("/api/v1/collections", headers=o_hdrs, json={"title": "B"})
        owner.post("/api/v1/items", headers=o_hdrs, json={"collection_id": col_a, "name": "Item A"})

        reg = build_application_registry()
        col_q = reg.get("collections.list").query_handler
        item_q = reg.get("items.list").query_handler
        assert col_q is not None and item_q is not None

        only_a = resolve_human_actor(
            user_id="u1",
            role="viewer",
            disabled=False,
            role_scopes=ROLE_SCOPES,
            resource_grants=frozenset({col_a}),
        )
        empty = resolve_human_actor(
            user_id="u2",
            role="viewer",
            disabled=False,
            role_scopes=ROLE_SCOPES,
            resource_grants=frozenset(),
        )
        assert [c["id"] for c in col_q(app.state.engine, only_a)["items"]] == [col_a]
        assert col_q(app.state.engine, empty)["items"] == []
        assert len(item_q(app.state.engine, only_a)["items"]) == 1
        assert item_q(app.state.engine, empty)["items"] == []


def test_genuine_registered_v2_operation_end_to_end_and_fingerprint_version(
    tmp_path: Path,
) -> None:
    # Version MUST be part of idempotency request_fingerprint!
    assert request_fingerprint(
        operation="collections.update", payload={"title": "X"}, operation_version=1
    ) != request_fingerprint(
        operation="collections.update", payload={"title": "X"}, operation_version=2
    )

    class UpdateCollectionV2In(BaseModel):
        model_config = ConfigDict(extra="forbid", strict=True)
        collection_id: str = Field(min_length=1, max_length=64)
        title: str = Field(min_length=1, max_length=200)
        expected_revision: int | None = Field(default=None, ge=1)

    data_dir = tmp_path / "data"
    app = create_app(data_dir, cookie_config=DEV_COOKIE)
    with TestClient(app) as owner:
        csrf = _claim(owner, data_dir)
        o_hdrs = {"Origin": ORIGIN, "X-CSRF-Token": csrf}
        col = owner.post("/api/v1/collections", headers=o_hdrs, json={"title": "Orig"}).json()["id"]
        owner_id = owner.get("/api/v1/auth/me").json()["user"]["id"]

        reg = build_application_registry()
        reg.register(
            OperationSpec(
                operation="collections.update",
                version=2,
                title="Update collection v2",
                description="Version 2 rename",
                input_model=UpdateCollectionV2In,
                output_model=UpdateCollectionV2In,
                required_scopes=("items:write",),
                requires_expected_revision=True,
                may_require_review=True,
                command_factory=lambda m: ref_commands.UpdateCollectionCmd(
                    collection_id=m.collection_id,  # type: ignore[attr-defined]
                    title=m.title,  # type: ignore[attr-defined]
                ),
            )
        )

        # Build genuine v2 command through ApplicationRegistry
        cmd_v2 = reg.build_command(
            "collections.update",
            {"collection_id": col, "title": "V2 Renamed", "expected_revision": 1},
            version=2,
        )

        class AlwaysReview:
            def evaluate(
                self, _a: Actor, _c: Any, _s: CommandResult | None = None
            ) -> ReviewDecision:
                return ReviewDecision.REQUIRE_REVIEW

        store = ref_proposals.SqliteProposalStore()
        pipe = Pipeline(
            app.state.engine,
            audit_store=ref_cmd_store.SqliteAuditStore(),
            review_policy=AlwaysReview(),  # type: ignore[arg-type]
            proposal_filer=ref_proposals.PipelineProposalFiler(store),
        )
        out = pipe.run(
            cmd_v2,
            actor_revalidator=lambda _conn, _now: resolve_human_actor(
                user_id=owner_id, role="owner", disabled=False, role_scopes=ROLE_SCOPES
            ),
            request_id="req-v2-e2e",
            options=MutationOptions(expected_revision=1),
            operation_version=2,
        )
        assert out.review_required is True
        pid = out.result["proposal_id"]

        # Confirm version 2 persisted AND reconstruct/approve through same registry!
        prop = owner.get(f"/api/v1/proposals/{pid}").json()
        assert prop["operations"][0]["version"] == 2

        op_reg = OperationRegistry()
        op_reg.register(
            "collections.update",
            2,
            lambda op: reg.build_command(
                op.op_id,
                {
                    **op.payload,
                    "collection_id": op.resource_id or op.payload.get("collection_id"),
                    "expected_revision": op.expected_revision,
                },
                version=op.version,
            ),
        )
        svc = ProposalService(
            app.state.engine,
            store=store,
            registry=op_reg,
            audit_store=ref_cmd_store.SqliteAuditStore(),
            allow_human_self_review=True,
        )
        app_res = svc.approve(
            pid,
            reviewer_revalidator=lambda _conn, _now: resolve_human_actor(
                user_id=owner_id, role="owner", disabled=False, role_scopes=ROLE_SCOPES
            ),
            submitter_revalidator=lambda conn, pr, now: ref_proposals.revalidate_submitter_on_conn(
                conn, pr, now, role_scopes=ROLE_SCOPES
            ),
            request_id="req-v2-approve",
        )
        assert app_res["status"] == "APPROVED"
        assert owner.get("/api/v1/collections").json()["items"][0]["title"] == "V2 Renamed"
