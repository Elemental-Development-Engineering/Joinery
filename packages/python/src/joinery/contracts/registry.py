"""Unified application command metadata registry and deterministic JSON Schema export."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from joinery.errors import AppError, ErrorCode

__all__ = [
    "ApplicationRegistry",
    "OperationSpec",
    "canonical_schema_json",
]


@dataclass(frozen=True, slots=True)
class OperationSpec:
    """Authoritative metadata contract shared by REST, CLI, and MCP adapters."""

    operation: str
    version: int
    title: str
    description: str
    input_model: type[BaseModel]
    output_model: type[BaseModel]
    read_only: bool = False
    required_scopes: tuple[str, ...] = ()
    human_only: bool = False
    requires_expected_revision: bool = False
    supports_idempotency: bool = True
    supports_dry_run: bool = True
    may_require_review: bool = False
    command_factory: Callable[[BaseModel], Any] | None = None
    query_handler: Callable[..., Any] | None = None
    lifecycle_handler: Callable[..., Any] | None = None
    error_codes: tuple[str, ...] = (
        ErrorCode.UNAUTHENTICATED,
        ErrorCode.FORBIDDEN,
        ErrorCode.VALIDATION_FAILED,
    )


def canonical_schema_json(data: dict[str, Any]) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


class ApplicationRegistry:
    """Consumer-owned registry of versioned operations (no dynamic code or imports)."""

    def __init__(self) -> None:
        self._specs: dict[tuple[str, int], OperationSpec] = {}

    def register(self, spec: OperationSpec) -> None:
        if not spec.operation or spec.version < 1:
            raise ValueError("Operation identifier must be non-empty and version must be >= 1.")
        key = (spec.operation, spec.version)
        if key in self._specs:
            raise ValueError(f"Duplicate operation registration: {spec.operation}@v{spec.version}")
        self._specs[key] = spec

    def get(self, operation: str, version: int = 1) -> OperationSpec:
        spec = self._specs.get((operation, version))
        if spec is None:
            raise AppError(
                422,
                ErrorCode.VALIDATION_FAILED,
                "Unsupported or unknown operation version.",
            )
        return spec

    def list_specs(
        self,
        *,
        include_human_only: bool,
        actor_scopes: frozenset[str] | None = None,
    ) -> list[OperationSpec]:
        out: list[OperationSpec] = []
        for key in sorted(self._specs):
            spec = self._specs[key]
            if spec.human_only and not include_human_only:
                continue
            if actor_scopes is not None and not frozenset(spec.required_scopes).issubset(
                actor_scopes
            ):
                continue
            out.append(spec)
        return out

    def build_command(self, operation: str, raw_input: dict[str, Any], *, version: int = 1) -> Any:
        spec = self.get(operation, version=version)
        if spec.command_factory is None:
            raise AppError(422, ErrorCode.VALIDATION_FAILED, "Operation is not a command.")
        try:
            validated = spec.input_model.model_validate(raw_input)
        except ValidationError as exc:
            raise AppError(422, ErrorCode.VALIDATION_FAILED, "Invalid operation input.") from exc
        cmd = spec.command_factory(validated)
        if (
            cmd.operation != spec.operation
            or tuple(cmd.required_scopes) != spec.required_scopes
            or bool(cmd.human_only) != spec.human_only
            or bool(cmd.requires_expected_revision) != spec.requires_expected_revision
        ):
            raise AppError(
                500,
                ErrorCode.INTERNAL_ERROR,
                "Registered operation metadata does not match command definition.",
            )
        return cmd

    def export_operation(self, spec: OperationSpec) -> dict[str, Any]:
        return {
            "operation": spec.operation,
            "version": spec.version,
            "title": spec.title,
            "description": spec.description,
            "read_only": spec.read_only,
            "required_scopes": list(spec.required_scopes),
            "human_only": spec.human_only,
            "requires_expected_revision": spec.requires_expected_revision,
            "supports_idempotency": spec.supports_idempotency,
            "supports_dry_run": spec.supports_dry_run,
            "may_require_review": spec.may_require_review,
            "error_codes": list(spec.error_codes),
            "input_schema": spec.input_model.model_json_schema(),
            "output_schema": spec.output_model.model_json_schema(),
        }

    def export_catalog(
        self,
        *,
        include_human_only: bool,
        actor_scopes: frozenset[str] | None = None,
    ) -> dict[str, Any]:
        specs = self.list_specs(
            include_human_only=include_human_only,
            actor_scopes=actor_scopes,
        )
        return {
            "schema_version": 1,
            "operations": [self.export_operation(s) for s in specs],
        }
