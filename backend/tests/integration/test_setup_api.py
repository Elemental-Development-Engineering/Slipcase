"""First-run setup (M1-04; D26, security.md §4.1 and §10 M1, api-contract §8.3, ADR-0010)."""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from slipcase.db.session import Database
from slipcase.main import create_app
from tests.auth_helpers import (
    LOCAL,
    ME,
    SETUP,
    SETUP_PASSWORD,
    all_text,
    audit_rows,
    cookie_attributes,
    fresh_code,
    login,
    scalar,
    setup_body,
    stored_base_url,
)
from tests.factory import count, create_test_database, insert_user, make_settings

CODE_RE = r"[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4}"


def _app(tmp_path: Path, template: Path, **overrides: Any) -> tuple[FastAPI, Database]:
    settings = make_settings(tmp_path, **overrides)
    db = create_test_database(settings, template)
    return create_app(settings, web_dir=tmp_path / "web"), db


def _banner_codes(caplog: pytest.LogCaptureFixture) -> list[str]:
    import re

    # One code per banner: it appears twice in it (the code and the /setup#code= link).
    return [
        m
        for r in caplog.records
        if r.name == "slipcase.setup" and getattr(r, "allow_setup_code", False)
        for m in dict.fromkeys(re.findall(CODE_RE, r.getMessage()))
    ]


# --------------------------------------------------------------------------- the code


def test_empty_db_prints_a_code_and_restart_rotates_it(
    tmp_path: Path, migrated_template: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="slipcase.setup")
    app, db = _app(tmp_path, migrated_template)
    with TestClient(app, base_url=LOCAL) as c:
        assert c.get(SETUP).json() == {"setup_required": True}
    first = _banner_codes(caplog)
    assert len(first) == 1
    banner = next(r for r in caplog.records if r.name == "slipcase.setup")
    assert "SETUP CODE" in banner.getMessage().upper()

    app2 = create_app(app.state.settings, web_dir=tmp_path / "web")  # a "restart"
    with TestClient(app2, base_url=LOCAL) as c2:
        second = _banner_codes(caplog)[1:]
        assert len(second) == 1 and second[0] != first[0]
        r = c2.post(SETUP, json=setup_body(first[0]), headers={"Origin": LOCAL})
        assert r.status_code == 401  # the previous boot's code no longer works
        r = c2.post(SETUP, json=setup_body(second[0]), headers={"Origin": LOCAL})
        assert r.status_code == 201
    db.dispose()


def test_no_code_once_a_user_exists(
    tmp_path: Path, migrated_template: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="slipcase.setup")
    app, db = _app(tmp_path, migrated_template)
    insert_user(db, "ada")
    with TestClient(app, base_url=LOCAL) as c:
        assert c.get(SETUP).json() == {"setup_required": False}
    assert _banner_codes(caplog) == []
    db.dispose()


def test_setup_impossible_without_the_code(client: TestClient, db: Database) -> None:
    body = setup_body("x")
    del body["setup_code"]
    assert client.post(SETUP, json=body).status_code == 422
    r = client.post(SETUP, json=setup_body("AAAA-BBBB-CCCC"), headers={"Origin": LOCAL})
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "UNAUTHENTICATED"
    assert r.json()["error"]["details"] == {"reason": "invalid_setup_code"}
    r = client.post(SETUP, json=setup_body(""))
    assert r.status_code == 401
    assert count(db, "users") == 0 and count(db, "people") == 0 and count(db, "audit_events") == 0
    assert "set-cookie" not in r.headers


