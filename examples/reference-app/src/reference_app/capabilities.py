"""Authoritative reference-app operation metadata and executable bindings."""

from __future__ import annotations

from typing import Any

from joinery.auth import require_scopes
from joinery.contracts.actor import Actor
from joinery.contracts.registry import ApplicationRegistry, OperationSpec
from joinery.errors import ErrorCode
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Engine, text

from . import commands
from . import search_store as ref_search


class PageInput(BaseModel):
    limit: int = Field(10, ge=1, le=20)
    offset: int = Field(0, ge=0, le=1000000)
    model_config = ConfigDict(extra="forbid", strict=True)


class CollectionOut(BaseModel):
    id: str
    title: str
    revision: int
    created_at: str


class CollectionListOut(BaseModel):
    items: list[CollectionOut]


class ItemOut(BaseModel):
    id: str
    collection_id: str
    name: str
    note: str
    revision: int
    created_at: str


class ItemListOut(BaseModel):
    items: list[ItemOut]


class CreateCollectionIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    title: str = Field(min_length=1, max_length=200)


class UpdateCollectionIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    collection_id: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=200)
    expected_revision: int | None = Field(default=None, ge=1)


class CreateItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    collection_id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=200)
    note: str = Field(default="", max_length=2000)


class UpdateItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    item_id: str = Field(min_length=1, max_length=64)
    collection_id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=200)
    note: str = Field(default="", max_length=2000)
    expected_revision: int | None = Field(default=None, ge=1)


class ApproveProposalIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    proposal_id: str = Field(min_length=1, max_length=64)
    rationale: str = Field(default="", max_length=500)


class SearchQueryIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    q: str = Field(default="", max_length=256)
    entity_type: str | None = Field(default=None, max_length=32)
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=1000000)


class SearchHitOut(BaseModel):
    entity_type: str
    entity_id: str
    resource_id: str
    title: str
    snippet: str
    score: float | None = None


class SearchResultOut(BaseModel):
    query: str
    limit: int
    offset: int
    items: list[SearchHitOut]


class ProposalReceiptOut(BaseModel):
    proposal_id: str
    status: str


def query_collections(
    engine: Engine, actor: Actor, *, limit: int = -1, offset: int = 0
) -> dict[str, Any]:
    """Authorization-aware collections query shared by REST and MCP."""
    require_scopes(actor, ("items:read",))
    if actor.resource_grants is not None:
        if not actor.resource_grants:
            return {"items": []}
        ids = sorted(actor.resource_grants)
        placeholders = ", ".join(f":id{i}" for i in range(len(ids)))
        params = {f"id{i}": v for i, v in enumerate(ids)}
        with engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT id, title, revision, created_at FROM collections "  # noqa: S608
                    f"WHERE id IN ({placeholders}) "
                    "ORDER BY created_at, id LIMIT :lim OFFSET :off"
                ),
                {**params, "lim": limit, "off": offset},
            ).mappings()
            return {"items": [dict(r) for r in rows]}
    return {"items": commands.list_collections(engine, limit, offset)}


def query_items(
    engine: Engine, actor: Actor, *, limit: int = -1, offset: int = 0
) -> dict[str, Any]:
    """Authorization-aware items query shared by REST and MCP."""
    require_scopes(actor, ("items:read",))
    if actor.resource_grants is not None:
        if not actor.resource_grants:
            return {"items": []}
        ids = sorted(actor.resource_grants)
        placeholders = ", ".join(f":id{i}" for i in range(len(ids)))
        params = {f"id{i}": v for i, v in enumerate(ids)}
        with engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT id, collection_id, name, note, revision, created_at "  # noqa: S608
                    f"FROM items WHERE collection_id IN ({placeholders}) "
                    "ORDER BY created_at, id LIMIT :lim OFFSET :off"
                ),
                {**params, "lim": limit, "off": offset},
            ).mappings()
            return {"items": [dict(r) for r in rows]}
    return {"items": commands.list_items(engine, limit, offset)}


def _make_create_collection(m: BaseModel) -> commands.CreateCollectionCmd:
    assert isinstance(m, CreateCollectionIn)
    return commands.CreateCollectionCmd(title=m.title)


def _make_update_collection(m: BaseModel) -> commands.UpdateCollectionCmd:
    assert isinstance(m, UpdateCollectionIn)
    return commands.UpdateCollectionCmd(collection_id=m.collection_id, title=m.title)


def _make_create_item(m: BaseModel) -> commands.CreateItemCmd:
    assert isinstance(m, CreateItemIn)
    return commands.CreateItemCmd(collection_id=m.collection_id, name=m.name, note=m.note)


