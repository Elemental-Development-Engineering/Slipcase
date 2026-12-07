"""Request-scoped ASGI middleware: request IDs, access log, security headers, body limit.

* ``X-Request-ID`` (≤64 chars ``[A-Za-z0-9._-]``) is accepted or generated, stored on
  ``scope["state"]["request_id"]`` and in the logging context, and echoed on every response (D16).
* Security headers from security.md §5 go on every response; ``/api/*`` and ``/openapi.json``
  get ``Cache-Control: no-store``. The app never emits CORS headers.
* The access log records the **route template**, never the raw path or query string (§7).
* An exception that escapes the app becomes ``500 INTERNAL_ERROR`` in the envelope.
* Request bodies over 1 MiB give ``413 REQUEST_TOO_LARGE`` whatever their ``Content-Type``;
  only routes registered with :func:`register_upload_route` (M4 image upload) get a larger limit.
"""

from __future__ import annotations

import logging
import re
import secrets
import time
from dataclasses import dataclass
from typing import Any

from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from slipcase.errors import ErrorCode, error_body
from slipcase.log import actor_label_var, request_id_var

__all__ = [
    "JSON_BODY_LIMIT",
    "SECURITY_HEADERS",
    "BodyLimit",
    "BodyLimits",
    "BodySizeLimitMiddleware",
    "BodyTooLarge",
    "RequestContextMiddleware",
    "UploadRoute",
    "register_upload_route",
]

access_log = logging.getLogger("slipcase.access")
log = logging.getLogger(__name__)

CSP = (
    "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self'; "
    "img-src 'self' blob: data:; font-src 'self'; connect-src 'self'; media-src 'self' blob:; "
    "worker-src 'self' blob:; object-src 'none'; base-uri 'none'; form-action 'self'; "
    "frame-ancestors 'none'"
)
SECURITY_HEADERS: tuple[tuple[str, str], ...] = (
    ("Content-Security-Policy", CSP),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "same-origin"),
    ("Permissions-Policy", "camera=(self), microphone=(), geolocation=(), payment=(), usb=()"),
    ("Cross-Origin-Opener-Policy", "same-origin"),
    ("Cross-Origin-Resource-Policy", "same-origin"),
    ("X-Frame-Options", "DENY"),
)
_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")
#: The only ``/api/*`` responses allowed to keep their own (``private``) ``Cache-Control``:
#: image variants, whose bytes never change (api-contract §11.6).
_CACHEABLE = re.compile(r"/api/v1/images/[0-9a-f-]{36}/variant/(?:320|1200)")
JSON_BODY_LIMIT = 1024 * 1024


def _new_request_id() -> str:
    return f"req_{secrets.token_hex(8)}"


def _header(scope: Scope, name: bytes) -> str | None:
    for key, value in scope.get("headers", ()):
        if key == name:
            return str(value.decode("latin-1"))
    return None


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        supplied = _header(scope, b"x-request-id")
        request_id = supplied if supplied and _REQUEST_ID.fullmatch(supplied) else _new_request_id()
        state: dict[str, Any] = scope.setdefault("state", {})
        state["request_id"] = request_id
        actor_token = actor_label_var.set(None)
        token = request_id_var.set(request_id)
        path: str = scope.get("path", "")
        no_store = path.startswith(("/api/", "/mcp/")) or path in ("/mcp", "/openapi.json")
        started = False
        status = 500
        t0 = time.perf_counter()

        async def send_wrapper(message: Message) -> None:
            nonlocal started, status
            if message["type"] == "http.response.start":
                started = True
                status = int(message["status"])
                headers = MutableHeaders(scope=message)
                headers["X-Request-ID"] = request_id
                for name, value in SECURITY_HEADERS:
                    if name not in headers:
                        headers[name] = value
                cacheable = (
                    status in (200, 304)
                    and _CACHEABLE.fullmatch(path) is not None
                    and headers.get("Cache-Control", "").startswith("private")
                )
                if no_store and not cacheable:
                    headers["Cache-Control"] = "no-store"
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:
            log.exception("unhandled error")
            state["error_code"] = "INTERNAL_ERROR"
            if started:
                raise
            await _send_json(
                send_wrapper,
                500,
                error_body("INTERNAL_ERROR", "Unexpected error.", request_id=request_id),
            )
        finally:
            route = scope.get("route")
            template = getattr(route, "path", None) or "<unmatched>"
            path_params = scope.get("path_params") or None
            if template == "/{path:path}":
                path_params = None
            access_log.info(
                "request",
                extra={
                    "event": "http.request",
                    "method": scope.get("method"),
                    "route": template,
                    "path_params": path_params,
                    "status": status,
                    "duration_ms": round((time.perf_counter() - t0) * 1000, 2),
                    "error_code": state.get("error_code"),
                    "actor_label": state.get("actor_label"),
                    "client_ip": (scope.get("client") or (None,))[0],
                },
            )
            actor_label_var.reset(actor_token)
            request_id_var.reset(token)


