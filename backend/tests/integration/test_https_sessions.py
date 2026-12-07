"""Sessions across the plain-HTTP and HTTPS addresses of one host (ADR-0014).

* over HTTPS the session cookie is ``__Host-accession_session`` (``Secure``, ``Path=/``, no
  ``Domain``); over plain HTTP it stays ``accession_session``;
* a plain-HTTP session carries over to the HTTPS address (cookies are not port-scoped and a
  non-``Secure`` cookie is sent over HTTPS too); the HTTPS cookie wins when both are present;
* signing out over HTTPS ends both and clears both cookies;
* the ``Secure`` decision also follows a validated same-origin ``https`` ``Origin``.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from accession.db.session import Database
from accession.main import create_app
from accession.security.actor import Role
from tests.auth_helpers import LOGOUT, ME, SETTINGS, login, scalar
from tests.factory import create_test_database, insert_user, make_settings

HTTP = "http://192.168.0.9:8080"
HTTPS = "https://192.168.0.9:8443"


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
    (attrs,) = _set_cookies(r)
    name, _, value = attrs[0].partition("=")
    return name, value


def test_https_login_sets_the_host_prefixed_secure_cookie(app_db: tuple[FastAPI, Database]) -> None:
    app, _db = app_db
    with TestClient(app, base_url=HTTPS) as c:
        r = login(c, "ada", origin=HTTPS)
        assert r.status_code == 200, r.text
        (attrs,) = _set_cookies(r)
        assert attrs[0].startswith("__Host-accession_session=")
        assert attrs[1:] == ["Path=/", "HttpOnly", "SameSite=Lax", "Secure"]
        assert not any(a.lower().startswith("domain") for a in attrs)
    with TestClient(app, base_url=HTTP) as c:
        r = login(c, "ada", origin=HTTP)
        (attrs,) = _set_cookies(r)
        assert attrs[0].startswith("accession_session=")
        assert attrs[1:] == ["Path=/", "HttpOnly", "SameSite=Lax"]


def test_a_plain_http_session_carries_over_to_the_https_address(
    app_db: tuple[FastAPI, Database],
) -> None:
    app, _db = app_db
    with TestClient(app, base_url=HTTP) as c:
        r = login(c, "ada", origin=HTTP)
        name, sid = _sid(r)
        csrf = r.json()["csrf_token"]
    assert name == "accession_session"
    with TestClient(app, base_url=HTTPS) as c:
        # What a browser sends to https://host:8443 after signing in at http://host:8080.
        cookie = {"Cookie": f"accession_session={sid}"}
        r = c.get(ME, headers=cookie)
        assert r.status_code == 200 and r.json()["user"]["username"] == "ada"
        r = c.patch(
            SETTINGS,
            json={"timezone": "UTC"},
            headers={**cookie, "Origin": HTTPS, "X-CSRF-Token": csrf},
        )
        assert r.status_code == 200, r.text
        assert "set-cookie" not in r.headers  # nothing is re-issued: the session just works


def test_the_https_cookie_wins_and_logout_ends_both(app_db: tuple[FastAPI, Database]) -> None:
    app, db = app_db
    with TestClient(app, base_url=HTTP) as c:
        _name, plain = _sid(login(c, "ben", origin=HTTP))
    with TestClient(app, base_url=HTTPS) as c:
        r = login(c, "ada", origin=HTTPS)
        name, secure = _sid(r)
        csrf = r.json()["csrf_token"]
        assert name == "__Host-accession_session"
        c.cookies.clear()
        both = {"Cookie": f"accession_session={plain}; __Host-accession_session={secure}"}
        r = c.get(ME, headers=both)
        assert r.json()["user"]["username"] == "ada"
        assert scalar(db, "SELECT count(*) FROM user_sessions") == 2
        r = c.post(LOGOUT, headers={**both, "Origin": HTTPS, "X-CSRF-Token": csrf})
        assert r.status_code == 204
        cleared = {attrs[0] for attrs in _set_cookies(r)}
        assert cleared == {"__Host-accession_session=", "accession_session="}
        assert all("Max-Age=0" in attrs for attrs in _set_cookies(r))
        assert scalar(db, "SELECT count(*) FROM user_sessions") == 0


@pytest.mark.parametrize("stale", ["expired", "forged"])
def test_logout_ends_the_plain_session_when_the_https_one_is_stale(
    app_db: tuple[FastAPI, Database], stale: str
) -> None:
    """The preferred ``__Host-`` cookie no longer authenticates (expired, or not a session at
    all), yet the plain session presented beside it is still valid: logout ends it too."""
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
        both = {"Cookie": f"accession_session={plain}; __Host-accession_session={secure}"}
        r = c.post(LOGOUT, headers={**both, "Origin": HTTPS})
        assert r.status_code == 204
        cleared = {attrs[0] for attrs in _set_cookies(r)}
        assert cleared == {"__Host-accession_session=", "accession_session="}
        assert (
            scalar(
                db,
                "SELECT count(*) FROM user_sessions WHERE user_id = "
                "(SELECT id FROM users WHERE username = 'ben')",
            )
            == 0
        )
    with TestClient(app, base_url=HTTP) as c:
        assert c.get(ME, headers={"Cookie": f"accession_session={plain}"}).status_code == 401


@pytest.mark.parametrize(
    "origin",
    ["https://evil.example", "http://192.168.0.9:8080", None],
    ids=["foreign", "plain-http-downgrade", "no-origin"],
)
def test_the_unchecked_sibling_logout_is_bounded_by_the_origin_check(
    app_db: tuple[FastAPI, Database], origin: str | None
) -> None:
    """security.md §5 accepts that logout ends a sibling session without its own CSRF token
    (with no token check at all when the first cookie is stale), because only a page already on
    an allowed origin of this host gets that far. Pin that bound: from anywhere else, carrying
    a stale ``__Host-`` cookie and a valid plain one, nothing ends."""
    app, db = app_db
    with TestClient(app, base_url=HTTP) as c:
        _name, plain = _sid(login(c, "ben", origin=HTTP))
    with TestClient(app, base_url=HTTPS) as c:
        c.cookies.clear()
        both = {"Cookie": f"accession_session={plain}; __Host-accession_session=not-a-session"}
        headers = {**both, **({"Origin": origin} if origin else {})}
        r = c.post(LOGOUT, headers=headers)
        assert r.status_code == 403 and r.json()["error"]["code"] == "CSRF_FAILED"
        assert "set-cookie" not in r.headers
    assert scalar(db, "SELECT count(*) FROM user_sessions") == 1
    with TestClient(app, base_url=HTTP) as c:
        assert c.get(ME, headers={"Cookie": f"accession_session={plain}"}).status_code == 200


def test_signing_in_over_http_after_https_is_not_shadowed(
    app_db: tuple[FastAPI, Database],
) -> None:
    """The HTTPS session has its own cookie name, so an http login afterwards sets a cookie
    the browser accepts (a same-name non-Secure cookie would be ignored, RFC 6265bis §5.7)."""
    app, _db = app_db
    with TestClient(app, base_url=HTTPS) as c:
        assert _sid(login(c, "ada", origin=HTTPS))[0] == "__Host-accession_session"
    with TestClient(app, base_url=HTTP) as c:
        r = login(c, "ada", origin=HTTP)
        assert r.status_code == 200, r.text
        assert _sid(r)[0] == "accession_session"


def test_host_prefixed_cookie_counts_as_a_cookie_credential_for_csrf(
    app_db: tuple[FastAPI, Database],
) -> None:
    app, _db = app_db
    with TestClient(app, base_url=HTTPS) as c:
        r = login(c, "ada", origin=HTTPS)
        _name, sid = _sid(r)
        csrf = r.json()["csrf_token"]
        c.cookies.clear()
        cookie = {"Cookie": f"__Host-accession_session={sid}", "X-CSRF-Token": csrf}
        # No Origin and no Referer on a cookie request: rejected before the route.
        r = c.patch(SETTINGS, json={"timezone": "UTC"}, headers=cookie)
        assert r.status_code == 403 and r.json()["error"]["code"] == "CSRF_FAILED"
        r = c.patch(SETTINGS, json={"timezone": "UTC"}, headers={**cookie, "Origin": HTTPS})
        assert r.status_code == 200, r.text


@pytest.mark.parametrize(
    ("client_url", "origin", "secure"),
    [
        # A TLS-terminating proxy on a name, not in TRUSTED_PROXIES, Host preserved.
        ("http://catalog.home.arpa", "https://catalog.home.arpa", True),
        ("http://catalog.home.arpa", "https://catalog.home.arpa:443", True),
        ("http://catalog.home.arpa:8443", "https://catalog.home.arpa:8443", True),
        ("http://catalog.home.arpa", "http://catalog.home.arpa", False),
        ("http://catalog.home.arpa", None, False),
    ],
)
def test_secure_follows_a_same_origin_https_origin(
    app_db: tuple[FastAPI, Database], client_url: str, origin: str | None, secure: bool
) -> None:
    app, _db = app_db
    with TestClient(app, base_url=client_url) as c:
        r = login(c, "ada", origin=origin)
        assert r.status_code == 200, r.text
        name, _sid_value = _sid(r)
        attrs = _set_cookies(r)[0]
        assert ("Secure" in attrs) is secure
        assert name == ("__Host-accession_session" if secure else "accession_session")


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
