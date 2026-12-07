"""M0-06 MCP compatibility spike (disposable).

FastAPI app with the official MCP Python SDK's MCPServer mounted at /mcp over
Streamable HTTP, gated by a bearer-token ASGI middleware. The token is resolved
again inside the tool from the request headers (no reliance on contextvars,
which do not cross the SDK's session task boundary).
"""

from __future__ import annotations

import contextlib
import json
import os
from collections.abc import AsyncIterator
from typing import Any

from fastapi import FastAPI, Header, HTTPException
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.transport_security import TransportSecuritySettings

SPIKE_TOKEN = os.environ.get("SPIKE_TOKEN", "acc_spike_read")
TOKENS = {SPIKE_TOKEN: {"agent": "spike-agent", "scopes": ["catalog:read"]}}
# Runtime host allowlist (our middleware is authoritative; SDK DNS-rebinding check disabled).
ALLOWED_HOSTS = {"localhost", "127.0.0.1", "[::1]"} | {
    h.strip().lower() for h in os.environ.get("ALLOWED_HOSTS", "").split(",") if h.strip()
}


def actor_from_auth(value: str | None) -> dict[str, Any] | None:
    if not value or not value.lower().startswith("bearer "):
        return None
    return TOKENS.get(value[7:].strip())


mcp = MCPServer(name="accession", version="0.0.0-spike")


@mcp.tool(description="Return a typed sample proving the authenticated actor reached the tool.")
async def catalog_ping(message: str, ctx: Context) -> dict[str, Any]:
    headers = ctx.headers or {}
    actor = actor_from_auth(headers.get("authorization"))
    if actor is None:  # defence in depth: middleware should already have rejected
        raise PermissionError("UNAUTHENTICATED")
    return {"echo": message, "actor": f"agent:{actor['agent']}", "scopes": actor["scopes"]}


def _host_only(host_header: str) -> str:
    host = host_header.strip().lower()
    if host.startswith("["):
        return host.split("]")[0] + "]"
    return host.rsplit(":", 1)[0] if ":" in host else host


async def _send_json(send: Any, status: int, code: str, extra: list[tuple[bytes, bytes]]) -> None:
    body = json.dumps({"error": {"code": code}}).encode()
    headers = [(b"content-type", b"application/json"), *extra]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


mcp_asgi = mcp.streamable_http_app(
    streamable_http_path="/",
    stateless_http=True,
    json_response=True,
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


class McpDispatch:
    """Outermost ASGI wrapper: serves /mcp (and /mcp/) without a slash redirect.

    Order: host allowlist -> POST-only method gate -> bearer auth -> SDK app (path rewritten).
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        path = scope.get("path", "")
        if scope["type"] != "http" or path not in ("/mcp", "/mcp/"):
            await self.app(scope, receive, send)
            return
        headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
        if _host_only(headers.get("host", "")) not in ALLOWED_HOSTS:
            await _send_json(send, 400, "HOST_NOT_ALLOWED", [])
            return
        if scope["method"] != "POST":
            await _send_json(send, 405, "METHOD_NOT_ALLOWED", [(b"allow", b"POST")])
            return
        if actor_from_auth(headers.get("authorization")) is None:
            await _send_json(send, 401, "UNAUTHENTICATED", [(b"www-authenticate", b"Bearer")])
            return
        await mcp_asgi({**scope, "path": "/", "raw_path": b"/", "root_path": ""}, receive, send)


@contextlib.asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    async with mcp.session_manager.run():
        yield


api = FastAPI(lifespan=lifespan)


@api.get("/api/v1/ping")
async def rest_ping(message: str, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    actor = actor_from_auth(authorization)
    if actor is None:
        raise HTTPException(401, "UNAUTHENTICATED")
    return {"echo": message, "actor": f"agent:{actor['agent']}", "scopes": actor["scopes"]}


app = McpDispatch(api)
