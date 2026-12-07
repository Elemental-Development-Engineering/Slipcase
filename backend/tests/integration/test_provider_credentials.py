"""A TMDB key entered in Settings (``PUT/DELETE /api/v1/settings/providers/{name}/credential``).

The key is stored in ``$DATA_DIR/secrets/tmdb_api_key`` (0600, never in the database), used by
the provider from the next call, never returned, logged, audited, exported or backed up.
``TMDB_API_KEY`` in the environment wins and makes it read-only.
"""

from __future__ import annotations

import json
import logging
import stat
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from slipcase.admin import cli
from slipcase.config import Settings
from slipcase.db.session import Database
from slipcase.log import JsonFormatter
from slipcase.main import create_app
from slipcase.providers import ProviderPolicy, ProviderService, install_provider_service
from slipcase.providers.context import ProviderContext
from slipcase.providers.http import OutboundClient
from slipcase.providers.mock import MOCK_ADDRESS
from slipcase.security.actor import StaticActorResolver, set_actor_resolver
from slipcase.services.app_settings import credentials_configured
from slipcase.services.portability.archive import create_backup
from slipcase.services.portability.gate import MaintenanceGate
from slipcase.services.provider_credentials import resolve_credential, stored_credential
from tests.auth_helpers import all_text, audit_rows
from tests.conftest import SeededUser, SetActor
from tests.factory import create_test_database, make_settings

SETTINGS = "/api/v1/settings"
TMDB = "/api/v1/settings/providers/tmdb/credential"
V3 = "0123456789abcdef0123456789abcdef"
V3_OTHER = "fedcba9876543210fedcba9876543210"
V4 = "eyJhbGciOiJIUzI1NiJ9.eyJhdWQiOiIwMTIzNDU2Nzg5YWJjZGVmIn0.c2lnbmF0dXJlLXZhbHVlLWhlcmU"


def _tmdb(body: dict[str, Any]) -> dict[str, Any]:
    (entry,) = [p for p in body["providers"] if p["name"] == "tmdb"]
    return entry


def _policy(app: FastAPI, name: str) -> ProviderPolicy:
    adapter = app.state.providers.registry.get(name)
    assert adapter is not None
    return adapter.policy  # type: ignore[no-any-return]


@dataclass
class FakeTmdb:
    """TMDB's API as the key check sees it: ``GET /3/configuration`` answers 200 for a key it
    issued (v3 ``api_key`` query parameter or v4 ``Authorization: Bearer``) and 401 with TMDB's
    own error body for any other. ``down`` makes every request fail to connect."""

    valid: set[str] = field(default_factory=lambda: {V3, V3_OTHER, V4})
    down: bool = False
    status: int | None = None
    retry_after: str | None = None
    requests: list[httpx.Request] = field(default_factory=list)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.down:
            raise httpx.ConnectError("connection refused", request=request)
        if self.status is not None:
            headers = {"retry-after": self.retry_after} if self.retry_after else {}
            return httpx.Response(self.status, headers=headers)
        bearer = request.headers.get("authorization", "")
        key = bearer.removeprefix("Bearer ") if bearer else request.url.params.get("api_key", "")
        if key.lower() in {v.lower() for v in self.valid}:
            if request.url.path == "/3/configuration":
                return httpx.Response(200, json={"images": {}, "change_keys": []})
            return httpx.Response(404, json={"status_code": 34, "success": False})
        return httpx.Response(
            401,
            json={
                "status_code": 7,
                "status_message": "Invalid API key: You must be granted a valid key.",
                "success": False,
            },
        )


@pytest.fixture(autouse=True)
def tmdb_api(app: FastAPI, db: Database) -> FakeTmdb:
    fake = FakeTmdb()
    current = app.state.providers
    http = OutboundClient(transport=httpx.MockTransport(fake), resolver=lambda _h: [MOCK_ADDRESS])
    install_provider_service(
        app, ProviderService(db, current.settings, current.registry, http=http)
    )
    return fake


