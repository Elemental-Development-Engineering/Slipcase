"""``/mcp``: read-only Streamable HTTP MCP (M2-12; ADR-0009, security.md §4.4, api-contract §7).

The real app runs under uvicorn on a free loopback port over the whole catalog fixture, and the
official SDK ``Client`` connects over Streamable HTTP with an ``Authorization: Bearer`` header,
as Hermes does. Raw HTTP checks (method gate, redirects, Host/Origin, cookies) use ``httpx``.
"""

from __future__ import annotations

import json
import re
import socket
import threading
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import httpx2
import jsonschema
import pytest
import uvicorn
from fastapi import FastAPI
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError
from sqlalchemy import text

from slipcase.db.session import Database
from slipcase.domain.clock import format_timestamp, new_id, utc_now, utc_now_iso
from slipcase.mcp import TOOL_NAMES, tools_for_scopes
from slipcase.mcp.results import absolutize_ui_urls, output_schema
from slipcase.schemas.activity import ActivitySessionPage
from slipcase.schemas.catalog import HoldingView, ReleaseDetail, WorkDetail, WorkPage
from slipcase.schemas.intake import ResolveResult
from slipcase.schemas.proposals import ProposalPage, ProposalView
from slipcase.schemas.reference import ReferenceData
from slipcase.security.host_origin import invalidate_hosts_cache
from slipcase.security.tokens import generate_token
from slipcase.services.agent_guide import load_agent_guide
from slipcase.services.app_settings import store_setting
from tests import live_http
from tests.catalog_support import snapshot
from tests.factory import FIXTURE_PASSWORD

ADMIN = "54b5f983-9109-46f6-81d0-7399b176743a"  # admin_demo
EDITOR = "8c37bddd-3ab0-4816-a725-754c7045fb04"  # editor_demo
SHELF_2 = "b70ddfc3-150e-4243-a034-6a27027b0b7b"
PAPER_LANTERNS_DVD = "dd849054-a14c-4553-9af9-bb898f61f010"
ON_SHELF_2 = {"The Lantern Cartographer", "Les Marées Lentes", "Station Nine"}
INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "pytest", "version": "1"},
    },
}
ACCEPT = {"Accept": "application/json, text/event-stream"}
MODELS = {
    "catalog_search": WorkPage,
    "catalog_get_work": WorkDetail,
    "catalog_get_release": ReleaseDetail,
    "catalog_get_holding": HoldingView,
    "catalog_get_reference_data": ReferenceData,
    "catalog_query_activity": ActivitySessionPage,
    "catalog_resolve_barcode": ResolveResult,
    "catalog_list_pending_proposals": ProposalPage,
    "catalog_get_proposal": ProposalView,
}


# --------------------------------------------------------------------------- live server


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


@dataclass
class Live:
    url: str
    db: Database

    @property
    def mcp(self) -> str:
        return f"{self.url}/mcp"

    def store(self, key: str, value: Any) -> None:
        with self.db.write() as s:
            store_setting(s, key, value, actor_label="system:test", now=utc_now_iso())
        if key in {"base_url", "allowed_hosts"}:
            invalidate_hosts_cache()

    def token(
        self, scopes: list[str], *, sponsor: str = EDITOR, revoked: bool = False
    ) -> tuple[str, str]:
        """Insert an agent token; returns ``(token, token_id)``."""
        issued, token_id, now = generate_token(), new_id(), utc_now_iso()
        with self.db.write() as s:
            s.execute(
                text(
                    "INSERT INTO agent_tokens (id, public_id, secret_sha256, name, "
                    "sponsor_user_id, scopes, created_by_user_id, revoked_at, revoked_by_user_id, "
                    "created_at, updated_at) "
                    "VALUES (:id, :p, :h, :n, :sp, :sc, :by, :rv, :rby, :t, :t)"
                ),
                {
                    "id": token_id,
                    "p": issued.public_id,
                    "h": issued.secret_sha256,
                    "n": f"agent-{token_id[:8]}",
                    "sp": sponsor,
                    "sc": json.dumps(scopes),
                    "by": ADMIN,
                    "rv": format_timestamp(utc_now()) if revoked else None,
                    "rby": ADMIN if revoked else None,
                    "t": now,
                },
            )
        return issued.token, token_id

    @contextmanager
    def admin_session(self) -> Iterator[tuple[httpx.Client, str]]:
        """A logged-in admin_demo (cookie + CSRF token) on a plain HTTP client."""
        with live_http.client(base_url=self.url, headers={"Origin": self.url}) as c:
            r = c.post(
                "/api/v1/auth/login",
                json={"username": "admin_demo", "password": FIXTURE_PASSWORD},
            )
            assert r.status_code == 200, r.text
            yield c, str(r.json()["csrf_token"])


@contextmanager
def serve(app: FastAPI, catalog_db: Database) -> Iterator[Live]:
    """The app served by uvicorn on loopback, MCP enabled through the stored setting."""
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.025)
    assert server.started
    running = Live(f"http://127.0.0.1:{port}", catalog_db)
    running.store("mcp_enabled", True)
    try:
        yield running
    finally:
        server.should_exit = True
        thread.join(10)


@pytest.fixture
def live(app: FastAPI, catalog_db: Database) -> Iterator[Live]:
    with serve(app, catalog_db) as running:
        yield running


@pytest.fixture
def read_token(live: Live) -> str:
    return live.token(["catalog:read"])[0]


