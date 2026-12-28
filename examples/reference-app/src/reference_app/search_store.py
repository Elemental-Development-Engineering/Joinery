"""App-owned SQLite FTS5 indexing, rebuild, and authorization-aware search."""

from __future__ import annotations

from typing import Any

from joinery.auth import require_scopes
from joinery.commands import CommandContext, CommandResult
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
            title = str(result.payload.get("title", ""))
            _upsert_doc(
                ctx.conn,
                entity_type="collection",
                entity_id=result.entity_id,
                resource_id=result.entity_id,
                title=title,
                body="",
            )
        elif et == "item":
            cid = str(result.payload.get("collection_id", result.resource_id or ""))
            name = str(result.payload.get("name", ""))
            note = str(result.payload.get("note", ""))
            _upsert_doc(
                ctx.conn,
                entity_type="item",
                entity_id=result.entity_id,
                resource_id=cid,
                title=name,
                body=note,
            )


def rebuild_search_index(engine: Engine) -> dict[str, int]:
    """Deterministically rebuild search_index from canonical collections and items."""
    with engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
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
    return {"collections": col_count, "items": item_count, "total": col_count + item_count}


def search_documents(
    engine: Engine,
    actor: Actor,
    *,
    q: str,
    entity_type: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    """Authorization-aware FTS5 search: ACLs enforced in SQL before LIMIT/OFFSET.

    Restricted actors receive deterministic ordering with NO corpus-wide BM25 score.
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

    clauses = ["search_index MATCH :match_expr"]
    params: dict[str, Any] = {
        "match_expr": compiled,
        "lim": bounded_limit,
        "off": bounded_offset,
    }
    if entity_type is not None:
        clauses.append("entity_type = :et")
        params["et"] = entity_type

    restricted = actor.resource_grants is not None
    if actor.resource_grants is not None:
        rids = sorted(actor.resource_grants)
        phs = ", ".join(f":rg{i}" for i in range(len(rids)))
        for i, rv in enumerate(rids):
            params[f"rg{i}"] = rv
        clauses.append(f"resource_id IN ({phs})")

    where_sql = " AND ".join(clauses)
    if restricted:
        order_sql = "entity_type ASC, entity_id ASC"
        score_select = "NULL AS score"
    else:
        order_sql = "bm25(search_index) ASC, entity_type ASC, entity_id ASC"
        score_select = "bm25(search_index) AS score"

    with engine.connect() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT entity_type, entity_id, resource_id, title, body, "  # noqa: S608
                    f"{score_select} FROM search_index WHERE {where_sql} "
                    f"ORDER BY {order_sql} LIMIT :lim OFFSET :off"
                ),
                params,
            )
            .mappings()
            .all()
        )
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
