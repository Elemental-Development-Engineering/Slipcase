"""SPA serving (M1-02) and forwarded-header trust (security.md §4.2)."""

from __future__ import annotations

import asyncio
import ipaddress
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from slipcase.config import Settings
from slipcase.db.session import Database
from slipcase.main import create_app
from slipcase.security.proxy import ProxyHeadersMiddleware, is_trusted

# --------------------------------------------------------------------------- SPA


@pytest.fixture
def spa(settings: Settings, db: Database, tmp_path: Path) -> Iterator[TestClient]:
    web = tmp_path / "built"
    (web / "assets").mkdir(parents=True)
    (web / "index.html").write_text("<!doctype html><title>Slipcase</title><div id=app></div>")
    (web / "assets" / "app-1a2b.js").write_text("console.log(1)")
    (web / "favicon.svg").write_text("<svg/>")
    (web / "attribution").mkdir()
    (web / "attribution" / "logo.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg"><defs><style>.c{fill:red}</style></defs></svg>'
    )
    (web / ".env").write_text("SECRET=1")
    app = create_app(settings, web_dir=web)
    with TestClient(app, base_url="http://localhost:8080") as c:
        yield c


def test_index_and_deep_links_serve_shell(spa: TestClient) -> None:
    for path in ("/", "/works/123", "/settings/agents", "/docs"):
        r = spa.get(path)
        assert r.status_code == 200, path
        assert "<div id=app>" in r.text
        assert r.headers["content-type"].startswith("text/html")
        assert r.headers["cache-control"] == "no-cache"


def test_assets_are_immutable(spa: TestClient) -> None:
    r = spa.get("/assets/app-1a2b.js")
    assert r.status_code == 200 and r.text == "console.log(1)"
    assert r.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert spa.get("/favicon.svg").headers["cache-control"] == "no-cache"
    assert spa.head("/assets/app-1a2b.js").status_code == 200


def test_attribution_svg_has_its_own_csp_and_the_page_csp_is_not_loosened(spa: TestClient) -> None:
    from slipcase.api.middleware import CSP

    logo = spa.get("/attribution/logo.svg")
    assert logo.status_code == 200 and logo.headers["content-type"].startswith("image/svg+xml")
    assert (
        logo.headers["content-security-policy"] == "default-src 'none'; style-src 'unsafe-inline'"
    )
    assert logo.headers["x-content-type-options"] == "nosniff"
    # Every other response, including other SVGs and the shell, keeps the strict page policy.
    assert "'unsafe-inline'" not in CSP
    for path in ("/", "/favicon.svg", "/assets/app-1a2b.js", "/works/1"):
        assert spa.get(path).headers["content-security-policy"] == CSP, path


# ``/mcp`` itself belongs to the MCP mount (404 MCP_DISABLED / 405; tests/integration/test_mcp.py).
@pytest.mark.parametrize(
    "path",
    ["/assets/missing-9z.js", "/.env", "/assets/../.env", "/api/v1/nothing", "/mcp/x"],
)
def test_missing_files_reserved_paths_and_dotfiles_are_json_404(spa: TestClient, path: str) -> None:
    r = spa.get(path)
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "NOT_FOUND"


def test_unsafe_method_on_spa_path_is_405(spa: TestClient) -> None:
    assert spa.post("/works/1").status_code == 405


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/nothing",
        "/api/nothing",
        "/api",
        "/readyz/x",
        "/healthz/x",
        "/livez",
        "/livez/x",
        "/openapi.json/x",
    ],
)
@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_backend_owned_paths_never_serve_the_html_shell(
    spa: TestClient, method: str, path: str
) -> None:
    """M8 R1B-09: a probe or API path is a JSON 404/405, never the SPA's 200 text/html."""
    r = spa.request(method, path)
    assert r.status_code in (404, 405), (method, path, r.status_code)
    assert not r.headers.get("content-type", "").startswith("text/html"), (method, path)
    assert b"<div id=app>" not in r.content


def test_not_built_page(client: TestClient) -> None:
    r = client.get("/works/1")
    assert r.status_code == 200
    assert 'name="slipcase-frontend" content="missing"' in r.text
    assert client.get("/assets/app.js").status_code == 404