@asynccontextmanager
async def connect(live: Live, token: str) -> AsyncIterator[Client]:
    headers = {"Authorization": f"Bearer {token}"}
    async with (
        httpx2.AsyncClient(headers=headers, timeout=10) as http,
        Client(streamable_http_client(live.mcp, http_client=http)) as client,
    ):
        yield client


def rest(live: Live, token: str, path: str, *, expect: int = 200, **params: Any) -> Any:
    r = live_http.request("GET", f"{live.url}{path}", params=params, headers=bearer(token))
    assert r.status_code == expect, r.text
    return r.json()


def add_copy(live: Live, token: str, release_id: str) -> None:
    body = {"release_id": release_id, "ownership_kind": "PHYSICAL"}
    r = live_http.request("POST", f"{live.url}/api/v1/holdings", json=body, headers=bearer(token))
    assert r.status_code == 201, r.text


def post_mcp(live: Live, path: str = "/mcp", **headers: str) -> httpx.Response:
    return live_http.request("POST", f"{live.url}{path}", json=INIT, headers={**ACCEPT, **headers})


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def tool_error(result: Any) -> dict[str, Any]:
    assert result.is_error, result
    error: dict[str, Any] = result.structured_content["error"]
    assert json.loads(result.content[0].text)["error"] == error  # text block = same JSON
    return error


def titles(result: Any) -> set[str]:
    assert not result.is_error, result.structured_content
    return {item["title"] for item in result.structured_content["items"]}


# --------------------------------------------------------------------------- surface


def _allowlists(doc: str) -> list[list[str]]:
    include = re.compile(r"include:\s*\[([^\]]*)\]")
    return [[t.strip() for t in m.split(",")] for m in include.findall(doc)]


def test_hermes_allowlists_and_the_agent_guide_name_served_tools() -> None:
    """V-04's and V-13's ``tools.include`` allowlists are what Settings → Agents generates for
    each recipe's token (only the tools its scopes can use). M6-08: the guide and the skill name
    exactly the served tools (every served tool, nothing else), and the skill's allowlist is
    the scope-filtered list for a typical read + write + proposals + activity token."""
    root = Path(__file__).resolve().parents[3]
    skill = (root / "clients/agent-skill/slipcase/SKILL.md").read_text(encoding="utf-8")
    pending = (root / "docs/verification-pending.md").read_text(encoding="utf-8")
    guide = load_agent_guide()[0]
    v04 = pending.split("## V-04 recipe")[1].split("\n## ")[0]
    v13 = pending.split("## V-13 recipe")[1].split("\n## ")[0]
    for recipe, scopes in (
        (v04, ["catalog:read"]),
        (v13, ["catalog:read", "activity:read", "activity:write"]),
    ):
        lists = _allowlists(recipe)
        assert lists, scopes
        for found in lists:
            assert found == tools_for_scopes(scopes), scopes
    assert "exactly the six `catalog_*` tools" in re.sub(r"\s+", " ", v04)
    typical = [
        "catalog:read",
        "catalog:write",
        "proposals:write",
        "activity:read",
        "activity:write",
    ]
    skill_lists = _allowlists(skill)
    assert skill_lists
    for found in skill_lists:
        assert found == tools_for_scopes(typical), found
    named = re.compile(r"\bcatalog_[a-z]+(?:_[a-z]+)*\b")
    for name, doc in (("guide", guide), ("skill", skill)):
        assert set(named.findall(doc)) == set(TOOL_NAMES), (
            name,
            set(named.findall(doc)) ^ set(TOOL_NAMES),
        )
        for tool in TOOL_NAMES:
            assert f"`{tool}`" in doc, (name, tool)


async def test_lists_the_fifteen_tools_and_two_resources(live: Live, read_token: str) -> None:
    async with connect(live, read_token) as client:
        tools = (await client.list_tools()).tools
        resources = (await client.list_resources()).resources
    assert [t.name for t in tools] == list(TOOL_NAMES)
    assert len(tools) == 15  # the ADR-0009 §7 budget, exactly
    reads = [t for t in tools if t.name in MODELS]
    assert [t.name for t in reads] == [*MODELS] and len(reads) == 9
    for tool in tools:
        assert tool.annotations is not None
        assert tool.input_schema["additionalProperties"] is False
        assert tool.description
    for tool in reads:
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.destructive_hint is False
        assert tool.output_schema == output_schema(MODELS[tool.name])
        assert tool.description and "dry_run" not in tool.description
    mutating = ("add", "create", "update", "delete", "record", "propose", "approve", "set")
    assert not [t.name for t in reads if any(word in t.name for word in mutating)]
    for tool in tools:
        if tool not in reads:
            assert tool.annotations is not None and tool.annotations.read_only_hint is False
            assert "dry_run" in tool.input_schema["properties"], tool.name
    assert {str(r.uri): r.mime_type for r in resources} == {
        "slipcase://agent-guide": "text/markdown",
        "slipcase://reference-data": "application/json",
    }


async def test_search_arguments_cover_every_search_filter(live: Live, read_token: str) -> None:
    from slipcase.schemas.search import SearchQuery

    async with connect(live, read_token) as client:
        search = next(t for t in (await client.list_tools()).tools if t.name == "catalog_search")
    properties = search.input_schema["properties"]
    # Personal history is read with catalog_query_activity, not through catalog_search (§12.5).
    activity_filters = {"activity_person_id", "activity_state"}
    assert set(properties) == set(SearchQuery.model_fields) - activity_filters
    assert properties["limit"]["maximum"] == 200 and properties["limit"]["default"] == 50
    assert properties["type"]["anyOf"][0]["items"]["enum"] == ["BOOK", "FILM", "TV_SERIES"]
    assert all(p.get("description") for p in properties.values())