async def _send_json(send: Send, status: int, body: dict[str, Any]) -> None:
    import json

    payload = json.dumps(body).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(payload)).encode("ascii")),
                *([(b"connection", b"close")] if status == 413 else []),
            ],
        }
    )
    await send({"type": "http.response.body", "body": payload})


class BodyTooLarge(StarletteHTTPException):
    """Raised from the wrapped ``receive`` once a body passes its limit (413).

    A Starlette ``HTTPException`` so FastAPI's body reader re-raises it unchanged and the app's
    handler (:mod:`slipcase.api.errors`) renders the envelope with ``error_code`` and
    ``details.limit_bytes``.
    """

    def __init__(self, limit: int, error_code: str = ErrorCode.REQUEST_TOO_LARGE) -> None:
        super().__init__(413)
        self.limit_bytes = limit
        self.error_code = error_code


@dataclass(frozen=True, slots=True)
class BodyLimit:
    """The limit that applies to one request."""

    limit: int
    error_code: str = ErrorCode.REQUEST_TOO_LARGE
    #: ``details.limit_bytes`` (e.g. the per-file limit when ``limit`` allows multipart framing).
    reported: int | None = None

    @property
    def limit_bytes(self) -> int:
        return self.reported if self.reported is not None else self.limit


@dataclass(frozen=True, slots=True)
class UploadRoute:
    """A route allowed a larger body than :data:`JSON_BODY_LIMIT` (image uploads, M4)."""

    method: str
    path: re.Pattern[str]
    limit: int
    error_code: str = ErrorCode.UPLOAD_TOO_LARGE
    reported_limit: int | None = None
    #: When set, the larger limit applies only to a body of this media type
    #: (``multipart/form-data``); any other body on the route gets the ordinary JSON limit.
    content_type: str | None = None


