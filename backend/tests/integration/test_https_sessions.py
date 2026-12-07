"""Session credentials and CSRF are scoped to the active request transport."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from slipcase.db.session import Database
from slipcase.main import create_app
from slipcase.security.actor import Role
from tests.auth_helpers import LOGOUT, ME, SETTINGS, login, scalar
from tests.factory import create_test_database, insert_user, make_settings

HTTP = "http://192.168.0.9:8080"
HTTPS = "https://192.168.0.9"


@pytest.fixture
def app_db(tmp_path: Path, migrated_template: Path) -> Iterator[tuple[FastAPI, Database]]:
    # Claimed without a base URL: names answer only when allowed (security.md §5).
    settings = make_settings(tmp_path, allowed_hosts=("catalog.home.arpa",))
    db = create_test_database(settings, migrated_template)
    insert_user(db, "ada", Role.ADMIN)
    insert_user(db, "ben", Role.EDITOR)
    app = create_app(settings, web_dir=tmp_path / "web")
    yield app, db
    db.dispose()


def _set_cookies(r: httpx.Response) -> list[list[str]]:
    return [[p.strip() for p in raw.split(";")] for raw in r.headers.get_list("set-cookie")]


def _sid(r: httpx.Response) -> tuple[str, str]:
    attrs = _set_cookies(r)[0]
    name, _, value = attrs[0].partition("=")
    return name, value


def test_https_login_sets_the_host_prefixed_secure_cookie(app_db: tuple[FastAPI, Database]) -> None:
    app, _db = app_db
    with TestClient(app, base_url=HTTPS) as c:
        r = login(c, "ada", origin=HTTPS)
        assert r.status_code == 200, r.text
        attrs, expired = _set_cookies(r)
        assert expired[0] == "slipcase_session=" and "Max-Age=0" in expired
        assert attrs[0].startswith("__Host-slipcase_session=")
        assert attrs[1:] == ["Path=/", "HttpOnly", "SameSite=Lax", "Secure"]
        assert not any(a.lower().startswith("domain") for a in attrs)
    with TestClient(app, base_url=HTTP) as c:
        r = login(c, "ada", origin=HTTP)
        (attrs,) = _set_cookies(r)
        assert attrs[0].startswith("slipcase_session=")
        assert attrs[1:] == ["Path=/", "HttpOnly", "SameSite=Lax"]


def test_https_refuses_the_plain_cookie(
    app_db: tuple[FastAPI, Database],
) -> None:
    app, _db = app_db
    with TestClient(app, base_url=HTTP) as c:
        r = login(c, "ada", origin=HTTP)
        name, sid = _sid(r)
        csrf = r.json()["csrf_token"]
    assert name == "slipcase_session"
    with TestClient(app, base_url=HTTPS) as c:
        # What a browser sends to https://host:8443 after signing in at http://host:8080.
        cookie = {"Cookie": f"slipcase_session={sid}"}
        r = c.get(ME, headers=cookie)
        assert r.status_code == 401
        r = c.patch(
            SETTINGS,
            json={"timezone": "UTC"},
            headers={**cookie, "Origin": HTTPS, "X-CSRF-Token": csrf},
        )
        assert r.status_code == 401


def test_logout_ends_only_the_authenticated_https_session(app_db: tuple[FastAPI, Database]) -> None:
    app, db = app_db
    with TestClient(app, base_url=HTTP) as c:
        _name, plain = _sid(login(c, "ben", origin=HTTP))
    with TestClient(app, base_url=HTTPS) as c:
        r = login(c, "ada", origin=HTTPS)
        name, secure = _sid(r)
        csrf = r.json()["csrf_token"]
        assert name == "__Host-slipcase_session"
        c.cookies.clear()
        both = {"Cookie": f"slipcase_session={plain}; __Host-slipcase_session={secure}"}
        r = c.get(ME, headers=both)
        assert r.json()["user"]["username"] == "ada"
        assert scalar(db, "SELECT count(*) FROM user_sessions") == 2
        r = c.post(LOGOUT, headers={**both, "Origin": HTTPS, "X-CSRF-Token": csrf})
        assert r.status_code == 204
        cleared = {attrs[0] for attrs in _set_cookies(r)}
        assert cleared == {"__Host-slipcase_session="}
        assert all("Max-Age=0" in attrs for attrs in _set_cookies(r))
        assert scalar(db, "SELECT count(*) FROM user_sessions") == 1


@pytest.mark.parametrize("stale", ["expired", "forged"])
def test_stale_https_cookie_cannot_end_a_plain_session(
    app_db: tuple[FastAPI, Database], stale: str
) -> None:
    app, db = app_db
    with TestClient(app, base_url=HTTP) as c:
        _name, plain = _sid(login(c, "ben", origin=HTTP))
    with TestClient(app, base_url=HTTPS) as c:
        if stale == "expired":
            _name, secure = _sid(login(c, "ada", origin=HTTPS))
            db_exec = "UPDATE user_sessions SET idle_expires_at = '2000-01-01T00:00:00.000Z'"
            with db.write() as s:
                from sqlalchemy import text

                s.execute(
                    text(db_exec + " WHERE user_id = (SELECT id FROM users WHERE username = 'ada')")
                )
        else:
            secure = "not-a-session"
        c.cookies.clear()
        both = {"Cookie": f"slipcase_session={plain}; __Host-slipcase_session={secure}"}
        r = c.post(LOGOUT, headers={**both, "Origin": HTTPS})
        assert r.status_code == 401
        assert "set-cookie" not in r.headers
    with TestClient(app, base_url=HTTP) as c:
        assert c.get(ME, headers={"Cookie": f"slipcase_session={plain}"}).status_code == 200


def test_signing_in_over_http_after_https_is_not_shadowed(
    app_db: tuple[FastAPI, Database],
) -> None:
    """The HTTPS session has its own cookie name, so an http login afterwards sets a cookie
    the browser accepts (a same-name non-Secure cookie would be ignored, RFC 6265bis §5.7)."""
    app, _db = app_db
    with TestClient(app, base_url=HTTPS) as c:
        assert _sid(login(c, "ada", origin=HTTPS))[0] == "__Host-slipcase_session"
    with TestClient(app, base_url=HTTP) as c:
        r = login(c, "ada", origin=HTTP)
        assert r.status_code == 200, r.text
        assert _sid(r)[0] == "slipcase_session"


def test_host_prefixed_cookie_counts_as_a_cookie_credential_for_csrf(
    app_db: tuple[FastAPI, Database],
) -> None:
    app, _db = app_db
    with TestClient(app, base_url=HTTPS) as c:
        r = login(c, "ada", origin=HTTPS)
        _name, sid = _sid(r)
        csrf = r.json()["csrf_token"]
        c.cookies.clear()
        cookie = {"Cookie": f"__Host-slipcase_session={sid}", "X-CSRF-Token": csrf}
        # No Origin and no Referer on a cookie request: rejected before the route.
        r = c.patch(SETTINGS, json={"timezone": "UTC"}, headers=cookie)
        assert r.status_code == 403 and r.json()["error"]["code"] == "CSRF_FAILED"
        r = c.patch(SETTINGS, json={"timezone": "UTC"}, headers={**cookie, "Origin": HTTPS})
        assert r.status_code == 200, r.text


@pytest.mark.parametrize(
    ("client_url", "origin", "secure"),
    [
        # A TLS-terminating proxy on a name, not in TRUSTED_PROXIES, Host preserved.
        ("http://catalog.home.arpa", "https://catalog.home.arpa", False),
        ("http://catalog.home.arpa", "https://catalog.home.arpa:443", False),
        ("http://catalog.home.arpa:8443", "https://catalog.home.arpa:8443", False),
        ("http://catalog.home.arpa", "http://catalog.home.arpa", False),
        ("http://catalog.home.arpa", None, False),
    ],
)
def test_origin_does_not_select_the_secure_cookie(
    app_db: tuple[FastAPI, Database], client_url: str, origin: str | None, secure: bool
) -> None:
    app, _db = app_db
    with TestClient(app, base_url=client_url) as c:
        r = login(c, "ben", origin=origin)
        assert r.status_code == 200, r.text
        name, _sid_value = _sid(r)
        attrs = _set_cookies(r)[0]
        assert ("Secure" in attrs) is secure
        assert name == ("__Host-slipcase_session" if secure else "slipcase_session")


def test_a_foreign_https_origin_never_reaches_the_cookie_rule(
    app_db: tuple[FastAPI, Database],
) -> None:
    app, _db = app_db
    with TestClient(app, base_url="http://catalog.home.arpa") as c:
        r = login(c, "ada", origin="https://evil.example")
        assert r.status_code == 403  # the Origin check stops it first
        assert "set-cookie" not in r.headers
    with TestClient(app, base_url="http://catalog.home.arpa:8080") as c:
        r = login(c, "ada", origin="https://catalog.home.arpa:8443")  # same name, another port
        assert r.status_code == 403
        assert "set-cookie" not in r.headers


def test_logout_uses_exact_bearer_scheme(app_db: tuple[FastAPI, Database]) -> None:
    app, db = app_db
    with TestClient(app, base_url=HTTPS) as c:
        session = login(c, "ada", origin=HTTPS)
        headers = {"Origin": HTTPS, "Authorization": "BearerOther sample"}
        assert c.post(LOGOUT, headers=headers).status_code == 403
        headers["X-CSRF-Token"] = session.json()["csrf_token"]
        assert (
            c.post(LOGOUT, headers={**headers, "Authorization": "bEaReR invalid"}).status_code
            == 401
        )
        assert c.post(LOGOUT, headers=headers).status_code == 204
        assert scalar(db, "SELECT count(*) FROM user_sessions") == 0
