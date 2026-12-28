"""Elemental Joinery — shared embedded toolkit for self-hosted, agent-ready apps."""

from joinery.errors import AppError, ErrorCode, FieldError, error_body, validation_failed

__version__ = "0.1.0.dev0"

__all__ = [
    "AppError",
    "ErrorCode",
    "FieldError",
    "__version__",
    "error_body",
    "validation_failed",
]
