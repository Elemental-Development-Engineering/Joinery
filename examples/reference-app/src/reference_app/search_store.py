"""App-owned SQLite FTS5 indexing, canonical-join search, consistency check, and rebuild."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from joinery.auth import require_human_actor, require_scopes
from joinery.commands import AuditStore, CommandContext, CommandResult, build_audit_event
from joinery.contracts.actor import Actor
from joinery.db.engine import WRITE_OPTIONS
from joinery.errors import AppError, ErrorCode
from joinery.search import MAX_PAGE_LIMIT, compile_fts_query, make_plain_snippet
from sqlalchemy import Connection, Engine, text

ALLOWED_ENTITY_TYPES = frozenset({"collection", "item"})


def _upsert_doc(
    conn: Connection,
    *,
    entity_type: str,
    entity_id: str,
    resource_id: str,
    title: str,
    body: str,
) -> None:
    conn.execute(
        text("DELETE FROM search_index WHERE entity_type = :et AND entity_id = :eid"),
        {"et": entity_type, "eid": entity_id},
    )
    conn.execute(
        text(
            "INSERT INTO search_index (entity_type, entity_id, resource_id, title, body) "
            "VALUES (:et, :eid, :rid, :title, :body)"
        ),
        {
            "et": entity_type,
            "eid": entity_id,
            "rid": resource_id,
            "title": title,
            "body": body,
        },
    )


class SqliteFtsSearchIndexer:
    """Transactional FTS5 adapter invoked inside Pipeline and ProposalService transactions."""

    def index_change(self, ctx: CommandContext, result: CommandResult) -> None:
        et = result.entity_type
        if et == "collection":
            _upsert_doc(
                ctx.conn,
                entity_type="collection",
                entity_id=result.entity_id,
                resource_id=result.entity_id,
                title=str(result.payload.get("title", "")),
                body="",
            )
        elif et == "item":
            cid = str(result.payload.get("collection_id", result.resource_id or ""))
            _upsert_doc(
                ctx.conn,
                entity_type="item",
                entity_id=result.entity_id,
                resource_id=cid,
                title=str(result.payload.get("name", "")),
                body=str(result.payload.get("note", "")),
            )

    def delete_document(self, conn: Connection, entity_type: str, entity_id: str) -> None:
        conn.execute(
            text("DELETE FROM search_index WHERE entity_type = :et AND entity_id = :eid"),
            {"et": entity_type, "eid": entity_id},
        )


def verify_search_consistency(engine: Engine) -> dict[str, Any]:
    """Compare search_index against canonical collections and items."""
    with engine.connect() as conn:
        canonical: dict[tuple[str, str], tuple[str, str, str]] = {}
        for r in conn.execute(text("SELECT id, title FROM collections")).fetchall():
            canonical[("collection", str(r[0]))] = (str(r[0]), str(r[1]), "")
        for r in conn.execute(text("SELECT id, collection_id, name, note FROM items")).fetchall():
            canonical[("item", str(r[0]))] = (str(r[1]), str(r[2]), str(r[3]))

        idx_rows = conn.execute(
            text("SELECT entity_type, entity_id, resource_id, title, body FROM search_index")
        ).fetchall()

    seen: dict[tuple[str, str], int] = {}
    orphaned = 0
    stale = 0
    for r in idx_rows:
        key = (str(r[0]), str(r[1]))
        seen[key] = seen.get(key, 0) + 1
        if key not in canonical:
            orphaned += 1
        elif (str(r[2]), str(r[3]), str(r[4])) != canonical[key]:
            stale += 1

    duplicates = sum(1 for cnt in seen.values() if cnt > 1)
    missing = sum(1 for k in canonical if k not in seen)
    ok = orphaned == 0 and stale == 0 and duplicates == 0 and missing == 0
    return {
        "ok": ok,
        "missing": missing,
        "orphaned": orphaned,
        "duplicates": duplicates,
        "stale": stale,
        "canonical_count": len(canonical),
    }


def rebuild_search_index(
    engine: Engine,
    *,
    revalidate: Callable[[Connection, float], Actor],
    audit_store: AuditStore | None = None,
    request_id: str = "maintenance-rebuild",
    clock: Callable[[], float],
) -> dict[str, int]:
    """Deterministically rebuild search_index from canonical collections and items."""
    with engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
        now = clock()
        actor = revalidate(conn, now)
        require_human_actor(actor)
        require_scopes(actor, ("search:maintain",))
        if actor.resource_grants is not None:
            raise AppError(403, ErrorCode.FORBIDDEN, "Search rebuild requires unrestricted access.")
        conn.execute(text("DELETE FROM search_index"))
        c_res = conn.execute(
            text(
                "INSERT INTO search_index (entity_type, entity_id, resource_id, title, body) "
                "SELECT 'collection', id, id, title, '' FROM collections"
            )
        )
        i_res = conn.execute(
            text(
                "INSERT INTO search_index (entity_type, entity_id, resource_id, title, body) "
                "SELECT 'item', id, collection_id, name, note FROM items"
            )
        )
        col_count = int(c_res.rowcount or 0)
        item_count = int(i_res.rowcount or 0)
        total = col_count + item_count
        if audit_store is not None:
            audit_store.append(
                conn,
                build_audit_event(
                    actor=actor,
                    operation="search.rebuild",
                    request_id=request_id,
                    entity_type="search_index",
                    entity_id="global",
                    entity_revision=None,
                    summary={"collections": col_count, "items": item_count, "total": total},
                    occurred_at=now,
                    allowed_summary_keys=frozenset({"collections", "items", "total"}),
                ),
            )
    return {"collections": col_count, "items": item_count, "total": total}


def search_documents(
    engine: Engine,
    actor: Actor,
    *,
    q: str,
    entity_type: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    """Canonical-join authorization-aware FTS5 search.

    Never trusts derived search_index.resource_id or stale indexed text for authorization
    or display. ACL filtering is applied in SQL BEFORE LIMIT/OFFSET.
    """
    require_scopes(actor, ("items:read",))
    if entity_type is not None and entity_type not in ALLOWED_ENTITY_TYPES:
        raise AppError(422, ErrorCode.VALIDATION_FAILED, "Unsupported search entity_type.")
    bounded_limit = max(1, min(limit, MAX_PAGE_LIMIT))
    bounded_offset = max(0, offset)
    compiled = compile_fts_query(q)
    if not compiled:
        return {"query": "", "items": [], "limit": bounded_limit, "offset": bounded_offset}
    if actor.resource_grants is not None and not actor.resource_grants:
        return {"query": q.strip(), "items": [], "limit": bounded_limit, "offset": bounded_offset}

    restricted = actor.resource_grants is not None
    params: dict[str, Any] = {
        "match_expr": compiled,
        "lim": bounded_limit,
        "off": bounded_offset,
    }
    if restricted:
        assert actor.resource_grants is not None
        rids = sorted(actor.resource_grants)
        phs = ", ".join(f":rg{i}" for i in range(len(rids)))
        for i, rv in enumerate(rids):
            params[f"rg{i}"] = rv
        acl_col = f"AND c.id IN ({phs})"
        acl_item = f"AND i.collection_id IN ({phs})"
        score_sel = "NULL AS score"
        order_sql = "entity_type ASC, entity_id ASC"
    else:
        acl_col = ""
        acl_item = ""
        score_sel = "s_score AS score"
        order_sql = "s_score ASC, entity_type ASC, entity_id ASC"

    type_filter = ""
    if entity_type is not None:
        type_filter = "WHERE entity_type = :et"
        params["et"] = entity_type

    sql = (
        "SELECT entity_type, entity_id, resource_id, title, body, "  # noqa: S608
        f"{score_sel} FROM ("
        "  SELECT 'collection' AS entity_type, c.id AS entity_id, c.id AS resource_id, "
        "         c.title AS title, '' AS body, bm25(search_index) AS s_score "
        "  FROM search_index "
        "  INNER JOIN collections c "
        "    ON search_index.entity_type = 'collection' AND search_index.entity_id = c.id "
        " AND search_index.title=c.title AND search_index.body='' "
        f"  WHERE search_index MATCH :match_expr {acl_col} "
        "  UNION ALL "
        "  SELECT 'item' AS entity_type, i.id AS entity_id, i.collection_id AS resource_id, "
        "         i.name AS title, i.note AS body, bm25(search_index) AS s_score "
        "  FROM search_index "
        "  INNER JOIN items i "
        "    ON search_index.entity_type = 'item' AND search_index.entity_id = i.id "
        " AND search_index.title=i.name AND search_index.body=i.note "
        f"  WHERE search_index MATCH :match_expr {acl_item}"
        f") {type_filter} ORDER BY {order_sql} LIMIT :lim OFFSET :off"
    )
    with engine.connect() as conn:
        rows = conn.execute(text(sql), params).mappings().all()

    return {
        "query": q.strip(),
        "limit": bounded_limit,
        "offset": bounded_offset,
        "items": [
            {
                "entity_type": str(r["entity_type"]),
                "entity_id": str(r["entity_id"]),
                "resource_id": str(r["resource_id"]),
                "title": str(r["title"]),
                "snippet": make_plain_snippet(str(r["body"] or r["title"])),
                "score": float(r["score"]) if r["score"] is not None else None,
            }
            for r in rows
        ],
    }
