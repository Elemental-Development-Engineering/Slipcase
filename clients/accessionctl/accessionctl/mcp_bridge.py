"""``accessionctl mcp``: a stdio MCP server that proxies to the server's ``/mcp`` (M6-02).

For MCP clients that can only launch a local process (ADR-0011 §1, fallback transport). The
bridge is a thin proxy built from the official SDK on both sides:

* **upstream**, an SDK :class:`mcp.Client` over Streamable HTTP to ``<ACCESSION_URL>/mcp`` with
  ``Authorization: Bearer <ACCESSION_TOKEN>`` (no response cache, so every call reaches the
  server and is authorised there);
* **downstream**, an SDK low-level :class:`mcp.server.lowlevel.Server` on stdin/stdout whose
  handlers forward each request (``tools/list``, ``tools/call``, ``resources/*``,
  ``prompts/*``) and return the server's result unchanged.

So tool names, descriptions, input and output schemas, results and the server's instructions are
exactly the server's, and tools added on the server (M6 write tools) appear with no bridge change.
Every rule (scopes, profile grants, revocation, rate limit) stays on the server; the bridge holds
no catalog logic, no database or file access, and needs nothing but network access to the
server URL, so it runs under an unprivileged account outside the ``docker`` group.

**Credentials** come from ``ACCESSION_TOKEN`` or ``--token-file`` (never argv), as for every
command. The token is sent only in the ``Authorization`` header and never logged.

**Errors.** Gate failures happen before the SDK on the server (``401``, ``403``, ``404
MCP_DISABLED``, ``429``...) and arrive as HTTP errors with the REST error body. The upstream
transport (:class:`_GateErrorTransport`) turns each one into a JSON-RPC error for the request it
answered: code :data:`BRIDGE_ERROR_CODE`, message ``"<CODE>: <message>"`` and ``data`` =
``{"status": <http status>, "error": <the REST error object>}`` (``status`` ``0`` when the server
could not be reached). The MCP client sees that error on the call. Tool-level failures (``403
INSUFFICIENT_SCOPE`` inside a tool, ``404``...) are already ``is_error`` tool results and pass
through untouched. If the first connection fails, the bridge prints the error on stderr and
exits with the usual exit code (3 for auth, 8 for unreachable, ...) before serving stdio.
"""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Callable
from contextlib import AsyncExitStack
from typing import Any, Final

import anyio
import httpx2
import mcp_types as types
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.context import ServerRequestContext
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from mcp.shared.exceptions import MCPError

from accessionctl import __version__, exit_codes, render
from accessionctl.client import ApiError
from accessionctl.config import Settings

__all__ = ["BRIDGE_ERROR_CODE", "build_bridge", "run", "serve"]

#: JSON-RPC code of a server-side HTTP failure seen by the bridge (implementation-defined band).
BRIDGE_ERROR_CODE: Final = -32010
#: Connect/write/pool timeout and read timeout for upstream requests, in seconds.
CONNECT_TIMEOUT: Final = 30.0
READ_TIMEOUT: Final = 120.0

log = logging.getLogger("accessionctl.mcp")

Log = Callable[[str], None]


# --------------------------------------------------------------------------- upstream errors


def _rpc_request(request: httpx2.Request) -> tuple[Any, str]:
    """The JSON-RPC ``id`` and ``method`` of an outgoing POST (``None``/``"?"`` if unreadable)."""
    try:
        body = json.loads(request.content or b"null")
    except (ValueError, httpx2.RequestNotRead):
        return None, "?"
    if not isinstance(body, dict):
        return None, "?"
    return body.get("id"), str(body.get("method", "?"))


def _rest_error(raw: bytes) -> dict[str, Any] | None:
    """The ``error`` object of a REST error body (api-contract §3), or ``None``."""
    try:
        body = json.loads(raw)
    except ValueError:
        return None
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict) and isinstance(error.get("code"), str) and "jsonrpc" not in body:
        return error
    return None


def _is_jsonrpc_error(raw: bytes) -> bool:
    try:
        body = json.loads(raw)
    except ValueError:
        return False
    return isinstance(body, dict) and body.get("jsonrpc") == "2.0" and "error" in body


