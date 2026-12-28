"""Typed application errors and standard error envelope.

Adapted from Elemental-Development-Engineering/Slipcase (MIT License, b903a064e1e2).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

__all__ = [
    "AppError",
    "ErrorCode",
    "FieldError",
    "error_body",
    "validation_failed",
]


class ErrorCode(StrEnum):
    HOST_NOT_ALLOWED = "HOST_NOT_ALLOWED"
    UNAUTHENTICATED = "UNAUTHENTICATED"
    INSUFFICIENT_SCOPE = "INSUFFICIENT_SCOPE"
    FORBIDDEN = "FORBIDDEN"
    CSRF_FAILED = "CSRF_FAILED"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    HUMAN_REQUIRED = "HUMAN_REQUIRED"
    SELF_APPROVAL_FORBIDDEN = "SELF_APPROVAL_FORBIDDEN"
    NOT_FOUND = "NOT_FOUND"
    METHOD_NOT_ALLOWED = "METHOD_NOT_ALLOWED"
    REVISION_CONFLICT = "REVISION_CONFLICT"
    IDEMPOTENCY_MISMATCH = "IDEMPOTENCY_MISMATCH"
    IDEMPOTENCY_IN_PROGRESS = "IDEMPOTENCY_IN_PROGRESS"
    REQUEST_TOO_LARGE = "REQUEST_TOO_LARGE"
    UNSUPPORTED_MEDIA_TYPE = "UNSUPPORTED_MEDIA_TYPE"
    VALIDATION_FAILED = "VALIDATION_FAILED"
    PRECONDITION_REQUIRED = "PRECONDITION_REQUIRED"
    RATE_LIMITED = "RATE_LIMITED"
    INTERNAL_ERROR = "INTERNAL_ERROR"
    SCHEMA_NOT_READY = "SCHEMA_NOT_READY"
    STORAGE_UNAVAILABLE = "STORAGE_UNAVAILABLE"
    MAINTENANCE_IN_PROGRESS = "MAINTENANCE_IN_PROGRESS"


@dataclass(frozen=True, slots=True)
class FieldError:
    """One entry of ``VALIDATION_FAILED`` ``details.errors[]``."""

    loc: tuple[str | int, ...]
    code: str
    message: str

    def as_dict(self) -> dict[str, Any]:
        return {"loc": list(self.loc), "code": self.code, "message": self.message}


class AppError(Exception):
    """Typed application error carrying an HTTP status and stable code."""

    def __init__(
        self,
        status: int,
        code: ErrorCode | str,
        message: str,
        *,
        details: Mapping[str, Any] | None = None,
        hint: str | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = str(code)
        self.message = message
        self.details: dict[str, Any] = dict(details or {})
        self.hint = hint
        self.headers: dict[str, str] = dict(headers or {})

    def __repr__(self) -> str:
        return f"AppError({self.status}, {self.code!r}, {self.message!r})"


def validation_failed(
    errors: Sequence[FieldError],
    *,
    message: str = "The request is not valid.",
    reason: str | None = None,
    hint: str | None = None,
) -> AppError:
    """Build a ``422 VALIDATION_FAILED`` error."""
    details: dict[str, Any] = {"errors": [e.as_dict() for e in errors]}
    if reason is not None:
        details["reason"] = reason
    return AppError(422, ErrorCode.VALIDATION_FAILED, message, details=details, hint=hint)


def error_body(
    code: str,
    message: str,
    *,
    details: Mapping[str, Any] | None = None,
    hint: str | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    return {
        "error": {
            "code": code,
            "message": message,
            "details": dict(details or {}),
            "hint": hint,
            "request_id": request_id,
        }
    }