@pytest.fixture
def as_admin(client: TestClient, set_actor: SetActor, admin: SeededUser) -> TestClient:
    set_actor(admin.actor)
    return client


# --------------------------------------------------------------------------- save, replace, remove


@pytest.mark.parametrize("key", [V3, V3.upper(), V4, f"  {V3}\n"])
def test_save_a_key_makes_tmdb_configured_and_never_returns_it(
    as_admin: TestClient, app: FastAPI, settings: Settings, key: str
) -> None:
    before = _tmdb(as_admin.get(SETTINGS).json())
    assert before["credentials_configured"] is False and before["credentials_source"] is None
    r = as_admin.put(TMDB, json={"api_key": key})
    assert r.status_code == 200, r.text
    assert key.strip() not in r.text
    entry = _tmdb(r.json())
    assert entry["credentials_configured"] is True and entry["credentials_source"] == "settings"
    again = as_admin.get(SETTINGS)
    assert key.strip() not in again.text
    assert _tmdb(again.json())["credentials_source"] == "settings"
    # Stored on disk, private, and what the provider uses from the next call.
    path = settings.data_dir / "secrets" / "tmdb_api_key"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert stored_credential(settings, "tmdb_api_key") == key.strip()
    assert resolve_credential(settings, "tmdb_api_key") == (key.strip(), "settings")
    assert credentials_configured(settings, _policy(app, "tmdb"))


def test_the_provider_uses_the_saved_key_immediately(as_admin: TestClient, app: FastAPI) -> None:
    service = app.state.providers
    as_admin.patch(SETTINGS, json={"providers": {"tmdb": {"enabled": True}}})
    assert [s.reason for s in service.statuses() if s.name == "tmdb"] == ["missing_credentials"]
    assert as_admin.put(TMDB, json={"api_key": V3}).status_code == 200
    assert [a.policy.name for a in service.enabled()] == ["tmdb"]
    ctx: ProviderContext = service.context(app.state.providers.registry.get("tmdb"))
    assert ctx.credential("tmdb_api_key") == V3
    assert as_admin.put(TMDB, json={"api_key": V3_OTHER}).status_code == 200
    assert ctx.credential("tmdb_api_key") == V3_OTHER
    assert as_admin.delete(TMDB).status_code == 200
    assert ctx.credential("tmdb_api_key") is None
    assert service.enabled() == []


def test_replace_and_remove_are_audited_without_the_key(
    as_admin: TestClient, db: Database, settings: Settings
) -> None:
    assert as_admin.put(TMDB, json={"api_key": V3}).status_code == 200
    assert as_admin.put(TMDB, json={"api_key": V4}).status_code == 200
    r = as_admin.delete(TMDB)
    assert r.status_code == 200
    entry = _tmdb(r.json())
    assert entry["credentials_configured"] is False and entry["credentials_source"] is None
    assert not (settings.data_dir / "secrets" / "tmdb_api_key").exists()
    rows = audit_rows(db, "settings.updated")
    assert [(a["entity_id"], a["before"], a["after"]) for a in rows] == [
        ("providers.tmdb.credential", {"configured": False}, {"configured": True}),
        # The first key switches TMDB on; removing the key switches it off (each audited).
        ("providers.tmdb.enabled", {"value": None}, {"value": True}),
        ("providers.tmdb.credential", {"configured": True}, {"configured": True}),
        ("providers.tmdb.credential", {"configured": True}, {"configured": False}),
        ("providers.tmdb.enabled", {"value": True}, {"value": False}),
    ]
    leaked = all_text(db, ["audit_events", "app_settings", "idempotency_records"])
    assert V3 not in leaked and V4 not in leaked
    # Removing again is harmless.
    assert as_admin.delete(TMDB).status_code == 200


def test_dry_run_writes_nothing(
    as_admin: TestClient, settings: Settings, db: Database, tmdb_api: FakeTmdb
) -> None:
    r = as_admin.put(TMDB, json={"api_key": V3}, params={"dry_run": "true"})
    assert r.status_code == 200 and r.json()["dry_run"] is True
    assert tmdb_api.requests == []
    assert stored_credential(settings, "tmdb_api_key") is None
    assert audit_rows(db) == []


