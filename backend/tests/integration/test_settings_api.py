"""``GET/PATCH /api/v1/settings`` (M1-10, api-contract §7, ADR-0010 "Base URL derivation")."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from accession.db.session import Database
from accession.main import create_app
from accession.security.actor import Actor, StaticActorResolver, set_actor_resolver
from tests.conftest import SeededUser, SetActor
from tests.factory import agent_actor, create_test_database, make_settings

URL = "/api/v1/settings"


def _audit(db: Database) -> list[dict[str, Any]]:
    with db.read() as s:
        rows = s.execute(
            text(
                "SELECT action, entity_type, entity_id, actor_label, actor_kind, after "
                "FROM audit_events ORDER BY seq"
            )
        )
        return [dict(r._mapping) for r in rows]


def _stored(db: Database, key: str) -> str | None:
    with db.read() as s:
        value = s.execute(text("SELECT value FROM app_settings WHERE key = :k"), {"k": key})
        return value.scalar_one_or_none()


# --------------------------------------------------------------------------- auth


def test_requires_authentication(client: TestClient) -> None:
    assert client.get(URL).status_code == 401
    r = client.patch(URL, json={"timezone": "Europe/Paris"}, params={"bogus": "1"})
    assert r.status_code == 401  # auth is checked before query/body validation


def test_requires_admin_scope(client: TestClient, set_actor: SetActor, editor: SeededUser) -> None:
    set_actor(editor.actor)
    r = client.get(URL)
    assert r.status_code == 403 and r.json()["error"]["code"] == "INSUFFICIENT_SCOPE"
    assert client.patch(URL, json={"timezone": "Europe/Paris"}).status_code == 403


def test_agents_cannot_hold_admin(
    client: TestClient, set_actor: SetActor, admin: SeededUser
) -> None:
    set_actor(agent_actor(admin.id, admin.username, sponsor_role="admin"))
    assert client.get(URL).status_code == 403


# --------------------------------------------------------------------------- view


def test_first_run_view(client: TestClient, set_actor: SetActor, admin: SeededUser) -> None:
    set_actor(admin.actor)
    body = client.get(URL).json()
    assert body["first_run_exemption"] is False  # claimed: the exemption is over
    assert body["base_url"] == {
        "value": None,
        "source": "unset",
        "read_only": False,
        "env_var": "BASE_URL",
    }
    assert body["timezone"]["source"] == "default" and body["timezone"]["value"] == "UTC"
    assert body["mcp_enabled"] == {
        "value": False,
        "source": "default",
        "read_only": False,
        "env_var": "MCP_ENABLED",
    }


@pytest.fixture
def env_client(tmp_path: Path, migrated_template: Path, admin_actor: Actor) -> Iterator[TestClient]:
    settings = make_settings(
        tmp_path / "env", base_url="https://catalog.lan", tz="Europe/Berlin", mcp_enabled=True
    )
    db = create_test_database(settings, migrated_template)
    app = create_app(settings, web_dir=tmp_path / "web")
    set_actor_resolver(app, StaticActorResolver(admin_actor))
    with TestClient(app, base_url="http://localhost:8080") as c:
        yield c
    db.dispose()


@pytest.fixture
def admin_actor(admin: SeededUser) -> Actor:
    return admin.actor


def test_env_values_are_read_only(env_client: TestClient) -> None:
    body = env_client.get(URL).json()
    assert body["base_url"]["source"] == "env" and body["base_url"]["read_only"] is True
    assert body["timezone"] == {
        "value": "Europe/Berlin",
        "source": "env",
        "read_only": True,
        "env_var": "TZ",
    }
    assert body["mcp_enabled"]["read_only"] is True
    assert body["first_run_exemption"] is False
    r = env_client.patch(URL, json={"base_url": "https://other.lan", "timezone": "UTC"})
    assert r.status_code == 422
    codes = {tuple(e["loc"]): e["code"] for e in r.json()["error"]["details"]["errors"]}
    assert codes == {
        ("body", "base_url"): "setting_read_only",
        ("body", "timezone"): "setting_read_only",
    }
    r = env_client.patch(URL, json={"mcp_enabled": False})
    assert r.status_code == 422
    assert r.json()["error"]["details"]["errors"][0]["code"] == "setting_read_only"


# --------------------------------------------------------------------------- PATCH


def test_patch_stores_normalized_values_and_audits(
    client: TestClient, set_actor: SetActor, admin: SeededUser, db: Database
) -> None:
    set_actor(admin.actor)
    r = client.patch(URL, json={"base_url": "HTTPS://Catalog.LAN:443/", "timezone": "Europe/Paris"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["base_url"] == {
        "value": "https://catalog.lan",
        "source": "database",
        "read_only": False,
        "env_var": "BASE_URL",
    }
    assert body["timezone"]["value"] == "Europe/Paris" and body["first_run_exemption"] is False
    assert body["warnings"] == []
    assert _stored(db, "base_url") == '"https://catalog.lan"'
    audit = _audit(db)
    assert [(a["action"], a["entity_type"], a["entity_id"]) for a in audit] == [
        ("settings.updated", "app_setting", "base_url"),
        ("settings.updated", "app_setting", "timezone"),
    ]
    assert all(a["actor_label"] == "user:ada" and a["actor_kind"] == "user" for a in audit)


def test_allowlist_applies_after_patch(
    client: TestClient, set_actor: SetActor, admin: SeededUser
) -> None:
    set_actor(admin.actor)
    # Claimed: names need the allowlist even before a base URL exists.
    assert client.get("/api/v1/version", headers={"Host": "catalog.lan"}).status_code == 400
    assert client.patch(URL, json={"base_url": "https://catalog.lan"}).status_code == 200
    assert client.get("/api/v1/version", headers={"Host": "elsewhere.lan"}).status_code == 400
    assert client.get("/api/v1/version", headers={"Host": "catalog.lan"}).status_code == 200


@pytest.mark.parametrize(
    ("patch", "loc", "code"),
    [
        ({"base_url": None}, "base_url", "base_url_required"),
        ({"base_url": "ftp://catalog.lan"}, "base_url", "invalid_base_url"),
        ({"base_url": "not a url"}, "base_url", "invalid_base_url"),
        ({"base_url": "https://catalog.lan/accession"}, "base_url", "invalid_base_url"),
        ({"timezone": "Mars/Olympus"}, "timezone", "invalid_timezone"),
        ({"timezone": None}, "timezone", "invalid_timezone"),
    ],
)
def test_patch_validation(
    client: TestClient,
    set_actor: SetActor,
    admin: SeededUser,
    db: Database,
    patch: dict[str, Any],
    loc: str,
    code: str,
) -> None:
    set_actor(admin.actor)
    r = client.patch(URL, json=patch)
    assert r.status_code == 422
    err = r.json()["error"]
    assert err["code"] == "VALIDATION_FAILED"
    assert {(tuple(e["loc"]), e["code"]) for e in err["details"]["errors"]} == {
        (("body", loc), code)
    }
    assert _audit(db) == []


def test_empty_patch_is_nothing_to_do(
    client: TestClient, set_actor: SetActor, admin: SeededUser
) -> None:
    set_actor(admin.actor)
    r = client.patch(URL, json={})
    assert r.status_code == 422 and r.json()["error"]["details"]["reason"] == "nothing_to_do"


def test_unknown_field_and_query_are_rejected(
    client: TestClient, set_actor: SetActor, admin: SeededUser
) -> None:
    set_actor(admin.actor)
    r = client.patch(URL, json={"ai_enabled": True})  # M7; not patchable yet
    assert r.status_code == 422
    assert r.json()["error"]["details"]["errors"][0]["loc"] == ["body", "ai_enabled"]
    r = client.patch(URL, json={"timezone": "UTC"}, params={"force": "true"})
    assert r.status_code == 422
    r = client.patch(URL, json={"timezone": "UTC"}, params={"dry_run": "yes"})
    assert r.status_code == 422


# --------------------------------------------------------------------------- origin guard


@pytest.mark.parametrize(
    ("headers", "body", "expected"),
    [
        # Browser on the same origin: saved.
        ({"Origin": "http://localhost:8080"}, {"base_url": "http://localhost:8080"}, 200),
        # Different scheme/host/port than the address in use: needs confirmation.
        ({"Origin": "http://localhost:8080"}, {"base_url": "https://localhost:8080"}, 422),
        ({"Origin": "http://localhost:8080"}, {"base_url": "http://catalog.lan:8080"}, 422),
        ({"Origin": "http://localhost:8080"}, {"base_url": "http://localhost:9090"}, 422),
        (
            {"Origin": "http://localhost:8080"},
            {"base_url": "https://catalog.lan", "confirm_origin_change": True},
            200,
        ),
        # Referer is the fallback reference origin.
        ({"Referer": "http://localhost:8080/settings"}, {"base_url": "https://catalog.lan"}, 422),
        # Non-browser client (no Origin, no Referer): guard skipped.
        ({}, {"base_url": "https://catalog.lan"}, 200),
    ],
)
def test_origin_change_guard(
    client: TestClient,
    set_actor: SetActor,
    admin: SeededUser,
    headers: dict[str, str],
    body: dict[str, Any],
    expected: int,
) -> None:
    set_actor(admin.actor)
    r = client.patch(URL, json=body, headers=headers)
    assert r.status_code == expected, r.text
    if expected == 422:
        err = r.json()["error"]
        assert err["details"]["reason"] == "base_url_origin_mismatch"
        assert err["details"]["errors"][0]["code"] == "base_url_origin_mismatch"


# --------------------------------------------------------------------------- pipeline features


def test_dry_run_does_not_persist(
    client: TestClient, set_actor: SetActor, admin: SeededUser, db: Database
) -> None:
    set_actor(admin.actor)
    r = client.patch(URL, json={"timezone": "Asia/Tokyo"}, params={"dry_run": "true"})
    assert r.status_code == 200
    body = r.json()
    assert body["dry_run"] is True and body["requires_review"] is False and body["review"] is None
    assert body["timezone"]["value"] == "Asia/Tokyo"
    assert _stored(db, "timezone") is None and _audit(db) == []


def test_idempotent_replay_and_mismatch(
    client: TestClient, set_actor: SetActor, admin: SeededUser, db: Database
) -> None:
    set_actor(admin.actor)
    key = {"Idempotency-Key": "settings-key-0001"}
    first = client.patch(URL, json={"timezone": "Asia/Tokyo"}, headers=key)
    again = client.patch(URL, json={"timezone": "Asia/Tokyo"}, headers=key)
    assert first.status_code == again.status_code == 200
    assert again.headers["idempotent-replayed"] == "true"
    assert again.json() == first.json()
    assert len(_audit(db)) == 1
    other = client.patch(URL, json={"timezone": "Europe/Rome"}, headers=key)
    assert other.status_code == 409 and other.json()["error"]["code"] == "IDEMPOTENCY_MISMATCH"


# --------------------------------------------------------------------------- mcp_enabled (M2)


def test_mcp_enabled_is_patchable_and_audited(
    client: TestClient, set_actor: SetActor, admin: SeededUser, db: Database
) -> None:
    set_actor(admin.actor)
    assert client.get(URL).json()["mcp_enabled"] == {
        "value": False,
        "source": "default",
        "read_only": False,
        "env_var": "MCP_ENABLED",
    }
    r = client.patch(URL, json={"mcp_enabled": True})
    assert r.status_code == 200, r.text
    assert r.json()["mcp_enabled"] == {
        "value": True,
        "source": "database",
        "read_only": False,
        "env_var": "MCP_ENABLED",
    }
    assert _stored(db, "mcp_enabled") == "true"
    assert [(a["action"], a["entity_id"]) for a in _audit(db)] == [
        ("settings.updated", "mcp_enabled")
    ]


@pytest.mark.parametrize("value", [None, "true", 1])
def test_mcp_enabled_takes_only_a_json_boolean(
    client: TestClient, set_actor: SetActor, admin: SeededUser, db: Database, value: Any
) -> None:
    set_actor(admin.actor)
    r = client.patch(URL, json={"mcp_enabled": value})
    assert r.status_code == 422
    assert r.json()["error"]["details"]["errors"][0]["loc"] == ["body", "mcp_enabled"]
    assert _audit(db) == []


# --------------------------------------------------------------------------- providers (M4)


def _provider(body: dict[str, Any], name: str) -> dict[str, Any]:
    (entry,) = [p for p in body["providers"] if p["name"] == name]
    return entry


def test_providers_are_listed_off_by_default_with_attribution(
    client: TestClient, set_actor: SetActor, admin: SeededUser
) -> None:
    set_actor(admin.actor)
    body = client.get(URL).json()
    assert [p["name"] for p in body["providers"]] == ["openlibrary", "tmdb"]
    ol, tmdb = body["providers"]
    assert ol == {
        "name": "openlibrary",
        "display_name": "Open Library",
        "media_types": ["BOOK"],
        "enabled": False,
        "source": "default",
        "read_only": False,
        "env_var": "PROVIDERS_ENABLED",
        "credentials_required": False,
        "credentials_env": None,
        "credentials_configured": True,
        "credentials_source": None,
        "usable": False,
        "reason": "not_enabled",
        "attribution": "Data from Open Library (openlibrary.org)",
        "terms_url": "https://openlibrary.org/developers/api",
    }
    assert tmdb["credentials_required"] is True and tmdb["credentials_configured"] is False
    assert tmdb["credentials_source"] is None
    assert tmdb["credentials_env"] == "TMDB_API_KEY"
    assert "not endorsed or certified by TMDB" in tmdb["attribution"]
    assert tmdb["terms_url"].startswith("https://www.themoviedb.org/")


def test_patch_enables_providers_audited_and_reports_missing_credentials(
    client: TestClient, set_actor: SetActor, admin: SeededUser, db: Database
) -> None:
    set_actor(admin.actor)
    r = client.patch(
        URL, json={"providers": {"openlibrary": {"enabled": True}, "tmdb": {"enabled": True}}}
    )
    assert r.status_code == 200, r.text
    ol, tmdb = _provider(r.json(), "openlibrary"), _provider(r.json(), "tmdb")
    assert (ol["enabled"], ol["source"], ol["usable"], ol["reason"]) == (
        True,
        "database",
        True,
        None,
    )
    assert (tmdb["enabled"], tmdb["usable"], tmdb["reason"]) == (True, False, "missing_credentials")
    assert _stored(db, "providers.openlibrary.enabled") == "true"
    assert sorted((a["action"], a["entity_id"]) for a in _audit(db)) == [
        ("settings.updated", "providers.openlibrary.enabled"),
        ("settings.updated", "providers.tmdb.enabled"),
    ]
    assert _provider(client.get(URL).json(), "openlibrary")["usable"] is True
    off = client.patch(URL, json={"providers": {"openlibrary": {"enabled": False}}}).json()
    assert _provider(off, "openlibrary")["enabled"] is False
    assert _provider(off, "tmdb")["enabled"] is True  # merge-patch: others untouched


def test_the_stored_switch_is_what_the_provider_service_uses(
    client: TestClient, app: Any, set_actor: SetActor, admin: SeededUser
) -> None:
    set_actor(admin.actor)
    service = app.state.providers
    assert service.enabled() == []
    client.patch(URL, json={"providers": {"openlibrary": {"enabled": True}}})
    assert [a.policy.name for a in service.enabled()] == ["openlibrary"]


def test_provider_patch_rejects_unknown_names_and_non_booleans(
    client: TestClient, set_actor: SetActor, admin: SeededUser, db: Database
) -> None:
    set_actor(admin.actor)
    r = client.patch(URL, json={"providers": {"nope": {"enabled": True}}})
    assert r.status_code == 422
    error = r.json()["error"]["details"]["errors"][0]
    assert error["code"] == "unknown_provider"
    assert error["loc"] == ["body", "providers", "nope", "enabled"]
    for bad in (
        {"enabled": None},
        {"enabled": "true"},
        {"enabled": 1},
        {},
        {"enabled": True, "x": 1},
    ):
        assert client.patch(URL, json={"providers": {"tmdb": bad}}).status_code == 422
    assert client.patch(URL, json={"providers": None}).status_code == 422
    assert _audit(db) == []


def test_providers_env_locks_the_switches(
    tmp_path: Path, migrated_template: Path, admin_actor: Actor
) -> None:
    settings = make_settings(
        tmp_path / "env",
        providers_enabled=("tmdb",),
        tmdb_api_key="0123456789abcdef0123456789abcdef",
    )
    db = create_test_database(settings, migrated_template)
    app = create_app(settings, web_dir=tmp_path / "web")
    set_actor_resolver(app, StaticActorResolver(admin_actor))
    with TestClient(app, base_url="http://localhost:8080") as c:
        response = c.get(URL)
        assert "0123456789abcdef" not in response.text  # the key is never shown
        tmdb, ol = _provider(response.json(), "tmdb"), _provider(response.json(), "openlibrary")
        assert (tmdb["enabled"], tmdb["source"], tmdb["read_only"], tmdb["usable"]) == (
            True,
            "env",
            True,
            True,
        )
        assert tmdb["credentials_configured"] is True and ol["enabled"] is False
        r = c.patch(URL, json={"providers": {"openlibrary": {"enabled": True}}})
        assert r.status_code == 422
        assert r.json()["error"]["details"]["errors"][0]["code"] == "setting_read_only"
    db.dispose()


def test_provider_patch_dry_run_changes_nothing(
    client: TestClient, set_actor: SetActor, admin: SeededUser, db: Database
) -> None:
    set_actor(admin.actor)
    r = client.patch(
        URL, json={"providers": {"openlibrary": {"enabled": True}}}, params={"dry_run": "true"}
    )
    assert r.status_code == 200 and r.json()["dry_run"] is True
    assert _provider(r.json(), "openlibrary")["enabled"] is True
    assert _stored(db, "providers.openlibrary.enabled") is None


# --------------------------------------------------------------------------- Other addresses


def test_allowed_hosts_view_default(
    client: TestClient, set_actor: SetActor, admin: SeededUser
) -> None:
    set_actor(admin.actor)
    assert client.get(URL).json()["allowed_hosts"] == {
        "value": [],
        "source": "default",
        "env_value": [],
        "env_var": "ALLOWED_HOSTS",
        "https_hosts": [],
    }


def test_allowed_hosts_patch_stores_normalized_list_and_audits(
    client: TestClient, set_actor: SetActor, admin: SeededUser, db: Database
) -> None:
    set_actor(admin.actor)
    hosts = ["Books.Home.Arpa.", "books.home.arpa", "x.tail1234.ts.net", "2001:db8::1"]
    r = client.patch(URL, json={"allowed_hosts": hosts})
    assert r.status_code == 200, r.text
    expected = ["books.home.arpa", "x.tail1234.ts.net", "[2001:db8::1]"]
    assert r.json()["allowed_hosts"] == {
        "value": expected,
        "source": "database",
        "env_value": [],
        "env_var": "ALLOWED_HOSTS",
        "https_hosts": [],
    }
    assert client.get(URL).json()["allowed_hosts"]["value"] == expected
    audit = _audit(db)
    assert [(a["action"], a["entity_type"], a["entity_id"]) for a in audit] == [
        ("settings.updated", "app_setting", "allowed_hosts")
    ]
    # Clearing the list is a change too.
    r = client.patch(URL, json={"allowed_hosts": []})
    assert r.status_code == 200 and r.json()["allowed_hosts"]["value"] == []
    assert _stored(db, "allowed_hosts") == "[]"


def test_allowed_hosts_apply_on_the_next_request(
    client: TestClient, set_actor: SetActor, admin: SeededUser
) -> None:
    set_actor(admin.actor)
    assert client.patch(URL, json={"base_url": "https://catalog.lan"}).status_code == 200
    assert client.get("/api/v1/version", headers={"Host": "books.lan"}).status_code == 400
    assert client.patch(URL, json={"allowed_hosts": ["books.lan"]}).status_code == 200
    assert client.get("/api/v1/version", headers={"Host": "books.lan:8090"}).status_code == 200
    assert client.patch(URL, json={"allowed_hosts": []}).status_code == 200
    assert client.get("/api/v1/version", headers={"Host": "books.lan"}).status_code == 400


@pytest.mark.parametrize(
    ("hosts", "bad_index"),
    [
        (["https://books.lan"], 0),
        (["ok.lan", "books.lan/x"], 1),
        (["books.lan:8090"], 0),
        (["*.lan"], 0),
        (["user@books.lan"], 0),
        ([""], 0),
        (["café.lan"], 0),
        (["192.168.000.9"], 0),
        (["0xc0a80009"], 0),
        (["[fe80::1%eth0]"], 0),
    ],
)
def test_allowed_hosts_validation(
    client: TestClient,
    set_actor: SetActor,
    admin: SeededUser,
    db: Database,
    hosts: list[str],
    bad_index: int,
) -> None:
    set_actor(admin.actor)
    r = client.patch(URL, json={"allowed_hosts": hosts})
    assert r.status_code == 422, r.text
    errors = r.json()["error"]["details"]["errors"]
    assert [(tuple(e["loc"]), e["code"]) for e in errors] == [
        (("body", "allowed_hosts", bad_index), "invalid_host")
    ]
    assert errors[0]["message"]  # a sentence a person can act on
    assert _audit(db) == [] and _stored(db, "allowed_hosts") is None


@pytest.mark.parametrize(
    "value",
    [None, "books.lan", [7], ["a" * 254], [f"h{i}.lan" for i in range(33)]],
)
def test_allowed_hosts_shape_limits(
    client: TestClient, set_actor: SetActor, admin: SeededUser, db: Database, value: object
) -> None:
    set_actor(admin.actor)
    r = client.patch(URL, json={"allowed_hosts": value})
    assert r.status_code == 422, r.text
    assert r.json()["error"]["code"] == "VALIDATION_FAILED"
    assert _stored(db, "allowed_hosts") is None


def test_allowed_hosts_requires_admin(
    client: TestClient, set_actor: SetActor, editor: SeededUser
) -> None:
    set_actor(editor.actor)
    assert client.patch(URL, json={"allowed_hosts": ["books.lan"]}).status_code == 403


def test_env_allowed_hosts_are_shown_read_only_and_merged(
    tmp_path: Path, migrated_template: Path, admin_actor: Actor
) -> None:
    settings = make_settings(
        tmp_path / "env", base_url="https://catalog.lan", allowed_hosts=("nas.lan",)
    )
    db = create_test_database(settings, migrated_template)
    app = create_app(settings, web_dir=tmp_path / "web")
    set_actor_resolver(app, StaticActorResolver(admin_actor))
    with TestClient(app, base_url="http://localhost:8080") as c:
        assert c.get(URL).json()["allowed_hosts"]["env_value"] == ["nas.lan"]
        r = c.patch(URL, json={"allowed_hosts": ["books.lan"]})
        assert r.status_code == 200, r.text
        assert r.json()["allowed_hosts"] == {
            "value": ["books.lan"],
            "source": "database",
            "env_value": ["nas.lan"],
            "env_var": "ALLOWED_HOSTS",
            "https_hosts": [],
        }
        for host in ("nas.lan", "books.lan", "catalog.lan"):
            assert c.get("/api/v1/version", headers={"Host": host}).status_code == 200
    db.dispose()


def test_https_hosts_names_are_shown_read_only_because_they_are_always_allowed(
    tmp_path: Path, migrated_template: Path, admin_actor: Actor
) -> None:
    """The valid HTTPS_HOSTS entries are accepted addresses (security.md §5), so the page can list
    them and knows that removing the same name from Other addresses locks nobody out. An entry the
    certificate leaves out is not accepted, so it is not shown."""
    settings = make_settings(
        tmp_path / "env",
        base_url="https://catalog.lan",
        https_hosts=("Box.Tail1234.ts.net", "*.lan"),
    )
    db = create_test_database(settings, migrated_template)
    app = create_app(settings, web_dir=tmp_path / "web")
    set_actor_resolver(app, StaticActorResolver(admin_actor))
    with TestClient(app, base_url="http://localhost:8080") as c:
        view = c.get(URL).json()["allowed_hosts"]
        assert view["https_hosts"] == ["box.tail1234.ts.net"]
        assert view["env_value"] == [] and view["value"] == []
        headers = {"Host": "box.tail1234.ts.net"}
        assert c.get("/api/v1/version", headers=headers).status_code == 200
    db.dispose()
