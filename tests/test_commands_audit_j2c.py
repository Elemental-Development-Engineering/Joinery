from __future__ import annotations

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
    redact_summary,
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

from reference_app import agents as ref_agents  # noqa: E402
from reference_app import auth as ref_auth  # noqa: E402
from reference_app.app import ROLE_SCOPES, create_app  # noqa: E402
from reference_app.command_store import (  # noqa: E402
    SqliteAuditStore,
    SqliteIdempotencyStore,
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


def test_audit_summary_redaction() -> None:
    sentinel = "SUPER_SECRET_BEARER_123"
    cleaned = redact_summary(
        {"title": "Safe", "password": sentinel, "raw_token": sentinel, "unlisted": "drop"},
        allowed_keys=frozenset({"title", "password", "raw_token"}),
    )
    assert cleaned["title"] == "Safe"
    assert cleaned["password"] == "<redacted>"
    assert cleaned["raw_token"] == "<redacted>"
    assert "unlisted" not in cleaned
    assert sentinel not in str(cleaned)


def test_two_independent_instances_reject_cross_instance_token_same_prefix(tmp_path: Path) -> None:
    dir1 = tmp_path / "inst1"
    dir2 = tmp_path / "inst2"
    app1 = create_app(dir1, cookie_config=DEV_COOKIE, token_prefix="ref")
    app2 = create_app(dir2, cookie_config=DEV_COOKIE, token_prefix="ref")
    with TestClient(app1) as c1, TestClient(app2) as c2:
        csrf1 = _claim(c1, dir1)
        _claim(c2, dir2)
        h1 = {"Origin": ORIGIN, "X-CSRF-Token": csrf1}
        col = c1.post("/api/v1/collections", headers=h1, json={"title": "Inst1 Col"}).json()["id"]
        aid = c1.post(
            "/api/v1/agents",
            headers=h1,
            json={"name": "A1", "scopes": ["items:read"], "resource_grants": [col]},
        ).json()["id"]
        tok = c1.post(f"/api/v1/agents/{aid}/credentials", headers=h1, json={}).json()["token"]
        assert tok.startswith("ref_")

        ac1 = TestClient(app1)
        ac2 = TestClient(app2)
        assert (
            ac1.get("/api/v1/collections", headers={"Authorization": f"Bearer {tok}"}).status_code
            == 200
        )
        # Same token prefix, completely separate database -> MUST fail closed with 401.
        assert (
            ac2.get("/api/v1/collections", headers={"Authorization": f"Bearer {tok}"}).status_code
            == 401
        )


def test_pipeline_rollback_on_audit_search_review_and_dry_run(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    db_path = data_dir / "db" / "reference.sqlite3"
    engine = create_db_engine(db_path)
    try:
        with InstanceLock(data_dir, holder="test") as lock:
            upgrade_database(engine, db_path, REF_MIGRATIONS, data_dir=data_dir, instance_lock=lock)
        user, _ = ref_auth.claim_owner(
            engine,
            username="owner",
            display_name="Owner",
            password="correct-horse-battery",
        )

        def reval(_conn: Any) -> Any:
            from joinery.auth import resolve_human_actor

            return resolve_human_actor(
                user_id=user.id, role="owner", disabled=False, role_scopes=ROLE_SCOPES
            )

        # 1. Audit failure rolls back canonical write.
        class FailingAudit:
            def append(self, _conn: Any, _event: Any) -> None:
                raise RuntimeError("audit down")

        p_bad_audit = Pipeline(
            engine, audit_store=FailingAudit(), idempotency_store=SqliteIdempotencyStore()
        )
        with pytest.raises(RuntimeError, match="audit down"):
            p_bad_audit.run(
                CreateCollectionCmd(title="ShouldRollback"),
                actor_revalidator=reval,
                request_id="req-1",
                options=MutationOptions(idempotency_key="k-audit-fail"),
            )
        with engine.connect() as conn:
            assert conn.execute(text("SELECT COUNT(*) FROM collections")).scalar() == 0
            assert conn.execute(text("SELECT COUNT(*) FROM idempotency_records")).scalar() == 0

        # 2. Search-index hook failure rolls back canonical write & audit.
        class FailingSearch:
            def index_change(self, _ctx: CommandContext, _res: CommandResult) -> None:
                raise RuntimeError("search down")

        p_bad_search = Pipeline(
            engine,
            audit_store=SqliteAuditStore(),
            idempotency_store=SqliteIdempotencyStore(),
            search_indexer=FailingSearch(),
        )
        with pytest.raises(RuntimeError, match="search down"):
            p_bad_search.run(
                CreateCollectionCmd(title="ShouldRollbackSearch"),
                actor_revalidator=reval,
                request_id="req-2",
            )
        with engine.connect() as conn:
            assert conn.execute(text("SELECT COUNT(*) FROM collections")).scalar() == 0
            assert conn.execute(text("SELECT COUNT(*) FROM audit_events")).scalar() == 0

        # 3. Review-required policy refuses without canonical mutation.
        class AlwaysReview:
            def requires_review(self, _a: Any, _c: Any, _s: Any) -> bool:
                return True

        p_review = Pipeline(engine, audit_store=SqliteAuditStore(), review_policy=AlwaysReview())
        with pytest.raises(AppError) as exc:
            p_review.run(
                CreateCollectionCmd(title="NeedsReview"),
                actor_revalidator=reval,
                request_id="req-3",
            )
        assert exc.value.status == 409
        assert exc.value.code == "REVIEW_REQUIRED"
        with engine.connect() as conn:
            assert conn.execute(text("SELECT COUNT(*) FROM collections")).scalar() == 0
            assert conn.execute(text("SELECT COUNT(*) FROM audit_events")).scalar() == 0

        # 4. Dry-run leaves zero DB/audit/idempotency writes.
        p_ok = Pipeline(
            engine, audit_store=SqliteAuditStore(), idempotency_store=SqliteIdempotencyStore()
        )
        out = p_ok.run(
            CreateCollectionCmd(title="PreviewOnly"),
            actor_revalidator=reval,
            request_id="req-4",
            options=MutationOptions(dry_run=True, idempotency_key="k-dry"),
        )
        assert out.dry_run is True
        assert out.result["title"] == "PreviewOnly"
        with engine.connect() as conn:
            assert conn.execute(text("SELECT COUNT(*) FROM collections")).scalar() == 0
            assert conn.execute(text("SELECT COUNT(*) FROM audit_events")).scalar() == 0
            assert conn.execute(text("SELECT COUNT(*) FROM idempotency_records")).scalar() == 0
    finally:
        engine.dispose()


def test_idempotency_revisions_rotation_continuity_and_audit_attribution(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    app = create_app(data_dir, cookie_config=DEV_COOKIE)
    with TestClient(app) as client:
        csrf = _claim(client, data_dir)
        hdrs = {"Origin": ORIGIN, "X-CSRF-Token": csrf}

        # Idempotent create + replay + mismatch.
        r1 = client.post(
            "/api/v1/collections",
            headers={**hdrs, "Idempotency-Key": "create-col-1"},
            json={"title": "Idem Col"},
        )
        assert r1.status_code == 201
        cid = r1.json()["id"]
        assert r1.json()["revision"] == 1

        r2 = client.post(
            "/api/v1/collections",
            headers={**hdrs, "Idempotency-Key": "create-col-1"},
            json={"title": "Idem Col"},
        )
        assert r2.status_code == 201
        assert r2.json()["id"] == cid
        assert r2.headers.get("x-idempotent-replay") == "true"

        r_mis = client.post(
            "/api/v1/collections",
            headers={**hdrs, "Idempotency-Key": "create-col-1"},
            json={"title": "Different Title"},
        )
        assert r_mis.status_code == 409
        assert r_mis.json()["error"]["code"] == "IDEMPOTENCY_MISMATCH"

        # Concurrent stale-revision updates: exactly one succeeds (200), other gets 409.
        def try_patch(idx: int) -> int:
            return client.patch(
                f"/api/v1/collections/{cid}",
                headers=hdrs,
                json={"title": f"Rename {idx}", "expected_revision": 1},
            ).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = sorted(pool.map(try_patch, range(2)))
        assert statuses == [200, 409]

        # Dry-run update leaves revision at 2.
        dr = client.patch(
            f"/api/v1/collections/{cid}?dry_run=true",
            headers=hdrs,
            json={"title": "Dry Title", "expected_revision": 2},
        )
        assert dr.status_code == 200
        assert dr.json()["dry_run"] is True
        cur = client.get("/api/v1/collections").json()["items"][0]
        assert cur["revision"] == 2
        assert cur["title"] != "Dry Title"

        # Agent mutation + credential rotation keeps idempotency namespace on stable actor_id.
        aid = client.post(
            "/api/v1/agents",
            headers=hdrs,
            json={
                "name": "Pipeline Agent",
                "scopes": ["items:read", "items:write"],
                "resource_grants": [cid],
            },
        ).json()["id"]
        cred1 = client.post(f"/api/v1/agents/{aid}/credentials", headers=hdrs, json={}).json()
        tok1 = cred1["token"]
        cid1 = cred1["credential_id"]

        ac = TestClient(app)
        ar1 = ac.post(
            "/api/v1/items",
            headers={"Authorization": f"Bearer {tok1}", "Idempotency-Key": "agent-item-1"},
            json={"collection_id": cid, "name": "Agent Item"},
        )
        assert ar1.status_code == 201
        item_id = ar1.json()["id"]

        # Rotate credential -> replay with NEW credential still hits same idempotency record!
        cred2 = client.post(f"/api/v1/agents/{aid}/credentials/{cid1}/rotate", headers=hdrs).json()
        tok2 = cred2["token"]
        ar2 = ac.post(
            "/api/v1/items",
            headers={"Authorization": f"Bearer {tok2}", "Idempotency-Key": "agent-item-1"},
            json={"collection_id": cid, "name": "Agent Item"},
        )
        assert ar2.status_code == 201
        assert ar2.json()["id"] == item_id
        assert ar2.headers.get("x-idempotent-replay") == "true"

        # Revoke credential -> replay MUST now be denied (401).
        client.post(
            f"/api/v1/agents/{aid}/credentials/{cred2['credential_id']}/revoke", headers=hdrs
        )
        assert (
            ac.post(
                "/api/v1/items",
                headers={"Authorization": f"Bearer {tok2}", "Idempotency-Key": "agent-item-1"},
                json={"collection_id": cid, "name": "Agent Item"},
            ).status_code
            == 401
        )

        # Audit feed attributes human AND agent/credential/sponsor accurately.
        events = list_audit_events(app.state.engine, limit=50)
        ops = {e["operation"] for e in events}
        assert "collections.create" in ops
        assert "collections.update" in ops
        assert "items.create" in ops
        agent_evt = next(e for e in events if e["operation"] == "items.create")
        assert agent_evt["actor_id"] == aid
        assert agent_evt["actor_kind"] == "agent"
        assert agent_evt["credential_id"] == cid1
        assert agent_evt["sponsor_id"] is not None
        assert client.get("/api/v1/audit").status_code == 200
        assert ref_agents.list_agents(app.state.engine)[0]["id"] == aid