def _bridge_error(request: httpx2.Request, status: int, error: dict[str, Any]) -> httpx2.Response:
    rpc_id, _ = _rpc_request(request)
    message = f"{error.get('code', 'ERROR')}: {error.get('message', '')}".strip()
    body = {
        "jsonrpc": "2.0",
        "id": rpc_id,
        "error": {
            "code": BRIDGE_ERROR_CODE,
            "message": message,
            "data": {"status": status, "error": error},
        },
    }
    return httpx2.Response(status or 502, json=body, request=request)


class _GateErrorTransport(httpx2.AsyncBaseTransport):
    """Turn HTTP-level failures of a JSON-RPC POST into a JSON-RPC error for that request.

    The SDK client surfaces a non-2xx response as a generic error unless its body is a JSON-RPC
    error, and a transport exception would end the whole client. Rewriting here keeps each
    failure attached to the call that caused it and keeps the REST error object.
    """

    def __init__(self, inner: httpx2.AsyncBaseTransport, *, log_line: Log | None = None) -> None:
        self._inner = inner
        self._log = log_line

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        _, method = _rpc_request(request) if request.method == "POST" else (None, request.method)
        try:
            response = await self._inner.handle_async_request(request)
        except httpx2.TransportError as exc:
            if self._log:
                self._log(f"{method} -> unreachable ({type(exc).__name__})")
            if request.method != "POST":
                raise
            return _bridge_error(
                request,
                0,
                {
                    "code": "SERVER_UNREACHABLE",
                    "message": f"Cannot reach the Accession server ({type(exc).__name__}).",
                    "hint": "Check ACCESSION_URL and that the server is running.",
                },
            )
        if self._log:
            self._log(f"{method} -> {response.status_code}")
        if response.status_code < 400 or request.method != "POST":
            return response
        try:
            raw = await response.aread()
        finally:
            await response.aclose()
        error = _rest_error(raw)
        if error is None:
            if _is_jsonrpc_error(raw):  # already a JSON-RPC error: the SDK reads it as is
                return httpx2.Response(
                    response.status_code,
                    headers={"content-type": "application/json"},
                    content=raw,
                    request=request,
                )
            text = raw.decode("utf-8", errors="replace").strip()[:200]
            error = {"code": f"HTTP_{response.status_code}", "message": text or "HTTP error."}
        return _bridge_error(request, response.status_code, error)

    async def aclose(self) -> None:
        await self._inner.aclose()


# --------------------------------------------------------------------------- downstream server


def build_bridge(upstream: Client) -> Server[Any]:
    """A low-level server that forwards each capability the upstream server advertises."""
    caps = upstream.server_capabilities
    info = upstream.server_info
    handlers: dict[str, Any] = {}

    if caps.tools is not None:

        async def list_tools(
            ctx: ServerRequestContext[Any], params: types.PaginatedRequestParams | None
        ) -> types.ListToolsResult:
            return await upstream.list_tools(cursor=params.cursor if params else None)

        async def call_tool(
            ctx: ServerRequestContext[Any], params: types.CallToolRequestParams
        ) -> types.CallToolResult:
            return await upstream.call_tool(params.name, params.arguments)

        handlers.update(on_list_tools=list_tools, on_call_tool=call_tool)

    if caps.resources is not None:

        async def list_resources(
            ctx: ServerRequestContext[Any], params: types.PaginatedRequestParams | None
        ) -> types.ListResourcesResult:
            return await upstream.list_resources(cursor=params.cursor if params else None)

        async def list_resource_templates(
            ctx: ServerRequestContext[Any], params: types.PaginatedRequestParams | None
        ) -> types.ListResourceTemplatesResult:
            cursor = params.cursor if params else None
            return await upstream.list_resource_templates(cursor=cursor)

        async def read_resource(
            ctx: ServerRequestContext[Any], params: types.ReadResourceRequestParams
        ) -> types.ReadResourceResult:
            return await upstream.read_resource(str(params.uri))

        handlers.update(
            on_list_resources=list_resources,
            on_list_resource_templates=list_resource_templates,
            on_read_resource=read_resource,
        )

    if caps.prompts is not None:

        async def list_prompts(
            ctx: ServerRequestContext[Any], params: types.PaginatedRequestParams | None
        ) -> types.ListPromptsResult:
            return await upstream.list_prompts(cursor=params.cursor if params else None)

        async def get_prompt(
            ctx: ServerRequestContext[Any], params: types.GetPromptRequestParams
        ) -> types.GetPromptResult:
            return await upstream.get_prompt(params.name, params.arguments)

        handlers.update(on_list_prompts=list_prompts, on_get_prompt=get_prompt)

    return Server(
        info.name if info else "accession",
        version=info.version if info else "",
        title=info.title if info else None,
        description=info.description if info else None,
        instructions=upstream.instructions,
        **handlers,
    )


