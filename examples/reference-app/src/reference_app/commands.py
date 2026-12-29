"""Typed synthetic collection and item commands/queries routed through Joinery Pipeline."""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from typing import Any

from joinery.assets import Assets
from joinery.commands import CommandContext, CommandResult
from joinery.errors import AppError, ErrorCode
from sqlalchemy import Engine, text


def list_collections(engine: Engine, limit: int = -1, offset: int = 0) -> list[dict[str, Any]]:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT id, title, revision, created_at FROM collections "
                "ORDER BY created_at, id LIMIT :lim OFFSET :off"
            ),
            {"lim": limit, "off": offset},
        ).mappings()
        return [dict(r) for r in rows]


def list_items(engine: Engine, limit: int = -1, offset: int = 0) -> list[dict[str, Any]]:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT id, collection_id, name, note, revision, created_at "
                "FROM items ORDER BY created_at, id LIMIT :lim OFFSET :off"
            ),
            {"lim": limit, "off": offset},
        ).mappings()
        return [dict(r) for r in rows]


@dataclass(frozen=True, slots=True)
class CreateCollectionCmd:
    title: str
    operation: str = "collections.create"
    required_scopes: tuple[str, ...] = ("items:write",)
    human_only: bool = True
    requires_expected_revision: bool = False

    def target_resource_id(self) -> str | None:
        return None

    def authorize(self, ctx: CommandContext) -> None:
        if ctx.actor.resource_grants is not None:
            raise AppError(
                403,
                ErrorCode.FORBIDDEN,
                "Resource-scoped actors cannot create new collections.",
            )

    def fingerprint_payload(self) -> dict[str, Any]:
        return {"title": self.title}

    def current_revision(self, ctx: CommandContext) -> int | None:
        del ctx
        return None

    def execute(self, ctx: CommandContext) -> CommandResult:
        cid = str(uuid.uuid4())
        ctx.conn.execute(
            text("INSERT INTO collections (id, title, revision) VALUES (:id, :title, 1)"),
            {"id": cid, "title": self.title},
        )
        row = (
            ctx.conn.execute(
                text("SELECT id, title, revision, created_at FROM collections WHERE id = :id"),
                {"id": cid},
            )
            .mappings()
            .one()
        )
        return CommandResult(
            entity_type="collection",
            entity_id=cid,
            revision=int(row["revision"]),
            resource_id=cid,
            replay_result={
                "entity_type": "collection",
                "id": cid,
                "revision": int(row["revision"]),
            },
            payload=dict(row),
            audit_summary={"fields": ["title"]},
            allowed_audit_keys=frozenset({"fields"}),
        )


@dataclass(frozen=True, slots=True)
class UpdateCollectionCmd:
    collection_id: str
    title: str
    operation: str = "collections.update"
    required_scopes: tuple[str, ...] = ("items:write",)
    human_only: bool = False
    requires_expected_revision: bool = True

    def target_resource_id(self) -> str | None:
        return self.collection_id

    def authorize(self, ctx: CommandContext) -> None:
        del ctx

    def fingerprint_payload(self) -> dict[str, Any]:
        return {"collection_id": self.collection_id, "title": self.title}

    def current_revision(self, ctx: CommandContext) -> int | None:
        val = ctx.conn.execute(
            text("SELECT revision FROM collections WHERE id = :id"),
            {"id": self.collection_id},
        ).scalar()
        return int(val) if val is not None else None

    def execute(self, ctx: CommandContext) -> CommandResult:
        if not self.title.strip():
            raise AppError(422, ErrorCode.VALIDATION_FAILED, "Title must not be empty.")
        res = ctx.conn.execute(
            text("UPDATE collections SET title = :title, revision = revision + 1 WHERE id = :id"),
            {"id": self.collection_id, "title": self.title.strip()},
        )
        if not res.rowcount:
            raise AppError(404, ErrorCode.NOT_FOUND, "Collection not found.")
        row = (
            ctx.conn.execute(
                text("SELECT id, title, revision, created_at FROM collections WHERE id = :id"),
                {"id": self.collection_id},
            )
            .mappings()
            .one()
        )
        return CommandResult(
            entity_type="collection",
            entity_id=self.collection_id,
            revision=int(row["revision"]),
            resource_id=self.collection_id,
            replay_result={
                "entity_type": "collection",
                "id": self.collection_id,
                "revision": int(row["revision"]),
            },
            payload=dict(row),
            audit_summary={"fields": ["title"]},
            allowed_audit_keys=frozenset({"fields"}),
        )


