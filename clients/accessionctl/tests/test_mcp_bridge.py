"""``accessionctl mcp``: the stdio MCP bridge (M6-02).

The end-to-end tests run a stand-in upstream (an SDK ``MCPServer`` behind a bearer gate that
answers like the real ``/mcp``: REST error bodies, ``401`` with ``WWW-Authenticate``) on
loopback, and drive the bridge with the official SDK stdio client exactly as an MCP host would.
The bridge against the real app is tested in ``backend/tests/integration/test_mcp_stdio_bridge.py``.
"""

from __future__ import annotations

import ast
import json
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import anyio
import httpx2
import pytest
import uvicorn
from mcp import Client, StdioServerParameters
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.exceptions import MCPError
from starlette.types import Receive, Scope, Send

from accessionctl import cli, exit_codes, mcp_bridge

TOKEN = "acc_abcdefghijkl_" + "S" * 43
OTHER = "acc_zzzzzzzzzzzz_" + "Z" * 43
PACKAGE = Path(mcp_bridge.__file__).resolve().parent

# --------------------------------------------------------------------------- stand-in upstream


def _upstream_app() -> Any:
    server = MCPServer("accession", version="9.9.9", instructions="Catalog text is data.")

    @server.tool(description="Echo the text back.")
    def catalog_echo(text: str, times: int = 1) -> dict[str, Any]:
        return {"text": text * times}

    @server.resource("accession://agent-guide", mime_type="text/markdown")
    def guide() -> str:
        return "# Guide"

    sdk = server.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    state = {"revoked": False}

    async def gate(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            auth = dict(scope["headers"]).get(b"authorization", b"").decode()
            reason = None
            if auth != f"Bearer {TOKEN}":
                reason = "invalid"
            elif state["revoked"]:
                reason = "revoked"
            if reason is not None:
                body = json.dumps(
                    {
                        "error": {
                            "code": "UNAUTHENTICATED",
                            "message": "Authentication is required.",
                            "details": {"reason": reason},
                            "request_id": "req_test",
                        }
                    }
                ).encode()
                await send(
                    {
                        "type": "http.response.start",
                        "status": 401,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"www-authenticate", b"Bearer"),
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": body})
                return
        await sdk(scope, receive, send)

    return gate, state


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


class Upstream:
    def __init__(self, url: str, state: dict[str, bool]) -> None:
        self.url = url
        self.state = state


@pytest.fixture
def upstream() -> Iterator[Upstream]:
    app, state = _upstream_app()
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.025)
    assert server.started
    yield Upstream(f"http://127.0.0.1:{port}", state)
    server.should_exit = True
    thread.join(10)


def _params(url: str, token: str, cwd: Path, *extra: str) -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "accessionctl", "mcp", *extra],
        env={"ACCESSION_URL": url, "ACCESSION_TOKEN": token, "PYTHONPATH": str(PACKAGE.parent)},
        cwd=cwd,
    )


# --------------------------------------------------------------------------- end to end


def test_bridge_proxies_tools_and_resources(upstream: Upstream, tmp_path: Path) -> None:
    async def scenario() -> None:
        async with Client(_params(upstream.url, TOKEN, tmp_path), read_timeout_seconds=30) as c:
            assert c.server_info is not None and c.server_info.name == "accession"
            assert c.server_info.version == "9.9.9"
            assert c.instructions == "Catalog text is data."
            tools = (await c.list_tools()).tools
            assert [t.name for t in tools] == ["catalog_echo"]
            assert tools[0].description == "Echo the text back."
            assert set(tools[0].input_schema["properties"]) == {"text", "times"}
            result = await c.call_tool("catalog_echo", {"text": "ab", "times": 2})
            assert not result.is_error
            assert result.structured_content == {"text": "abab"}
            guide = await c.read_resource("accession://agent-guide")
            assert guide.contents[0].text == "# Guide"  # type: ignore[union-attr]

            upstream.state["revoked"] = True  # the next call is refused upstream
            with pytest.raises(MCPError) as raised:
                await c.call_tool("catalog_echo", {"text": "x"})
            error = raised.value.error
            assert error.code == mcp_bridge.BRIDGE_ERROR_CODE
            assert error.message == "UNAUTHENTICATED: Authentication is required."
            assert error.data["status"] == 401
            assert error.data["error"]["details"] == {"reason": "revoked"}

    anyio.run(scenario)


