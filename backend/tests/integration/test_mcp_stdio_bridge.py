"""``accessionctl mcp`` against the real app (M6-02; ADR-0009 §9, ADR-0011 §1).

The official SDK stdio client launches the bridge as a subprocess, the way Hermes or any
command-launching MCP client does, with the SDK's minimal default environment plus
``ACCESSION_URL`` / ``ACCESSION_TOKEN`` (never argv), in an empty working directory. The bridge
reaches the real app (uvicorn on loopback, from ``test_mcp``) over HTTP only: it gets no
``DATA_DIR``, no database path and no Docker access.

The bridge is run from the source tree (``clients/accessionctl`` on ``PYTHONPATH``) with this
interpreter, which already has its two dependencies (``httpx`` and the pinned ``mcp``).
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from mcp import Client, StdioServerParameters
from mcp.shared.exceptions import MCPError

from accession.mcp import TOOL_NAMES
from accession.services.agent_guide import load_agent_guide
from tests.integration import test_mcp
from tests.integration.test_mcp import Live, connect

# The live-server fixtures of test_mcp, shared by name.
live = test_mcp.live
read_token = test_mcp.read_token

CLI_DIR = Path(__file__).resolve().parents[3] / "clients" / "accessionctl"
BRIDGE_ERROR_CODE = -32010  # accessionctl.mcp_bridge.BRIDGE_ERROR_CODE

pytestmark = pytest.mark.skipif(
    not (CLI_DIR / "accessionctl" / "mcp_bridge.py").is_file(),
    reason="clients/accessionctl is not in this checkout",
)


def bridge_env(live: Live, token: str) -> dict[str, str]:
    return {"ACCESSION_URL": live.url, "ACCESSION_TOKEN": token, "PYTHONPATH": str(CLI_DIR)}


@asynccontextmanager
async def bridge(live: Live, token: str, cwd: Path) -> AsyncIterator[Client]:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "accessionctl", "mcp"],  # no URL, no token: both come from the environment
        env=bridge_env(live, token),
        cwd=cwd,
    )
    async with Client(params, read_timeout_seconds=30) as client:
        yield client


def dump(model: Any) -> Any:
    return model.model_dump(mode="json", by_alias=True, exclude_none=True)


async def test_bridge_lists_and_calls_exactly_the_server_tools(
    live: Live, read_token: str, tmp_path: Path
) -> None:
    async with connect(live, read_token) as direct, bridge(live, read_token, tmp_path) as stdio:
        direct_tools = await direct.list_tools()
        bridged_tools = await stdio.list_tools()
        assert {t.name for t in bridged_tools.tools} == set(TOOL_NAMES)
        # identical names, descriptions, annotations, input and output schemas
        assert dump(bridged_tools) == dump(direct_tools)
        assert stdio.instructions == direct.instructions
        assert stdio.server_info is not None and stdio.server_info.name == "accession"

        bridged = await stdio.call_tool("catalog_search", {"type": ["FILM"], "limit": 5})
        assert not bridged.is_error, bridged.structured_content
        plain = await direct.call_tool("catalog_search", {"type": ["FILM"], "limit": 5})
        assert bridged.structured_content == plain.structured_content

        refs = await stdio.call_tool("catalog_get_reference_data", {})
        assert not refs.is_error and "locations" in (refs.structured_content or {})

        # argument checks stay on the server: unknown arguments are rejected the same way
        bad = await stdio.call_tool("catalog_search", {"colour": "red"})
        same = await direct.call_tool("catalog_search", {"colour": "red"})
        assert bad.is_error and same.is_error
        assert bad.structured_content is not None and same.structured_content is not None
        bad.structured_content["error"].pop("request_id")  # one per HTTP request
        same.structured_content["error"].pop("request_id")
        assert bad.structured_content == same.structured_content

        resources = await stdio.list_resources()
        assert dump(resources) == dump(await direct.list_resources())
        guide = await stdio.read_resource("accession://agent-guide")
        assert guide.contents[0].text == load_agent_guide()[0]  # type: ignore[union-attr]


async def test_scope_errors_come_back_as_tool_errors(live: Live, tmp_path: Path) -> None:
    token, _ = live.token(["proposals:write"])  # authenticated, but no catalog:read
    async with bridge(live, token, tmp_path) as stdio:
        result = await stdio.call_tool("catalog_search", {})
    assert result.is_error
    assert result.structured_content is not None
    assert result.structured_content["error"]["code"] == "INSUFFICIENT_SCOPE"


async def test_revocation_reaches_the_next_bridged_call(live: Live, tmp_path: Path) -> None:
    token, token_id = live.token(["catalog:read"])
    async with bridge(live, token, tmp_path) as stdio:
        assert not (await stdio.call_tool("catalog_search", {})).is_error
        with live.admin_session() as (session, csrf):
            r = session.post(
                f"/api/v1/agent-tokens/{token_id}/revoke", headers={"X-CSRF-Token": csrf}
            )
            assert r.status_code == 200, r.text
        with pytest.raises(MCPError) as raised:
            await stdio.call_tool("catalog_search", {})
    error = raised.value.error
    assert error.code == BRIDGE_ERROR_CODE
    assert error.message.startswith("UNAUTHENTICATED")
    assert error.data["status"] == 401
    assert error.data["error"]["code"] == "UNAUTHENTICATED"
    assert error.data["error"]["details"] == {"reason": "revoked"}
    assert token not in str(error)


def run_bridge(live: Live, token: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(cwd), **bridge_env(live, token)}
    return subprocess.run(
        [sys.executable, "-m", "accessionctl", "mcp"],
        env=env,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_a_bad_token_fails_at_start_with_the_auth_exit_code(live: Live, tmp_path: Path) -> None:
    revoked, _ = live.token(["catalog:read"], revoked=True)
    done = run_bridge(live, revoked, tmp_path)
    assert done.returncode == 3, done.stderr
    assert "error UNAUTHENTICATED" in done.stderr
    assert "reason: revoked" in done.stderr
    assert revoked not in done.stderr + done.stdout
    assert done.stdout == ""  # stdout is reserved for the protocol

    invalid = "acc_aaaaaaaaaaaa_" + "A" * 43
    done = run_bridge(live, invalid, tmp_path)
    assert done.returncode == 3 and "reason: invalid" in done.stderr, done.stderr


async def test_a_bad_token_fails_the_mcp_client_cleanly(live: Live, tmp_path: Path) -> None:
    revoked, _ = live.token(["catalog:read"], revoked=True)
    with pytest.raises(Exception):
        async with bridge(live, revoked, tmp_path) as stdio:
            await stdio.list_tools()


def test_disabled_mcp_and_unreachable_server_exit_cleanly(
    live: Live, read_token: str, tmp_path: Path
) -> None:
    live.store("mcp_enabled", False)
    done = run_bridge(live, read_token, tmp_path)
    assert done.returncode == 4, done.stderr
    assert "error MCP_DISABLED" in done.stderr

    gone = Live("http://127.0.0.1:9", live.db)  # nothing listens on the discard port
    done = run_bridge(gone, read_token, tmp_path)
    assert done.returncode == 8, done.stderr
    assert "error SERVER_UNREACHABLE" in done.stderr


def test_a_good_token_connects_and_exits_cleanly_on_eof(
    live: Live, read_token: str, tmp_path: Path
) -> None:
    """The documented manual check: ``accessionctl mcp </dev/null`` exits 0 once connected."""
    done = run_bridge(live, read_token, tmp_path)
    assert done.returncode == 0, done.stderr
    assert done.stdout == "" and done.stderr == ""
