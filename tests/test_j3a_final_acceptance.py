from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from joinery.auth import SessionCookieConfig
from joinery.commands import CommandContext, CommandResult, Pipeline
from joinery.contracts.actor import Actor
from joinery.errors import AppError
from joinery.proposals import ReviewDecision
from sqlalchemy import text

REF_SRC = Path(__file__).resolve().parent.parent / "examples" / "reference-app" / "src"
if str(REF_SRC) not in sys.path:
    sys.path.insert(0, str(REF_SRC))

from reference_app import command_store as ref_cmd_store  # noqa: E402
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


def test_authoritative_registry_validates_and_builds_command() -> None:
    reg = build_application_registry()
    cmd = reg.build_command("collections.create", {"title": "FromRegistry"}, version=1)
    assert cmd.operation == "collections.create"
    with pytest.raises(AppError) as exc:
        reg.build_command("collections.create", {"title": "Bad", "unexpected": 1}, version=1)
    assert exc.value.status == 422


def test_proposal_filer_type_error_rolls_back_without_retry(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    app = create_app(data_dir, cookie_config=DEV_COOKIE)
    with TestClient(app) as owner:
        _claim(owner, data_dir)
        owner_id = owner.get("/api/v1/auth/me").json()["user"]["id"]
        calls = [0]

        class AlwaysReview:
            def evaluate(
                self, _a: Actor, _c: Any, _s: CommandResult | None = None
            ) -> ReviewDecision:
                return ReviewDecision.REQUIRE_REVIEW

        class FaultyFiler:
            def file_proposal(
                self,
                ctx: CommandContext,
                _cmd: Any,
                _staged: CommandResult,
                *,
                expected_revision: int | None = None,
                operation_version: int = 1,
            ) -> dict[str, Any]:
                del expected_revision, operation_version
                calls[0] += 1
                ctx.conn.execute(
                    text("INSERT INTO collections (id, title, revision) VALUES ('bad', 'Bad', 1)")
                )
                raise TypeError("filer exploded")

        p = Pipeline(
            app.state.engine,
            audit_store=ref_cmd_store.SqliteAuditStore(),
            review_policy=AlwaysReview(),  # type: ignore[arg-type]
            proposal_filer=FaultyFiler(),
        )
        with pytest.raises(TypeError, match="filer exploded"):
            p.run(
                CreateCollectionCmd(title="ShouldRollback"),
                actor_revalidator=lambda _conn, _now: __import__(
                    "joinery.auth", fromlist=["resolve_human_actor"]
                ).resolve_human_actor(
                    user_id=owner_id, role="owner", disabled=False, role_scopes=ROLE_SCOPES
                ),
                request_id="req-no-retry",
            )
        # MUST be invoked exactly ONCE (no TypeError fallback retry) and roll back cleanly!
        assert calls[0] == 1
        with app.state.engine.connect() as conn:
            assert conn.execute(text("SELECT COUNT(*) FROM collections")).scalar() == 0


def test_more_than_200_inaccessible_proposals_do_not_hide_authorized_one(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    app = create_app(data_dir, cookie_config=DEV_COOKIE)
    with TestClient(app) as owner:
        csrf = _claim(owner, data_dir)
        o_hdrs = {"Origin": ORIGIN, "X-CSRF-Token": csrf}
        col_a = owner.post("/api/v1/collections", headers=o_hdrs, json={"title": "A"}).json()["id"]
        col_b = owner.post("/api/v1/collections", headers=o_hdrs, json={"title": "B"}).json()["id"]

        # Seed 1 OLD authorized proposal for col_a and 205 NEWER inaccessible proposals for col_b
        with app.state.engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO proposals "
                    "(id, status, submitter_id, submitter_kind, operations_json, "
                    "resource_ids_json, created_at) "
                    "VALUES ('old-auth', 'PENDING', 'owner', 'user', '[]', :ra, 1.0)"
                ),
                {"ra": f'["{col_a}"]'},
            )
            for i in range(205):
                conn.execute(
                    text(
                        "INSERT INTO proposals "
                        "(id, status, submitter_id, submitter_kind, operations_json, "
                        "resource_ids_json, created_at) "
                        "VALUES (:id, 'PENDING', 'other', 'user', '[]', :rb, :ts)"
                    ),
                    {"id": f"other-{i}", "rb": f'["{col_b}"]', "ts": float(100 + i)},
                )
            conn.execute(
                text("UPDATE users SET resource_grants_json = :ga"),
                {"ga": f'["{col_a}"]'},
            )

        items = owner.get("/api/v1/proposals?limit=50").json()["items"]
        assert [p["id"] for p in items] == ["old-auth"]


def test_keyed_mutation_initial_and_replay_response_parity(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    app = create_app(data_dir, cookie_config=DEV_COOKIE)
    with TestClient(app) as owner:
        csrf = _claim(owner, data_dir)
        o_hdrs = {"Origin": ORIGIN, "X-CSRF-Token": csrf, "Idempotency-Key": "parity-1"}
        r1 = owner.post("/api/v1/collections", headers=o_hdrs, json={"title": "Parity"})
        r2 = owner.post("/api/v1/collections", headers=o_hdrs, json={"title": "Parity"})
        assert r1.status_code == 201 and r2.status_code == 201
        assert r1.json() == r2.json()
        assert set(r1.json().keys()) == {"entity_type", "id", "revision"}
        assert r2.headers.get("x-idempotent-replay") == "true"
