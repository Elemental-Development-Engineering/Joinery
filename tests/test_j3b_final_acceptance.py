from __future__ import annotations

import sys
from pathlib import Path

from fastapi.testclient import TestClient
from joinery.auth import SessionCookieConfig
from joinery.db.engine import create_db_engine
from joinery.db.migrations import upgrade_database
from joinery.lock import InstanceLock
from sqlalchemy import text

REF_SRC = Path(__file__).resolve().parent.parent / "examples" / "reference-app" / "src"
REF_MIGRATIONS = (
    Path(__file__).resolve().parent.parent / "examples" / "reference-app" / "migrations"
)
if str(REF_SRC) not in sys.path:
    sys.path.insert(0, str(REF_SRC))

from reference_app import search_store as ref_search  # noqa: E402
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


def test_canonical_search_blocks_orphans_poisoned_resource_id_and_moves(tmp_path: Path) -> None:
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
        item_b = owner.post(
            "/api/v1/items",
            headers=o_hdrs,
            json={"collection_id": col_b, "name": "SecretB", "note": "canonicallock"},
        ).json()["id"]

        aid = owner.post(
            "/api/v1/agents",
            headers=o_hdrs,
            json={"name": "A", "scopes": ["items:read"], "resource_grants": [col_a]},
        ).json()["id"]
        tok = owner.post(f"/api/v1/agents/{aid}/credentials", headers=o_hdrs, json={}).json()[
            "token"
        ]
        ac = TestClient(app)
        a_hdrs = {"Authorization": f"Bearer {tok}"}

        # 1. Poison search_index.resource_id for item_b to falsely claim col_a!
        with app.state.engine.begin() as conn:
            conn.execute(
                text("UPDATE search_index SET resource_id = :ca WHERE entity_id = :ib"),
                {"ca": col_a, "ib": item_b},
            )
            # Also insert an orphaned ghost row
            conn.execute(
                text(
                    "INSERT INTO search_index (entity_type, entity_id, resource_id, title, body) "
                    "VALUES ('item', 'ghost-1', :ca, 'Ghost', 'canonicallock')"
                ),
                {"ca": col_a},
            )

        # Agent restricted to col_a MUST see ZERO hits despite poisoned resource_id & orphan!
        assert ac.get("/api/v1/search?q=canonicallock", headers=a_hdrs).json()["items"] == []
        # Owner MUST see item_b (NOT the orphan ghost-1)!
        o_hits = owner.get("/api/v1/search?q=canonicallock").json()["items"]
        assert [h["entity_id"] for h in o_hits] == [item_b]

        # Consistency check detects both stale poisoned resource_id AND orphaned row
        report = ref_search.verify_search_consistency(app.state.engine)
        assert report["ok"] is False
        assert report["orphaned"] == 1
        assert report["stale"] == 1

        # Rebuild restores full canonical equivalence + records search.rebuild audit event
        reb = owner.post("/api/v1/search/rebuild", headers=o_hdrs)
        assert reb.status_code == 200
        assert ref_search.verify_search_consistency(app.state.engine)["ok"] is True
        evts = owner.get("/api/v1/audit?limit=10").json()["items"]
        assert any(e["operation"] == "search.rebuild" for e in evts)

        # Agent CANNOT call search rebuild (403)
        assert ac.post("/api/v1/search/rebuild", headers=a_hdrs).status_code == 403

        # Canonical item move col_b -> col_a immediately grants access to agent A!
        with app.state.engine.begin() as conn:
            conn.execute(
                text("UPDATE items SET collection_id = :ca WHERE id = :ib"),
                {"ca": col_a, "ib": item_b},
            )
        moved_hits = ac.get("/api/v1/search?q=canonicallock", headers=a_hdrs).json()["items"]
        assert [h["entity_id"] for h in moved_hits] == [item_b]
        assert moved_hits[0]["resource_id"] == col_a


def test_populated_0005_to_0006_migration_backfill(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    db_path = data_dir / "db" / "reference.sqlite3"
    engine = create_db_engine(db_path)
    try:
        with InstanceLock(data_dir, holder="test") as lock:
            # Upgrade first to 0005_proposals (pre-search)
            from alembic import command as alembic_command
            from alembic.config import Config

            cfg = Config()
            cfg.set_main_option("script_location", str(REF_MIGRATIONS))
            cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
            alembic_command.upgrade(cfg, "0005_proposals")
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO collections (id, title, revision) VALUES ('c1', 'BackCol', 1)"
                    )
                )
                conn.execute(
                    text(
                        "INSERT INTO items (id, collection_id, name, note, revision) "
                        "VALUES ('i1', 'c1', 'BackItem', 'legacytext', 1)"
                    )
                )
            # Upgrade to 0006_search_fts -> MUST backfill existing rows!
            upgrade_database(engine, db_path, REF_MIGRATIONS, data_dir=data_dir, instance_lock=lock)
        report = ref_search.verify_search_consistency(engine)
        assert report["ok"] is True
        assert report["canonical_count"] == 2
    finally:
        engine.dispose()


def test_stale_text_and_rebuild_revalidation(tmp_path: Path) -> None:
    from sqlalchemy import event

    app = create_app(tmp_path, cookie_config=DEV_COOKIE)
    with TestClient(app) as owner:
        headers = {"Origin": ORIGIN, "X-CSRF-Token": _claim(owner, tmp_path)}
        cid = owner.post("/api/v1/collections", headers=headers, json={"title": "Before"}).json()[
            "id"
        ]
        owner.post(
            "/api/v1/items",
            headers=headers,
            json={"collection_id": cid, "name": "One", "note": "Before"},
        ).raise_for_status()
        with app.state.engine.begin() as conn:
            conn.execute(text("UPDATE collections SET title='After'"))
            conn.execute(text("UPDATE items SET note='After'"))
        assert owner.get("/api/v1/search?q=Before").json()["items"] == []

        @event.listens_for(app.state.engine, "begin")
        def simulate_disable(conn):
            if conn.get_execution_options().get("joinery_begin") == "IMMEDIATE":
                conn.exec_driver_sql("UPDATE users SET disabled=1")

        assert owner.post("/api/v1/search/rebuild", headers=headers).status_code == 401
        assert ref_search.verify_search_consistency(app.state.engine)["stale"] == 2