def test_mcp_is_not_in_openapi(app: FastAPI) -> None:
    assert not [p for p in app.openapi()["paths"] if p.startswith("/mcp")]


# --------------------------------------------------------------------------- results = REST


async def test_every_tool_returns_the_rest_body(live: Live, read_token: str) -> None:
    async with connect(live, read_token) as client:
        page = await client.call_tool("catalog_search", {"q": "station"})
        assert not page.is_error
        assert page.structured_content == absolutize_ui_urls(
            rest(live, read_token, "/api/v1/search", q="station"), live.url
        )
        assert json.loads(page.content[0].text) == page.structured_content
        work_id = page.structured_content["items"][0]["id"]

        work = await client.call_tool("catalog_get_work", {"work_id": work_id})
        assert work.structured_content == absolutize_ui_urls(
            rest(live, read_token, f"/api/v1/works/{work_id}"), live.url
        )
        assert work.structured_content["ui_url"] == f"{live.url}/works/{work_id}"
        release_id = work.structured_content["releases"][0]["id"]

        release = await client.call_tool("catalog_get_release", {"release_id": release_id})
        body = rest(live, read_token, f"/api/v1/releases/{release_id}")
        assert release.structured_content == absolutize_ui_urls(body, live.url)
        holding_id = body["holdings"][0]["id"]

        holding = await client.call_tool("catalog_get_holding", {"holding_id": holding_id})
        assert holding.structured_content == absolutize_ui_urls(
            rest(live, read_token, f"/api/v1/holdings/{holding_id}"), live.url
        )

        ref = await client.call_tool("catalog_get_reference_data", {})
        expected = rest(live, read_token, "/api/v1/reference-data")
        assert {**ref.structured_content, "generated_at": None} == {
            **expected,
            "generated_at": None,
        }
        assert ref.structured_content["actor"]["kind"] == "agent"

    for name, result in (
        ("catalog_search", page),
        ("catalog_get_work", work),
        ("catalog_get_release", release),
        ("catalog_get_holding", holding),
        ("catalog_get_reference_data", ref),
    ):
        jsonschema.validate(result.structured_content, output_schema(MODELS[name]))


async def test_ui_url_is_absolute_once_a_base_url_is_configured(
    live: Live, read_token: str
) -> None:
    live.store("base_url", "http://127.0.0.1:8080")
    async with connect(live, read_token) as client:
        page = await client.call_tool("catalog_search", {"q": "station"})
    item = page.structured_content["items"][0]
    assert item["ui_url"] == f"http://127.0.0.1:8080/works/{item['id']}"


async def test_resources_serve_the_guide_and_reference_data(live: Live, read_token: str) -> None:
    async with connect(live, read_token) as client:
        guide = (await client.read_resource("slipcase://agent-guide")).contents[0]
        ref = (await client.read_resource("slipcase://reference-data")).contents[0]
    assert guide.text == load_agent_guide()[0]
    assert guide.mime_type == "text/markdown"
    document = json.loads(ref.text)
    ReferenceData.model_validate(document)
    expected = rest(live, read_token, "/api/v1/reference-data")
    assert {**document, "generated_at": None} == {**expected, "generated_at": None}


async def test_errors_carry_the_rest_error_object(live: Live, read_token: str) -> None:
    async with connect(live, read_token) as client:
        missing = await client.call_tool("catalog_get_work", {"work_id": "nope"})
        conflict = await client.call_tool(
            "catalog_search", {"owned": False, "location_id": SHELF_2}
        )
        unknown = await client.call_tool("catalog_search", {"owned_format_only": ["DVD"]})
        bad_type = await client.call_tool("catalog_search", {"type": ["MOVIE"], "limit": 500})
        bad_code = await client.call_tool("catalog_search", {"format": ["CUSTOM_LASERDISC"]})
        bad_isbn = await client.call_tool("catalog_search", {"identifier": "9780000000001"})
        no_shelf = await client.call_tool(
            "catalog_search", {"location_id": "00000000-0000-4000-8000-000000000000"}
        )

    error = tool_error(missing)
    rest_error = rest(live, read_token, "/api/v1/works/nope", expect=404)["error"]
    assert {**error, "request_id": None} == {**rest_error, "request_id": None}
    assert error["code"] == "NOT_FOUND" and error["request_id"].startswith("req_")

    error = tool_error(conflict)
    assert error["code"] == "VALIDATION_FAILED"
    assert error["details"]["errors"][0]["loc"] == ["query", "location_id"]
    assert error["details"]["errors"][0]["code"] == "conflicting_filters"

    # a misspelt argument never silently widens the result
    error = tool_error(unknown)
    assert error["details"]["errors"] == [
        {
            "loc": ["arguments", "owned_format_only"],
            "code": "extra_forbidden",
            "message": "Extra inputs are not permitted",
        }
    ]
    error = tool_error(bad_type)
    assert {tuple(e["loc"]) for e in error["details"]["errors"]} == {
        ("arguments", "type", 0),
        ("arguments", "limit"),
    }
    error = tool_error(bad_code)
    assert error["details"]["errors"][0]["code"] == "unknown_format_code"
    assert tool_error(bad_isbn)["code"] == "INVALID_IDENTIFIER"
    assert tool_error(no_shelf)["code"] == "NOT_FOUND"


async def test_unknown_tool_is_an_error(live: Live, read_token: str) -> None:
    async with connect(live, read_token) as client:
        result = await client.call_tool("catalog_approve_proposal", {"proposal_id": "x"})
    assert result.is_error


# --------------------------------------------------------------------------- authorization


