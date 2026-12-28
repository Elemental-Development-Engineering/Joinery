"""Sanitized request-validation error formatting (never echoes raw inputs or unknown keys)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from joinery.errors import ErrorCode, FieldError, error_body

__all__ = ["sanitize_validation_errors", "validation_error_body"]


def sanitize_validation_errors(
    raw_errors: Sequence[Any],
    *,
    allowed_fields: frozenset[str] | None = None,
) -> list[FieldError]:
    """Convert framework validation error items to safe FieldErrors.

    Discards raw ``input``, ``ctx``, and untrusted error text, and redacts unknown
    user-supplied field names (such as ``extra_forbidden`` keys) from ``loc``.
    """
    cleaned: list[FieldError] = []
    for item in raw_errors:
        if not isinstance(item, dict):
            cleaned.append(FieldError(loc=(), code="invalid", message="Invalid input."))
            continue
        raw_type = str(item.get("type", "invalid"))
        code = raw_type.replace(" ", "_").lower()[:64] or "invalid"
        raw_loc = item.get("loc", ())
        loc_parts = list(raw_loc) if isinstance(raw_loc, (list, tuple)) else []
        safe_loc: list[str | int] = []
        for idx, part in enumerate(loc_parts):
            if (
                code == "extra_forbidden" and idx == len(loc_parts) - 1 and isinstance(part, str)
            ) or (
                allowed_fields is not None
                and idx == len(loc_parts) - 1
                and isinstance(part, str)
                and part not in allowed_fields
            ):
                safe_loc.append("<redacted>")
            elif isinstance(part, (str, int)):
                safe_loc.append(part)
            else:
                safe_loc.append("<redacted>")

        msg = "Field is invalid."
        if code == "missing":
            msg = "Field is required."
        elif code == "extra_forbidden":
            msg = "Unexpected field is not permitted."
        elif code == "json_invalid":
            msg = "Request body is not valid JSON."
        cleaned.append(FieldError(loc=tuple(safe_loc), code=code, message=msg))
    return cleaned


def validation_error_body(
    raw_errors: Sequence[Any],
    *,
    request_id: str | None = None,
    allowed_fields: frozenset[str] | None = None,
) -> dict[str, Any]:
    errors = sanitize_validation_errors(raw_errors, allowed_fields=allowed_fields)
    return error_body(
        ErrorCode.VALIDATION_FAILED,
        "The request is not valid.",
        details={"errors": [e.as_dict() for e in errors]},
        request_id=request_id,
    )
