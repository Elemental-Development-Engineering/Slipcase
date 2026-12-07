"""Exception → error-envelope mapping (api-contract §3)."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError
from starlette.exceptions import HTTPException as StarletteHTTPException

from slipcase.errors import AppError, ErrorCode, error_body
from slipcase.storage import is_disk_full, storage_error

__all__ = ["error_response", "install_error_handlers", "request_id_from_scope"]

log = logging.getLogger(__name__)


def request_id_from_scope(scope: Mapping[str, Any]) -> str | None:
    state = scope.get("state")
    if isinstance(state, dict):
        value = state.get("request_id")
        return value if isinstance(value, str) else None
    return None


def error_response(error: AppError, request_id: str | None) -> JSONResponse:
    return JSONResponse(
        error_body(
            error.code,
            error.message,
            details=error.details,
            hint=error.hint,
            request_id=request_id,
        ),
        status_code=error.status,
        headers=error.headers,
    )


def _note_code(request: Request, code: str) -> None:
    request.state.error_code = code


async def _app_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, AppError)
    _note_code(request, exc.code)
    return error_response(exc, request_id_from_scope(request.scope))


def _loc(raw: Any) -> list[str | int]:
    return [p if isinstance(p, int) else str(p) for p in (raw or ())]


async def _validation_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    errors = [
        {
            "loc": _loc(e.get("loc")),
            "code": "literal_error"
            if e.get("type") == "enum"
            and e.get("loc", ())[-1:]
            in (("status",), ("state",), ("activity_type",), ("metadata_state",))
            else str(e.get("type", "invalid")),
            "message": str(e.get("msg", "")),
        }
        for e in exc.errors()
    ]
    error = AppError(
        422,
        ErrorCode.VALIDATION_FAILED,
        "The request is not valid.",
        details={"errors": errors},
        hint="Fix the fields listed in details.errors and retry.",
    )
    _note_code(request, error.code)
    return error_response(error, request_id_from_scope(request.scope))


_HTTP_CODES = {
    404: (ErrorCode.NOT_FOUND, "Not found."),
    405: (ErrorCode.METHOD_NOT_ALLOWED, "Method not allowed."),
    413: (ErrorCode.REQUEST_TOO_LARGE, "The request body is too large."),
    415: (ErrorCode.UNSUPPORTED_MEDIA_TYPE, "Unsupported media type."),
}


async def _http_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)
    code, message = _HTTP_CODES.get(
        exc.status_code,
        (ErrorCode.INTERNAL_ERROR, "Unexpected error.")
        if exc.status_code >= 500
        else (ErrorCode.VALIDATION_FAILED, "The request is not valid."),
    )
    headers = dict(exc.headers or {})
    details: dict[str, Any] = {}
    if exc.status_code == 405 and "Allow" in headers:
        details["allowed"] = [m.strip() for m in headers["Allow"].split(",") if m.strip()]
    if exc.status_code == 413:
        details["limit_bytes"] = getattr(exc, "limit_bytes", None)
        if getattr(exc, "error_code", None) == ErrorCode.UPLOAD_TOO_LARGE:
            code, message = ErrorCode.UPLOAD_TOO_LARGE, "The upload is too large."
    error = AppError(exc.status_code, code, message, details=details, headers=headers)
    _note_code(request, error.code)
    return error_response(error, request_id_from_scope(request.scope))


async def _database_error(request: Request, exc: Exception) -> JSONResponse:
    """``SQLITE_FULL`` and a writer lock held past the busy timeout are ``503
    STORAGE_UNAVAILABLE`` (M8-08; the transaction rolled back, no idempotency record was kept);
    any other driver error stays an unexpected ``500``."""
    error = storage_error(exc)
    if error is None:
        raise exc
    if is_disk_full(exc):
        log.error("a write found the database volume full", extra={"event": "storage.disk_full"})
    else:
        log.warning("a write found the database busy", extra={"event": "storage.database_busy"})
    _note_code(request, error.code)
    return error_response(error, request_id_from_scope(request.scope))


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, _app_error)
    app.add_exception_handler(OperationalError, _database_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(StarletteHTTPException, _http_error)