async def test_read_token_can_call_everything_and_nothing_changes(
    live: Live, read_token: str
) -> None:
    before = snapshot(live.db)
    async with connect(live, read_token) as client:
        for name in tools_for_scopes(["catalog:read"]):
            args: dict[str, Any] = {}
            if name == "catalog_get_work":
                page = await client.call_tool("catalog_search", {"q": "station"})
                args = {"work_id": page.structured_content["items"][0]["id"]}
            elif name in ("catalog_get_release", "catalog_get_holding"):
                continue  # covered by test_every_tool_returns_the_rest_body
            elif name == "catalog_resolve_barcode":
                args = {"raw_code": "9781000000207"}
            result = await client.call_tool(name, args)
            assert not result.is_error, (name, result.structured_content)
    assert snapshot(live.db) == before


async def test_token_without_catalog_read_gets_insufficient_scope(live: Live) -> None:
    token, _ = live.token(["activity:read"])
    async with connect(live, token) as client:
        assert len((await client.list_tools()).tools) == 15  # listing is not scope-filtered
        # activity:read alone reads activity, but a token without grants sees nobody's.
        page = await client.call_tool("catalog_query_activity", {})
        assert not page.is_error
        assert page.structured_content == {"items": [], "total": 0, "limit": 50, "offset": 0}
        for name, args in (
            ("catalog_search", {}),
            ("catalog_get_work", {"work_id": "x"}),
            ("catalog_get_release", {"release_id": "x"}),
            ("catalog_get_holding", {"holding_id": "x"}),
            ("catalog_get_reference_data", {}),
            ("catalog_resolve_barcode", {"raw_code": "9781000000207"}),
        ):
            error = tool_error(await client.call_tool(name, args))
            assert error["code"] == "INSUFFICIENT_SCOPE", name
            assert error["details"] == {
                "required_scope": "catalog:read",
                "effective_scopes": ["activity:read"],
            }
        with pytest.raises(MCPError) as raised:
            await client.read_resource("slipcase://reference-data")
        assert raised.value.error.data["error"]["code"] == "INSUFFICIENT_SCOPE"
        guide = await client.read_resource("slipcase://agent-guide")  # any authenticated agent
        assert guide.contents[0].text == load_agent_guide()[0]


def test_missing_invalid_and_revoked_tokens_get_401(live: Live) -> None:
    revoked, _ = live.token(["catalog:read"], revoked=True)
    cases = {
        "missing": {},
        "invalid": bearer("slp_aaaaaaaaaaaa_" + "A" * 43),
        "revoked": bearer(revoked),
    }
    for reason, headers in cases.items():
        r = post_mcp(live, **headers)
        assert r.status_code == 401, reason
        assert r.headers["WWW-Authenticate"] == "Bearer"
        assert r.json()["error"]["code"] == "UNAUTHENTICATED"
        assert r.json()["error"]["details"] == {"reason": reason}
    r = post_mcp(live, Authorization="Basic YWRhOnB3")  # not a bearer credential
    assert r.status_code == 401 and r.json()["error"]["details"] == {"reason": "missing"}


def test_token_in_the_query_string_is_rejected(live: Live, read_token: str) -> None:
    r = live_http.request(
        "POST",
        f"{live.mcp}?access_token={read_token}",
        json=INIT,
        headers={**ACCEPT, **bearer(read_token)},
    )
    assert r.status_code == 422
    assert r.json()["error"]["details"]["errors"][0]["code"] == "token_in_query"


def test_session_cookie_never_authenticates_mcp(live: Live) -> None:
    with live.admin_session() as (session, csrf):
        assert session.get("/api/v1/auth/me").status_code == 200  # the cookie works on REST
        r = session.post("/mcp", json=INIT, headers={**ACCEPT, "X-CSRF-Token": csrf})
    assert r.status_code == 401
    assert r.headers["WWW-Authenticate"] == "Bearer"
    assert r.json()["error"]["details"] == {"reason": "missing"}


async def test_revocation_applies_on_the_next_call(live: Live, read_token: str) -> None:
    token, token_id = live.token(["catalog:read"])
    async with connect(live, token) as client:
        assert not (await client.call_tool("catalog_search", {})).is_error
        with live.admin_session() as (session, csrf):
            r = session.post(
                f"/api/v1/agent-tokens/{token_id}/revoke", headers={"X-CSRF-Token": csrf}
            )
            assert r.status_code == 200, r.text
        with pytest.raises(MCPError):  # the SDK client's view of the HTTP 401
            await client.call_tool("catalog_search", {})
    assert post_mcp(live, **bearer(token)).json()["error"]["details"] == {"reason": "revoked"}


# --------------------------------------------------------------------------- transport


def test_disabled_by_default_and_enabled_by_settings_without_restart(
    live: Live, read_token: str
) -> None:
    live.store("mcp_enabled", False)
    for method in ("POST", "GET"):
        r = live_http.request(method, live.mcp, json=INIT, headers={**ACCEPT, **bearer(read_token)})
        assert r.status_code == 404, method
        assert r.json()["error"]["code"] == "MCP_DISABLED"
    assert post_mcp(live).json()["error"]["code"] == "MCP_DISABLED"  # before authentication
    with live.admin_session() as (session, csrf):
        r = session.patch(
            "/api/v1/settings", json={"mcp_enabled": True}, headers={"X-CSRF-Token": csrf}
        )
        assert r.status_code == 200, r.text
        assert post_mcp(live, **bearer(read_token)).status_code == 200  # the next request
        r = session.patch(
            "/api/v1/settings", json={"mcp_enabled": False}, headers={"X-CSRF-Token": csrf}
        )
        assert r.status_code == 200, r.text
    assert post_mcp(live, **bearer(read_token)).status_code == 404


