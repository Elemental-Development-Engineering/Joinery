"""Authoritative reference-app operation metadata registry for REST, CLI, and MCP."""

from __future__ import annotations

from joinery.contracts.registry import ApplicationRegistry, OperationSpec
from joinery.errors import ErrorCode
from pydantic import BaseModel, ConfigDict, Field

from . import commands


class EmptyInput(BaseModel):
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
    expected_revision: int = Field(ge=1)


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
    expected_revision: int = Field(ge=1)


class ApproveProposalIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    proposal_id: str = Field(min_length=1, max_length=64)
    rationale: str = Field(default="", max_length=500)


class ProposalReceiptOut(BaseModel):
    proposal_id: str
    status: str


def build_application_registry() -> ApplicationRegistry:
    reg = ApplicationRegistry()
    reg.register(
        OperationSpec(
            operation="collections.list",
            version=1,
            title="List collections",
            description="Return collections visible to the caller.",
            input_model=EmptyInput,
            output_model=CollectionListOut,
            read_only=True,
            required_scopes=("items:read",),
            supports_idempotency=False,
            supports_dry_run=False,
        )
    )
    reg.register(
        OperationSpec(
            operation="items.list",
            version=1,
            title="List items",
            description="Return items visible to the caller.",
            input_model=EmptyInput,
            output_model=ItemListOut,
            read_only=True,
            required_scopes=("items:read",),
            supports_idempotency=False,
            supports_dry_run=False,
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
            command_factory=lambda m: commands.CreateCollectionCmd(title=m.title),  # type: ignore[attr-defined]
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
        )
    )
    return reg
