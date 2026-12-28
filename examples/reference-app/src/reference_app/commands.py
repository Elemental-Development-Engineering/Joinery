"""Typed synthetic collection and item commands/queries."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from joinery.db.engine import WRITE_OPTIONS
from joinery.errors import AppError, ErrorCode
from sqlalchemy import Engine, text


@dataclass(frozen=True, slots=True)
class CreateCollectionCommand:
    title: str


@dataclass(frozen=True, slots=True)
class CreateItemCommand:
    collection_id: str
    name: str
    note: str = ""


def list_collections(engine: Engine) -> list[dict[str, Any]]:
    with engine.connect() as conn:
        rows = conn.execute(
            text("SELECT id, title, created_at FROM collections ORDER BY created_at, id")
        ).mappings()
        return [dict(r) for r in rows]


def create_collection(engine: Engine, cmd: CreateCollectionCommand) -> dict[str, Any]:
    cid = str(uuid.uuid4())
    with engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
        conn.execute(
            text("INSERT INTO collections (id, title) VALUES (:id, :title)"),
            {"id": cid, "title": cmd.title},
        )
        row = (
            conn.execute(
                text("SELECT id, title, created_at FROM collections WHERE id = :id"),
                {"id": cid},
            )
            .mappings()
            .one()
        )
        return dict(row)


def list_items(engine: Engine) -> list[dict[str, Any]]:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT id, collection_id, name, note, created_at "
                "FROM items ORDER BY created_at, id"
            )
        ).mappings()
        return [dict(r) for r in rows]


def create_item(engine: Engine, cmd: CreateItemCommand) -> dict[str, Any]:
    iid = str(uuid.uuid4())
    with engine.connect().execution_options(**WRITE_OPTIONS) as conn, conn.begin():
        exists = conn.execute(
            text("SELECT 1 FROM collections WHERE id = :id"),
            {"id": cmd.collection_id},
        ).first()
        if exists is None:
            raise AppError(404, ErrorCode.NOT_FOUND, "Collection not found.")
        conn.execute(
            text(
                "INSERT INTO items (id, collection_id, name, note) VALUES (:id, :cid, :name, :note)"
            ),
            {"id": iid, "cid": cmd.collection_id, "name": cmd.name, "note": cmd.note},
        )
        row = (
            conn.execute(
                text("SELECT id, collection_id, name, note, created_at FROM items WHERE id = :id"),
                {"id": iid},
            )
            .mappings()
            .one()
        )
        return dict(row)
