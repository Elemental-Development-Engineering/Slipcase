"""Every ordinary household address works without configuration (security.md §4.3, §5).

* a private IP-literal ``Host`` (RFC 1918, CGNAT/Tailscale, link-local, ULA, loopback) is accepted
  on any port once a base URL is configured; names and public IP literals still need the
  allowlist, so a DNS-rebinding name is still refused;
* an unsafe request whose ``Origin`` is the origin the browser addressed (same host and port as
  ``Host``) passes, for any allowed ``Host``;
* the session cookie's ``Secure`` flag is decided per request;
* ``Settings → Other addresses`` (``app_settings.allowed_hosts``) extends the allowlist at runtime;
* a browser navigation to a blocked host gets a small HTML page, API clients keep the JSON error.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from accession.db.session import Database
from accession.main import create_app
from accession.security.actor import Role
from accession.services.app_settings import store_setting
from tests.auth_helpers import LOGIN, LOGOUT, SETTINGS, cookie_attributes, login
from tests.factory import create_test_database, insert_user, make_settings

PATCH = "/api/v1/settings"
COOKIE = {"Cookie": "accession_session=abc"}
NOW = "2026-12-05T00:00:00.000Z"
HTML_ACCEPT = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"


def _client(
    tmp_path: Path,
    template: Path,
    *,
    client_url: str = "http://localhost:8080",
    **overrides: object,
) -> Iterator[TestClient]:
    settings = make_settings(tmp_path, **overrides)
    db = create_test_database(settings, template)
    app = create_app(settings, web_dir=tmp_path / "web")
    with TestClient(app, base_url=client_url) as c:
        c.app_db = db  # type: ignore[attr-defined]
        yield c
    db.dispose()


@pytest.fixture
def configured(tmp_path: Path, migrated_template: Path) -> Iterator[TestClient]:
    yield from _client(
        tmp_path,
        migrated_template,
        base_url="https://catalog.example.lan",
        allowed_hosts=("nas.lan",),
    )


def _status(
    c: TestClient, method: str, path: str = PATCH, **headers: str
) -> tuple[int, str | None]:
    r = c.request(method, path, json={}, headers=headers)
    code = (
        r.json().get("error", {}).get("code")
        if r.headers.get("content-type", "").startswith("application/json")
        else None
    )
    return r.status_code, code


# --------------------------------------------------------------------------- private IP literals


@pytest.mark.parametrize(
    "host",
    [
        "192.168.0.9:8090",
        "192.168.0.9",
        "10.0.0.5:1",
        "172.16.3.4:8090",
        "172.31.255.254",
        "100.101.102.103:8090",  # Tailscale (CGNAT)
        "169.254.10.10",
        "127.0.0.2:8090",
        "[fd7a:115c:a1e0::53]:8090",  # Tailscale IPv6 (ULA)
        "[fe80::1]",
        "[::ffff:192.168.0.9]:8090",
    ],
)
def test_private_ip_literal_hosts_are_allowed_on_any_port(
    configured: TestClient, host: str
) -> None:
    assert configured.get("/api/v1/version", headers={"Host": host}).status_code == 200


@pytest.mark.parametrize(
    "host",
    [
        "8.8.8.8",
        "203.0.113.7:8090",
        "172.32.0.1",
        "100.128.0.1",
        "[2001:db8::1]:8090",
        "[::]:8090",
        "0.0.0.0:8090",
        "192.168.0.9.evil.example",  # a rebinding name that starts with a private address
        "192.168.0.9.evil.example:8090",
        "192.168.0.9.",
        "192.168.000.9",
        "192.168.0.09:8090",
        "3232235529:8090",
        "0xc0a80009",
        "0300.0250.0.9",
        "192.168.9",
        "[fe80::1%eth0]:8090",
        "[fe80::1%25eth0]",
        "evil.example",
        "192.168.0.9:99999",
    ],
)
def test_public_literals_names_and_odd_spellings_are_refused(
    configured: TestClient, host: str
) -> None:
    status, code = _status(configured, "GET", "/api/v1/version", Host=host)
    assert (status, code) == (400, "HOST_NOT_ALLOWED")


def test_private_literals_allowed_when_settings_unreadable(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, auto_migrate=False)
    app = create_app(settings, web_dir=tmp_path / "web")
    with TestClient(app, base_url="http://localhost:8080") as c:
        assert c.get("/api/v1/version", headers={"Host": "192.168.0.9:8090"}).status_code == 200
        assert c.get("/api/v1/version", headers={"Host": "evil.example"}).status_code == 400


def test_first_run_exemption_unchanged(tmp_path: Path, migrated_template: Path) -> None:
    for c in _client(tmp_path, migrated_template):
        for host in ("evil.example", "8.8.8.8", "192.168.0.9:8090"):
            assert c.get("/api/v1/version", headers={"Host": host}).status_code == 200


# --------------------------------------------------------------------------- same-origin Origin


@pytest.mark.parametrize(
    ("host", "headers", "expected"),
    [
        # The browser's own address: private IP literal
        ("192.168.0.9:8090", {"Origin": "http://192.168.0.9:8090"}, 401),
        ("192.168.0.9:8090", {"Origin": "https://192.168.0.9:8090"}, 401),
        ("192.168.0.9", {"Origin": "http://192.168.0.9"}, 401),  # no port: scheme default
        ("192.168.0.9:80", {"Origin": "http://192.168.0.9"}, 401),
        ("192.168.0.9", {"Origin": "https://192.168.0.9"}, 401),
        ("[fd7a::9]:8090", {"Origin": "http://[fd7a::9]:8090"}, 401),
        ("100.101.102.103:8090", {"Origin": "http://100.101.102.103:8090"}, 401),
        ("192.168.0.9:8090", {"Referer": "http://192.168.0.9:8090/works/1"}, 401),
        # The configured base URL and loopback are still accepted from any allowed Host
        ("192.168.0.9:8090", {"Origin": "https://catalog.example.lan"}, 401),
        ("192.168.0.9:8090", {"Origin": "http://localhost:5173"}, 401),
        # Cross-site against an allowed IP Host
        ("192.168.0.9:8090", {"Origin": "https://evil.example"}, 403),
        ("192.168.0.9:8090", {"Origin": "http://192.168.0.10:8090"}, 403),  # another device
        ("192.168.0.9:8090", {"Origin": "http://192.168.0.9:9999"}, 403),  # another port
        ("192.168.0.9:8090", {"Origin": "http://192.168.0.9"}, 403),
        ("192.168.0.9", {"Origin": "http://192.168.0.9:8090"}, 403),
        ("192.168.0.9", {"Origin": "https://192.168.0.9:80"}, 403),
        ("192.168.0.9:8090", {"Origin": "null"}, 403),
        ("192.168.0.9:8090", {"Referer": "https://evil.example/x"}, 403),
        ("192.168.0.9:8090", {}, 403),  # cookie request with neither Origin nor Referer
        # An ALLOWED_HOSTS name with another scheme and port than the base URL
        ("nas.lan:8090", {"Origin": "http://nas.lan:8090"}, 401),
        ("nas.lan", {"Origin": "http://nas.lan"}, 401),
        ("nas.lan", {"Origin": "https://nas.lan"}, 401),
        ("nas.lan:8090", {"Origin": "http://nas.lan:9090"}, 403),
        ("nas.lan", {"Origin": "http://evil.example"}, 403),
        # The base-URL host is HTTPS: a plain-http Origin on it is a downgrade
        ("catalog.example.lan", {"Origin": "http://catalog.example.lan"}, 403),
        ("catalog.example.lan", {"Origin": "http://nas.lan"}, 403),
        ("catalog.example.lan", {"Origin": "https://catalog.example.lan"}, 401),
    ],
)
def test_same_origin_unsafe_requests(
    configured: TestClient, host: str, headers: dict[str, str], expected: int
) -> None:
    status, code = _status(configured, "PATCH", **{"Host": host, **COOKIE, **headers})
    assert status == expected, (host, headers)
    if expected == 403:
        assert code == "CSRF_FAILED"


def test_rebinding_name_is_refused_at_the_host_check(configured: TestClient) -> None:
    # The page's own origin is the attacker's name, so Origin matches Host: the Host check stops it.
    for host in ("rebind.evil.example", "rebind.evil.example:8090"):
        origin = f"http://{host}"
        status, code = _status(configured, "PATCH", Host=host, Origin=origin, **COOKIE)
        assert (status, code) == (400, "HOST_NOT_ALLOWED")


def test_bearer_mcp_same_origin_and_foreign_origin(configured: TestClient) -> None:
    bearer = {"Host": "192.168.0.9:8090", "Authorization": "Bearer acc_x"}
    foreign = _status(configured, "POST", "/mcp", **bearer, Origin="https://evil.example")
    assert foreign == (403, "CSRF_FAILED")
    same = _status(configured, "POST", "/mcp", **bearer, Origin="http://192.168.0.9:8090")
    assert same[0] in (404, 405)


# --------------------------------------------------------------------------- login on any address


def _app_with_admin(tmp_path: Path, template: Path, **overrides: object) -> tuple[object, Database]:
    settings = make_settings(tmp_path, **overrides)
    db = create_test_database(settings, template)
    insert_user(db, "ada", Role.ADMIN)
    return create_app(settings, web_dir=tmp_path / "web"), db


def _session_id(response: object) -> str:
    attrs = cookie_attributes(response)  # type: ignore[arg-type]
    name, _, value = attrs[0].partition("=")
    assert name == "accession_session"
    return value


def test_login_and_mutation_on_a_lan_ip_with_an_https_tailnet_base_url(
    tmp_path: Path, migrated_template: Path
) -> None:
    app, db = _app_with_admin(tmp_path, migrated_template, base_url="https://x.ts.net")
    lan = "http://192.168.0.9:8090"
    with TestClient(app, base_url=lan) as c:  # type: ignore[arg-type]
        r = login(c, "ada", origin=lan)
        assert r.status_code == 200, r.text
        assert "Secure" not in cookie_attributes(r)  # a plain-http page can keep the session
        sid, csrf = _session_id(r), r.json()["csrf_token"]
        c.cookies.clear()
        auth = {"Cookie": f"accession_session={sid}", "X-CSRF-Token": csrf}
        r = c.patch(SETTINGS, json={"timezone": "UTC"}, headers={**auth, "Origin": lan})
        assert r.status_code == 200, r.text
        r = c.patch(
            SETTINGS, json={"timezone": "UTC"}, headers={**auth, "Origin": "https://evil.example"}
        )
        assert r.status_code == 403
        r = c.post(LOGOUT, headers={**auth, "Origin": lan})
        assert r.status_code in (200, 204)
        assert "Secure" not in cookie_attributes(r)  # cleared with the attributes it was set with
    db.dispose()


def test_login_on_the_https_base_url_host_behind_an_untrusted_proxy_is_secure(
    tmp_path: Path, migrated_template: Path
) -> None:
    # A TLS-terminating proxy that is not in TRUSTED_PROXIES and preserves Host.
    app, db = _app_with_admin(tmp_path, migrated_template, base_url="https://x.ts.net")
    with TestClient(app, base_url="http://x.ts.net", client=("172.17.0.1", 1)) as c:  # type: ignore[arg-type]
        r = login(c, "ada", origin="https://x.ts.net")
        assert r.status_code == 200, r.text
        assert "Secure" in cookie_attributes(r)
    db.dispose()


def test_login_behind_a_trusted_proxy_on_an_allowed_host(
    tmp_path: Path, migrated_template: Path
) -> None:
    app, db = _app_with_admin(
        tmp_path,
        migrated_template,
        base_url="http://192.168.0.9:8090",
        allowed_hosts=("catalog.home.arpa",),
        trusted_proxies=("172.16.0.0/12",),
    )
    forwarded = {
        "X-Forwarded-Proto": "https",
        "X-Forwarded-Host": "catalog.home.arpa",
        "X-Forwarded-For": "192.168.0.50",
    }
    with TestClient(app, base_url="http://accession:8090", client=("172.17.0.1", 1)) as c:  # type: ignore[arg-type]
        r = login(c, "ada", origin="https://catalog.home.arpa", **forwarded)
        assert r.status_code == 200, r.text
        assert "Secure" in cookie_attributes(r)  # the proxy said https
        r = login(c, "ada", origin="https://evil.example", **forwarded)
        assert r.status_code == 403
    db.dispose()


def test_untrusted_proxy_cannot_claim_a_host_or_scheme(
    tmp_path: Path, migrated_template: Path
) -> None:
    app, db = _app_with_admin(
        tmp_path,
        migrated_template,
        base_url="https://x.ts.net",
        allowed_hosts=("catalog.home.arpa",),
    )
    forwarded = {"X-Forwarded-Proto": "https", "X-Forwarded-Host": "x.ts.net"}
    # The peer is not trusted: Host stays catalog.home.arpa, the scheme stays http.
    with TestClient(app, base_url="http://catalog.home.arpa", client=("203.0.113.5", 1)) as c:  # type: ignore[arg-type]
        # No Origin: only the (ignored) forwarded scheme could make this https.
        r = login(c, "ada", origin=None, **forwarded)
        assert r.status_code == 200, r.text
        assert "Secure" not in cookie_attributes(r)
        # ADR-0014: the browser's own https Origin for exactly this Host does (the proxy is
        # simply not listed in TRUSTED_PROXIES); the forwarded headers still change nothing.
        r = login(c, "ada", origin="https://catalog.home.arpa", **forwarded)
        assert r.status_code == 200, r.text
        assert "Secure" in cookie_attributes(r)
        r = login(c, "ada", origin="https://x.ts.net:8443", **forwarded)
        assert r.status_code == 403
    db.dispose()


# --------------------------------------------------------------------------- stored allowed_hosts


def test_stored_allowed_hosts_apply_on_next_request(configured: TestClient) -> None:
    status, code = _status(configured, "GET", "/api/v1/version", Host="books.home.arpa")
    assert (status, code) == (400, "HOST_NOT_ALLOWED")
    db: Database = configured.app_db  # type: ignore[attr-defined]
    with db.write() as s:
        store_setting(s, "allowed_hosts", ["books.home.arpa"], actor_label="user:ada", now=NOW)
    assert configured.get("/api/v1/version", headers={"Host": "books.home.arpa"}).status_code == 200
    origin = {"Origin": "http://books.home.arpa:8090", **COOKIE}
    assert _status(configured, "PATCH", Host="books.home.arpa:8090", **origin)[0] == 401
    # The env list still applies.
    assert configured.get("/api/v1/version", headers={"Host": "nas.lan"}).status_code == 200


def test_stored_allowed_hosts_with_env_base_url(tmp_path: Path, migrated_template: Path) -> None:
    for c in _client(tmp_path, migrated_template, base_url="https://e.lan"):
        db: Database = c.app_db  # type: ignore[attr-defined]
        with db.write() as s:
            store_setting(s, "allowed_hosts", ["books.lan"], actor_label="a", now=NOW)
        assert c.get("/api/v1/version", headers={"Host": "books.lan"}).status_code == 200
        assert c.get("/api/v1/version", headers={"Host": "e.lan"}).status_code == 200


def test_malformed_stored_allowed_hosts_are_ignored(configured: TestClient) -> None:
    db: Database = configured.app_db  # type: ignore[attr-defined]
    with db.write() as s:
        store_setting(
            s, "allowed_hosts", ["*.evil", "ok.lan", 7, "http://x.lan"], actor_label="a", now=NOW
        )
    assert configured.get("/api/v1/version", headers={"Host": "ok.lan"}).status_code == 200
    assert configured.get("/api/v1/version", headers={"Host": "x.lan"}).status_code == 400


# --------------------------------------------------------------------------- blocked host page


@pytest.mark.parametrize("method", ["GET", "HEAD"])
@pytest.mark.parametrize("path", ["/", "/works/1", "/api/v1/version"])
def test_browser_navigation_to_blocked_host_gets_an_html_page(
    configured: TestClient, method: str, path: str
) -> None:
    r = configured.request(method, path, headers={"Host": "evil.example", "Accept": HTML_ACCEPT})
    assert r.status_code == 400
    assert r.headers["content-type"].startswith("text/html")
    assert r.headers["cache-control"] == "no-store"
    csp = r.headers["content-security-policy"]
    assert "default-src 'none'" in csp and "script-src" not in csp
    if method == "GET":
        text = r.text
        assert "Settings" in text and "Other addresses" in text
        assert '<meta name="viewport"' in text
        assert "prefers-color-scheme: dark" in text
        assert "<script" not in text.lower()
        assert "http://" not in text and "https://" not in text  # no external assets, no URLs
        for secret in ("catalog.example.lan", "nas.lan", "evil.example"):
            assert secret not in text
        assert "—" not in text  # no em dashes in user-facing copy


def test_blocked_page_says_what_is_true_and_gives_the_server_side_way_back(
    configured: TestClient,
) -> None:
    """Numbered addresses are accepted, but an install answering on this computer only
    (``--local-only``) cannot be reached by them at all; and an operator without a working
    address needs the command run on the server, not only Settings. Still static: no name."""
    r = configured.get("/", headers={"Host": "evil.example", "Accept": HTML_ACCEPT})
    text = " ".join(r.text.split())
    assert "always work" not in text
    assert "--local-only" in text
    assert "docker compose exec accession accession-admin hosts add NAME" in text
    assert "install folder" in text
    assert "evil.example" not in text


def test_blocked_page_csp_allows_its_own_style_only(configured: TestClient) -> None:
    import base64
    import hashlib
    import re

    r = configured.get("/", headers={"Host": "evil.example", "Accept": HTML_ACCEPT})
    style = re.search(r"<style>(.*?)</style>", r.text, re.S)
    assert style is not None
    digest = base64.b64encode(hashlib.sha256(style.group(1).encode()).digest()).decode()
    assert f"style-src 'sha256-{digest}'" in r.headers["content-security-policy"]


@pytest.mark.parametrize(
    ("method", "accept"),
    [
        ("GET", "application/json"),
        ("GET", "*/*"),
        ("GET", None),
        ("POST", HTML_ACCEPT),
        ("PATCH", HTML_ACCEPT),
    ],
)
def test_api_clients_keep_the_json_error(
    configured: TestClient, method: str, accept: str | None
) -> None:
    headers = {"Host": "evil.example"}
    if accept is not None:
        headers["Accept"] = accept
    r = configured.request(method, "/api/v1/version", headers=headers)
    assert r.status_code == 400
    body = r.json()["error"]
    assert body["code"] == "HOST_NOT_ALLOWED"
    assert "Settings" in body["hint"] and "Other addresses" in body["hint"]


def test_login_route_untouched(configured: TestClient) -> None:
    # A JSON login from a blocked host is still a JSON 400, before any credential check.
    r = configured.post(
        LOGIN, json={"username": "a", "password": "b"}, headers={"Host": "evil.example"}
    )
    assert r.status_code == 400 and r.json()["error"]["code"] == "HOST_NOT_ALLOWED"
