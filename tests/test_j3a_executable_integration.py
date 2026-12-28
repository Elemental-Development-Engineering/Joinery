from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from joinery.auth import SessionCookieConfig
from joinery.commands import CommandResult, Pipeline
from joinery.contracts.actor import Actor
from joinery.contracts.registry import ApplicationRegistry, OperationSpec
from joinery.errors import AppError
from joinery.proposals import ReviewDecision
from pydantic import BaseModel

REF_SRC = Path(__file__).resolve().parent.parent / "examples" / "reference-app" / "src"
if str(REF_SRC) not in sys.path:
    sys.path.insert(0, str(REF_SRC))

from reference_app import command_store as ref_cmd_store  # noqa: E402
from reference_app import proposal_store as ref_proposals  # noqa: E402
from reference_app.app import ROLE_SCOPES, create_app  # noqa: E402
from reference_app.capabilities import build_application_registry  # noqa: E402
from reference_app.commands import CreateCollectionCmd  # noqa: E402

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


def test_all_seven_capabilities_have_executable_bindings_and_match_metadata() -> None:
    reg = build_application_registry()
    specs = reg.list_specs(include_human_only=True)
    assert {s.operation for s in specs} == {
        "collections.list",
        "items.list",
        "collections.create",
        "collections.update",
        "items.create",
        "items.update",
        "proposals.approve",
        "search.query",
    }
    for spec in specs:
        assert (
            spec.command_factory is not None
            or spec.query_handler is not None
            or spec.lifecycle_handler is not None
        ), f"missing executable binding for {spec.operation}"

    # Verify every command_factory agrees with spec metadata (incl. human_only)
    assert reg.build_command("collections.create", {"title": "T"}).human_only is True
    assert (
        reg.build_command(
            "collections.update",
            {"collection_id": "c1", "title": "T", "expected_revision": 1},
        ).requires_expected_revision
        is True
    )
    assert (
        reg.build_command("items.create", {"collection_id": "c1", "name": "N"}).operation
        == "items.create"
    )
    assert (
        reg.build_command(
            "items.update",
            {"item_id": "i1", "collection_id": "c1", "name": "N", "expected_revision": 1},
        ).requires_expected_revision
        is True
    )


def test_registry_fails_closed_on_metadata_command_mismatch() -> None:
    class M(BaseModel):
        title: str

    reg = ApplicationRegistry()
    reg.register(
        OperationSpec(
            operation="collections.create",
            version=1,
            title="Create",
            description="Mismatch test",
            input_model=M,
            output_model=M,
            human_only=False,  # Deliberately mismatches CreateCollectionCmd.human_only=True
            required_scopes=("items:write",),
            command_factory=lambda m: CreateCollectionCmd(title=m.title),  # type: ignore[attr-defined]
        )
    )
    with pytest.raises(AppError) as exc:
        reg.build_command("collections.create", {"title": "X"})
    assert exc.value.status == 500


def test_automatic_proposal_filing_preserves_operation_version_2(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    app = create_app(data_dir, cookie_config=DEV_COOKIE)
    with TestClient(app) as owner:
        csrf = _claim(owner, data_dir)
        o_hdrs = {"Origin": ORIGIN, "X-CSRF-Token": csrf}
        col = owner.post("/api/v1/collections", headers=o_hdrs, json={"title": "V2"}).json()["id"]
        owner_id = owner.get("/api/v1/auth/me").json()["user"]["id"]

        class AlwaysReview:
            def evaluate(
                self, _a: Actor, _c: Any, _s: CommandResult | None = None
            ) -> ReviewDecision:
                return ReviewDecision.REQUIRE_REVIEW

        store = ref_proposals.SqliteProposalStore()
        p = Pipeline(
            app.state.engine,
            audit_store=ref_cmd_store.SqliteAuditStore(),
            review_policy=AlwaysReview(),  # type: ignore[arg-type]
            proposal_filer=ref_proposals.PipelineProposalFiler(store),
        )
        reg = build_application_registry()
        cmd = reg.build_command(
            "collections.update",
            {"collection_id": col, "title": "V2 Title", "expected_revision": 1},
        )
        from joinery.commands import MutationOptions

        out = p.run(
            cmd,
            actor_revalidator=lambda _conn, _now: __import__(
                "joinery.auth", fromlist=["resolve_human_actor"]
            ).resolve_human_actor(
                user_id=owner_id, role="owner", disabled=False, role_scopes=ROLE_SCOPES
            ),
            request_id="req-v2",
            options=MutationOptions(expected_revision=1),
            operation_version=2,
        )
        assert out.review_required is True
        pid = out.result["proposal_id"]
        saved = owner.get(f"/api/v1/proposals/{pid}").json()
        assert saved["operations"][0]["version"] == 2
        assert saved["operations"][0]["expected_revision"] == 1
