"""Runtime routes, error envelope, request IDs, headers, readiness (M1-02, api-contract §3)."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from pathlib import Path

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from slipcase.config import Settings
from slipcase.main import create_app
from tests.conftest import SeededUser, SetActor
from tests.factory import make_settings

SECURITY_HEADERS = {
    "content-security-policy",
    "x-content-type-options",
    "referrer-policy",
    "permissions-policy",
    "cross-origin-opener-policy",
    "cross-origin-resource-policy",
    "x-frame-options",
}


def test_healthz(client: TestClient) -> None:
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json() == {"status": "ok"}


def test_readyz_ready(client: TestClient) -> None:
    r = client.get("/readyz")
    assert r.status_code == 200
    assert r.json() == {
        "status": "ready",
        "checks": {"database": "ok", "schema": "ok", "storage": "ok"},
    }


def test_version(client: TestClient) -> None:
    r = client.get("/api/v1/version")
    assert r.status_code == 200
    body = r.json()
    assert body["api_version"] == "1" and body["schema_revision"] == "db006_proposals"
    assert body["app_version"]
    assert r.headers["cache-control"] == "no-store"


def test_version_and_readyz_do_not_build_alembic_contexts(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """I-03: the head is cached and the DB revision is one SELECT; no alembic log lines."""
    from alembic.runtime.migration import MigrationContext
    from alembic.script import ScriptDirectory

    def boom(*_a: object, **_k: object) -> None:
        raise AssertionError("alembic machinery used per request")

    monkeypatch.setattr(MigrationContext, "configure", boom)
    monkeypatch.setattr(ScriptDirectory, "from_config", boom)
    caplog.set_level(logging.DEBUG)
    for _ in range(3):
        assert client.get("/api/v1/version").json()["schema_revision"] == "db006_proposals"
        assert client.get("/readyz").status_code == 200
    assert not [r for r in caplog.records if r.name.startswith("alembic")]


def test_configure_logging_holds_alembic_at_warning_outside_migrations(tmp_path: Path) -> None:
    from slipcase.db.engine import create_db_engine
    from slipcase.db.migrations import upgrade_to_head
    from slipcase.log import configure_logging

    root = logging.getLogger()
    saved_handlers, saved_level = list(root.handlers), root.level
    seen: list[str] = []

    class Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            seen.append(record.name)

    try:
        configure_logging("info")
        root.addHandler(Collect())
        assert logging.getLogger("alembic").getEffectiveLevel() == logging.WARNING
        engine = create_db_engine(tmp_path / "db" / "x.sqlite3")
        upgrade_to_head(engine, db_path=tmp_path / "db" / "x.sqlite3", snapshot_dir=None)
        engine.dispose()
        assert any(name.startswith("alembic") for name in seen)  # migrations still log
        assert logging.getLogger("alembic").getEffectiveLevel() == logging.WARNING
    finally:
        for handler in list(root.handlers):
            root.removeHandler(handler)
        for handler in saved_handlers:
            root.addHandler(handler)
        root.setLevel(saved_level)
        logging.getLogger("alembic").setLevel(logging.NOTSET)


def test_security_headers_and_request_id_everywhere(client: TestClient) -> None:
    for path in ("/healthz", "/api/v1/version", "/", "/api/v1/missing"):
        r = client.get(path)
        assert set(r.headers) >= SECURITY_HEADERS, path
        assert r.headers["x-request-id"].startswith("req_")
        assert "access-control-allow-origin" not in r.headers
    csp = client.get("/").headers["content-security-policy"]
    assert "default-src 'self'" in csp and "frame-ancestors 'none'" in csp and "https:" not in csp


def test_request_id_is_echoed_or_replaced(client: TestClient) -> None:
    assert (
        client.get("/healthz", headers={"X-Request-ID": "abc.DEF-1_2"}).headers["x-request-id"]
        == "abc.DEF-1_2"
    )
    bad = client.get("/healthz", headers={"X-Request-ID": "has space!"}).headers["x-request-id"]
    assert bad.startswith("req_")
    r = client.get("/api/v1/nope", headers={"X-Request-ID": "trace-1"})
    assert r.json()["error"]["request_id"] == "trace-1"


def test_not_found_and_method_not_allowed_envelopes(client: TestClient) -> None:
    r = client.get("/api/v1/unknown")
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "NOT_FOUND"
    assert set(r.json()["error"]) == {"code", "message", "details", "hint", "request_id"}
    r = client.post("/api/v1/version")
    assert r.status_code == 405
    assert r.json()["error"]["code"] == "METHOD_NOT_ALLOWED"
    assert r.json()["error"]["details"]["allowed"] == ["GET"]
    assert r.headers["allow"] == "GET"


def test_openapi_requires_authentication(
    client: TestClient, set_actor: SetActor, admin: SeededUser
) -> None:
    r = client.get("/openapi.json")
    assert r.status_code == 401 and r.json()["error"]["details"] == {"reason": "missing"}
    assert r.headers["www-authenticate"] == "Bearer"
    set_actor(admin.actor)
    spec = client.get("/openapi.json").json()
    assert "/api/v1/settings" in spec["paths"]
    assert "HTTPValidationError" not in spec["components"]["schemas"]
    assert "ErrorEnvelope" in spec["components"]["schemas"]
    assert client.get("/docs").status_code == 200  # SPA shell, no Swagger UI
    assert "swagger" not in client.get("/docs").text.lower()


class _Body(BaseModel):
    name: str


def _app_with_test_routes(settings: Settings, tmp_path: Path) -> FastAPI:
    app = create_app(settings, web_dir=tmp_path / "web")
    router = APIRouter()

    @router.post("/api/v1/test-echo")
    def echo(body: _Body) -> dict[str, str]:
        return {"name": body.name}

    @router.get("/api/v1/test-crash")
    def crash() -> None:
        raise RuntimeError("Bearer slp_secret should be scrubbed")

    app.router.routes.insert(0, router.routes[0])
    app.router.routes.insert(0, router.routes[1])
    return app


def test_validation_error_shape(settings: Settings, db: object, tmp_path: Path) -> None:
    with TestClient(_app_with_test_routes(settings, tmp_path), base_url="http://localhost") as c:
        r = c.post("/api/v1/test-echo", json={"nam": "x"})
    assert r.status_code == 422
    err = r.json()["error"]
    assert err["code"] == "VALIDATION_FAILED"
    codes = {(tuple(e["loc"]), e["code"]) for e in err["details"]["errors"]}
    assert (("body", "name"), "missing") in codes
    assert all(set(e) == {"loc", "code", "message"} for e in err["details"]["errors"])


def test_unhandled_error_is_500_envelope(
    settings: Settings, db: object, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with TestClient(
        _app_with_test_routes(settings, tmp_path),
        base_url="http://localhost",
        raise_server_exceptions=False,
    ) as c:
        r = c.get("/api/v1/test-crash")
    assert r.status_code == 500
    assert r.json()["error"]["code"] == "INTERNAL_ERROR"
    assert "slp_secret" not in r.text
    assert r.headers["x-request-id"]


def test_body_limit(settings: Settings, db: object, tmp_path: Path) -> None:
    with TestClient(_app_with_test_routes(settings, tmp_path), base_url="http://localhost") as c:
        r = c.post(
            "/api/v1/test-echo",
            content=b'{"name":"' + b"x" * (1024 * 1024) + b'"}',
            headers={"content-type": "application/json"},
        )
        assert r.status_code == 413
        assert r.json()["error"]["code"] == "REQUEST_TOO_LARGE"
        assert r.json()["error"]["details"]["limit_bytes"] == 1024 * 1024

        def chunks():  # type: ignore[no-untyped-def]
            yield b'{"name":"'
            for _ in range(20):
                yield b"y" * (64 * 1024)
            yield b'"}'

        r = c.post(
            "/api/v1/test-echo", content=chunks(), headers={"content-type": "application/json"}
        )
        assert r.status_code == 413
        assert r.json()["error"]["code"] == "REQUEST_TOO_LARGE"


def test_access_log_uses_route_template_and_no_query(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="slipcase.access")
    client.get("/api/v1/version?q=secret-search-text")
    records = [r for r in caplog.records if r.name == "slipcase.access"]
    assert records
    rec = records[-1]
    assert getattr(rec, "route") == "/api/v1/version"
    assert "secret-search-text" not in json.dumps({k: str(v) for k, v in rec.__dict__.items()})


# --------------------------------------------------------------------------- readiness


def test_readyz_schema_not_ready_without_auto_migrate(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, auto_migrate=False)
    app = create_app(settings, web_dir=tmp_path / "web")
    with TestClient(app, base_url="http://localhost") as c:
        r = c.get("/readyz")
        assert r.status_code == 503
        err = r.json()["error"]
        assert err["code"] == "SCHEMA_NOT_READY"
        assert err["details"]["current"] is None and err["details"]["head"] == "db006_proposals"
        assert err["details"]["checks"]["schema"] == "not_at_head"
        assert r.headers["retry-after"]
        assert c.get("/healthz").status_code == 200
        assert c.get("/api/v1/version").json()["schema_revision"] is None


def test_api_routes_answer_schema_not_ready(tmp_path: Path, admin: SeededUser) -> None:
    settings = make_settings(tmp_path / "other", auto_migrate=False)
    app = create_app(settings, web_dir=tmp_path / "web")
    from slipcase.security.actor import StaticActorResolver, set_actor_resolver

    set_actor_resolver(app, StaticActorResolver(admin.actor))
    with TestClient(app, base_url="http://localhost") as c:
        r = c.get("/api/v1/settings")
    assert r.status_code == 503 and r.json()["error"]["code"] == "SCHEMA_NOT_READY"


def test_auto_migrate_on_first_boot_creates_private_dirs(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    app = create_app(settings, web_dir=tmp_path / "web")
    with TestClient(app, base_url="http://localhost") as c:
        assert c.get("/readyz").status_code == 200
    assert settings.database_path.is_file()
    assert oct(settings.data_dir.stat().st_mode & 0o777) == oct(0o700)


def test_auto_migrate_failure_keeps_app_up_but_not_ready(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.database_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(settings.database_path)
    conn.execute("CREATE TABLE works (x)")  # conflicts with the baseline
    conn.commit()
    conn.close()
    app = create_app(settings, web_dir=tmp_path / "web")
    with TestClient(app, base_url="http://localhost") as c:
        assert c.get("/healthz").status_code == 200
        assert c.get("/readyz").json()["error"]["code"] == "SCHEMA_NOT_READY"
    snaps = list((settings.data_dir / "backups").glob("pre-migration-*.sqlite3"))
    assert len(snaps) == 1  # the snapshot was taken before the failed attempt


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_readyz_storage_unavailable(client: TestClient, data_dir: Path) -> None:
    data_dir.chmod(0o500)
    try:
        r = client.get("/readyz")
    finally:
        data_dir.chmod(0o700)
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "STORAGE_UNAVAILABLE"
    assert r.json()["error"]["details"]["path"] == str(data_dir)


# --------------------------------------------------------------------------- HEAD (M8 R1B-09)


def test_head_readyz_and_healthz_answer_with_the_real_status(client: TestClient) -> None:
    """``curl -I`` must not fall through to the SPA shell: HEAD gives the probe's own status."""
    for path in ("/readyz", "/healthz"):
        r = client.head(path)
        assert r.status_code == 200, path
        assert r.headers["content-type"].startswith("application/json"), path
        assert r.content == b""


def test_head_readyz_is_503_when_not_ready(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, auto_migrate=False)
    app = create_app(settings, web_dir=tmp_path / "web")
    with TestClient(app, base_url="http://localhost") as c:
        assert c.head("/readyz").status_code == 503
        assert c.head("/healthz").status_code == 200


def test_database_error_invalidates_cached_schema(app: FastAPI, client: TestClient) -> None:
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError

    assert client.get("/readyz").status_code == 200
    readiness = app.state.readiness
    assert readiness.snapshot_state()["schema_ok"]
    with pytest.raises(OperationalError), app.state.db.read() as session:
        session.execute(text("SELECT * FROM missing_readiness_fixture"))
    assert not readiness.snapshot_state()["schema_ok"]
    readiness.require_schema()
    assert readiness.snapshot_state()["schema_ok"]