def test_disabled_when_never_stored(app: FastAPI, catalog_db: Database) -> None:
    from fastapi.testclient import TestClient

    with TestClient(app, base_url="http://localhost:8080") as client:
        r = client.post("/mcp", json=INIT, headers=ACCEPT)
    assert r.status_code == 404 and r.json()["error"]["code"] == "MCP_DISABLED"


def test_only_post_is_accepted(live: Live, read_token: str) -> None:
    for method in ("GET", "DELETE", "PUT", "PATCH", "HEAD", "OPTIONS"):
        r = live_http.request(method, live.mcp, headers={**ACCEPT, **bearer(read_token)})
        assert r.status_code == 405, method
        assert r.headers["Allow"] == "POST"
        if method != "HEAD":
            assert r.json()["error"]["code"] == "METHOD_NOT_ALLOWED"
            assert r.json()["error"]["details"] == {"allowed": ["POST"]}


def test_mcp_and_mcp_slash_are_served_without_redirect(live: Live, read_token: str) -> None:
    for path in ("/mcp", "/mcp/"):
        r = post_mcp(live, path, **bearer(read_token))
        assert r.status_code == 200, (path, r.text)
        body = r.json()
        assert body["result"]["serverInfo"]["name"] == "slipcase"
        assert "mcp-session-id" not in r.headers  # stateless
        assert r.headers["content-type"].startswith("application/json")  # json_response


def test_foreign_host_and_origin_are_rejected(live: Live, read_token: str) -> None:
    # claimed (the token's sponsor exists), no base URL: an unlisted name is refused already
    r = post_mcp(live, Host="catalog.example.lan", **bearer(read_token))
    assert r.status_code == 400 and r.json()["error"]["code"] == "HOST_NOT_ALLOWED"
    live.store("base_url", "https://catalog.example.lan")
    r = post_mcp(live, Host="evil.example", **bearer(read_token))
    assert r.status_code == 400 and r.json()["error"]["code"] == "HOST_NOT_ALLOWED"
    assert post_mcp(live, Host="catalog.example.lan", **bearer(read_token)).status_code == 200
    assert post_mcp(live, **bearer(read_token)).status_code == 200  # loopback, any port
    r = post_mcp(live, Origin="https://evil.example", **bearer(read_token))
    assert r.status_code == 403 and r.json()["error"]["details"] == {"reason": "origin"}


# --------------------------------------------------------------------------- M6-01 hardening


def test_origin_rules_on_mcp(live: Live, read_token: str) -> None:
    """A browser ``Origin`` must be the app's own; ``null`` never is; no ``Origin`` is fine."""
    # first run: the Origin's host must equal the Host header's host
    assert post_mcp(live, Origin=live.url, **bearer(read_token)).status_code == 200
    r = post_mcp(live, Origin="http://rebind.example:8080", **bearer(read_token))
    assert r.status_code == 403 and r.json()["error"]["code"] == "CSRF_FAILED"
    live.store("base_url", "https://catalog.example.lan")
    for origin in ("null", "https://catalog.example.lan:8443", "http://catalog.example.lan"):
        r = post_mcp(live, Host="catalog.example.lan", Origin=origin, **bearer(read_token))
        assert r.status_code == 403, origin
        assert r.json()["error"]["details"] == {"reason": "origin"}, origin
    ok = post_mcp(
        live, Host="catalog.example.lan", Origin="https://catalog.example.lan", **bearer(read_token)
    )
    assert ok.status_code == 200, ok.text


def test_oversized_request_is_rejected_before_the_sdk(live: Live, read_token: str) -> None:
    from slipcase.api.middleware import JSON_BODY_LIMIT

    padded = {**INIT, "params": {**INIT["params"], "pad": "x" * JSON_BODY_LIMIT}}  # type: ignore[dict-item]
    body = json.dumps(padded).encode()
    headers = {**ACCEPT, **bearer(read_token), "Content-Type": "application/json"}
    r = live_http.request("POST", live.mcp, content=body, headers=headers)
    assert r.status_code == 413
    assert r.json()["error"]["code"] == "REQUEST_TOO_LARGE"

    def chunks() -> Iterator[bytes]:  # no Content-Length: counted while streaming
        for start in range(0, len(body), 64 * 1024):
            yield body[start : start + 64 * 1024]

    r = live_http.request("POST", live.mcp, content=chunks(), headers=headers)
    assert r.status_code == 413
    assert r.json()["error"]["code"] == "REQUEST_TOO_LARGE"
    assert post_mcp(live, **bearer(read_token)).status_code == 200  # a normal request still works


def test_requests_are_rate_limited_per_token(app: FastAPI, live: Live, read_token: str) -> None:
    from slipcase.mcp.mount import MCP_RATE_LIMIT, MCP_RATE_WINDOW
    from slipcase.security.throttle import SlidingWindowLimiter

    assert app.state.mcp.limiter.limit == MCP_RATE_LIMIT
    assert app.state.mcp.limiter.window == MCP_RATE_WINDOW
    app.state.mcp.limiter = SlidingWindowLimiter(3, 60)
    for _ in range(3):
        assert post_mcp(live, **bearer(read_token)).status_code == 200
    r = post_mcp(live, **bearer(read_token))
    assert r.status_code == 429
    assert r.json()["error"]["code"] == "RATE_LIMITED"
    assert int(r.headers["Retry-After"]) >= 1
    assert r.json()["error"]["details"]["retry_after_seconds"] == int(r.headers["Retry-After"])
    other, _ = live.token(["catalog:read"])
    assert post_mcp(live, **bearer(other)).status_code == 200  # the limit is per token
    # unauthenticated requests are refused before the limiter and never count against it
    assert post_mcp(live).status_code == 401


