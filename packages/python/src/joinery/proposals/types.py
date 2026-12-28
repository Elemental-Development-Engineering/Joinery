"""Typed immutable proposals, state transitions, and application-owned registry."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from sqlalchemy import Connection

from joinery.commands.pipeline import Command
from joinery.errors import AppError, ErrorCode

__all__ = [
    "MAX_PROPOSAL_OPS",
    "MAX_PROPOSAL_PAYLOAD_BYTES",
    "MAX_RATIONALE_LENGTH",
    "OperationBuilder",
    "OperationRegistry",
    "ProposalOperation",
    "ProposalRecord",
    "ProposalStatus",
    "ProposalStore",
    "ReviewDecision",
    "serialize_operations",
]

MAX_PROPOSAL_OPS = 20
MAX_PROPOSAL_PAYLOAD_BYTES = 16384
MAX_RATIONALE_LENGTH = 500


class ProposalStatus(StrEnum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    WITHDRAWN = "WITHDRAWN"
    STALE = "STALE"


class ReviewDecision(StrEnum):
    ALLOW_DIRECT = "ALLOW_DIRECT"
    REQUIRE_REVIEW = "REQUIRE_REVIEW"
    DENY = "DENY"


@dataclass(frozen=True, slots=True)
class ProposalOperation:
    op_id: str
    version: int
    payload: dict[str, Any]
    resource_id: str | None = None
    expected_revision: int | None = None


@dataclass(frozen=True, slots=True)
class ProposalRecord:
    id: str
    status: ProposalStatus
    submitter_id: str
    submitter_kind: str
    credential_id: str | None
    sponsor_id: str | None
    operations: tuple[ProposalOperation, ...]
    resource_ids: frozenset[str]
    rationale: str
    review_rationale: str
    reviewer_id: str | None
    created_at: float
    reviewed_at: float | None


OperationBuilder = Callable[[ProposalOperation], Command]


class OperationRegistry:
    """Explicit allowlist of versioned proposal operations (no dynamic imports/code)."""

    def __init__(self) -> None:
        self._builders: dict[tuple[str, int], OperationBuilder] = {}

    def register(self, op_id: str, version: int, builder: OperationBuilder) -> None:
        self._builders[(op_id, version)] = builder

    def build(self, op: ProposalOperation) -> Command:
        builder = self._builders.get((op.op_id, op.version))
        if builder is None:
            raise AppError(
                422,
                ErrorCode.VALIDATION_FAILED,
                "Unsupported or unknown proposal operation.",
            )
        return builder(op)


def serialize_operations(ops: tuple[ProposalOperation, ...]) -> str:
    if not ops or len(ops) > MAX_PROPOSAL_OPS:
        raise AppError(
            422,
            ErrorCode.VALIDATION_FAILED,
            "Proposal operation count is out of bounds.",
        )
    raw = json.dumps(
        [
            {
                "op_id": op.op_id,
                "version": op.version,
                "payload": op.payload,
                "resource_id": op.resource_id,
                "expected_revision": op.expected_revision,
            }
            for op in ops
        ],
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    if len(raw.encode("utf-8")) > MAX_PROPOSAL_PAYLOAD_BYTES:
        raise AppError(
            413,
            ErrorCode.REQUEST_TOO_LARGE,
            "Proposal payload exceeds maximum allowed size.",
        )
    return raw


class ProposalStore(Protocol):
    def insert(self, conn: Connection, record: ProposalRecord, ops_json: str) -> None: ...

    def get(self, conn: Connection, proposal_id: str) -> ProposalRecord | None: ...

    def transition(
        self,
        conn: Connection,
        *,
        proposal_id: str,
        expected_status: ProposalStatus,
        new_status: ProposalStatus,
        reviewer_id: str | None,
        review_rationale: str,
        reviewed_at: float,
    ) -> bool: ...