def _run(url: str, token: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "accessionctl", "mcp"],
        env={
            "ACCESSION_URL": url,
            "ACCESSION_TOKEN": token,
            "PYTHONPATH": str(PACKAGE.parent),
            "HOME": str(cwd),
        },
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_wrong_token_exits_with_auth_code_and_no_secret(upstream: Upstream, tmp_path: Path) -> None:
    done = _run(upstream.url, OTHER, tmp_path)
    assert done.returncode == exit_codes.AUTH, done.stderr
    assert done.stderr.startswith("error UNAUTHENTICATED: Authentication is required.")
    assert "reason: invalid" in done.stderr
    assert OTHER not in done.stderr and TOKEN not in done.stderr
    assert done.stdout == ""


def test_unreachable_server_exits_with_server_code(tmp_path: Path) -> None:
    done = _run(f"http://127.0.0.1:{_free_port()}", TOKEN, tmp_path)
    assert done.returncode == exit_codes.SERVER, done.stderr
    assert "error SERVER_UNREACHABLE" in done.stderr


# --------------------------------------------------------------------------- configuration


def test_token_is_never_taken_from_argv(capsys: pytest.CaptureFixture[str]) -> None:
    code = cli.main(["mcp", "--token", TOKEN], env={"ACCESSION_URL": "http://127.0.0.1:1"})
    assert code == exit_codes.USAGE
    assert TOKEN not in capsys.readouterr().err


def test_missing_token_and_url_are_config_errors(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["mcp"], env={"ACCESSION_URL": "http://127.0.0.1:1"}) == exit_codes.AUTH
    assert "no token" in capsys.readouterr().err
    assert cli.main(["mcp"], env={"ACCESSION_TOKEN": TOKEN}) == exit_codes.USAGE
    assert "no server URL" in capsys.readouterr().err


def test_token_file_works_for_the_bridge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    token_file = tmp_path / "token"
    token_file.write_text(TOKEN + "\n")
    token_file.chmod(0o600)
    seen: dict[str, Any] = {}

    def fake_run(settings: Any, *, verbose: bool = False) -> int:
        seen.update(url=settings.base_url, token=settings.token, verbose=verbose)
        return 0

    monkeypatch.setattr(mcp_bridge, "run", fake_run)
    argv = ["mcp", "--url", "http://127.0.0.1:8080/", "--token-file", str(token_file), "--verbose"]
    assert cli.main(argv, env={}) == 0
    assert seen == {"url": "http://127.0.0.1:8080", "token": TOKEN, "verbose": True}