def test_code_check_uses_the_constant_time_path(
    client: TestClient, app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hmac

    from slipcase.security import setup_code as module

    calls: list[tuple[bytes, bytes]] = []
    real = hmac.compare_digest

    def spy(a: bytes, b: bytes) -> bool:
        calls.append((a, b))
        return real(a, b)

    monkeypatch.setattr(module.hmac, "compare_digest", spy)
    fresh_code(app)
    assert client.post(SETUP, json=setup_body("AAAA-BBBB-CCCC")).status_code == 401
    assert client.post(SETUP, json=setup_body("not a code")).status_code == 401
    assert len(calls) == 2 and all(len(a) == len(b) == 32 for a, b in calls)


def test_setup_throttle_per_client_ip(app: FastAPI, db: Database) -> None:
    with TestClient(app, base_url=LOCAL, client=("192.0.2.10", 1)) as c:
        code = fresh_code(app)
        for _ in range(10):
            assert c.post(SETUP, json=setup_body("AAAA-BBBB-CCCC")).status_code == 401
        r = c.post(SETUP, json=setup_body(code))
        assert r.status_code == 429
        assert r.json()["error"]["code"] == "RATE_LIMITED"
        assert int(r.headers["Retry-After"]) > 0
        assert r.json()["error"]["details"]["retry_after_seconds"] == int(r.headers["Retry-After"])
    with TestClient(app, base_url=LOCAL, client=("192.0.2.11", 1)) as other:
        assert other.post(SETUP, json=setup_body(code)).status_code == 201


def test_concurrent_claims_let_exactly_one_succeed(app: FastAPI, db: Database) -> None:
    with TestClient(app, base_url=LOCAL) as c:
        code = fresh_code(app)
        barrier = threading.Barrier(4)
        results: list[int] = []

        def claim(i: int) -> None:
            barrier.wait()
            r = c.post(SETUP, json=setup_body(code, username=f"admin{i}", display_name=f"A{i}"))
            results.append(r.status_code)

        threads = [threading.Thread(target=claim, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    assert sorted(results).count(201) == 1
    assert all(s in (201, 409) for s in results)
    assert count(db, "users") == 1 and count(db, "people") == 1


def test_after_the_first_user_setup_gives_409(client: TestClient, app: FastAPI) -> None:
    code = fresh_code(app)
    assert client.post(SETUP, json=setup_body(code)).status_code == 201
    # The client now holds the admin's cookie, so the Origin rules for cookie requests apply.
    assert client.post(SETUP, json=setup_body(code, username="eve")).status_code == 403
    r = client.post(
        SETUP, json=setup_body(code, username="eve", display_name="Eve"), headers={"Origin": LOCAL}
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "SETUP_ALREADY_COMPLETE"
    assert not app.state.auth.setup_code.active
    assert client.get(SETUP).json() == {"setup_required": False}


def test_create_admin_elsewhere_closes_setup_even_with_the_right_code(
    client: TestClient, app: FastAPI, db: Database
) -> None:
    code = fresh_code(app)
    insert_user(db, "operator")
    assert client.get(SETUP).json() == {"setup_required": False}
    assert app.state.auth.setup_code.consumed
    r = client.post(SETUP, json=setup_body(code))
    assert r.status_code == 409
    assert not app.state.auth.setup_code.active


# --------------------------------------------------------------------------- success


def test_setup_creates_admin_person_grant_session_and_audit(
    client: TestClient, app: FastAPI, db: Database
) -> None:
    code = fresh_code(app)
    r = client.post(SETUP, json=setup_body(code, username="Ada", display_name=" Ada "))
    assert r.status_code == 201
    body = r.json()
    assert set(body) == {"user", "csrf_token", "session", "notice", "book_lookups", "warnings"}
    user = body["user"]
    assert user["username"] == "ada" and user["display_name"] == "Ada"
    assert user["role"] == "admin" and user["can_review"] is False and user["person_id"]
    assert len(body["csrf_token"]) >= 43
    assert set(body["session"]) == {"idle_expires_at", "absolute_expires_at"}
    assert body["notice"] is None and body["warnings"] == []
    assert r.headers["Location"] == f"/api/v1/users/{user['id']}"
    attrs = cookie_attributes(r)
    assert attrs[0].startswith("slipcase_session=") and len(attrs[0]) > 40
    assert attrs[1:] == ["Path=/", "HttpOnly", "SameSite=Lax"]  # plain http: no Secure

    assert (
        scalar(db, "SELECT person_id FROM users WHERE id = :i", i=user["id"]) == user["person_id"]
    )
    assert (
        scalar(
            db,
            "SELECT permission FROM user_person_access WHERE user_id = :u AND person_id = :p",
            u=user["id"],
            p=user["person_id"],
        )
        == "edit"
    )
    hashed = scalar(db, "SELECT password_hash FROM users WHERE id = :i", i=user["id"])
    assert hashed.startswith("$argon2id$")
    rows = audit_rows(db)
    assert [r["action"] for r in rows] == ["setup.completed"]
    assert rows[0]["actor_label"] == "user:ada" and rows[0]["actor_kind"] == "user"
    # no credential material anywhere in the audit trail or the session row
    leaked = all_text(db, ["audit_events"])
    assert SETUP_PASSWORD not in leaked and body["csrf_token"] not in leaked
    raw_cookie = attrs[0].split("=", 1)[1]
    assert raw_cookie not in all_text(db, ["user_sessions"])

    me = client.get(ME)  # setup logged the admin in
    assert me.status_code == 200 and me.json()["csrf_token"] == body["csrf_token"]
    assert login(client, "ada", SETUP_PASSWORD).status_code == 200


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"password": "too short"}, "password_too_short"),
        ({"username": "ada", "password": "ada"}, "password_too_short"),
        ({"username": "adalovelace1", "password": "AdaLovelace1"}, "password_equals_username"),
        ({"username": "a!"}, "invalid_username"),
        ({"display_name": "  "}, "invalid_display_name"),
    ],
)
def test_account_policy(client: TestClient, app: FastAPI, body: dict[str, str], code: str) -> None:
    r = client.post(SETUP, json=setup_body(fresh_code(app), **body))
    assert r.status_code == 422
    assert code in [e["code"] for e in r.json()["error"]["details"]["errors"]]


