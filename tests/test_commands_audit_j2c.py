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

from reference_app import auth as ref_auth  # noqa: E402
from reference_app.app import ROLE_SCOPES, create_app  # noqa: E402
from reference_app.command_store import (  # noqa: E402
    SqliteAuditStore,
    SqliteIdempotencyStore,
    list_audit_events,
    purge_expired_idempotency,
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


def test_audit_summary_fails_closed_and_redacts_sentinels() -> None:
    sentinel = "SUPER_SECRET_BEARER_123"
    # Missing allowlist MUST fail closed to {}!
    assert redact_summary({"title": sentinel}) == {}
    cleaned = redact_summary(
        {"fields": ["title"], "password": sentinel, "raw_token": sentinel, "unlisted": sentinel},
        allowed_keys=frozenset({"fields", "password", "raw_token"}),
    )
    assert cleaned["fields"] == ["title"]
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
        ac1 = TestClient(app1)
        ac2 = TestClient(app2)
        assert (
            ac1.get("/api/v1/collections", headers={"Authorization": f"Bearer {tok}"}).status_code
            == 200
        )
        assert (
            ac2.get("/api/v1/collections", headers={"Authorization": f"Bearer {tok}"}).status_code
            == 401
        )


def test_pipeline_rollback_missing_store_review_dry_run_and_cleanup(tmp_path: Path) -> None:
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

        def reval(_conn: Any, _now: float) -> Any:
            from joinery.auth import resolve_human_actor

            return resolve_human_actor(
                user_id=user.id, role="owner", disabled=False, role_scopes=ROLE_SCOPES
            )

        # Missing idempotency store rejects supplied Idempotency-Key
        p_no_idem = Pipeline(engine, audit_store=SqliteAuditStore())
        with pytest.raises(AppError) as no_idem_exc:
            p_no_idem.run(
                CreateCollectionCmd(title="NoStore"),
                actor_revalidator=reval,
                request_id="req-ns",
                options=MutationOptions(idempotency_key="k-1"),
            )
        assert no_idem_exc.value.status == 400

        # Invalid retention TTL rejected
        p_ok = Pipeline(
            engine, audit_store=SqliteAuditStore(), idempotency_store=SqliteIdempotencyStore()
        )
        with pytest.raises(AppError) as ttl_exc:
            p_ok.run(
                CreateCollectionCmd(title="BadTTL"),
                actor_revalidator=reval,
                request_id="req-ttl",
                options=MutationOptions(idempotency_key="k-ttl", idempotency_ttl_seconds=-5),
            )
        assert ttl_exc.value.status == 422

        # Audit failure rolls back canonical write & idempotency record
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

        # Search-index hook failure rolls back canonical write & audit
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

        # Review-required policy refuses non-dry-run & exposes review_required on dry-run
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
        rev_dry = p_review.run(
            CreateCollectionCmd(title="NeedsReviewDry"),
            actor_revalidator=reval,
            request_id="req-3d",
            options=MutationOptions(dry_run=True),
        )
        assert rev_dry.dry_run is True
        assert rev_dry.review_required is True
        with engine.connect() as conn:
            assert conn.execute(text("SELECT COUNT(*) FROM collections")).scalar() == 0

        # Bounded expired-record cleanup
        p_ok.run(
            CreateCollectionCmd(title="ExpireMe"),
            actor_revalidator=reval,
            request_id="req-exp",
            options=MutationOptions(idempotency_key="k-exp", idempotency_ttl_seconds=10),
        )
        assert purge_expired_idempotency(engine, now=9_999_999_999.0, limit=50) == 1
    finally:
        engine.dispose()


def test_pre_replay_authz_same_conn_revalidation_and_duplicate_key_header(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    app = create_app(data_dir, cookie_config=DEV_COOKIE)
    with TestClient(app) as client:
        csrf = _claim(client, data_dir)
        hdrs = {"Origin": ORIGIN, "X-CSRF-Token": csrf}

        # Duplicate Idempotency-Key header rejected with 400
        dup = client.post(
            "/api/v1/collections",
            headers=[
                ("Origin", ORIGIN),
                ("X-CSRF-Token", csrf),
                ("Idempotency-Key", "k1"),
                ("Idempotency-Key", "k2"),
            ],
            json={"title": "Dup"},
        )
        assert dup.status_code == 400

        # Unrestricted agent creates collection with idempotency key
        aid = client.post(
            "/api/v1/agents",
            headers=hdrs,
            json={"name": "Creator", "scopes": ["items:read", "items:write"]},
        ).json()["id"]
        cred = client.post(f"/api/v1/agents/{aid}/credentials", headers=hdrs, json={}).json()
        tok = cred["token"]
        ac = TestClient(app)
        a_hdrs = {"Authorization": f"Bearer {tok}", "Idempotency-Key": "create-via-agent"}
        sentinel = "PRIVATE_TITLE_SENTINEL_999"
        # Agent collections.create is DENY under J2-D mandatory review policy
        assert (
            ac.post("/api/v1/collections", headers=a_hdrs, json={"title": sentinel}).status_code
            == 403
        )
        # Owner creates collection with idempotency key; free-text sentinel stays out of audit
        r1 = client.post(
            "/api/v1/collections",
            headers={**hdrs, "Idempotency-Key": "create-via-owner"},
            json={"title": sentinel},
        )
        assert r1.status_code == 201
        cid = r1.json()["id"]

        # Free-text title sentinel MUST NOT appear in audit summaries!
        events = list_audit_events(app.state.engine, limit=50)
        assert all(sentinel not in json.dumps(e["summary"]) for e in events)

        # Owner becomes resource-scoped to [] -> replay MUST be denied (403), NOT cached 201!
        with app.state.engine.begin() as conn:
            conn.execute(text("UPDATE users SET resource_grants_json = '[]'"))
        assert (
            client.post(
                "/api/v1/collections",
                headers={**hdrs, "Idempotency-Key": "create-via-owner"},
                json={"title": sentinel},
            ).status_code
            == 403
        )

        # Restore unrestricted owner -> replay succeeds with X-Idempotent-Replay!
        with app.state.engine.begin() as conn:
            conn.execute(text("UPDATE users SET resource_grants_json = NULL"))
        r_rep = client.post(
            "/api/v1/collections",
            headers={**hdrs, "Idempotency-Key": "create-via-owner"},
            json={"title": sentinel},
        )
        assert r_rep.status_code == 201
        assert r_rep.json()["id"] == cid
        assert r_rep.headers.get("x-idempotent-replay") == "true"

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

        # Owner with audit:read can read audit feed; agent denied (403).
        assert client.get("/api/v1/audit").status_code == 200
        assert (
            ac.get("/api/v1/audit", headers={"Authorization": f"Bearer {tok}"}).status_code == 403
        )