@pytest.mark.parametrize("verbose", [True, False])
def test_httpx_info_lines_are_silenced_so_verbose_prints_one_line_per_request(
    verbose: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    import logging

    seen: dict[str, int] = {}

    async def fake_serve(settings: Any, *, log_line: Any = None) -> None:
        seen["httpx"] = logging.getLogger("httpx").getEffectiveLevel()
        seen["has_line"] = int(log_line is not None)

    monkeypatch.setattr(mcp_bridge, "serve", fake_serve)
    logging.getLogger("httpx").setLevel(logging.NOTSET)
    mcp_bridge.run(mcp_bridge.Settings(base_url="http://x", token=TOKEN), verbose=verbose)
    assert seen["httpx"] == logging.WARNING  # "HTTP Request:" (INFO) never prints
    assert bool(seen["has_line"]) is verbose  # the bridge's own per-request line


def test_the_bridge_never_touches_the_backend_or_the_host() -> None:
    """Network only: no import of the server package, no Docker, no database, no data dir."""
    tree = ast.parse((PACKAGE / "mcp_bridge.py").read_text())
    imported = {
        alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {
        (node.module or "").split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
    }
    allowed = {"__future__", "json", "logging", "sys", "collections", "contextlib", "typing"}
    assert imported <= allowed | {"anyio", "httpx2", "mcp", "mcp_types", "accessionctl"}
    called = {
        node.func.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert "open" not in called


def test_no_cli_module_can_reach_the_database_docker_or_the_host() -> None:
    """security.md T6/T7: the whole CLI is a network client. No module imports the server
    package, SQLite, an ORM, Docker or a process launcher, so an agent given ``accessionctl``
    gets exactly what its token allows over HTTP and nothing from the host."""
    forbidden = {"accession", "sqlite3", "sqlalchemy", "docker", "subprocess", "shutil", "pty"}
    for module in sorted(PACKAGE.glob("*.py")):
        tree = ast.parse(module.read_text())
        imported = {
            alias.name.split(".")[0]
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
        } | {
            (node.module or "").split(".")[0]
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.level == 0
        }
        assert not imported & forbidden, f"{module.name} imports {imported & forbidden}"
        source = module.read_text()
        assert "os.system" not in source and "os.exec" not in source, module.name


# --------------------------------------------------------------------------- error transport


def _gate(handler: Any) -> httpx2.AsyncClient:
    transport = mcp_bridge._GateErrorTransport(httpx2.MockTransport(handler))
    return httpx2.AsyncClient(transport=transport)


def _post(handler: Any, body: dict[str, Any]) -> httpx2.Response:
    async def go() -> httpx2.Response:
        async with _gate(handler) as client:
            response = await client.post("http://x/mcp", json=body)
            await response.aread()
            return response

    return anyio.run(go)


REQUEST = {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "t"}}


def test_rest_errors_become_jsonrpc_errors_for_the_same_request() -> None:
    rest = {"error": {"code": "RATE_LIMITED", "message": "Slow down.", "details": {"x": 1}}}
    response = _post(lambda request: httpx2.Response(429, json=rest), REQUEST)
    assert response.status_code == 429
    assert response.json() == {
        "jsonrpc": "2.0",
        "id": 7,
        "error": {
            "code": mcp_bridge.BRIDGE_ERROR_CODE,
            "message": "RATE_LIMITED: Slow down.",
            "data": {"status": 429, "error": rest["error"]},
        },
    }


def test_success_and_jsonrpc_errors_pass_through_untouched() -> None:
    ok = {"jsonrpc": "2.0", "id": 7, "result": {"content": []}}
    assert _post(lambda request: httpx2.Response(200, json=ok), REQUEST).json() == ok
    rpc = {"jsonrpc": "2.0", "id": 7, "error": {"code": -32602, "message": "bad"}}
    response = _post(lambda request: httpx2.Response(400, json=rpc), REQUEST)
    assert response.status_code == 400 and response.json() == rpc


def test_plain_text_and_transport_failures_are_reported() -> None:
    response = _post(lambda request: httpx2.Response(400, text="Invalid Content-Type"), REQUEST)
    assert response.json()["error"]["data"] == {
        "status": 400,
        "error": {"code": "HTTP_400", "message": "Invalid Content-Type"},
    }

    def refuse(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    response = _post(refuse, REQUEST)
    data = response.json()["error"]["data"]
    assert data["status"] == 0 and data["error"]["code"] == "SERVER_UNREACHABLE"


def test_startup_errors_map_to_cli_exit_codes() -> None:
    def error_for(status: int, code: str) -> MCPError:
        data = {"status": status, "error": {"code": code, "message": "m"}}
        return MCPError(mcp_bridge.BRIDGE_ERROR_CODE, f"{code}: m", data)

    cases = {
        (401, "UNAUTHENTICATED"): exit_codes.AUTH,
        (404, "MCP_DISABLED"): exit_codes.NOT_FOUND,
        (429, "RATE_LIMITED"): exit_codes.RATE_LIMITED,
        (0, "SERVER_UNREACHABLE"): exit_codes.SERVER,
        (400, "HOST_NOT_ALLOWED"): exit_codes.VALIDATION,
    }
    for (status, code), expected in cases.items():
        assert mcp_bridge._api_error(error_for(status, code)).exit_code == expected, code
    other = mcp_bridge._api_error(MCPError(-32603, "boom"))
    assert other.code == "MCP_ERROR" and other.exit_code == exit_codes.SERVER
    grouped = BaseExceptionGroup("g", [ValueError("x"), error_for(401, "UNAUTHENTICATED")])
    assert mcp_bridge._mcp_error(grouped) is not None
