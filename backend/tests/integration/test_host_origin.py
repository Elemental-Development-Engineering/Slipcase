"""HostOriginMiddleware (ADR-0010 §4-5, security.md §4.3, §5, §10 M1 checklist).

Requests that pass the middleware reach an auth-protected route and get ``401`` (no actor is
configured); requests it rejects get ``400 HOST_NOT_ALLOWED`` or ``403 CSRF_FAILED``.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from accession.db.session import Database
from accession.main import create_app
from accession.services.app_settings import store_setting
from tests.factory import create_test_database, make_settings

PATCH = "/api/v1/settings"
COOKIE = {"Cookie": "accession_session=abc"}


def _client(tmp_path: Path, template: Path, **overrides: object) -> Iterator[TestClient]:
    settings = make_settings(tmp_path, **overrides)
    db = create_test_database(settings, template)
    app = create_app(settings, web_dir=tmp_path / "web")
    with TestClient(app, base_url="http://localhost:8080") as c:
        c.app_db = db  # type: ignore[attr-defined]
        yield c
    db.dispose()


@pytest.fixture
def first_run(tmp_path: Path, migrated_template: Path) -> Iterator[TestClient]:
    yield from _client(tmp_path, migrated_template)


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


# --------------------------------------------------------------------------- Host allowlist


def test_first_run_exemption_accepts_any_host(first_run: TestClient) -> None:
    for host in ("192.168.1.20:8080", "proxy.example.lan", "evil.example"):
        assert first_run.get("/api/v1/version", headers={"Host": host}).status_code == 200


def test_configured_rejects_foreign_host(configured: TestClient) -> None:
    r = configured.get("/api/v1/version", headers={"Host": "evil.example"})
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "HOST_NOT_ALLOWED"
    assert r.json()["error"]["details"] == {"host": "evil.example"}
    assert configured.get("/", headers={"Host": "evil.example"}).status_code == 400
    assert configured.post("/mcp", headers={"Host": "evil.example"}).status_code == 400


@pytest.mark.parametrize(
    "host",
    [
        "catalog.example.lan",
        "Catalog.Example.LAN:443",
        "catalog.example.lan:8080",
        "nas.lan",
        "localhost:5173",
        "127.0.0.1:1",
        "[::1]:8080",
        "localhost",
    ],
)
def test_configured_allows_allowlist_and_loopback_any_port(
    configured: TestClient, host: str
) -> None:
    assert configured.get("/api/v1/version", headers={"Host": host}).status_code == 200


def test_health_routes_always_exempt(configured: TestClient) -> None:
    assert configured.get("/healthz", headers={"Host": "evil.example"}).status_code == 200
    assert configured.get("/readyz", headers={"Host": "evil.example"}).status_code == 200


def test_malformed_or_missing_host_rejected_when_configured(configured: TestClient) -> None:
    assert configured.get("/api/v1/version", headers={"Host": "a:b:c"}).status_code == 400


def test_stored_base_url_applies_on_next_request(first_run: TestClient) -> None:
    assert first_run.get("/api/v1/version", headers={"Host": "evil.example"}).status_code == 200
    db: Database = first_run.app_db  # type: ignore[attr-defined]
    with db.write() as s:
        store_setting(
            s,
            "base_url",
            "https://catalog.lan",
            actor_label="user:ada",
            now="2026-11-07T00:00:00.000Z",
        )
    assert first_run.get("/api/v1/version", headers={"Host": "evil.example"}).status_code == 400
    assert first_run.get("/api/v1/version", headers={"Host": "catalog.lan"}).status_code == 200


def test_env_base_url_wins_over_stored(tmp_path: Path, migrated_template: Path) -> None:
    for c in _client(tmp_path, migrated_template, base_url="https://env.lan"):
        db: Database = c.app_db  # type: ignore[attr-defined]
        with db.write() as s:
            store_setting(
                s, "base_url", "https://stored.lan", actor_label="a", now="2026-11-07T00:00:00.000Z"
            )
        assert c.get("/api/v1/version", headers={"Host": "stored.lan"}).status_code == 400
        assert c.get("/api/v1/version", headers={"Host": "env.lan"}).status_code == 200


def test_fails_closed_when_settings_unreadable(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, auto_migrate=False, allowed_hosts=("nas.lan",))
    app = create_app(settings, web_dir=tmp_path / "web")
    with TestClient(app, base_url="http://localhost:8080") as c:
        assert c.get("/api/v1/version", headers={"Host": "evil.example"}).status_code == 400
        assert c.get("/api/v1/version", headers={"Host": "nas.lan"}).status_code == 200
        assert c.get("/api/v1/version", headers={"Host": "localhost"}).status_code == 200


# --------------------------------------------------------------------------- Origin (configured)


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"Origin": "https://catalog.example.lan"}, 401),
        ({"Origin": "https://catalog.example.lan:443"}, 401),
        ({"Origin": "https://nas.lan"}, 401),  # ALLOWED_HOSTS host, base URL scheme/port
        # Loopback on any port, but this request counts as HTTPS (Host = the https base URL's
        # host), so a plain-http loopback page is a downgrade; an https one passes.
        ({"Origin": "http://localhost:5173"}, 403),
        ({"Origin": "http://127.0.0.1:9999"}, 403),
        ({"Origin": "https://localhost:5173"}, 401),
        ({"Origin": "http://catalog.example.lan"}, 403),  # scheme mismatch
        ({"Origin": "https://catalog.example.lan:8443"}, 403),  # port mismatch
        ({"Origin": "http://nas.lan"}, 403),
        ({"Origin": "https://evil.example"}, 403),
        ({"Origin": "null"}, 403),
        ({"Referer": "https://catalog.example.lan/works/1"}, 401),
        ({"Referer": "https://evil.example/page"}, 403),
        ({"Referer": "not a url"}, 403),
        ({}, 403),  # cookie request with neither Origin nor Referer
    ],
)
def test_cookie_unsafe_requests_origin_rules(
    configured: TestClient, headers: dict[str, str], expected: int
) -> None:
    status, code = _status(
        configured, "PATCH", **{"Host": "catalog.example.lan", **COOKIE, **headers}
    )
    assert status == expected
    if expected == 403:
        assert code == "CSRF_FAILED"


@pytest.mark.parametrize(
    "cookie",
    [
        "x=a b c; accession_session=abc",  # SimpleCookie parses nothing here (R1-19)
        'theme="dark; accession_session=abc',
        "accession_session=abc; broken",
    ],
)
def test_session_cookie_detection_matches_auth_parser(configured: TestClient, cookie: str) -> None:
    # The auth resolver uses Starlette's cookie parser; the Origin rule must see the same
    # session cookie, so a cookie request with neither Origin nor Referer is rejected.
    from starlette.requests import cookie_parser

    assert "accession_session" in cookie_parser(cookie)
    status, code = _status(configured, "PATCH", Host="catalog.example.lan", Cookie=cookie)
    assert (status, code) == (403, "CSRF_FAILED")


def test_csrf_failed_body_has_reason_origin(configured: TestClient) -> None:
    r = configured.patch(
        PATCH,
        json={},
        headers={"Host": "catalog.example.lan", "Origin": "https://evil.example", **COOKIE},
    )
    assert r.json()["error"]["details"] == {"reason": "origin"}


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_all_unsafe_methods_checked(configured: TestClient, method: str) -> None:
    status, code = _status(
        configured, method, Host="catalog.example.lan", Origin="https://evil.example"
    )
    assert (status, code) == (403, "CSRF_FAILED")


def test_safe_methods_not_origin_checked(configured: TestClient) -> None:
    r = configured.get(
        "/api/v1/version", headers={"Host": "catalog.example.lan", "Origin": "https://evil.example"}
    )
    assert r.status_code == 200


def test_credential_less_requests(configured: TestClient) -> None:
    host = {"Host": "catalog.example.lan"}
    assert _status(configured, "PATCH", **host)[0] == 401  # scripted: no Origin, no Referer
    assert _status(configured, "PATCH", **host, Origin="null")[0] == 403
    assert _status(configured, "PATCH", **host, Origin="https://evil.example")[0] == 403
    assert _status(configured, "PATCH", **host, Origin="https://catalog.example.lan")[0] == 401


def test_bearer_requests_are_exempt_except_mcp_foreign_origin(configured: TestClient) -> None:
    bearer = {"Host": "catalog.example.lan", "Authorization": "Bearer acc_x", **COOKIE}
    assert _status(configured, "PATCH", **bearer)[0] == 401
    assert _status(configured, "PATCH", **bearer, Origin="https://evil.example")[0] == 401
    assert _status(configured, "POST", "/mcp", **bearer, Origin="https://evil.example") == (
        403,
        "CSRF_FAILED",
    )
    # /mcp is not mounted until M5; passing the middleware means "not 403".
    assert _status(configured, "POST", "/mcp", **bearer)[0] in (404, 405)  # absent Origin is fine
    same = _status(configured, "POST", "/mcp", **bearer, Origin="https://catalog.example.lan")
    assert same[0] in (404, 405)


# --------------------------------------------------------------------------- Origin (first run)


@pytest.mark.parametrize(
    ("host", "origin", "expected"),
    [
        ("proxy.example.lan", "https://proxy.example.lan", 401),  # TLS-terminating proxy
        ("proxy.example.lan:8080", "https://proxy.example.lan:443", 401),
        ("192.168.1.20:8080", "http://192.168.1.20:8080", 401),
        ("localhost:5173", "http://localhost:5173", 401),  # Vite dev, default proxy
        ("localhost:8080", "http://localhost:5173", 401),  # Vite dev, changeOrigin to localhost
        ("127.0.0.1:8080", "http://localhost:5173", 403),  # host must match exactly
        ("proxy.example.lan", "https://evil.example", 403),
        ("proxy.example.lan", "null", 403),
    ],
)
def test_first_run_origin_compares_host_only(
    first_run: TestClient, host: str, origin: str, expected: int
) -> None:
    status, _ = _status(first_run, "PATCH", Host=host, Origin=origin, **COOKIE)
    assert status == expected


def test_first_run_cookie_request_without_origin_or_referer_rejected(first_run: TestClient) -> None:
    assert _status(first_run, "PATCH", Host="proxy.lan", **COOKIE) == (403, "CSRF_FAILED")
    assert (
        _status(first_run, "PATCH", Host="proxy.lan", Referer="http://proxy.lan/setup", **COOKIE)[0]
        == 401
    )


# ------------------------------------------------- HTTPS listener with a plain-http base URL


@pytest.fixture
def https_listener(tmp_path: Path, migrated_template: Path) -> Iterator[TestClient]:
    """The automatic HTTPS listener (scope scheme ``https``) of an instance whose base URL is
    its plain-HTTP address on another port (ADR-0014)."""
    settings = make_settings(tmp_path, base_url="http://10.0.0.5:18500", allowed_hosts=("nas.lan",))
    db = create_test_database(settings, migrated_template)
    app = create_app(settings, web_dir=tmp_path / "web")
    with TestClient(app, base_url="https://10.0.0.5:18501") as c:
        yield c
    db.dispose()


@pytest.mark.parametrize(
    ("host", "origin", "expected"),
    [
        ("10.0.0.5:18501", "https://10.0.0.5:18501", 401),  # the page the browser addressed
        # A plain-http Origin on an HTTPS request is a downgrade, also when it is the base URL
        # or an allowlisted name on the base URL's scheme and port.
        ("10.0.0.5:18501", "http://10.0.0.5:18500", 403),
        ("10.0.0.5:18501", "http://nas.lan:18500", 403),
        ("nas.lan:18501", "http://nas.lan:18500", 403),
        # Loopback: only an https page, on an HTTPS request.
        ("localhost:18501", "https://localhost:18501", 401),
        ("localhost:18501", "https://localhost:3000", 401),
        ("localhost:18501", "http://localhost:18500", 403),
        ("10.0.0.5:18501", "http://127.0.0.1:3000", 403),
    ],
)
def test_https_request_never_accepts_a_plain_http_origin(
    https_listener: TestClient, host: str, origin: str, expected: int
) -> None:
    status, code = _status(https_listener, "PATCH", Host=host, Origin=origin, **COOKIE)
    assert status == expected
    if expected == 403:
        assert code == "CSRF_FAILED"


def test_plain_http_request_keeps_the_base_url_and_loopback_origins(
    tmp_path: Path, migrated_template: Path
) -> None:
    for c in _client(tmp_path, migrated_template, base_url="http://10.0.0.5:18500"):
        base = {"Host": "10.0.0.5:18500", "Origin": "http://10.0.0.5:18500"}
        assert _status(c, "PATCH", **base, **COOKIE)[0] == 401
        dev = {"Host": "localhost:18500", "Origin": "http://localhost:5173"}
        assert _status(c, "PATCH", **dev, **COOKIE)[0] == 401


# ---------------------------------------- claimed without a base URL (setup on loopback)


def _claim(c: TestClient) -> None:
    from tests.factory import insert_user

    insert_user(c.app_db, "ada")  # type: ignore[attr-defined]


def _version(c: TestClient, host: str) -> int:
    return c.get("/api/v1/version", headers={"Host": host}).status_code


def test_the_host_exemption_ends_when_the_instance_is_claimed(first_run: TestClient) -> None:
    assert _version(first_run, "evil.example") == 200
    _claim(first_run)  # e.g. set up from http://localhost: no base URL is derived
    r = first_run.get("/api/v1/version", headers={"Host": "evil.example"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "HOST_NOT_ALLOWED"
    page = first_run.get("/", headers={"Host": "evil.example", "Accept": "text/html"})
    assert page.status_code == 400
    for host in ("localhost:8080", "127.0.0.1", "192.168.1.20:8080", "100.101.102.103"):
        assert _version(first_run, host) == 200, host


def test_claimed_without_base_url_uses_the_other_addresses_and_env(
    tmp_path: Path, migrated_template: Path
) -> None:
    for c in _client(tmp_path, migrated_template, allowed_hosts=("nas.lan",)):
        _claim(c)
        db: Database = c.app_db  # type: ignore[attr-defined]
        with db.write() as s:
            store_setting(s, "allowed_hosts", ["box.ts.net"], actor_label="a", now="x")
        assert _version(c, "nas.lan") == 200
        assert _version(c, "box.ts.net") == 200
        assert _version(c, "evil.example") == 400
        # Origin rules are the configured ones: the origin the browser addressed.
        same = {"Host": "nas.lan:8080", "Origin": "http://nas.lan:8080"}
        assert _status(c, "PATCH", **same, **COOKIE)[0] == 401
        other = {"Host": "nas.lan:8080", "Origin": "http://nas.lan:9090"}
        assert _status(c, "PATCH", **other, **COOKIE)[0] == 403


MBP = "Harrison-Personal-MBP.local"


@pytest.mark.parametrize("auto_https", [True, False])
@pytest.mark.parametrize("listener", ["http://localhost:8080", "https://localhost:8443"])
def test_https_hosts_names_are_allowed_hosts(
    tmp_path: Path, migrated_template: Path, auto_https: bool, listener: str
) -> None:
    """Every valid HTTPS_HOSTS entry (what the installer writes: the LAN address and the host's
    names, as the operator declared them) is an allowed host, on both listeners, case-insensitive;
    an entry dropped as invalid for the certificate is not."""
    hosts = ("192.168.0.163", "Harrison-Personal-MBP", MBP, "bad_name")
    settings = make_settings(tmp_path, https_hosts=hosts, auto_https=auto_https)
    db = create_test_database(settings, migrated_template)
    from tests.factory import insert_user

    insert_user(db, "ada")
    app = create_app(settings, web_dir=tmp_path / "web")
    port = listener.rsplit(":", 1)[1]
    with TestClient(app, base_url=listener) as c:
        assert _version(c, f"{MBP}:{port}") == 200
        assert _version(c, f"{MBP.lower()}:{port}") == 200
        assert _version(c, "harrison-personal-mbp") == 200
        assert _version(c, "bad_name") == 400
        assert _version(c, "other.local") == 400
        # Unsafe requests: the same-origin rule admits the page on that name and port.
        scheme = listener.split(":", 1)[0]
        same = {"Host": f"{MBP}:{port}", "Origin": f"{scheme}://{MBP.lower()}:{port}"}
        assert _status(c, "PATCH", **same, **COOKIE)[0] == 401
        other = {"Host": f"{MBP}:{port}", "Origin": f"{scheme}://other.local:{port}"}
        assert _status(c, "PATCH", **other, **COOKIE)[0] == 403
    db.dispose()


def test_https_hosts_names_are_allowed_when_settings_are_unreadable(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, auto_migrate=False, https_hosts=(MBP, "bad_name"))
    app = create_app(settings, web_dir=tmp_path / "web")
    with TestClient(app, base_url="http://localhost:8080") as c:
        assert _version(c, MBP) == 200
        assert _version(c, "bad_name") == 400
        assert _version(c, "evil.example") == 400


def test_a_user_written_elsewhere_ends_the_exemption_on_the_next_request(
    first_run: TestClient,
) -> None:
    """No cache: the next request sees a user written by another process (create-admin, a
    restore swapping the database), and an unclaimed database again."""
    from sqlalchemy import text

    db: Database = first_run.app_db  # type: ignore[attr-defined]
    assert _version(first_run, "evil.example") == 200
    _claim(first_run)
    assert _version(first_run, "evil.example") == 400
    with db.write() as s:
        s.execute(text("DELETE FROM users"))
    assert _version(first_run, "evil.example") == 200