def test_stateless_mode_keeps_no_session(app: FastAPI, live: Live, read_token: str) -> None:
    """Nothing to cap or expire: no session id is issued and the SDK tracks no sessions."""
    manager = app.state.mcp.server.session_manager
    assert manager.stateless is True
    for _ in range(3):
        r = post_mcp(live, **bearer(read_token))
        assert r.status_code == 200 and "mcp-session-id" not in r.headers
    assert manager._server_instances == {}  # nothing was retained between requests


async def test_a_tool_call_succeeds_and_revocation_stops_the_next_one(live: Live) -> None:
    """M6-01 verify: a call succeeds; after revocation the next call is refused with 401."""
    token, token_id = live.token(["catalog:read"])
    async with connect(live, token) as client:
        result = await client.call_tool("catalog_get_reference_data", {})
        assert not result.is_error
        with live.admin_session() as (session, csrf):
            r = session.post(
                f"/api/v1/agent-tokens/{token_id}/revoke", headers={"X-CSRF-Token": csrf}
            )
            assert r.status_code == 200, r.text
        with pytest.raises(MCPError):
            await client.list_tools()
    r = post_mcp(live, **bearer(token))
    assert r.status_code == 401 and r.headers["WWW-Authenticate"] == "Bearer"


# --------------------------------------------------------------------------- M2 gate


@pytest.mark.usefixtures("no_review")  # the agent's copy add on a PROVISIONAL Release (M6 §13.2)
async def test_m2_gate_films_owned_only_on_dvd(live: Live, read_token: str) -> None:
    """ "Which films do I own only on DVD?" is one catalog_search call (plan §12.4)."""
    writer, _ = live.token(["catalog:read", "catalog:write"])
    query = {"type": ["FILM"], "owned_formats_only": ["DVD"]}
    async with connect(live, read_token) as client:
        assert titles(await client.call_tool("catalog_search", query)) == set()
        dvd_only = await client.call_tool("catalog_search", {"owned_formats_only": ["DVD"]})
        assert titles(dvd_only) == {"Station Nine"}  # the TV series is
        add_copy(live, writer, PAPER_LANTERNS_DVD)  # the household now owns it on DVD
        assert titles(await client.call_tool("catalog_search", query)) == {"Paper Lanterns"}


async def test_m2_gate_whats_on_shelf_2(live: Live, read_token: str) -> None:
    """ "What's on Shelf 2?": resolve the name with reference data, then one search."""
    async with connect(live, read_token) as client:
        ref = await client.call_tool("catalog_get_reference_data", {})
        shelf = next(
            loc for loc in ref.structured_content["locations"] if loc["path"][-1] == "Shelf 2"
        )
        assert shelf["id"] == SHELF_2
        on_shelf = await client.call_tool("catalog_search", {"location_id": shelf["id"]})
        dvds = await client.call_tool("catalog_search", {"location_id": SHELF_2, "format": ["DVD"]})
    assert titles(on_shelf) == ON_SHELF_2
    assert on_shelf.structured_content == absolutize_ui_urls(
        rest(live, read_token, "/api/v1/search", location_id=SHELF_2), live.url
    )
    assert titles(dvds) == {"Station Nine"}


# --------------------------------------------------------------------------- M5 activity

AVERY = "bfd112fa-1663-41d2-b6b2-59b7ff3cad03"  # admin_demo's person
BLAKE = "d5dc1093-c940-4faf-81b5-8c8dd7fc1aeb"  # editor_demo's person
SHARED_BOOK = "5219cb79-63bf-4387-b55b-91ef576a8e14"  # Avery (twice) and Blake read it


async def test_query_activity_and_get_work_see_only_granted_people(live: Live) -> None:
    """The MCP activity reads apply token grants ∩ sponsor access like REST (§12.5)."""
    token, token_id = live.token(["catalog:read", "activity:read"], sponsor=ADMIN)
    with live.db.write() as s:
        s.execute(
            text(
                "INSERT INTO agent_token_person_access (token_id, person_id, permission) "
                "VALUES (:t, :p, 'view')"
            ),
            {"t": token_id, "p": BLAKE},
        )
    async with connect(live, token) as client:
        page = await client.call_tool("catalog_query_activity", {})
        assert not page.is_error, page.structured_content
        assert page.structured_content == absolutize_ui_urls(
            rest(live, token, "/api/v1/activity-sessions"), live.url
        )
        assert {i["person"]["id"] for i in page.structured_content["items"]} == {BLAKE}
        assert page.structured_content["total"] == 3
        jsonschema.validate(page.structured_content, output_schema(ActivitySessionPage))

        reading = await client.call_tool(
            "catalog_query_activity", {"state": ["READING"], "current": True}
        )
        assert [i["state"] for i in reading.structured_content["items"]] == ["READING"]

        work = await client.call_tool("catalog_get_work", {"work_id": SHARED_BOOK})
        assert work.structured_content == absolutize_ui_urls(
            rest(live, token, f"/api/v1/works/{SHARED_BOOK}"), live.url
        )
        (entry,) = work.structured_content["activity"]
        assert entry["person"]["id"] == BLAKE and entry["permission"] == "view"
        assert entry["current_session"]["can_edit"] is False

        forbidden = await client.call_tool("catalog_query_activity", {"person_id": [AVERY]})
        assert tool_error(forbidden)["code"] == "PROFILE_FORBIDDEN"
        unknown = await client.call_tool("catalog_query_activity", {"sort": "title"})
        assert unknown.is_error


