"""Typed application errors and the error envelope (api-contract §3, brief D15).

Every layer raises :class:`AppError` (or a helper below); the API layer renders it as::

    {"error": {"code", "message", "details", "hint", "request_id"}}

Errors never carry secrets, tokens, passwords or raw provider payloads.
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
    INVALID_IDENTIFIER = "INVALID_IDENTIFIER"
    HOST_NOT_ALLOWED = "HOST_NOT_ALLOWED"
    UNAUTHENTICATED = "UNAUTHENTICATED"
    INSUFFICIENT_SCOPE = "INSUFFICIENT_SCOPE"
    PROFILE_FORBIDDEN = "PROFILE_FORBIDDEN"
    ACTIVE_SESSION_EXISTS = "ACTIVE_SESSION_EXISTS"
    CSRF_FAILED = "CSRF_FAILED"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    HUMAN_REQUIRED = "HUMAN_REQUIRED"
    SELF_APPROVAL_FORBIDDEN = "SELF_APPROVAL_FORBIDDEN"
    NOT_FOUND = "NOT_FOUND"
    MCP_DISABLED = "MCP_DISABLED"
    METHOD_NOT_ALLOWED = "METHOD_NOT_ALLOWED"
    REVISION_CONFLICT = "REVISION_CONFLICT"
    IDEMPOTENCY_MISMATCH = "IDEMPOTENCY_MISMATCH"
    IDEMPOTENCY_IN_PROGRESS = "IDEMPOTENCY_IN_PROGRESS"
    POSSIBLE_DUPLICATE = "POSSIBLE_DUPLICATE"
    SETUP_ALREADY_COMPLETE = "SETUP_ALREADY_COMPLETE"
    PROPOSAL_NOT_PENDING = "PROPOSAL_NOT_PENDING"
    PROPOSAL_SUBMITTER_INACTIVE = "PROPOSAL_SUBMITTER_INACTIVE"
    CANDIDATE_NOT_OPEN = "CANDIDATE_NOT_OPEN"
    REQUEST_TOO_LARGE = "REQUEST_TOO_LARGE"
    UPLOAD_BUSY = "UPLOAD_BUSY"
    UPLOAD_TOO_LARGE = "UPLOAD_TOO_LARGE"
    UNSUPPORTED_MEDIA_TYPE = "UNSUPPORTED_MEDIA_TYPE"
    VALIDATION_FAILED = "VALIDATION_FAILED"
    PRECONDITION_REQUIRED = "PRECONDITION_REQUIRED"
    RATE_LIMITED = "RATE_LIMITED"
    INTERNAL_ERROR = "INTERNAL_ERROR"
    PROVIDER_UNAVAILABLE = "PROVIDER_UNAVAILABLE"
    AI_UNAVAILABLE = "AI_UNAVAILABLE"
    SCHEMA_NOT_READY = "SCHEMA_NOT_READY"
    STORAGE_UNAVAILABLE = "STORAGE_UNAVAILABLE"
    MAINTENANCE_IN_PROGRESS = "MAINTENANCE_IN_PROGRESS"


@dataclass(frozen=True, slots=True)
class FieldError:
    """One entry of ``VALIDATION_FAILED`` ``details.errors[]``; ``code`` is stable snake_case."""

    loc: tuple[str | int, ...]
    code: str
    message: str

    def as_dict(self) -> dict[str, Any]:
        return {"loc": list(self.loc), "code": self.code, "message": self.message}


class AppError(Exception):
    """An error with an HTTP status and a stable code. Rendered by ``slipcase.api.errors``."""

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
    """Build a ``422 VALIDATION_FAILED`` error; ``reason`` becomes ``details.reason``."""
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