# --------------------------------------------------------------------------- entry points


class StartupError(Exception):
    def __init__(self, error: ApiError) -> None:
        super().__init__(str(error))
        self.error = error


def _mcp_error(exc: BaseException) -> MCPError | None:
    if isinstance(exc, MCPError):
        return exc
    if isinstance(exc, BaseExceptionGroup):
        for inner in exc.exceptions:
            found = _mcp_error(inner)
            if found is not None:
                return found
    return None


def _api_error(error: MCPError) -> ApiError:
    data = error.data if isinstance(error.data, dict) else {}
    rest = data.get("error") if isinstance(data.get("error"), dict) else None
    if error.code == BRIDGE_ERROR_CODE and rest is not None:
        details = rest.get("details")
        retry = details.get("retry_after_seconds") if isinstance(details, dict) else None
        return ApiError(
            int(data.get("status") or 0),
            str(rest.get("code", "ERROR")),
            str(rest.get("message", "")),
            hint=rest.get("hint"),
            request_id=rest.get("request_id"),
            details=details,
            body={"error": rest},
            retry_after=str(retry) if retry is not None else None,
        )
    return ApiError(0, "MCP_ERROR", f"{error.message} (JSON-RPC {error.code})")


async def serve(
    settings: Settings,
    *,
    log_line: Log | None = None,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> None:
    """Connect upstream, then serve stdio until the client closes stdin.

    Raises :class:`StartupError` when the first connection to the server fails.
    """
    gate = _GateErrorTransport(transport or httpx2.AsyncHTTPTransport(), log_line=log_line)
    headers = {
        "Authorization": f"Bearer {settings.token}",
        "User-Agent": f"accessionctl/{__version__} (mcp bridge)",
    }
    timeout = httpx2.Timeout(CONNECT_TIMEOUT, read=READ_TIMEOUT)
    async with AsyncExitStack() as stack:
        http = await stack.enter_async_context(
            httpx2.AsyncClient(headers=headers, timeout=timeout, transport=gate)
        )
        upstream_client = Client(
            streamable_http_client(f"{settings.base_url}/mcp", http_client=http),
            cache=None,
            client_info=types.Implementation(name="accessionctl-mcp", version=__version__),
        )
        try:
            upstream = await stack.enter_async_context(upstream_client)
        except Exception as exc:
            found = _mcp_error(exc)
            if found is None:
                raise
            raise StartupError(_api_error(found)) from None
        bridge = build_bridge(upstream)
        async with stdio_server() as (read_stream, write_stream):
            await bridge.run(read_stream, write_stream, bridge.create_initialization_options())


def run(settings: Settings, *, verbose: bool = False) -> int:
    """``accessionctl mcp``: serve until stdin closes; the exit code on a failed start."""
    logging.basicConfig(
        stream=sys.stderr,
        level=logging.INFO if verbose else logging.WARNING,
        format="accessionctl mcp: %(levelname)s %(name)s: %(message)s",
    )
    # httpx logs every HTTP exchange at INFO; with --verbose the bridge prints its own line per
    # request, so keep only that one (and, without it, keep stderr for real problems).
    for name in ("httpx", "httpx2"):
        logging.getLogger(name).setLevel(logging.WARNING)
    log_line: Log | None = log.info if verbose else None
    try:
        anyio.run(lambda: serve(settings, log_line=log_line))
    except StartupError as exc:
        sys.stderr.write(render.render_error(exc.error, as_json=False) + "\n")
        return exc.error.exit_code
    except KeyboardInterrupt:
        return exit_codes.OK
    return exit_codes.OK
