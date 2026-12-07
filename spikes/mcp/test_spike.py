from __future__ import annotations

import os
import socket
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def server_url():
    from spike_app import app

    port = _free_port()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    t.join(5)


def _http2_client(token: str | None):
    import httpx2  # the SDK's HTTP client package

    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return httpx2.AsyncClient(headers=headers, timeout=10)


@pytest.mark.anyio
async def test_http_tool_with_bearer(server_url):
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    async with _http2_client("acc_spike_read") as hc:
        transport = streamable_http_client(f"{server_url}/mcp", http_client=hc)
        async with Client(transport) as client:
            tools = await client.list_tools()
            assert [t.name for t in tools.tools] == ["catalog_ping"]
            res = await client.call_tool("catalog_ping", {"message": "hi"})
            assert res.structured_content["actor"] == "agent:spike-agent"
            assert res.structured_content["echo"] == "hi"


def test_http_unauthenticated_rejected(server_url):
    r = httpx.post(f"{server_url}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
                   headers={"accept": "application/json, text/event-stream"})
    assert r.status_code == 401
    r = httpx.post(f"{server_url}/mcp/", json={}, headers={"authorization": "Bearer wrong"})
    assert r.status_code == 401


@pytest.mark.anyio
async def test_stdio_bridge(server_url):
    from mcp import Client
    from mcp.client.stdio import StdioServerParameters

    params = StdioServerParameters(
        command=sys.executable, args=[str(HERE / "stdio_bridge.py")],
        env={**os.environ, "ACCESSION_URL": server_url, "ACCESSION_TOKEN": "acc_spike_read"},
    )
    async with Client(params) as client:
        res = await client.call_tool("catalog_ping", {"message": "via-stdio"})
        assert res.structured_content["actor"] == "agent:spike-agent"


INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "t", "version": "1"},
    },
}
ACCEPT = {"accept": "application/json, text/event-stream"}
AUTH = {"authorization": "Bearer acc_spike_read"}


def test_bare_mcp_path_served_without_redirect(server_url):
    r = httpx.post(f"{server_url}/mcp", json=INIT, headers={**ACCEPT, **AUTH})
    assert r.status_code == 200, r.text
    assert r.json()["result"]["serverInfo"]["name"] == "accession"


def test_non_post_methods_rejected_405(server_url):
    for method in ("GET", "DELETE", "PUT"):
        r = httpx.request(method, f"{server_url}/mcp", headers={**ACCEPT, **AUTH}, timeout=5)
        assert r.status_code == 405, method
        assert r.headers["allow"] == "POST"


def test_foreign_host_rejected(server_url):
    r = httpx.post(
        f"{server_url}/mcp", json=INIT, headers={**ACCEPT, **AUTH, "host": "evil.example"}
    )
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "HOST_NOT_ALLOWED"