# --------------------------------------------------------------------------- the key check


def _logged(records: list[logging.LogRecord]) -> str:
    """What the key check could leave in the log: every record of ours whole (message and
    extras), and every record at all as the production formatter writes it. httpx's own request
    lines are held at WARNING by ``configure_logging`` (test_log.py) and scrubbed besides."""
    ours = [r for r in records if not r.name.startswith(("httpx", "httpcore"))]
    return "\n".join(
        [r.getMessage() + str(r.__dict__) for r in ours]
        + [JsonFormatter().format(r) for r in records]
    )


def _used_key(request: httpx.Request) -> str:
    bearer = request.headers.get("authorization", "")
    return bearer.removeprefix("Bearer ") if bearer else request.url.params.get("api_key", "")


@pytest.mark.parametrize("key", [V3, V4])
def test_a_key_tmdb_refuses_is_not_stored(
    as_admin: TestClient,
    tmdb_api: FakeTmdb,
    settings: Settings,
    db: Database,
    caplog: pytest.LogCaptureFixture,
    key: str,
) -> None:
    caplog.set_level(logging.DEBUG)
    tmdb_api.valid = set()
    r = as_admin.put(TMDB, json={"api_key": key})
    assert r.status_code == 422, r.text
    error = r.json()["error"]["details"]["errors"][0]
    assert error["loc"] == ["body", "api_key"] and error["code"] == "invalid_credentials"
    assert "TMDB refused this key" in error["message"]
    assert key not in r.text
    assert stored_credential(settings, "tmdb_api_key") is None
    assert audit_rows(db) == []
    assert _tmdb(as_admin.get(SETTINGS).json())["enabled"] is False
    # One cheap authenticated call, the key sent the way TMDB expects it.
    (request,) = tmdb_api.requests
    assert request.url.path == "/3/configuration" and _used_key(request) == key
    logged = _logged(caplog.records)
    assert key not in logged


def test_a_working_key_is_checked_and_the_first_one_switches_tmdb_on(
    as_admin: TestClient, app: FastAPI, tmdb_api: FakeTmdb, db: Database
) -> None:
    r = as_admin.put(TMDB, json={"api_key": V4})
    assert r.status_code == 200, r.text
    assert r.json()["warnings"] == []
    entry = _tmdb(r.json())
    assert entry["enabled"] is True and entry["usable"] is True and entry["source"] == "database"
    assert [a.policy.name for a in app.state.providers.enabled()] == ["tmdb"]
    assert [_used_key(q) for q in tmdb_api.requests] == [V4]
    # Someone switches TMDB off again: replacing the key leaves that choice alone.
    assert as_admin.patch(SETTINGS, json={"providers": {"tmdb": {"enabled": False}}}).is_success
    r = as_admin.put(TMDB, json={"api_key": V3})
    assert r.status_code == 200 and _tmdb(r.json())["enabled"] is False
    # Removing the key switches it off (here: already off, so nothing more is audited).
    assert as_admin.delete(TMDB).status_code == 200
    enabled = [a for a in audit_rows(db, "settings.updated") if a["entity_id"].endswith("enabled")]
    assert [a["after"] for a in enabled] == [{"value": True}, {"value": False}]


def test_a_rate_limited_key_check_backs_off_like_any_tmdb_call(
    as_admin: TestClient, tmdb_api: FakeTmdb, settings: Settings
) -> None:
    """A 429 on the check starts TMDB's cooldown, as a 429 on a lookup does: saving again (or
    any lookup) during it does not reach TMDB, so the check cannot be used to hammer it."""
    tmdb_api.status, tmdb_api.retry_after = 429, "120"
    r = as_admin.put(TMDB, json={"api_key": V3})
    assert r.status_code == 200, r.text
    (warning,) = r.json()["warnings"]
    assert warning["code"] == "KEY_NOT_CHECKED" and warning["details"]["reason"] == "unreachable"
    assert stored_credential(settings, "tmdb_api_key") == V3
    tmdb_api.status = None
    r = as_admin.put(TMDB, json={"api_key": V3_OTHER})
    assert r.status_code == 200 and r.json()["warnings"][0]["code"] == "KEY_NOT_CHECKED"
    assert len(tmdb_api.requests) == 1


