"""Easier first run: the browser time zone and Open Library lookups chosen at setup.

``POST /api/v1/setup`` takes two optional fields (api-contract §8.3):

* ``timezone``: the browser's IANA zone, validated and stored as the ``timezone`` setting
  unless ``TZ`` sets it (then ignored);
* ``enable_book_lookups`` (default false): switch on the ``openlibrary`` provider exactly as
  Settings → Metadata sources does (``providers.openlibrary.enabled``, audited
  ``settings.updated``). Ignored when ``PROVIDERS_ENABLED`` locks the list; the response's
  ``book_lookups`` says what happened so the done screen can tell the truth.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from accession.db.session import Database
from accession.main import create_app
from tests.auth_helpers import LOCAL, SETUP, audit_rows, fresh_code, setup_body
from tests.factory import count, create_test_database, make_settings


def _stored(db: Database, key: str) -> Any:
    with db.read() as s:
        value = s.execute(
            text("SELECT value FROM app_settings WHERE key = :k"), {"k": key}
        ).scalar_one_or_none()
    return None if value is None else json.loads(value)


@pytest.fixture
def make_client(tmp_path: Path, migrated_template: Path) -> Iterator[Any]:
    opened: list[tuple[TestClient, Database]] = []

    def _make(**overrides: Any) -> tuple[TestClient, Database]:
        root = tmp_path / f"i{len(opened)}"
        settings = make_settings(root, **overrides)
        db = create_test_database(settings, migrated_template)
        client = TestClient(create_app(settings, web_dir=root / "web"), base_url=LOCAL)
        client.__enter__()
        opened.append((client, db))
        return client, db

    yield _make
    for client, db in opened:
        client.__exit__(None, None, None)
        db.dispose()


def _post(client: TestClient, **fields: Any) -> Any:
    code = fresh_code(client.app)  # type: ignore[arg-type]
    return client.post(SETUP, json=setup_body(code, **fields), headers={"Origin": LOCAL})


# --------------------------------------------------------------------------- time zone


def test_browser_timezone_is_stored_and_audited(make_client: Any) -> None:
    client, db = make_client()
    r = _post(client, timezone="Europe/Berlin")
    assert r.status_code == 201
    assert _stored(db, "timezone") == "Europe/Berlin"
    rows = audit_rows(db, "settings.updated")
    assert [(a["entity_id"], a["after"]) for a in rows] == [
        ("timezone", {"value": "Europe/Berlin"})
    ]


def test_settings_show_the_setup_timezone(make_client: Any) -> None:
    client, _db = make_client()
    assert _post(client, timezone="America/Chicago").status_code == 201
    tz = client.get("/api/v1/settings").json()["timezone"]
    assert tz == {
        "value": "America/Chicago",
        "source": "database",
        "read_only": False,
        "env_var": "TZ",
    }


@pytest.mark.parametrize("value", ["Mars/Olympus_Mons", "../etc/passwd", "not a zone"])
def test_unknown_timezone_is_422_and_nothing_is_created(make_client: Any, value: str) -> None:
    client, db = make_client()
    r = _post(client, timezone=value)
    assert r.status_code == 422
    errors = r.json()["error"]["details"]["errors"]
    assert errors[0]["loc"] == ["body", "timezone"] and errors[0]["code"] == "invalid_timezone"
    assert count(db, "users") == 0


@pytest.mark.parametrize("value", [None, ""])
def test_absent_or_empty_timezone_stores_nothing(make_client: Any, value: str | None) -> None:
    client, db = make_client()
    assert _post(client, timezone=value).status_code == 201
    assert _stored(db, "timezone") is None
    assert audit_rows(db, "settings.updated") == []


def test_tz_env_wins_and_the_body_value_is_ignored(make_client: Any) -> None:
    client, db = make_client(tz="Asia/Tokyo")
    # Even a value the server would reject is ignored: TZ decides.
    assert _post(client, timezone="Mars/Olympus_Mons").status_code == 201
    assert _stored(db, "timezone") is None
    assert audit_rows(db, "settings.updated") == []


# --------------------------------------------------------------------------- book lookups


def test_book_lookups_default_off_for_existing_clients(make_client: Any) -> None:
    client, db = make_client()
    r = _post(client)
    assert r.status_code == 201
    assert r.json()["book_lookups"] == {
        "requested": False,
        "enabled": False,
        "read_only": False,
        "offline": False,
    }
    assert _stored(db, "providers.openlibrary.enabled") is None


def test_book_lookups_enable_openlibrary_like_the_settings_switch(make_client: Any) -> None:
    client, db = make_client()
    r = _post(client, enable_book_lookups=True)
    assert r.status_code == 201
    assert r.json()["book_lookups"] == {
        "requested": True,
        "enabled": True,
        "read_only": False,
        "offline": False,
    }
    assert _stored(db, "providers.openlibrary.enabled") is True
    rows = audit_rows(db)
    assert [a["action"] for a in rows] == ["settings.updated", "setup.completed"]
    assert rows[0]["entity_type"] == "app_setting"
    assert rows[0]["entity_id"] == "providers.openlibrary.enabled"
    assert rows[0]["before"] == {"value": None} and rows[0]["after"] == {"value": True}
    assert rows[0]["actor_label"] == "user:ada"
    providers = {p["name"]: p for p in client.get("/api/v1/settings").json()["providers"]}
    assert providers["openlibrary"]["enabled"] is True
    assert providers["openlibrary"]["source"] == "database"
    assert providers["openlibrary"]["usable"] is True
    assert providers["tmdb"]["enabled"] is False


def test_book_lookups_ignored_when_providers_enabled_locks_the_list(make_client: Any) -> None:
    client, db = make_client(providers_enabled=("tmdb",))
    r = _post(client, enable_book_lookups=True)
    assert r.status_code == 201
    assert r.json()["book_lookups"] == {
        "requested": True,
        "enabled": False,
        "read_only": True,
        "offline": False,
    }
    assert _stored(db, "providers.openlibrary.enabled") is None
    assert audit_rows(db, "settings.updated") == []


def test_book_lookups_report_env_enabled_openlibrary(make_client: Any) -> None:
    client, db = make_client(providers_enabled=("openlibrary",))
    r = _post(client)
    assert r.json()["book_lookups"] == {
        "requested": False,
        "enabled": True,
        "read_only": True,
        "offline": False,
    }
    assert _stored(db, "providers.openlibrary.enabled") is None


def test_book_lookups_report_the_offline_kill_switch(make_client: Any) -> None:
    client, db = make_client(providers_offline=True)
    r = _post(client, enable_book_lookups=True)
    assert r.status_code == 201
    # The switch is stored (it takes effect when PROVIDERS_OFFLINE is lifted); offline says no
    # request will leave the server meanwhile.
    assert r.json()["book_lookups"] == {
        "requested": True,
        "enabled": True,
        "read_only": False,
        "offline": True,
    }
    assert _stored(db, "providers.openlibrary.enabled") is True


def test_book_lookups_must_be_a_boolean(make_client: Any) -> None:
    client, db = make_client()
    r = _post(client, enable_book_lookups="yes")
    assert r.status_code == 422
    assert count(db, "users") == 0


def test_failed_setup_changes_no_setting(make_client: Any) -> None:
    client, db = make_client()
    r = client.post(
        SETUP,
        json=setup_body("AAAA-BBBB-CCCC", timezone="Europe/Berlin", enable_book_lookups=True),
        headers={"Origin": LOCAL},
    )
    assert r.status_code == 401
    assert _stored(db, "timezone") is None
    assert _stored(db, "providers.openlibrary.enabled") is None
    assert count(db, "audit_events") == 0