async def test_catalog_get_work_without_activity_read_has_null_activity(
    live: Live, read_token: str
) -> None:
    async with connect(live, read_token) as client:
        work = await client.call_tool("catalog_get_work", {"work_id": SHARED_BOOK})
    assert work.structured_content["activity"] is None


def test_tool_request_resolves_its_actor_once(
    app: FastAPI, catalog_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    from slipcase.mcp import context, mount

    live = Live("http://localhost", catalog_db)
    live.store("mcp_enabled", True)
    token, token_id = live.token(["catalog:read"])
    resolutions = []
    resolve = mount.bearer_actor

    def counted(*args: Any, **kwargs: Any) -> Any:
        resolutions.append(None)
        return resolve(*args, **kwargs)

    monkeypatch.setattr(mount, "bearer_actor", counted)
    monkeypatch.setattr(context, "bearer_actor", counted)
    with TestClient(app, base_url=live.url) as client:
        call = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "catalog_search", "arguments": {}},
        }
        headers = {**ACCEPT, **bearer(token)}
        response = client.post("/mcp", json=call, headers=headers)
        assert response.status_code == 200
        assert not response.json()["result"].get("isError")
        assert len(resolutions) == 1
        with catalog_db.write() as session:
            session.execute(
                text(
                    "UPDATE agent_tokens SET revoked_at=:stamp, revoked_by_user_id=:admin "
                    "WHERE id=:id"
                ),
                {"stamp": utc_now_iso(), "admin": ADMIN, "id": token_id},
            )
        assert client.post("/mcp", json=call, headers=headers).status_code == 401
        assert len(resolutions) == 2


async def test_catalog_get_reference_data_reflects_scope_and_sponsor_changes(
    live: Live,
) -> None:
    token, token_id = live.token(["catalog:read", "proposals:write"], sponsor=EDITOR)
    async with connect(live, token) as client:
        ref = await client.call_tool("catalog_get_reference_data", {})
        assert not ref.is_error
        assert ref.structured_content["effective_scopes"] == ["catalog:read", "proposals:write"]

        # Downgrade sponsor to viewer and confirm next reference-data call drops proposals:write.
        with live.db.write() as session:
            session.execute(
                text("UPDATE users SET role=:role, can_review=0 WHERE id=:id"),
                {"role": "viewer", "id": EDITOR},
            )
        ref_downgraded = await client.call_tool("catalog_get_reference_data", {})
        assert not ref_downgraded.is_error
        assert ref_downgraded.structured_content["effective_scopes"] == ["catalog:read"]

        # Restore sponsor to editor and narrow token scopes directly.
        with live.db.write() as session:
            session.execute(
                text("UPDATE users SET role=:role WHERE id=:id"),
                {"role": "editor", "id": EDITOR},
            )
            session.execute(
                text("UPDATE agent_tokens SET scopes=:scopes WHERE id=:id"),
                {"scopes": json.dumps(["catalog:read"]), "id": token_id},
            )
        ref_narrowed = await client.call_tool("catalog_get_reference_data", {})
        assert ref_narrowed.structured_content["effective_scopes"] == ["catalog:read"]


async def test_catalog_propose_change_accepts_explicit_null_and_rejects_bad_enum(
    live: Live,
) -> None:
    token, _ = live.token(["catalog:read", "proposals:write"], sponsor=EDITOR)
    async with connect(live, token) as client:
        ok = await client.call_tool(
            "catalog_propose_change",
            {
                "dry_run": True,
                "rationale": "Explicit null fields on create operation",
                "operations": [
                    {
                        "command": "CreateCatalogEntry",
                        "target_entity_type": None,
                        "target_id": None,
                        "expected_revision": None,
                        "payload": {
                            "work": {"mode": "new", "type": "BOOK", "title": "Null Schema Test"},
                            "release": {
                                "mode": "new",
                                "display_name": "Paperback",
                                "formats": [{"code": "PAPERBACK", "quantity": 1}],
                            },
                            "holding": {"ownership_kind": "PHYSICAL"},
                        },
                    }
                ],
            },
        )
        assert not ok.is_error, ok.content
        assert ok.structured_content["dry_run"] is True

        bad = await client.call_tool(
            "catalog_propose_change",
            {
                "dry_run": True,
                "operations": [
                    {
                        "command": "UpdateWork",
                        "target_entity_type": "bogus_entity",
                        "target_id": SHARED_BOOK,
                        "expected_revision": 1,
                        "payload": {"title": "Nope"},
                    }
                ],
            },
        )
        assert bad.is_error
        assert tool_error(bad)["code"] == "VALIDATION_FAILED"