def _make_update_item(m: BaseModel) -> commands.UpdateItemCmd:
    assert isinstance(m, UpdateItemIn)
    return commands.UpdateItemCmd(
        item_id=m.item_id, collection_id=m.collection_id, name=m.name, note=m.note
    )


def _approve_lifecycle(svc: Any, proposal_id: str, **kw: Any) -> Any:
    return svc.approve(proposal_id, **kw)


def build_application_registry() -> ApplicationRegistry:
    reg = ApplicationRegistry()
    reg.register(
        OperationSpec(
            operation="collections.list",
            version=1,
            title="List collections",
            description="Return collections visible to the caller.",
            input_model=PageInput,
            output_model=CollectionListOut,
            read_only=True,
            required_scopes=("items:read",),
            supports_idempotency=False,
            supports_dry_run=False,
            query_handler=query_collections,
        )
    )
    reg.register(
        OperationSpec(
            operation="items.list",
            version=1,
            title="List items",
            description="Return items visible to the caller.",
            input_model=PageInput,
            output_model=ItemListOut,
            read_only=True,
            required_scopes=("items:read",),
            supports_idempotency=False,
            supports_dry_run=False,
            query_handler=query_items,
        )
    )
    reg.register(
        OperationSpec(
            operation="collections.create",
            version=1,
            title="Create collection",
            description="Create a new top-level collection.",
            input_model=CreateCollectionIn,
            output_model=CollectionOut,
            required_scopes=("items:write",),
            human_only=True,
            command_factory=_make_create_collection,
            error_codes=(
                ErrorCode.UNAUTHENTICATED,
                ErrorCode.FORBIDDEN,
                ErrorCode.HUMAN_REQUIRED,
                ErrorCode.VALIDATION_FAILED,
                ErrorCode.IDEMPOTENCY_MISMATCH,
            ),
        )
    )
    reg.register(
        OperationSpec(
            operation="collections.update",
            version=1,
            title="Update collection",
            description="Rename a collection with optimistic concurrency control.",
            input_model=UpdateCollectionIn,
            output_model=CollectionOut,
            required_scopes=("items:write",),
            requires_expected_revision=True,
            may_require_review=True,
            command_factory=_make_update_collection,
            error_codes=(
                ErrorCode.UNAUTHENTICATED,
                ErrorCode.FORBIDDEN,
                ErrorCode.NOT_FOUND,
                ErrorCode.PRECONDITION_REQUIRED,
                ErrorCode.REVISION_CONFLICT,
                ErrorCode.VALIDATION_FAILED,
                ErrorCode.IDEMPOTENCY_MISMATCH,
            ),
        )
    )
    reg.register(
        OperationSpec(
            operation="items.create",
            version=1,
            title="Create item",
            description="Add an item inside an accessible collection.",
            input_model=CreateItemIn,
            output_model=ItemOut,
            required_scopes=("items:write",),
            command_factory=_make_create_item,
        )
    )
    reg.register(
        OperationSpec(
            operation="items.update",
            version=1,
            title="Update item",
            description="Update an existing item with optimistic concurrency control.",
            input_model=UpdateItemIn,
            output_model=ItemOut,
            required_scopes=("items:write",),
            requires_expected_revision=True,
            may_require_review=True,
            command_factory=_make_update_item,
            error_codes=(
                ErrorCode.UNAUTHENTICATED,
                ErrorCode.FORBIDDEN,
                ErrorCode.NOT_FOUND,
                ErrorCode.PRECONDITION_REQUIRED,
                ErrorCode.REVISION_CONFLICT,
                ErrorCode.VALIDATION_FAILED,
                ErrorCode.IDEMPOTENCY_MISMATCH,
            ),
        )
    )
    reg.register(
        OperationSpec(
            operation="proposals.approve",
            version=1,
            title="Approve proposal",
            description="Human-only approval and atomic execution of a pending proposal.",
            input_model=ApproveProposalIn,
            output_model=ProposalReceiptOut,
            required_scopes=("proposals:review",),
            human_only=True,
            supports_idempotency=False,
            supports_dry_run=False,
            lifecycle_handler=_approve_lifecycle,
        )
    )
    reg.register(
        OperationSpec(
            operation="search.query",
            version=1,
            title="Search collections and items",
            description="Authorization-aware SQLite FTS5 literal search.",
            input_model=SearchQueryIn,
            output_model=SearchResultOut,
            read_only=True,
            required_scopes=("items:read",),
            supports_idempotency=False,
            supports_dry_run=False,
            query_handler=ref_search.search_documents,
        )
    )
    return reg
