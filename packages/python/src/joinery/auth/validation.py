"""Sanitized request-validation error formatting (never echoes raw inputs)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from joinery.errors import ErrorCode, FieldError, error_body

__all__ = ["sanitize_validation_errors", "validation_error_body"]


def sanitize_validation_errors(raw_errors: Sequence[Any]) -> list[FieldError]:
    """Convert framework validation error items to safe FieldErrors without raw values."""
    cleaned: list[FieldError] = []
    for item in raw_errors:
        if not isinstance(item, dict):
            cleaned.append(FieldError(loc=(), code="invalid", message="Invalid input."))
            continue
        raw_loc = item.get("loc", ())
        loc = tuple(
            part if isinstance(part, (str, int)) else str(part)
            for part in (raw_loc if isinstance(raw_loc, (list, tuple)) else ())
        )
        raw_type = str(item.get("type", "invalid"))
        code = raw_type.replace(" ", "_").lower()[:64] or "invalid"
        # Intentionally discard item["input"], item["ctx"], and raw error text
        # so credentials, setup codes, or extra-field secrets are never echoed.
        msg = "Field is invalid."
        if code == "missing":
            msg = "Field is required."
        elif code == "extra_forbidden":
            msg = "Unexpected field is not permitted."
        elif code == "json_invalid":
            msg = "Request body is not valid JSON."
        cleaned.append(FieldError(loc=loc, code=code, message=msg))
    return cleaned


def validation_error_body(
    raw_errors: Sequence[Any], *, request_id: str | None = None
) -> dict[str, Any]:
    errors = sanitize_validation_errors(raw_errors)
    return error_body(
        ErrorCode.VALIDATION_FAILED,
        "The request is not valid.",
        details={"errors": [e.as_dict() for e in errors]},
        request_id=request_id,
    )
