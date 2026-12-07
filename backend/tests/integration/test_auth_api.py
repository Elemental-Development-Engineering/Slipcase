"""Login, sessions, logout, ``/auth/me`` and CSRF (M1-04; D22, D23, security.md §4.2-§4.3, §10).

Also: the global guarantees — no anonymous route outside security.md §2, and no unsafe
cookie-authenticated route without the CSRF token — are checked by walking every registered
route, so routes added later (catalog, M2+) are covered automatically.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI
from fastapi.testclient import TestClient

from slipcase.config import Settings
from slipcase.db.session import Database
from slipcase.log import JsonFormatter
from slipcase.main import create_app
from slipcase.security.actor import Role
from slipcase.security.origins import parse_origin
from slipcase.services import login as login_service
from slipcase.services.login import authenticate, complete_login
from tests.auth_helpers import (
    LOCAL,
    LOGIN,
    LOGOUT,
    ME,
    SETTINGS,
    TOKENS,
    audit_rows,
    cookie_attributes,
    csrf_headers,
    execute,
    login,
    scalar,
    stored_base_url,
)
from tests.conftest import SeededUser
from tests.factory import (
    FIXTURE_PASSWORD,
    count,
    create_test_database,
    insert_person,
    insert_user,
    make_settings,
)

#: security.md §2: the only routes an anonymous caller may use (plus static SPA assets).
ANONYMOUS = {
    ("GET", "/healthz"),
    ("GET", "/readyz"),
    ("GET", "/api/v1/version"),
    ("GET", "/api/v1/setup"),
    ("POST", "/api/v1/setup"),
    ("POST", "/api/v1/auth/login"),
    ("GET", "/{path:path}"),  # SPA shell and assets (data loads through the API)
    ("HEAD", "/{path:path}"),
}
UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}


def _session_cookie(response: Any) -> str:
    return str(cookie_attributes(response)[0].split("=", 1)[1])


@pytest.fixture
def ada(client: TestClient, admin: SeededUser) -> str:
    """Log the seeded admin in on ``client``; returns the CSRF token."""
    r = login(client, "ada")
    assert r.status_code == 200, r.text
    return str(r.json()["csrf_token"])


def _routes(app: FastAPI) -> list[tuple[str, str]]:
    """Every documented operation (the OpenAPI snapshot is the route inventory) plus the
    undocumented ``/openapi.json``; the SPA catch-all is checked separately."""
    out = [
        (method.upper(), path)
        for path, item in app.openapi()["paths"].items()
        for method in item
        if method.upper() in {"GET", "POST", "PUT", "PATCH", "DELETE"}
    ]
    out.append(("GET", "/openapi.json"))
    return out


def _concrete(path: str) -> str:
    return re.sub(r"\{[^}/]+\}", "00000000-0000-4000-8000-000000000000", path)


# --------------------------------------------------------------------------- login


def test_no_default_login(client: TestClient, db: Database) -> None:
    for username, password in [
        ("admin", "admin"),
        ("admin", "password"),
        ("root", ""),
        ("slipcase", "slipcase"),
    ]:
        r = login(client, username, password)
        assert r.status_code == 401
        assert r.json()["error"]["details"] == {"reason": "invalid_credentials"}
    assert count(db, "users") == 0
    assert client.get("/api/v1/setup").json() == {"setup_required": True}


def test_login_success_shape_and_cookie(
    client: TestClient, admin: SeededUser, db: Database
) -> None:
    person = insert_person(db, "Ada Person")
    execute(db, "UPDATE users SET person_id = :p WHERE id = :u", p=person, u=admin.id)
    r = login(client, "ADA ")  # usernames are case-insensitive and trimmed
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"user", "csrf_token", "session", "notice"}
    assert body["user"] == {
        "id": admin.id,
        "username": "ada",
        "display_name": "Ada",
        "role": "admin",
        "can_review": False,
        "person_id": person,
    }
    assert body["notice"] is None
    assert body["session"]["idle_expires_at"] < body["session"]["absolute_expires_at"]
    attrs = cookie_attributes(r)
    assert attrs[0].startswith("slipcase_session=")
    assert attrs[1:] == ["Path=/", "HttpOnly", "SameSite=Lax"]
    raw = _session_cookie(r)
    assert scalar(db, "SELECT count(*) FROM user_sessions WHERE session_hash = :h", h=raw) == 0
    assert scalar(db, "SELECT csrf_token FROM user_sessions") == body["csrf_token"]
    assert scalar(db, "SELECT last_login_at FROM users WHERE id = :u", u=admin.id) is not None


def test_unknown_user_and_wrong_password_are_indistinguishable(
    client: TestClient, admin: SeededUser, monkeypatch: pytest.MonkeyPatch
) -> None:
    dummy_calls: list[str] = []
    real = login_service.dummy_verify
    monkeypatch.setattr(login_service, "dummy_verify", lambda p: (dummy_calls.append(p), real(p)))
    unknown = login(client, "nobody", "whatever-password")
    wrong = login(client, "ada", "whatever-password")
    assert unknown.status_code == wrong.status_code == 401

    def strip(r: Any) -> dict[str, Any]:
        err = dict(r.json()["error"])
        err.pop("request_id")
        return err

    assert strip(unknown) == strip(wrong)
    assert "set-cookie" not in unknown.headers and "set-cookie" not in wrong.headers
    assert dummy_calls == ["whatever-password"]  # the unknown user still paid for a verify


def test_disabled_user_cannot_log_in(client: TestClient, db: Database) -> None:
    insert_user(db, "zed", Role.EDITOR, is_active=False)
    r = login(client, "zed")
    assert r.status_code == 401 and r.json()["error"]["details"]["reason"] == "invalid_credentials"


def test_login_throttle_per_username_and_ip(app: FastAPI, admin: SeededUser) -> None:
    with TestClient(app, base_url=LOCAL, client=("192.0.2.1", 1)) as c:
        for _ in range(5):
            assert login(c, "ada", "wrong-password-123").status_code == 401
        r = login(c, "ada")  # even the right password
        assert r.status_code == 429 and r.json()["error"]["code"] == "RATE_LIMITED"
        assert int(r.headers["Retry-After"]) > 0
        assert login(c, "ben", "wrong-password-123").status_code == 401  # other username: 401
    with TestClient(app, base_url=LOCAL, client=("192.0.2.2", 1)) as other_ip:
        assert login(other_ip, "ada").status_code == 200


def test_login_throttle_ceiling_per_ip(app: FastAPI, admin: SeededUser) -> None:
    with TestClient(app, base_url=LOCAL, client=("192.0.2.3", 1)) as c:
        for i in range(30):
            assert login(c, f"user{i}", "wrong-password-123").status_code == 401
        assert login(c, "ada").status_code == 429


def test_session_id_changes_on_every_login(
    client: TestClient, admin: SeededUser, db: Database
) -> None:
    first = login(client, "ada")
    second = login(client, "ada")  # the client presents the first cookie
    assert _session_cookie(first) != _session_cookie(second)
    assert first.json()["csrf_token"] != second.json()["csrf_token"]
    assert count(db, "user_sessions") == 1  # the presented session was replaced
    with TestClient(client.app, base_url=LOCAL) as other:
        login(other, "ada")
    assert count(db, "user_sessions") == 2


def test_rehash_on_login_when_parameters_change(
    client: TestClient, admin: SeededUser, db: Database
) -> None:
    weak = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1).hash(FIXTURE_PASSWORD)
    execute(db, "UPDATE users SET password_hash = :h WHERE id = :u", h=weak, u=admin.id)
    assert login(client, "ada").status_code == 200
    upgraded = scalar(db, "SELECT password_hash FROM users WHERE id = :u", u=admin.id)
    assert upgraded != weak and upgraded.startswith("$argon2id$v=19$m=65536,t=3,p=4$")
    assert login(client, "ada").status_code == 200


def test_login_rejects_idempotency_key_and_query(client: TestClient, admin: SeededUser) -> None:
    r = login(client, "ada", **{"Idempotency-Key": "abc"})
    assert r.status_code == 422
    assert r.json()["error"]["details"]["errors"][0]["code"] == "idempotency_not_supported"
    r = client.post(
        LOGIN, json={"username": "ada", "password": FIXTURE_PASSWORD}, params={"dry_run": "true"}
    )
    assert r.status_code == 422


def test_login_origin_rules(client: TestClient, admin: SeededUser) -> None:
    assert login(client, "ada", origin="null").status_code == 403
    assert login(client, "ada", origin="http://evil.example").status_code == 403
    assert login(client, "ada", origin=None).status_code == 200  # scripted login


# --------------------------------------------------------------------------- sessions


def test_idle_expiry(client: TestClient, ada: str, db: Database) -> None:
    execute(db, "UPDATE user_sessions SET idle_expires_at = '2020-01-01T00:00:00.000Z'")
    r = client.get(ME)
    assert r.status_code == 401 and r.json()["error"]["details"] == {"reason": "session_expired"}
    assert count(db, "user_sessions") == 0


def test_absolute_expiry(client: TestClient, ada: str, db: Database) -> None:
    execute(db, "UPDATE user_sessions SET absolute_expires_at = '2020-01-01T00:00:00.000Z'")
    r = client.get(ME)
    assert r.status_code == 401 and r.json()["error"]["details"]["reason"] == "session_expired"


def test_idle_expiry_slides_at_most_once_a_minute(
    client: TestClient, ada: str, db: Database
) -> None:
    execute(
        db,
        "UPDATE user_sessions SET last_seen_at = '2026-01-01T00:00:00.000Z', "
        "idle_expires_at = '2099-01-01T00:00:00.000Z'",
    )
    assert client.get(ME).status_code == 200
    slid = scalar(db, "SELECT idle_expires_at FROM user_sessions")
    assert (
        slid < "2099-01-01" and scalar(db, "SELECT last_seen_at FROM user_sessions") > "2026-01-02"
    )
    execute(db, "UPDATE user_sessions SET idle_expires_at = '2099-01-01T00:00:00.000Z'")
    assert client.get(ME).status_code == 200  # within the minute: no write
    assert scalar(db, "SELECT idle_expires_at FROM user_sessions") == "2099-01-01T00:00:00.000Z"


def test_unknown_session_cookie(client: TestClient, db: Database) -> None:
    r = client.get(ME, headers={"Cookie": "slipcase_session=forged"})
    assert r.status_code == 401 and r.json()["error"]["details"]["reason"] == "invalid"
    assert "www-authenticate" not in r.headers


def test_disabled_user_sessions_stop_working(
    client: TestClient, ada: str, admin: SeededUser, db: Database
) -> None:
    execute(db, "UPDATE users SET is_active = 0 WHERE id = :u", u=admin.id)
    r = client.get(ME)
    assert r.status_code == 401 and r.json()["error"]["details"]["reason"] == "user_disabled"
    assert count(db, "user_sessions") == 0


def test_logout_invalidates_the_session_server_side(
    client: TestClient, ada: str, db: Database
) -> None:
    cookie = client.cookies.get("slipcase_session")
    assert cookie
    r = client.post(LOGOUT, headers={"Origin": LOCAL})
    assert r.status_code == 403 and r.json()["error"]["details"]["reason"] == "missing_token"
    assert count(db, "user_sessions") == 1  # CSRF failure changed nothing
    r = client.post(LOGOUT, headers=csrf_headers(ada))
    assert r.status_code == 204
    assert cookie_attributes(r)[:3] == ["slipcase_session=", "Max-Age=0", cookie_attributes(r)[2]]
    assert count(db, "user_sessions") == 0
    # Replaying the old cookie value fails even though the client still had it.
    r = client.get(ME, headers={"Cookie": f"slipcase_session={cookie}"})
    assert r.status_code == 401
    assert client.post(LOGOUT, headers={"Origin": LOCAL}).status_code == 401


def test_logout_without_any_session(client: TestClient) -> None:
    r = client.post(LOGOUT)
    assert r.status_code == 401 and "set-cookie" not in r.headers


def test_password_never_reaches_the_session_table(
    client: TestClient, ada: str, db: Database
) -> None:
    from tests.auth_helpers import all_text

    assert FIXTURE_PASSWORD not in all_text(db, ["user_sessions", "audit_events", "users"])


# --------------------------------------------------------------------------- /auth/me


def test_me_for_an_admin_session(
    client: TestClient, ada: str, admin: SeededUser, db: Database
) -> None:
    p1, p2 = insert_person(db, "Zoe"), insert_person(db, "Ben")
    body = client.get(ME).json()
    assert body["actor"] == {"kind": "user", "id": admin.id, "label": "user:ada"}
    assert body["user"]["username"] == "ada" and body["csrf_token"] == ada
    assert body["effective_scopes"] == [
        "catalog:read",
        "catalog:write",
        "activity:read",
        "activity:write",
        "images:write",
        "proposals:write",
        "proposals:approve",
        "admin",
    ]
    assert body["profiles"] == [
        {"person_id": p2, "display_name": "Ben", "permission": "edit"},
        {"person_id": p1, "display_name": "Zoe", "permission": "edit"},
    ]
    assert "agent" not in body


def test_me_for_an_editor_lists_only_granted_profiles(client: TestClient, db: Database) -> None:
    mine, other = insert_person(db, "Ben"), insert_person(db, "Kid")
    insert_person(db, "Hidden")
    uid = insert_user(db, "ben", Role.EDITOR, person_id=mine)
    for pid, perm in ((mine, "edit"), (other, "view")):
        execute(
            db,
            "INSERT INTO user_person_access (user_id, person_id, permission, granted_by_actor) "
            "VALUES (:u, :p, :perm, 'user:ada')",
            u=uid,
            p=pid,
            perm=perm,
        )
    login(client, "ben")
    body = client.get(ME).json()
    assert "admin" not in body["effective_scopes"]
    assert "proposals:approve" not in body["effective_scopes"]
    assert body["profiles"] == [
        {"person_id": mine, "display_name": "Ben", "permission": "edit"},
        {"person_id": other, "display_name": "Kid", "permission": "view"},
    ]


# --------------------------------------------------------------------------- global guarantees


def test_unauthenticated_reads_and_writes_give_401(client: TestClient) -> None:
    assert client.get(ME).json()["error"]["details"] == {"reason": "missing"}
    assert client.get(SETTINGS).status_code == 401
    assert client.patch(SETTINGS, json={"timezone": "Europe/Paris"}).status_code == 401
    assert client.get(TOKENS).status_code == 401
    assert client.post(TOKENS, json={}).status_code == 401
    assert client.get("/openapi.json").status_code == 401


def test_only_the_documented_routes_are_anonymous(client: TestClient, app: FastAPI) -> None:
    seen: set[tuple[str, str]] = set()
    for method, path in _routes(app):
        seen.add((method, path))
        if (method, path) in ANONYMOUS:
            continue
        r = client.request(method, _concrete(path), json={} if method in UNSAFE else None)
        assert r.status_code == 401, f"{method} {path} answered {r.status_code} anonymously"
        assert r.json()["error"]["code"] == "UNAUTHENTICATED"
    assert {("GET", "/api/v1/setup"), ("POST", "/api/v1/auth/login"), ("GET", ME)} <= seen


def test_every_unsafe_cookie_route_requires_the_csrf_token(
    client: TestClient, app: FastAPI, ada: str
) -> None:
    exempt = {("POST", "/api/v1/setup"), ("POST", "/api/v1/auth/login")}
    checked = 0
    for method, path in _routes(app):
        if method not in UNSAFE or (method, path) in exempt:
            continue
        for headers, reason in (
            ({"Origin": LOCAL}, "missing_token"),
            ({"Origin": LOCAL, "X-CSRF-Token": "wrong"}, "mismatch"),
        ):
            r = client.request(method, _concrete(path), json={}, headers=headers)
            assert r.status_code == 403, f"{method} {path}: {r.status_code}"
            assert r.json()["error"] == {
                **r.json()["error"],
                "code": "CSRF_FAILED",
                "details": {"reason": reason},
            }
        checked += 1
    assert checked >= 4  # settings PATCH, logout, agent-token create and revoke at least


def test_settings_patch_with_session_and_csrf(client: TestClient, ada: str) -> None:
    r = client.patch(SETTINGS, json={"timezone": "Europe/Paris"}, headers=csrf_headers(ada))
    assert r.status_code == 200 and r.json()["timezone"]["value"] == "Europe/Paris"
    r = client.patch(SETTINGS, json={"timezone": "UTC"}, headers=csrf_headers("x" * 43))
    assert r.status_code == 403 and r.json()["error"]["details"]["reason"] == "mismatch"


@pytest.mark.parametrize("name", ["access_token", "token"])
def test_token_in_query_string_is_rejected(client: TestClient, name: str) -> None:
    r = client.get(ME, params={name: "slp_abcdefghijkl_" + "a" * 43})
    assert r.status_code == 422
    err = r.json()["error"]
    assert err["details"]["errors"][0] == {
        "loc": ["query", name],
        "code": "token_in_query",
        "message": "Tokens are accepted only in the Authorization header.",
    }
    assert "slp_" not in r.text


# --------------------------------------------------------------------------- origin matrix

BASE = "https://catalog.example.lan"


@pytest.fixture
def configured(tmp_path: Path, migrated_template: Path) -> Iterator[tuple[TestClient, str]]:
    settings = make_settings(tmp_path, base_url=BASE)
    db = create_test_database(settings, migrated_template)
    insert_user(db, "ada", Role.ADMIN)
    app = create_app(settings, web_dir=tmp_path / "web")
    with TestClient(app, base_url=BASE) as c:
        r = login(c, "ada", origin=BASE)
        assert r.status_code == 200 and "Secure" in cookie_attributes(r)
        yield c, r.json()["csrf_token"]
    db.dispose()


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({"Origin": BASE}, 200),
        ({"Origin": "https://evil.example"}, 403),
        ({"Origin": "http://catalog.example.lan"}, 403),  # scheme mismatch
        ({"Origin": "https://catalog.example.lan:8443"}, 403),  # port mismatch
        ({"Origin": "null"}, 403),
        ({"Referer": f"{BASE}/settings"}, 200),
        ({"Referer": "https://evil.example/page"}, 403),
        ({}, 403),
    ],
)
def test_cookie_write_origin_rules_against_the_base_url(
    configured: tuple[TestClient, str], headers: dict[str, str], status: int
) -> None:
    c, csrf = configured
    r = c.patch(
        SETTINGS, json={"timezone": "Europe/Paris"}, headers={**headers, "X-CSRF-Token": csrf}
    )
    assert r.status_code == status, r.text
    if status == 403:
        assert r.json()["error"] == {
            **r.json()["error"],
            "code": "CSRF_FAILED",
            "details": {"reason": "origin"},
        }


def test_foreign_host_rejected_once_configured(configured: tuple[TestClient, str]) -> None:
    c, _ = configured
    r = c.get(ME, headers={"Host": "evil.example"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "HOST_NOT_ALLOWED"


# --------------------------------------------------------------------------- base URL at login


def test_first_admin_login_from_a_lan_origin_derives_the_base_url(
    client: TestClient, admin: SeededUser, db: Database
) -> None:
    lan = {"Host": "192.168.1.20:8080"}
    r = login(client, "ada", origin="http://192.168.1.20:8080", **lan)
    assert r.status_code == 200
    assert r.json()["notice"] == {
        "code": "BASE_URL_DERIVED",
        "base_url": "http://192.168.1.20:8080",
    }
    assert stored_base_url(db) == "http://192.168.1.20:8080"
    rows = audit_rows(db, "settings.base_url_derived")
    assert len(rows) == 1 and rows[0]["actor_label"] == "user:ada"
    assert rows[0]["after"] == {
        "value": "http://192.168.1.20:8080",
        "source_origin": "http://192.168.1.20:8080",
        "source": "login",
    }
    again = login(client, "ada", origin="http://192.168.1.20:8080", **lan)
    assert again.status_code == 200 and again.json()["notice"] is None
    assert len(audit_rows(db, "settings.base_url_derived")) == 1
    assert client.get("/api/v1/version", headers={"Host": "other.lan"}).status_code == 400


@pytest.mark.parametrize(
    ("username", "role", "origin", "status"),
    [
        ("ben", Role.EDITOR, "http://192.168.1.20:8080", 200),  # not an admin
        ("ada", Role.ADMIN, LOCAL, 200),  # loopback Origin
        ("ada", Role.ADMIN, "http://127.0.0.1:8080", 200),
        # Claimed: a name that is not allowed never reaches login, so it can never be pinned
        # as the base URL (a DNS-rebinding name after a setup on localhost).
        ("ada", Role.ADMIN, "http://app.localhost:8080", 400),
        ("ada", Role.ADMIN, "http://evil.example", 400),
        ("ada", Role.ADMIN, None, 200),  # no Origin (scripted)
    ],
)
def test_login_that_never_derives(
    client: TestClient, db: Database, username: str, role: Role, origin: str | None, status: int
) -> None:
    insert_user(db, username, role)
    host = {"Host": origin.split("//", 1)[1]} if origin else {}
    r = login(client, username, origin=origin, **host)
    assert r.status_code == status, r.text
    if status == 200:
        assert r.json()["notice"] is None
    else:
        assert r.json()["error"]["code"] == "HOST_NOT_ALLOWED"
    assert stored_base_url(db) is None and audit_rows(db) == []


def test_login_never_derives_when_base_url_env_is_set(
    tmp_path: Path, migrated_template: Path
) -> None:
    settings = make_settings(tmp_path, allowed_hosts=("nas.lan",), base_url="http://nas.lan:8080")
    db = create_test_database(settings, migrated_template)
    insert_user(db, "ada")
    app = create_app(settings, web_dir=tmp_path / "web")
    with TestClient(app, base_url="http://nas.lan:8080") as c:
        r = login(c, "ada", origin="http://nas.lan:8080")
        assert r.status_code == 200 and r.json()["notice"] is None
    assert stored_base_url(db) is None
    db.dispose()


def test_concurrent_admin_logins_keep_the_first_value(
    db: Database, settings: Settings, admin: SeededUser
) -> None:
    other = insert_user(db, "eve", Role.ADMIN)
    auths = [authenticate(db, "ada", FIXTURE_PASSWORD), authenticate(db, "eve", FIXTURE_PASSWORD)]
    assert all(a is not None for a in auths) and other
    origins = ["http://first.lan", "http://second.lan"]
    barrier = threading.Barrier(2)
    results: list[str | None] = []

    def go(i: int) -> None:
        barrier.wait()
        a = auths[i]
        assert a is not None
        r = complete_login(
            db,
            settings,
            a,
            replace_session_hash=None,
            origin=parse_origin(origins[i]),
            client_ip="192.0.2.1",
            user_agent=None,
            request_id=None,
        )
        assert r is not None
        results.append(r.derived_base_url)

    threads = [threading.Thread(target=go, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    derived = [r for r in results if r is not None]
    assert len(derived) == 1
    assert stored_base_url(db) == derived[0]
    assert len(audit_rows(db, "settings.base_url_derived")) == 1


# --------------------------------------------------------------------------- logging


def test_logs_contain_no_credentials(
    client: TestClient, app: FastAPI, db: Database, caplog: pytest.LogCaptureFixture
) -> None:
    from tests.auth_helpers import SETUP, fresh_code, setup_body

    caplog.set_level(logging.DEBUG)
    code = fresh_code(app)
    r = client.post(SETUP, json=setup_body(code), headers={"Origin": LOCAL})
    csrf = r.json()["csrf_token"]
    cookie = _session_cookie(r)
    r = client.post(
        TOKENS,
        json={"name": "bot", "sponsor_user_id": r.json()["user"]["id"], "scopes": ["catalog:read"]},
        headers=csrf_headers(csrf),
    )
    token = r.json()["token"]
    with TestClient(app, base_url=LOCAL) as anon:
        anon.get(ME, headers={"Authorization": f"Bearer {token}"})
        anon.get(ME, headers={"Authorization": f"Bearer {token[:-1]}x"})
        login(anon, "ada", "correct horse battery wrong")
    formatter = JsonFormatter()
    lines = [formatter.format(rec) for rec in caplog.records]
    text = "\n".join(lines)
    for secret in (token, token[:-1] + "x", csrf, cookie, "correct horse battery"):
        assert secret not in text
    assert code not in "\n".join(
        line
        for rec, line in zip(caplog.records, lines, strict=True)
        if not getattr(rec, "allow_setup_code", False)
    )
    assert "/api/v1/auth/me" in text or "auth" in text  # the access log ran


def test_login_reserves_before_authentication(
    app: FastAPI, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from slipcase.api.v1 import auth
    from slipcase.security.auth import get_auth_state

    state = get_auth_state(app)
    calls = []

    def reject(_db: Database, username: str, _password: str) -> None:
        assert sum(state.pending_checks.values()) == 2  # per-IP and per-user slots
        calls.append(username)

    monkeypatch.setattr(auth, "authenticate", reject)
    for _ in range(5):
        assert login(client, "ben").status_code == 401
    assert login(client, "ben").status_code == 429
    assert calls == ["ben"] * 5


def test_backup_hold_blocks_login_transaction(
    client: TestClient, app: FastAPI, admin: SeededUser, db: Database
) -> None:
    with app.state.maintenance_gate.hold():
        response = login(client, "ada")
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "MAINTENANCE_IN_PROGRESS"
        assert count(db, "user_sessions") == 0
    assert login(client, "ada").status_code == 200