def test_secret_route_rejects_idempotency_key_and_query(client: TestClient, app: FastAPI) -> None:
    code = fresh_code(app)
    r = client.post(SETUP, json=setup_body(code), headers={"Idempotency-Key": "k1"})
    assert r.status_code == 422
    assert r.json()["error"]["details"]["errors"][0]["code"] == "idempotency_not_supported"
    r = client.post(SETUP, json=setup_body(code), params={"dry_run": "true"})
    assert r.status_code == 422
    assert r.json()["error"]["details"]["errors"][0]["code"] == "unknown_query_parameter"
    r = client.post(SETUP, json={**setup_body(code), "role": "admin"})
    assert r.status_code == 422  # extra="forbid"


@pytest.mark.parametrize(
    "headers",
    [{"Origin": "null"}, {"Origin": "http://evil.example"}, {"Referer": "http://evil.example/x"}],
)
def test_setup_origin_rules(client: TestClient, app: FastAPI, headers: dict[str, str]) -> None:
    r = client.post(SETUP, json=setup_body(fresh_code(app)), headers=headers)
    assert r.status_code == 403 and r.json()["error"]["details"] == {"reason": "origin"}


# --------------------------------------------------------------------------- base URL


def test_non_loopback_origin_is_stored_and_ends_the_exemption(
    client: TestClient, app: FastAPI, db: Database
) -> None:
    # Before setup: no base URL, so any Host is answered (first-run exemption).
    assert client.get("/api/v1/version", headers={"Host": "nas.lan:8080"}).status_code == 200
    h = {"Host": "nas.lan:8080", "Origin": "http://nas.lan:8080"}
    r = client.post(SETUP, json=setup_body(fresh_code(app)), headers=h)
    assert r.status_code == 201
    assert r.json()["notice"] == {"code": "BASE_URL_DERIVED", "base_url": "http://nas.lan:8080"}
    assert stored_base_url(db) == "http://nas.lan:8080"
    derived = audit_rows(db, "settings.base_url_derived")
    assert len(derived) == 1 and derived[0]["after"]["source_origin"] == "http://nas.lan:8080"
    # The Host allowlist now applies on the very next request.
    assert client.get("/api/v1/version", headers={"Host": "other.lan"}).status_code == 400
    assert client.get("/api/v1/version", headers={"Host": "nas.lan:8080"}).status_code == 200
    assert client.get("/api/v1/version").status_code == 200  # loopback stays allowlisted


def test_loopback_origin_derives_nothing(client: TestClient, app: FastAPI, db: Database) -> None:
    r = client.post(SETUP, json=setup_body(fresh_code(app)), headers={"Origin": LOCAL})
    assert r.status_code == 201 and r.json()["notice"] is None
    assert stored_base_url(db) is None
    assert audit_rows(db, "settings.base_url_derived") == []
    # The exemption still ends with the claim: a name is refused until it is allowed (a
    # rebinding page cannot guess passwords or pin its name), private IP literals still answer.
    assert client.get("/api/v1/version", headers={"Host": "nas.lan"}).status_code == 400
    assert client.get("/api/v1/version", headers={"Host": "192.168.1.20:8080"}).status_code == 200


def test_scripted_setup_without_origin_derives_nothing(
    client: TestClient, app: FastAPI, db: Database
) -> None:
    r = client.post(SETUP, json=setup_body(fresh_code(app)))
    assert r.status_code == 201 and stored_base_url(db) is None


def test_explicit_base_url_matching_the_origin(
    client: TestClient, app: FastAPI, db: Database
) -> None:
    h = {"Host": "nas.lan:8080", "Origin": "http://nas.lan:8080"}
    body = setup_body(fresh_code(app), base_url="HTTP://NAS.lan:8080/")
    r = client.post(SETUP, json=body, headers=h)
    assert r.status_code == 201
    assert stored_base_url(db) == "http://nas.lan:8080"
    assert [a["action"] for a in audit_rows(db)] == ["settings.updated", "setup.completed"]