@dataclass(frozen=True, slots=True)
class CreateItemCmd:
    collection_id: str
    name: str
    note: str = ""
    operation: str = "items.create"
    required_scopes: tuple[str, ...] = ("items:write",)
    human_only: bool = False
    requires_expected_revision: bool = False

    def target_resource_id(self) -> str | None:
        return self.collection_id

    def authorize(self, ctx: CommandContext) -> None:
        del ctx

    def fingerprint_payload(self) -> dict[str, Any]:
        return {"collection_id": self.collection_id, "name": self.name, "note": self.note}

    def current_revision(self, ctx: CommandContext) -> int | None:
        del ctx
        return None

    def execute(self, ctx: CommandContext) -> CommandResult:
        exists = ctx.conn.execute(
            text("SELECT 1 FROM collections WHERE id = :id"),
            {"id": self.collection_id},
        ).first()
        if exists is None:
            raise AppError(404, ErrorCode.NOT_FOUND, "Collection not found.")
        iid = str(uuid.uuid4())
        ctx.conn.execute(
            text(
                "INSERT INTO items (id, collection_id, name, note, revision) "
                "VALUES (:id, :cid, :name, :note, 1)"
            ),
            {"id": iid, "cid": self.collection_id, "name": self.name, "note": self.note},
        )
        row = (
            ctx.conn.execute(
                text(
                    "SELECT id, collection_id, name, note, revision, created_at "
                    "FROM items WHERE id = :id"
                ),
                {"id": iid},
            )
            .mappings()
            .one()
        )
        return CommandResult(
            entity_type="item",
            entity_id=iid,
            revision=int(row["revision"]),
            resource_id=self.collection_id,
            replay_result={"entity_type": "item", "id": iid, "revision": int(row["revision"])},
            payload=dict(row),
            audit_summary={"collection_id": self.collection_id, "fields": ["name", "note"]},
            allowed_audit_keys=frozenset({"collection_id", "fields"}),
        )


@dataclass(frozen=True, slots=True)
class UpdateItemCmd:
    item_id: str
    collection_id: str
    name: str
    note: str = ""
    operation: str = "items.update"
    required_scopes: tuple[str, ...] = ("items:write",)
    human_only: bool = False
    requires_expected_revision: bool = True

    def target_resource_id(self) -> str | None:
        return self.collection_id

    def authorize(self, ctx: CommandContext) -> None:
        del ctx

    def fingerprint_payload(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "collection_id": self.collection_id,
            "name": self.name,
            "note": self.note,
        }

    def current_revision(self, ctx: CommandContext) -> int | None:
        val = ctx.conn.execute(
            text("SELECT revision FROM items WHERE id = :id AND collection_id = :cid"),
            {"id": self.item_id, "cid": self.collection_id},
        ).scalar()
        return int(val) if val is not None else None

    def execute(self, ctx: CommandContext) -> CommandResult:
        if not self.name.strip():
            raise AppError(422, ErrorCode.VALIDATION_FAILED, "Item name must not be empty.")
        res = ctx.conn.execute(
            text(
                "UPDATE items SET name = :name, note = :note, revision = revision + 1 "
                "WHERE id = :id AND collection_id = :cid"
            ),
            {
                "id": self.item_id,
                "cid": self.collection_id,
                "name": self.name.strip(),
                "note": self.note,
            },
        )
        if not res.rowcount:
            raise AppError(404, ErrorCode.NOT_FOUND, "Item not found.")
        row = (
            ctx.conn.execute(
                text(
                    "SELECT id, collection_id, name, note, revision, created_at "
                    "FROM items WHERE id = :id"
                ),
                {"id": self.item_id},
            )
            .mappings()
            .one()
        )
        return CommandResult(
            entity_type="item",
            entity_id=self.item_id,
            revision=int(row["revision"]),
            resource_id=self.collection_id,
            replay_result={
                "entity_type": "item",
                "id": self.item_id,
                "revision": int(row["revision"]),
            },
            payload=dict(row),
            audit_summary={"collection_id": self.collection_id, "fields": ["name", "note"]},
            allowed_audit_keys=frozenset({"collection_id", "fields"}),
        )


@dataclass(frozen=True)
class AttachImage:
    collection_id: str
    variants: dict[str, bytes]
    store: Assets
    operation: str = "images.attach"
    required_scopes: tuple[str, ...] = ("items:write",)
    human_only: bool = True
    requires_expected_revision: bool = False

    def target_resource_id(self) -> str:
        return self.collection_id

    def authorize(self, ctx: CommandContext) -> None:
        if not ctx.conn.scalar(
            text("SELECT 1 FROM collections WHERE id=:id"), {"id": self.collection_id}
        ):
            raise AppError(404, ErrorCode.NOT_FOUND, "Unknown collection")

    def fingerprint_payload(self) -> dict[str, Any]:
        return {
            "collection_id": self.collection_id,
            "digest": hashlib.sha256(self.variants["master"]).hexdigest(),
        }

    def current_revision(self, ctx: CommandContext) -> None:
        return None

    def execute(self, ctx: CommandContext) -> CommandResult:
        try:
            ref = self.store.attach(ctx.conn, self.collection_id, self.variants, "upload")
        except OverflowError as exc:
            raise AppError(413, ErrorCode.REQUEST_TOO_LARGE, "Asset quota exceeded") from exc
        return CommandResult(
            entity_type="image",
            entity_id=ref,
            revision=1,
            resource_id=self.collection_id,
            payload={"id": ref, "variants": list(self.variants)},
        )