# --------------------------------------------------------------------------- proxy headers

TRUSTED = (ipaddress.ip_network("10.0.0.0/8"), ipaddress.ip_network("::1/128"))


def _run(
    peer: str, headers: dict[str, str], trusted: Any = TRUSTED, *, trust_host: bool = False
) -> dict[str, Any]:
    seen: dict[str, Any] = {}

    async def inner(scope: Any, receive: Any, send: Any) -> None:
        seen["client"] = scope["client"]
        seen["scheme"] = scope["scheme"]
        seen["host"] = dict(scope["headers"]).get(b"host", b"").decode()

    scope = {
        "type": "http",
        "scheme": "http",
        "client": (peer, 1234),
        "headers": [(b"host", b"internal:8080")]
        + [(k.lower().encode(), v.encode()) for k, v in headers.items()],
    }

    async def noop() -> dict[str, Any]:
        return {}

    async def send(_: Any) -> None:
        return None

    asyncio.run(
        ProxyHeadersMiddleware(inner, trusted, trust_forwarded_host=trust_host)(scope, noop, send)
    )
    return seen


FORWARDED = {
    "X-Forwarded-For": "203.0.113.9, 10.0.0.7",
    "X-Forwarded-Proto": "https",
    "X-Forwarded-Host": "catalog.lan",
}


def test_trusted_proxy_headers_are_applied() -> None:
    seen = _run("10.0.0.2", FORWARDED)
    assert seen == {"client": ("203.0.113.9", 0), "scheme": "https", "host": "internal:8080"}
    assert _run("10.0.0.2", FORWARDED, trust_host=True)["host"] == "catalog.lan"


def test_forwarded_for_ignores_non_ip_entries() -> None:
    assert _run("10.0.0.2", {"X-Forwarded-For": "203.0.113.8, broken"})["client"] == (
        "203.0.113.8",
        0,
    )
    assert _run("10.0.0.2", {"X-Forwarded-For": "broken"})["client"] == ("10.0.0.2", 1234)


def test_untrusted_peer_headers_are_ignored() -> None:
    seen = _run("192.168.1.5", FORWARDED)
    assert seen == {"client": ("192.168.1.5", 1234), "scheme": "http", "host": "internal:8080"}
    assert _run("10.0.0.2", FORWARDED, trusted=())["scheme"] == "http"


def test_spoofed_left_most_entry_is_not_the_client() -> None:
    seen = _run("10.0.0.2", {"X-Forwarded-For": "1.2.3.4, 198.51.100.4, 10.0.0.9"})
    assert seen["client"] == ("198.51.100.4", 0)


def test_bad_proto_is_ignored_and_ipv6_peer_trusted() -> None:
    assert _run("10.0.0.2", {"X-Forwarded-Proto": "gopher"})["scheme"] == "http"
    assert _run("::1", {"X-Forwarded-Proto": "https"})["scheme"] == "https"
    assert is_trusted("[::1]", TRUSTED) and not is_trusted("testclient", TRUSTED)


@pytest.mark.parametrize("path", ["/mcp", "/mcp/missing"])
def test_mcp_responses_are_not_cached(spa: TestClient, path: str) -> None:
    assert spa.get(path).headers["Cache-Control"] == "no-store"


async def test_request_context_restores_actor_after_failure() -> None:
    from starlette.types import Message, Receive, Scope, Send

    from slipcase.api.middleware import RequestContextMiddleware
    from slipcase.log import actor_label_var

    async def fail(scope: Scope, receive: Receive, send: Send) -> None:
        assert actor_label_var.get() is None
        actor_label_var.set("test-user")
        raise ValueError("fixture")

    async def receive() -> Message:
        return {"type": "http.request", "body": b""}

    async def send(message: Message) -> None:
        pass

    token = actor_label_var.set("outer-context")
    try:
        await RequestContextMiddleware(fail)({"type": "http", "headers": []}, receive, send)
        assert actor_label_var.get() == "outer-context"
    finally:
        actor_label_var.reset(token)