@pytest.mark.parametrize(
    "base_url",
    ["https://nas.lan:8080", "http://other.lan:8080", "http://nas.lan:9090"],
    ids=["scheme", "host", "port"],
)
def test_explicit_base_url_mismatch_needs_confirmation(
    client: TestClient, app: FastAPI, db: Database, base_url: str
) -> None:
    code = fresh_code(app)
    h = {"Host": "nas.lan:8080", "Origin": "http://nas.lan:8080"}
    r = client.post(SETUP, json=setup_body(code, base_url=base_url), headers=h)
    assert r.status_code == 422
    err = r.json()["error"]
    assert err["details"]["reason"] == "base_url_origin_mismatch"
    assert err["details"]["errors"][0]["loc"] == ["body", "base_url"]
    assert count(db, "users") == 0 and stored_base_url(db) is None
    r = client.post(
        SETUP, json=setup_body(code, base_url=base_url, confirm_origin_change=True), headers=h
    )
    assert r.status_code == 201 and stored_base_url(db) == base_url


def test_referer_is_the_reference_origin_without_origin(client: TestClient, app: FastAPI) -> None:
    h = {"Host": "nas.lan", "Referer": "http://nas.lan/setup"}
    r = client.post(SETUP, json=setup_body(fresh_code(app), base_url="http://x.lan"), headers=h)
    assert r.status_code == 422


def test_explicit_base_url_from_a_non_browser_client_skips_the_guard(
    client: TestClient, app: FastAPI, db: Database
) -> None:
    body = setup_body(fresh_code(app), base_url="https://catalog.example.lan")
    assert client.post(SETUP, json=body).status_code == 201
    assert stored_base_url(db) == "https://catalog.example.lan"


def test_invalid_base_url(client: TestClient, app: FastAPI) -> None:
    r = client.post(SETUP, json=setup_body(fresh_code(app), base_url="ftp://x"))
    assert r.status_code == 422
    assert r.json()["error"]["details"]["errors"][0]["code"] == "invalid_base_url"


@pytest.fixture
def env_base_url(tmp_path: Path, migrated_template: Path) -> Iterator[tuple[TestClient, Database]]:
    app, db = _app(tmp_path, migrated_template, base_url="https://catalog.example.lan")
    with TestClient(app, base_url="https://catalog.example.lan") as c:
        yield c, db
    db.dispose()


def test_body_base_url_ignored_when_env_is_set(env_base_url: tuple[TestClient, Database]) -> None:
    c, db = env_base_url
    h = {"Origin": "https://catalog.example.lan"}
    body = setup_body(fresh_code(c.app), base_url="https://elsewhere.lan")  # type: ignore[arg-type]
    r = c.post(SETUP, json=body, headers=h)
    assert r.status_code == 201 and r.json()["notice"] is None
    assert stored_base_url(db) is None
    assert "Secure" in cookie_attributes(r)  # effective base URL is https


def test_setup_through_a_tls_terminating_proxy(tmp_path: Path, migrated_template: Path) -> None:
    app, db = _app(tmp_path, migrated_template, trusted_proxies=("10.0.0.0/8",))
    with TestClient(app, base_url="http://catalog.lan", client=("10.0.0.2", 1)) as c:
        h = {
            "Origin": "https://catalog.lan",
            "X-Forwarded-For": "192.168.1.20",
            "X-Forwarded-Proto": "https",
        }
        r = c.post(SETUP, json=setup_body(fresh_code(app)), headers=h)
        assert r.status_code == 201
        assert stored_base_url(db) == "https://catalog.lan"
        assert "Secure" in cookie_attributes(r)
        session_ip = scalar(db, "SELECT client_ip FROM user_sessions")
        assert session_ip == "192.168.1.20"
    db.dispose()


def test_forwarded_headers_ignored_from_untrusted_peer(
    tmp_path: Path, migrated_template: Path
) -> None:
    app, db = _app(tmp_path, migrated_template)
    with TestClient(app, base_url="http://catalog.lan", client=("10.0.0.2", 1)) as c:
        h = {"Origin": "http://catalog.lan", "X-Forwarded-Proto": "https"}
        r = c.post(SETUP, json=setup_body(fresh_code(app)), headers=h)
        assert r.status_code == 201 and "Secure" not in cookie_attributes(r)
    db.dispose()


def test_setup_needs_a_migrated_schema(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, auto_migrate=False)
    app = create_app(settings, web_dir=tmp_path / "web")
    with TestClient(app, base_url=LOCAL) as c:
        r = c.post(SETUP, json=setup_body("AAAA-BBBB-CCCC"))
        assert r.status_code == 503 and r.json()["error"]["code"] == "SCHEMA_NOT_READY"
        assert not app.state.auth.setup_code.issued