class BodyLimits:
    """Which limit applies to a request: :data:`JSON_BODY_LIMIT` unless allowlisted (R1-07).

    The limit applies to **every** request body whatever its ``Content-Type``. A route that
    needs a larger body registers itself explicitly with :meth:`allow_upload` (or
    :func:`register_upload_route`), e.g. M4's ``POST /api/v1/images`` with its 15 MB limit and
    ``413 UPLOAD_TOO_LARGE``. M1 registers none.
    """

    def __init__(self, default: int = JSON_BODY_LIMIT) -> None:
        self.default = default
        self._uploads: list[UploadRoute] = []

    def allow_upload(
        self,
        method: str,
        path: str,
        limit: int,
        *,
        error_code: str = ErrorCode.UPLOAD_TOO_LARGE,
        reported_limit: int | None = None,
        content_type: str | None = None,
    ) -> UploadRoute:
        """Allow ``limit`` bytes on ``method`` + ``path`` (a full-match regex on the raw path).
        ``reported_limit`` is the ``details.limit_bytes`` of the 413 (default ``limit``).
        ``content_type`` restricts the allowance to that media type."""
        if limit <= 0:
            raise ValueError("an upload limit must be positive")
        route = UploadRoute(
            method.upper(), re.compile(path), limit, error_code, reported_limit, content_type
        )
        self._uploads.append(route)
        return route

    @property
    def uploads(self) -> tuple[UploadRoute, ...]:
        return tuple(self._uploads)

    def for_request(self, method: str, path: str) -> tuple[int, str]:
        applied = self.limit_for(method, path)
        return applied.limit, applied.error_code

    def limit_for(self, method: str, path: str, content_type: str | None = None) -> BodyLimit:
        media = (content_type or "").split(";", 1)[0].strip().lower()
        for route in self._uploads:
            if route.content_type is not None and route.content_type != media:
                continue
            if route.method == method and route.path.fullmatch(path):
                return BodyLimit(route.limit, route.error_code, route.reported_limit)
        return BodyLimit(self.default, ErrorCode.REQUEST_TOO_LARGE)


def register_upload_route(
    app: Any,
    method: str,
    path: str,
    limit: int,
    *,
    error_code: str = ErrorCode.UPLOAD_TOO_LARGE,
    reported_limit: int | None = None,
    content_type: str | None = None,
) -> UploadRoute:
    """Registration seam for upload routes (M4): see :class:`BodyLimits`."""
    limits: BodyLimits = app.state.body_limits
    return limits.allow_upload(
        method,
        path,
        limit,
        error_code=error_code,
        reported_limit=reported_limit,
        content_type=content_type,
    )


class BodySizeLimitMiddleware:
    """Reject bodies over their limit with ``413`` in the error envelope (R1-07).

    * A declared ``Content-Length`` over the limit is answered at once; the body is never read.
    * Otherwise (chunked or unknown length) the bytes are counted as the app reads them; the read
      that passes the limit raises :class:`BodyTooLarge`, so nothing past the limit is buffered,
      and the unread rest is left to the server (Uvicorn reads and discards it; memory stays flat).
    * Every ``413`` that leaves the app, whichever layer produced it (this middleware, the error
      handler for :class:`BodyTooLarge`, or an upload service's own ``UPLOAD_TOO_LARGE``), carries
      ``Connection: close`` (M8-05, R2-02), so the server drops the connection instead of
      draining the rest of an oversized body for keep-alive.
    """

    def __init__(self, app: ASGIApp, limits: BodyLimits | None = None) -> None:
        self.app = app
        self.limits = limits or BodyLimits()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        applied = self.limits.limit_for(
            str(scope.get("method", "")), scope.get("path", ""), _header(scope, b"content-type")
        )
        limit, code = applied.limit, applied.error_code
        declared = _header(scope, b"content-length")
        if declared is not None and declared.strip().isdigit() and int(declared) > limit:
            await self._reject(scope, send, applied.limit_bytes, code)
            return
        received = 0
        started = False

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise BodyTooLarge(applied.limit_bytes, code)
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                if message.get("status") == 413:
                    MutableHeaders(scope=message)["connection"] = "close"
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except BodyTooLarge:
            # Read outside the routed app (e.g. by a middleware): answer here if we still can.
            if started:
                raise
            await self._reject(scope, send, applied.limit_bytes, code)

    @staticmethod
    async def _reject(scope: Scope, send: Send, limit: int, code: str) -> None:
        state: dict[str, Any] = scope.setdefault("state", {})
        state["error_code"] = code
        message = (
            "The upload is too large."
            if code == ErrorCode.UPLOAD_TOO_LARGE
            else "The request body is too large."
        )
        await _send_json(
            send,
            413,
            error_body(
                code,
                message,
                details={"limit_bytes": limit},
                request_id=state.get("request_id"),
            ),
        )
