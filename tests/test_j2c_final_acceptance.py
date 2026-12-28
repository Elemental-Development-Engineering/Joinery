from __future__ import annotations

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from joinery.auth import SessionCookieConfig
from joinery.commands import (
    CommandContext,
    CommandResult,
    MutationOptions,
    Pipeline,
)
from joinery.db.engine import create_db_engine
from joinery.db.migrations import upgrade_database
from joinery.errors import AppError
from joinery.lock import InstanceLock
from sqlalchemy import text

REF_SRC = Path(__file__).resolve().parent.parent / "examples" / "reference-app" / "src"
REF_MIGRATIONS = (
    Path(__file__).resolve().parent.parent / "examples" / "reference-app" / "migrations"
)
if str(REF_SRC) not in sys.path:
    sys.path.insert(0, str(REF_SRC))

from reference_app import auth as ref_auth  # noqa: E402
from reference_app.app import ROLE_SCOPES, create_app  # noqa: E402
from reference_app.command_store import (  # noqa: E402
    SqliteAuditStore,
    list_audit_events,
)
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


def test_j2d_deny_decision_blocks_even_with_proposal_filer(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    db_path = data_dir / "db" / "reference.sqlite3"
    engine = create_db_engine(db_path)
    try:
        with InstanceLock(data_dir, holder="test") as lock:
            upgrade_database(engine, db_path, REF_MIGRATIONS, data_dir=data_dir, instance_lock=lock)
        user, _ = ref_auth.claim_owner(
            engine, username="owner", display_name="Owner", password="correct-horse-battery"
        )

        def reval(_conn: Any, _now: float) -> Any:
            from joinery.auth import resolve_human_actor

            return resolve_human_actor(
                user_id=user.id, role="owner", disabled=False, role_scopes=ROLE_SCOPES
            )

        called = [False]

        class AlwaysDeny:
            def evaluate(self, _a: Any, _c: Any, _s: Any) -> str:
                return "DENY"

        class StubProposalFiler:
            def file_proposal(
                self, _ctx: CommandContext, _cmd: Any, _staged: CommandResult
            ) -> dict[str, Any]:
                called[0] = True
                return {"proposal_id": "should-not-happen"}

        p = Pipeline(
            engine,
            audit_store=SqliteAuditStore(),
            review_policy=AlwaysDeny(),  # type: ignore[arg-type]
            proposal_filer=StubProposalFiler(),
        )
        with pytest.raises(AppError) as exc:
            p.run(
                CreateCollectionCmd(title="Blocked"),
                actor_revalidator=reval,
                request_id="req-r08",
            )
        assert exc.value.status == 403
        assert exc.value.code == "FORBIDDEN"
        assert called[0] is False
        with engine.connect() as conn:
            assert conn.execute(text("SELECT COUNT(*) FROM collections")).scalar() == 0
    finally:
        engine.dispose()


def test_j2c_r07_r09_replay_safe_storage_cleanup_concurrency_and_rotation(
    tmp_path: Path,
) -> None:
    wall = [1_700_000_000.0]
    data_dir = tmp_path / "data"
    app = create_app(data_dir, cookie_config=DEV_COOKIE, clock=lambda: wall[0])
    with TestClient(app) as client:
        csrf = _claim(client, data_dir)
        hdrs = {"Origin": ORIGIN, "X-CSRF-Token": csrf}

        # 1. Concurrent identical idempotency requests produce EXACTLY 1 collection & 1 audit event.
        sentinel = "PRIVATE_FREE_TEXT_SENTINEL_456"

        def do_create(_: int) -> int:
            return client.post(
                "/api/v1/collections",
                headers={**hdrs, "Idempotency-Key": "concurrent-col"},
                json={"title": sentinel},
            ).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(do_create, range(2)))
        assert statuses == [201, 201]

        with app.state.engine.connect() as conn:
            assert conn.execute(text("SELECT COUNT(*) FROM collections")).scalar() == 1
            assert conn.execute(text("SELECT COUNT(*) FROM audit_events")).scalar() == 1
            # R07: Free-text sentinel MUST NOT be duplicated in idempotency_records.result_json!
            stored = str(conn.execute(text("SELECT result_json FROM idempotency_records")).scalar())
            assert sentinel not in stored
            parsed = json.loads(stored)
            assert set(parsed.keys()) == {"entity_type", "id", "revision"}

        # 2. Fingerprint mismatch returns 409 IDEMPOTENCY_MISMATCH.
        mis = client.post(
            "/api/v1/collections",
            headers={**hdrs, "Idempotency-Key": "concurrent-col"},
            json={"title": "Changed Title"},
        )
        assert mis.status_code == 409
        assert mis.json()["error"]["code"] == "IDEMPOTENCY_MISMATCH"

        # 3. Normal-operation bounded expired-idempotency cleanup runs on ordinary mutations.
        wall[0] += 2 * 24 * 3600.0
        r_new = client.post(
            "/api/v1/collections",
            headers={**hdrs, "Idempotency-Key": "fresh-after-expiry"},
            json={"title": "Fresh"},
        )
        assert r_new.status_code == 201
        with app.state.engine.connect() as conn:
            # Expired 'concurrent-col' row was purged during normal mutation!
            cnt = conn.execute(text("SELECT COUNT(*) FROM idempotency_records")).scalar()
            assert cnt == 1

        # 4. Agent mutation + credential rotation continuity + audit attribution.
        cid = r_new.json()["id"]
        aid = client.post(
            "/api/v1/agents",
            headers=hdrs,
            json={
                "name": "AuditAgent",
                "scopes": ["items:read", "items:write"],
                "resource_grants": [cid],
            },
        ).json()["id"]
        c1 = client.post(f"/api/v1/agents/{aid}/credentials", headers=hdrs, json={}).json()
        ac = TestClient(app)
        i1 = ac.post(
            "/api/v1/items",
            headers={"Authorization": f"Bearer {c1['token']}", "Idempotency-Key": "agent-k"},
            json={"collection_id": cid, "name": "Item1"},
        )
        assert i1.status_code == 201

        c2 = client.post(
            f"/api/v1/agents/{aid}/credentials/{c1['credential_id']}/rotate", headers=hdrs
        ).json()
        i2 = ac.post(
            "/api/v1/items",
            headers={"Authorization": f"Bearer {c2['token']}", "Idempotency-Key": "agent-k"},
            json={"collection_id": cid, "name": "Item1"},
        )
        assert i2.status_code == 201
        assert i2.headers.get("x-idempotent-replay") == "true"

        client.post(f"/api/v1/agents/{aid}/credentials/{c2['credential_id']}/revoke", headers=hdrs)
        assert (
            ac.post(
                "/api/v1/items",
                headers={"Authorization": f"Bearer {c2['token']}", "Idempotency-Key": "agent-k"},
                json={"collection_id": cid, "name": "Item1"},
            ).status_code
            == 401
        )

        evts = list_audit_events(app.state.engine, limit=20)
        item_evt = next(e for e in evts if e["operation"] == "items.create")
        assert item_evt["actor_kind"] == "agent"
        assert item_evt["actor_id"] == aid
        assert item_evt["credential_id"] == c1["credential_id"]
        assert item_evt["sponsor_id"] is not None

        # 5. Staged write followed by exception rolls back cleanly.
        class FailAfterStage:
            operation = "test.fail_after_stage"
            required_scopes = ("items:write",)
            human_only = False
            requires_expected_revision = False

            def target_resource_id(self) -> str | None:
                return None

            def authorize(self, _ctx: CommandContext) -> None:
                pass

            def fingerprint_payload(self) -> dict[str, Any]:
                return {}

            def current_revision(self, _ctx: CommandContext) -> int | None:
                return None

            def execute(self, ctx: CommandContext) -> CommandResult:
                ctx.conn.execute(
                    text("INSERT INTO collections (id, title, revision) VALUES ('tmp', 'Tmp', 1)")
                )
                raise ValueError("boom after stage")

        p = Pipeline(app.state.engine, audit_store=SqliteAuditStore())
        with pytest.raises(ValueError, match="boom after stage"):
            p.run(
                FailAfterStage(),
                actor_revalidator=lambda _c, _t: __import__(
                    "joinery.auth", fromlist=["resolve_human_actor"]
                ).resolve_human_actor(
                    user_id="owner", role="owner", disabled=False, role_scopes=ROLE_SCOPES
                ),
                request_id="req-boom",
                options=MutationOptions(),
            )
        with app.state.engine.connect() as conn:
            assert (
                conn.execute(text("SELECT COUNT(*) FROM collections WHERE id = 'tmp'")).scalar()
                == 0
            )