async def test_mcp_ui_url_deployments_and_spoofed_headers(live: Live) -> None:
    token, _ = live.token(["catalog:read", "proposals:write"])

    # 1. Without base_url configured, loopback MCP calls get live.url for entities and proposals
    #    and spoofed X-Forwarded-* headers from an untrusted peer are ignored.
    async with connect(live, token) as client:
        work = (
            await client.call_tool("catalog_get_work", {"work_id": SHARED_BOOK})
        ).structured_content
        assert work["ui_url"] == f"{live.url}/works/{SHARED_BOOK}"
        rel_id = work["releases"][0]["id"]
        rel = (
            await client.call_tool("catalog_get_release", {"release_id": rel_id})
        ).structured_content
        assert rel["ui_url"] == f"{live.url}/releases/{rel_id}"
        hold_id = work["holdings"][0]["id"]
        hold = (
            await client.call_tool("catalog_get_holding", {"holding_id": hold_id})
        ).structured_content
        assert hold["ui_url"] == f"{live.url}/holdings/{hold_id}"

        prop = (
            await client.call_tool(
                "catalog_propose_change",
                {
                    "dry_run": True,
                    "operations": [
                        {
                            "command": "UpdateWork",
                            "target_entity_type": "work",
                            "target_id": SHARED_BOOK,
                            "expected_revision": work["revision"],
                            "payload": {"sort_title": "Lantern Cartographer, The"},
                        }
                    ],
                },
            )
        ).structured_content
        assert prop["ui_url"] == f"{live.url}/review/{prop['id']}"

    # Untrusted forwarded headers must not influence ui_url, and disallowed Host is rejected.
    with live_http.client(base_url=live.url) as raw:
        spoofed = raw.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "catalog_get_work", "arguments": {"work_id": SHARED_BOOK}},
            },
            headers={
                **ACCEPT,
                **bearer(token),
                "X-Forwarded-Host": "evil.example",
                "X-Forwarded-Proto": "javascript",
            },
        )
        assert spoofed.status_code == 200
        body = (
            json.loads(spoofed.text.split("data: ", 1)[1].splitlines()[0])
            if "data: " in spoofed.text
            else spoofed.json()
        )
        assert body["result"]["structuredContent"]["ui_url"] == f"{live.url}/works/{SHARED_BOOK}"

        bad_host = raw.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            headers={**ACCEPT, **bearer(token), "Host": "evil.example"},
        )
        assert bad_host.status_code == 400
        assert bad_host.json()["error"]["code"] == "HOST_NOT_ALLOWED"

    # 2. Once canonical base_url is configured (e.g. Tailscale HTTPS), it overrides loopback Host.
    live.store("base_url", "https://slipcase.tailnet.example")
    async with connect(live, token) as client:
        work = (
            await client.call_tool("catalog_get_work", {"work_id": SHARED_BOOK})
        ).structured_content
        assert work["ui_url"] == f"https://slipcase.tailnet.example/works/{SHARED_BOOK}"


def test_mcp_trusted_proxy_and_unconfigured_private_ip_links(
    app: FastAPI, catalog_db: Database, tmp_path: Path
) -> None:
    import ipaddress

    from slipcase.config import Settings
    from slipcase.main import create_app

    settings = Settings(
        data_dir=app.state.settings.data_dir,
        backup_dir=tmp_path / "backups",
        trusted_proxies=(ipaddress.ip_network("127.0.0.1/32"),),
        trust_forwarded_host=True,
        allowed_hosts=("slipcase.tailnet.example",),
    )
    proxied_app = create_app(settings)
    try:
        with serve(proxied_app, catalog_db) as proxied_live:
            token, _ = proxied_live.token(["catalog:read", "proposals:write"])
            with live_http.client(base_url=proxied_live.url) as raw:
                r_work = raw.post(
                    "/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {
                            "name": "catalog_get_work",
                            "arguments": {"work_id": SHARED_BOOK},
                        },
                    },
                    headers={
                        **ACCEPT,
                        **bearer(token),
                        "X-Forwarded-Proto": "https",
                        "X-Forwarded-Host": "slipcase.tailnet.example",
                    },
                )
                assert r_work.status_code == 200
                work_body = (
                    json.loads(r_work.text.split("data: ", 1)[1].splitlines()[0])
                    if "data: " in r_work.text
                    else r_work.json()
                )
                assert (
                    work_body["result"]["structuredContent"]["ui_url"]
                    == f"https://slipcase.tailnet.example/works/{SHARED_BOOK}"
                )

                r_prop = raw.post(
                    "/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {
                            "name": "catalog_propose_change",
                            "arguments": {
                                "dry_run": True,
                                "operations": [
                                    {
                                        "command": "UpdateWork",
                                        "target_entity_type": "work",
                                        "target_id": SHARED_BOOK,
                                        "expected_revision": 1,
                                        "payload": {"sort_title": "Lantern Cartographer, The"},
                                    }
                                ],
                            },
                        },
                    },
                    headers={
                        **ACCEPT,
                        **bearer(token),
                        "X-Forwarded-Proto": "https",
                        "X-Forwarded-Host": "slipcase.tailnet.example",
                    },
                )
                assert r_prop.status_code == 200
                prop_body = (
                    json.loads(r_prop.text.split("data: ", 1)[1].splitlines()[0])
                    if "data: " in r_prop.text
                    else r_prop.json()
                )
                prop_id = prop_body["result"]["structuredContent"]["id"]
                assert (
                    prop_body["result"]["structuredContent"]["ui_url"]
                    == f"https://slipcase.tailnet.example/review/{prop_id}"
                )

                # Unconfigured private IP Host (allowed by HostPolicy, not trusted for links)
                r_priv = raw.post(
                    "/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "tools/call",
                        "params": {
                            "name": "catalog_get_work",
                            "arguments": {"work_id": SHARED_BOOK},
                        },
                    },
                    headers={
                        **ACCEPT,
                        **bearer(token),
                        "Host": "192.168.1.99:9999",
                    },
                )
                assert r_priv.status_code == 200
                priv_body = (
                    json.loads(r_priv.text.split("data: ", 1)[1].splitlines()[0])
                    if "data: " in r_priv.text
                    else r_priv.json()
                )
                assert priv_body["result"]["structuredContent"]["ui_url"] == f"/works/{SHARED_BOOK}"
    finally:
        proxied_app.state.db.dispose()
