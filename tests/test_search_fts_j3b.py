from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from joinery.auth import SessionCookieConfig, resolve_human_actor
from joinery.commands import CommandContext, CommandResult, Pipeline
from joinery.db.engine import create_db_engine
from joinery.db.migrations import upgrade_database
from joinery.errors import AppError
from joinery.lock import InstanceLock
from joinery.search import compile_fts_query
from sqlalchemy import text

REF_SRC = Path(__file__).resolve().parent.parent / "examples" / "reference-app" / "src"
REF_MIGRATIONS = (
    Path(__file__).resolve().parent.parent / "examples" / "reference-app" / "migrations"
)
if str(REF_SRC) not in sys.path:
    sys.path.insert(0, str(REF_SRC))

from reference_app import auth as ref_auth  # noqa: E402
from reference_app import command_store as ref_cmd_store  # noqa: E402
from reference_app.app import ROLE_SCOPES, create_app  # noqa: E402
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


def test_compile_fts_query_neutralizes_operators_and_bounds() -> None:
    assert compile_fts_query("") == ""
    assert compile_fts_query("   !!!   ") == ""
    assert (
        compile_fts_query('alpha "OR" NOT title:beta')
        == '"alpha" AND "OR" AND "NOT" AND "title" AND "beta"'
    )
    assert compile_fts_query("café résumé") == '"café" AND "résumé"'
    with pytest.raises(AppError) as exc:
        compile_fts_query("a" * 300)
    assert exc.value.status == 422
    with pytest.raises(AppError) as exc2:
        compile_fts_query(" ".join(f"w{i}" for i in range(20)))
    assert exc2.value.status == 422


def test_search_authz_proposals_dry_run_rebuild_and_sponsor_revocation(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    app = create_app(data_dir, cookie_config=DEV_COOKIE)
    with TestClient(app) as owner:
        csrf = _claim(owner, data_dir)
        o_hdrs = {"Origin": ORIGIN, "X-CSRF-Token": csrf}

        col_a = owner.post(
            "/api/v1/collections", headers=o_hdrs, json={"title": "Shared Alpha"}
        ).json()["id"]
        col_b = owner.post(
            "/api/v1/collections", headers=o_hdrs, json={"title": "Secret Beta"}
        ).json()["id"]
        owner.post(
            "/api/v1/items",
            headers=o_hdrs,
            json={"collection_id": col_b, "name": "Needle Beta", "note": "secretword"},
        )
        aid = owner.post(
            "/api/v1/agents",
            headers=o_hdrs,
            json={
                "name": "SearchAgent",
                "scopes": ["items:read", "items:write"],
                "resource_grants": [col_a],
            },
        ).json()["id"]
        tok = owner.post(f"/api/v1/agents/{aid}/credentials", headers=o_hdrs, json={}).json()[
            "token"
        ]
        ac = TestClient(app)
        a_hdrs = {"Authorization": f"Bearer {tok}"}

        # Agent creates searchable item in col_a
        item_res = ac.post(
            "/api/v1/items",
            headers=a_hdrs,
            json={"collection_id": col_a, "name": "Needle Alpha", "note": "secretword"},
        )
        assert item_res.status_code == 201
        item_id = item_res.json()["id"]

        # Unrestricted owner sees BOTH alpha & beta with BM25 scores
        o_hits = owner.get("/api/v1/search?q=secretword").json()["items"]
        assert len(o_hits) == 2
        assert all(h["score"] is not None for h in o_hits)

        # Restricted agent sees ONLY col_a with score=None (no BM25 leakage!)
        a_hits = ac.get("/api/v1/search?q=secretword", headers=a_hdrs).json()["items"]
        assert [h["entity_id"] for h in a_hits] == [item_id]
        assert a_hits[0]["score"] is None

        # Dry-run update leaves search unchanged
        dr = owner.patch(
            f"/api/v1/collections/{col_a}?dry_run=true",
            headers=o_hdrs,
            json={"title": "DryPhantom", "expected_revision": 1},
        )
        assert dr.status_code == 200
        assert owner.get("/api/v1/search?q=DryPhantom").json()["items"] == []

        # Pending proposal leaves search on pre-approval content until approved
        p_res = ac.patch(
            f"/api/v1/collections/{col_a}",
            headers=a_hdrs,
            json={"title": "ApprovedGamma", "expected_revision": 1},
        )
        assert p_res.status_code == 202
        pid = p_res.json()["proposal_id"]
        assert owner.get("/api/v1/search?q=ApprovedGamma").json()["items"] == []

        assert (
            owner.post(f"/api/v1/proposals/{pid}/approve", headers=o_hdrs, json={}).status_code
            == 200
        )
        hits_after = ac.get("/api/v1/search?q=ApprovedGamma", headers=a_hdrs).json()["items"]
        assert [h["entity_id"] for h in hits_after] == [col_a]

        # Empty resource allowlist returns ZERO results
        with app.state.engine.begin() as conn:
            conn.execute(
                text("UPDATE agents SET resource_grants_json = '[]' WHERE id = :id"), {"id": aid}
            )
        assert ac.get("/api/v1/search?q=secretword", headers=a_hdrs).json()["items"] == []

        # Rebuild repairs corrupted/stale search_index atomically
        with app.state.engine.begin() as conn:
            conn.execute(text("DELETE FROM search_index"))
            conn.execute(
                text(
                    "INSERT INTO search_index (entity_type, entity_id, resource_id, title, body) "
                    "VALUES ('item', 'orphan', 'orphan', 'OrphanDoc', 'ghost')"
                )
            )
        # Canonical join hides orphaned FTS rows even before rebuild!
        assert owner.get("/api/v1/search?q=OrphanDoc").json()["items"] == []
        reb = owner.post("/api/v1/search/rebuild", headers=o_hdrs)
        assert reb.status_code == 200
        assert reb.json()["total"] == 4
        assert owner.get("/api/v1/search?q=OrphanDoc").json()["items"] == []
        assert len(owner.get("/api/v1/search?q=secretword").json()["items"]) == 2


def test_search_indexer_failure_rolls_back_canonical_and_audit(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    db_path = data_dir / "db" / "reference.sqlite3"
    engine = create_db_engine(db_path)
    try:
        with InstanceLock(data_dir, holder="test") as lock:
            upgrade_database(engine, db_path, REF_MIGRATIONS, data_dir=data_dir, instance_lock=lock)
        user, _ = ref_auth.claim_owner(
            engine, username="owner", display_name="Owner", password="correct-horse-battery"
        )

        class BrokenIndex:
            def index_change(self, _ctx: CommandContext, _res: CommandResult) -> None:
                raise RuntimeError("fts exploded")

        p = Pipeline(
            engine, audit_store=ref_cmd_store.SqliteAuditStore(), search_indexer=BrokenIndex()
        )
        with pytest.raises(RuntimeError, match="fts exploded"):
            p.run(
                CreateCollectionCmd(title="NoPersist"),
                actor_revalidator=lambda _c, _t: resolve_human_actor(
                    user_id=user.id, role="owner", disabled=False, role_scopes=ROLE_SCOPES
                ),
                request_id="req-fts-fail",
            )
        with engine.connect() as conn:
            assert conn.execute(text("SELECT COUNT(*) FROM collections")).scalar() == 0
            assert conn.execute(text("SELECT COUNT(*) FROM audit_events")).scalar() == 0
    finally:
        engine.dispose()