@pytest.mark.parametrize("failure", ["down", "timeout", "503", "403"])
def test_an_unreachable_tmdb_saves_the_key_and_says_it_was_not_checked(
    as_admin: TestClient, app: FastAPI, tmdb_api: FakeTmdb, settings: Settings, failure: str
) -> None:
    if failure == "down":
        tmdb_api.down = True
    elif failure == "timeout":

        def slow(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("timed out", request=request)

        app.state.providers.http = OutboundClient(
            transport=httpx.MockTransport(slow), resolver=lambda _h: [MOCK_ADDRESS]
        )
    else:
        # 403 without TMDB's error body: an edge or regional block, nothing about the key.
        tmdb_api.status = int(failure)
    r = as_admin.put(TMDB, json={"api_key": V3})
    assert r.status_code == 200, r.text
    (warning,) = r.json()["warnings"]
    assert warning["code"] == "KEY_NOT_CHECKED"
    assert warning["details"] == {"provider": "tmdb", "reason": "unreachable"}
    assert V3 not in r.text
    assert stored_credential(settings, "tmdb_api_key") == V3
    assert _tmdb(r.json())["enabled"] is True


def test_offline_mode_skips_the_check(
    as_admin: TestClient, app: FastAPI, db: Database, tmdb_api: FakeTmdb, settings: Settings
) -> None:
    current = app.state.providers
    offline = current.settings.model_copy(update={"providers_offline": True})
    install_provider_service(app, ProviderService(db, offline, current.registry, http=current.http))
    r = as_admin.put(TMDB, json={"api_key": V3})
    assert r.status_code == 200, r.text
    (warning,) = r.json()["warnings"]
    assert warning["code"] == "KEY_NOT_CHECKED"
    assert warning["details"] == {"provider": "tmdb", "reason": "offline"}
    assert tmdb_api.requests == []
    assert stored_credential(settings, "tmdb_api_key") == V3


def test_a_provider_list_set_in_the_environment_is_never_switched(
    tmp_path: Path, migrated_template: Path, admin: SeededUser
) -> None:
    settings = make_settings(tmp_path / "env", providers_enabled=("openlibrary",))
    db = create_test_database(settings, migrated_template)
    app = create_app(settings, web_dir=tmp_path / "web")
    fake = FakeTmdb()
    http = OutboundClient(transport=httpx.MockTransport(fake), resolver=lambda _h: [MOCK_ADDRESS])
    install_provider_service(
        app, ProviderService(db, settings, app.state.providers.registry, http=http)
    )
    set_actor_resolver(app, StaticActorResolver(admin.actor))
    with TestClient(app, base_url="http://localhost:8080") as c:
        r = c.put(TMDB, json={"api_key": V3})
        assert r.status_code == 200, r.text
        entry = _tmdb(r.json())
        assert entry["enabled"] is False and entry["read_only"] is True
        assert c.delete(TMDB).status_code == 200
    entities = [a["entity_id"] for a in audit_rows(db, "settings.updated")]
    assert entities == ["providers.tmdb.credential", "providers.tmdb.credential"]
    db.dispose()


# --------------------------------------------------------------------------- refusals


@pytest.mark.parametrize(
    "key",
    ["", "   ", "short", "0123456789abcdef0123456789abcdeZ", V3 + "0", "eyJ.not-a-token", "a b"],
)
def test_malformed_key_is_422_without_echoing_it(
    as_admin: TestClient, settings: Settings, key: str
) -> None:
    r = as_admin.put(TMDB, json={"api_key": key})
    assert r.status_code == 422
    error = r.json()["error"]["details"]["errors"][0]
    assert error["loc"] == ["body", "api_key"] and error["code"] == "invalid_api_key"
    assert error["message"].startswith("This does not look like a TMDB API key.")
    if key.strip():
        assert key not in r.text
    assert stored_credential(settings, "tmdb_api_key") is None


def test_unknown_or_keyless_provider(as_admin: TestClient) -> None:
    r = as_admin.put("/api/v1/settings/providers/nope/credential", json={"api_key": V3})
    assert r.status_code == 404
    r = as_admin.put("/api/v1/settings/providers/openlibrary/credential", json={"api_key": V3})
    assert r.status_code == 422
    assert r.json()["error"]["details"]["errors"][0]["code"] == "credentials_not_supported"


def test_requires_admin_and_refuses_idempotency_keys(
    client: TestClient, set_actor: SetActor, editor: SeededUser, admin: SeededUser
) -> None:
    assert client.put(TMDB, json={"api_key": V3}).status_code == 401
    set_actor(editor.actor)
    assert client.put(TMDB, json={"api_key": V3}).status_code == 403
    assert client.delete(TMDB).status_code == 403
    set_actor(admin.actor)
    r = client.put(TMDB, json={"api_key": V3}, headers={"Idempotency-Key": "k1"})
    assert r.status_code == 422
    assert r.json()["error"]["details"]["errors"][0]["code"] == "idempotency_not_supported"
    r = client.put(TMDB, json={"api_key": V3, "extra": 1})
    assert r.status_code == 422


def test_env_key_wins_and_is_read_only(
    tmp_path: Path, migrated_template: Path, admin: SeededUser
) -> None:
    settings = make_settings(tmp_path / "env", tmdb_api_key=V3)
    db = create_test_database(settings, migrated_template)
    app = create_app(settings, web_dir=tmp_path / "web")
    set_actor_resolver(app, StaticActorResolver(admin.actor))
    with TestClient(app, base_url="http://localhost:8080") as c:
        entry = _tmdb(c.get(SETTINGS).json())
        assert entry["credentials_configured"] is True and entry["credentials_source"] == "env"
        for r in (c.put(TMDB, json={"api_key": V3_OTHER}), c.delete(TMDB)):
            assert r.status_code == 422
            error = r.json()["error"]["details"]["errors"][0]
            assert error["code"] == "setting_read_only"
            assert V3 not in r.text
        assert stored_credential(settings, "tmdb_api_key") is None
    db.dispose()


def test_env_key_beats_a_saved_one(
    tmp_path: Path, as_admin: TestClient, settings: Settings
) -> None:
    assert as_admin.put(TMDB, json={"api_key": V3_OTHER}).status_code == 200
    env_settings = settings.model_copy(update={"tmdb_api_key": V3})
    env_settings.model_fields_set.add("tmdb_api_key")
    assert resolve_credential(env_settings, "tmdb_api_key")[1] == "env"


# --------------------------------------------------------------------------- never leaks


def test_key_never_in_logs_export_backup_or_doctor(
    as_admin: TestClient,
    settings: Settings,
    db: Database,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    caplog.set_level(logging.DEBUG)
    assert as_admin.put(TMDB, json={"api_key": V3}).status_code == 200
    assert as_admin.put(TMDB, json={"api_key": "not-a-valid-key-" + V3}).status_code == 422
    export = as_admin.get("/api/v1/export")
    assert export.status_code == 200 and V3 not in export.text
    csv = as_admin.get("/api/v1/export", params={"format": "csv"})
    assert csv.status_code == 200 and V3.encode() not in csv.content

    archive = create_backup(
        settings,
        gate=MaintenanceGate(settings.data_dir),
        retention=7,
        trigger="cli",
        created_by="system:admin-cli",
    )
    with zipfile.ZipFile(archive.path) as z:
        assert not any("secrets" in n for n in z.namelist())
        for name in z.namelist():
            assert V3.encode() not in z.read(name), name

    monkeypatch.setenv("DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("BACKUP_DIR", str(settings.backup_dir))
    cli.main(["doctor", "--json"])
    out, err = capsys.readouterr()
    assert V3 not in out and V3 not in err
    json.loads(out)

    logged = _logged(caplog.records)
    assert V3 not in logged
