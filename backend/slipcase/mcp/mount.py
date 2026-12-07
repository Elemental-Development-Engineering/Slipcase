"""The ``/mcp`` mount: an ASGI wrapper in front of the SDK's Streamable HTTP app (ADR-0009).

:class:`McpMount` is the innermost app middleware, so ``ProxyHeadersMiddleware``,
``RequestContextMiddleware`` (request id, access log), ``BodySizeLimitMiddleware`` (1 MiB) and
``HostOriginMiddleware`` (Host allowlist → ``400 HOST_NOT_ALLOWED``, a present foreign ``Origin``
→ ``403 CSRF_FAILED``) all run first; the SDK's own DNS-rebinding check is disabled
(ADR-0009 §5). For ``/mcp`` and ``/mcp/`` (served directly: no ``307`` slash redirect) it then:

1. reads the **effective** ``mcp_enabled`` (``MCP_ENABLED`` env, else the stored setting, else
   false) on every request, so a Settings change applies on the next request →
   ``404 MCP_DISABLED`` while off;
2. accepts only ``POST`` → ``405 METHOD_NOT_ALLOWED`` with ``Allow: POST`` before the SDK;
3. authenticates the bearer token (never a cookie) → ``401`` with ``WWW-Authenticate: Bearer``
   (``reason`` ``missing`` / ``invalid`` / ``revoked`` / ``expired`` / ``sponsor_disabled``);
4. counts the request against the token's rate limit (:data:`MCP_RATE_LIMIT` requests per
   :data:`MCP_RATE_WINDOW` seconds per token) → ``429 RATE_LIMITED`` with ``Retry-After``;
5. hands the request to the SDK app (``stateless_http=True, json_response=True``) with the path
   rewritten to ``/``.

Every control above sits in front of the SDK, so it covers every present and future tool and
resource with no per-tool code (M6-01).

**Sessions.** Stateless mode keeps no server-side MCP session: each POST gets a fresh SDK
transport that ends with the response, no ``Mcp-Session-Id`` is issued, and nothing about the
caller survives between requests. The SDK's ``max_sessions`` and ``session_idle_timeout`` govern
stateful sessions only, so there is nothing to cap or expire; the per-token rate limit and the
body limit bound what one caller can make the server do (ADR-0009 §3). The SDK's own body limit
is also set to :data:`~slipcase.api.middleware.JSON_BODY_LIMIT`, the same as the app-wide
``BodySizeLimitMiddleware`` that answers first (``413 REQUEST_TOO_LARGE``).

Each tool call receives the authenticated actor in its own ASGI request scope.

**Lifespan.** :meth:`McpMount.serve` runs inside the app lifespan. It builds a fresh SDK app and
session manager for that run (a manager runs once only) and registers it for the running event
loop, so an app whose lifespan runs several times, or concurrently under several test clients,
always routes a request to the manager of its own loop.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Final

import anyio.to_thread
from fastapi import FastAPI
from mcp.server.transport_security import TransportSecuritySettings
from sqlalchemy.orm import Session
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from slipcase.api.errors import error_response, request_id_from_scope
from slipcase.api.middleware import JSON_BODY_LIMIT
from slipcase.config import Settings
from slipcase.db.readiness import Readiness
from slipcase.db.session import Database
from slipcase.errors import AppError, ErrorCode
from slipcase.mcp.auth import bearer_actor
from slipcase.mcp.server import SlipcaseMCPServer, build_server
from slipcase.security.throttle import SlidingWindowLimiter, rate_limited
from slipcase.services.app_settings import read_setting

__all__ = [
    "MCP_PATHS",
    "MCP_RATE_LIMIT",
    "MCP_RATE_WINDOW",
    "McpMount",
    "McpService",
    "effective_mcp_enabled",
    "install_mcp",
]

log = logging.getLogger(__name__)

MCP_PATHS: Final = frozenset({"/mcp", "/mcp/"})
#: ``/mcp`` requests (every JSON-RPC POST, ``initialize`` included) allowed per token per window.
MCP_RATE_LIMIT: Final = 300
MCP_RATE_WINDOW: Final = 60.0


def effective_mcp_enabled(app: FastAPI) -> bool:
    """``MCP_ENABLED`` if set, else the stored ``mcp_enabled``, else false (api-contract §8.24)."""
    settings: Settings = app.state.settings
    if settings.is_env_set("mcp_enabled"):
        return settings.mcp_enabled
    readiness: Readiness = app.state.readiness
    readiness.require_schema()
    db: Database = app.state.db
    with db.read() as session:
        return mcp_enabled_in(settings, session)


def mcp_enabled_in(settings: Settings, session: Session) -> bool:
    """The same answer from an open read session (the admin CLI has no app)."""
    if settings.is_env_set("mcp_enabled"):
        return settings.mcp_enabled
    stored = read_setting(session, "mcp_enabled")
    return stored if isinstance(stored, bool) else settings.mcp_enabled


def _disabled() -> AppError:
    return AppError(
        404,
        ErrorCode.MCP_DISABLED,
        "MCP is disabled on this server.",
        hint="An administrator can enable it in Settings (mcp_enabled) or with MCP_ENABLED=true.",
    )


def _method_not_allowed() -> AppError:
    return AppError(
        405,
        ErrorCode.METHOD_NOT_ALLOWED,
        "Method not allowed.",
        details={"allowed": ["POST"]},
        hint="/mcp is stateless Streamable HTTP: send JSON-RPC messages with POST.",
        headers={"Allow": "POST"},
    )


class McpService:
    """Per-app MCP state: the server and the session manager running on each event loop."""

    def __init__(self, owner: FastAPI) -> None:
        self.owner = owner
        self.server: SlipcaseMCPServer = build_server(owner)
        #: Per-token request limit (in memory and per process, like every throttle: security.md §1).
        self.limiter = SlidingWindowLimiter(MCP_RATE_LIMIT, MCP_RATE_WINDOW)
        self._lock = threading.Lock()
        self._running: dict[asyncio.AbstractEventLoop, ASGIApp] = {}

    @asynccontextmanager
    async def serve(self) -> AsyncIterator[None]:
        """Run an SDK session manager for the current event loop (app lifespan)."""
        with self._lock:
            sdk_app = self.server.streamable_http_app(
                streamable_http_path="/",
                stateless_http=True,
                json_response=True,
                # Host/Origin: HostOriginMiddleware is the single runtime allowlist (ADR-0009 §5).
                transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
                max_request_body_size=JSON_BODY_LIMIT,
            )
            manager = self.server.session_manager
        loop = asyncio.get_running_loop()
        async with manager.run():
            self._running[loop] = sdk_app
            try:
                yield
            finally:
                self._running.pop(loop, None)

    def sdk_app(self) -> ASGIApp:
        sdk_app = self._running.get(asyncio.get_running_loop())
        if sdk_app is None:
            raise RuntimeError("the MCP session manager is not running (app lifespan not started)")
        return sdk_app


async def _read_body(receive: Receive) -> Receive:
    """Read the whole request body here, outside the SDK app, and return a replaying ``receive``.

    ``BodySizeLimitMiddleware`` raises ``BodyTooLarge`` (a Starlette ``HTTPException``) from
    ``receive`` once a streamed body passes the limit. Raised inside the SDK's Starlette app it
    would become a plain-text 413; raised here it reaches the app's handler and gets the
    ``REQUEST_TOO_LARGE`` envelope. The body is at most ``JSON_BODY_LIMIT``, and the SDK buffers
    it whole anyway.
    """
    chunks: list[bytes] = []
    trailing: list[Message] = []
    while True:
        message = await receive()
        if message["type"] != "http.request":
            trailing.append(message)  # http.disconnect: hand it on so the SDK sees it
            break
        chunks.append(message.get("body", b""))
        if not message.get("more_body", False):
            break
    pending: list[Message] = [{"type": "http.request", "body": b"".join(chunks)}, *trailing]

    async def replay() -> Message:
        return pending.pop(0) if pending else await receive()

    return replay


class McpMount:
    """ASGI middleware serving ``/mcp`` (see the module docstring)."""

    def __init__(self, app: ASGIApp, *, service: McpService) -> None:
        self.app = app
        self.service = service
        self.owner = service.owner

    # ------------------------------------------------------------------ requests

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path") not in MCP_PATHS:
            await self.app(scope, receive, send)
            return
        try:
            if not await anyio.to_thread.run_sync(effective_mcp_enabled, self.owner):
                raise _disabled()
            if scope.get("method") != "POST":
                raise _method_not_allowed()
            client = scope.get("client")
            actor = await anyio.to_thread.run_sync(
                lambda: bearer_actor(
                    self.owner,
                    Headers(scope=scope),
                    client=(str(client[0]), int(client[1])) if client else None,
                    scheme=str(scope.get("scheme", "http")),
                    query_string=scope.get("query_string", b""),
                )
            )
            self._throttle(actor.id)
        except AppError as error:
            await self._reject(scope, receive, send, error)
            return
        state: dict[str, Any] = scope.setdefault("state", {})
        state["mcp_actor"] = actor
        state["actor_label"] = actor.label
        replay = await _read_body(receive)
        sdk_app = self.service.sdk_app()
        inner = {**scope, "path": "/", "raw_path": b"/", "root_path": ""}
        await sdk_app(inner, replay, send)

    def _throttle(self, token_id: str) -> None:
        limiter = self.service.limiter
        key = f"agent:{token_id}"
        retry = limiter.retry_after(key)
        if retry is not None:
            raise rate_limited(retry, "Too many MCP requests for this token; slow down.")
        limiter.hit(key)

    @staticmethod
    async def _reject(scope: Scope, receive: Receive, send: Send, error: AppError) -> None:
        state: dict[str, Any] = scope.setdefault("state", {})
        state["error_code"] = error.code
        response = error_response(error, request_id_from_scope(scope))
        await response(scope, receive, send)


def install_mcp(app: FastAPI) -> McpService:
    """Add the ``/mcp`` mount as ``app.state.mcp``; call it before adding the other middleware
    (the mount must be innermost). The app lifespan must run ``app.state.mcp.serve()``."""
    service = McpService(app)
    app.state.mcp = service
    app.add_middleware(McpMount, service=service)
    return service
