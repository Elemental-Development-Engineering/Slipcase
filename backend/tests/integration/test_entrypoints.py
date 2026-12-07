"""``python -m accession.healthcheck`` against a real server, and the OpenAPI snapshot tool."""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
import uvicorn

from accession import healthcheck, openapi_snapshot
from accession.config import Settings
from accession.db.session import Database
from accession.main import create_app


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def server(settings: Settings, db: Database, tmp_path: Path) -> Iterator[int]:
    port = _free_port()
    config = uvicorn.Config(
        create_app(settings, web_dir=tmp_path / "web"),
        host="127.0.0.1",
        port=port,
        log_config=None,
        access_log=False,
        lifespan="on",
    )
    srv = uvicorn.Server(config)
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not srv.started:
        if time.monotonic() > deadline:
            raise RuntimeError("uvicorn did not start")
        time.sleep(0.02)
    try:
        yield port
    finally:
        srv.should_exit = True
        thread.join(timeout=10)


def test_healthcheck_against_running_server(server: int, monkeypatch: pytest.MonkeyPatch) -> None:
    assert healthcheck.check(server, tls=False) is True
    monkeypatch.setenv("PORT", str(server))
    assert healthcheck.main() == 0


def test_healthcheck_fails_when_nothing_listens(monkeypatch: pytest.MonkeyPatch) -> None:
    port = _free_port()
    assert healthcheck.check(port, tls=False) is False
    assert healthcheck.check(port, tls=True) is False
    monkeypatch.setenv("PORT", "not-a-port")
    assert healthcheck.main() == 1


def test_openapi_snapshot_is_deterministic_and_checkable(tmp_path: Path) -> None:
    out = tmp_path / "openapi.json"
    assert openapi_snapshot.main(["--check", "--out", str(out)]) == 1  # missing file is drift
    assert openapi_snapshot.main(["--out", str(out)]) == 0
    first = out.read_text()
    assert openapi_snapshot.main(["--check", "--out", str(out)]) == 0
    assert openapi_snapshot.render(openapi_snapshot.build_spec()) == first
    out.write_text(first.replace('"/api/v1/settings"', '"/api/v1/settingz"'))
    assert openapi_snapshot.main(["--check", "--out", str(out)]) == 1


def test_committed_openapi_snapshot_is_current() -> None:
    assert openapi_snapshot.DEFAULT_PATH.is_file(), (
        "run `uv run python -m accession.openapi_snapshot`"
    )
    current = openapi_snapshot.DEFAULT_PATH.read_text()
    assert current == openapi_snapshot.render(openapi_snapshot.build_spec())


def test_spec_covers_runtime_routes_with_error_envelopes() -> None:
    spec = openapi_snapshot.build_spec()
    paths = spec["paths"]
    for path in ("/healthz", "/readyz", "/api/v1/version", "/api/v1/settings"):
        assert path in paths, path
    patch = paths["/api/v1/settings"]["patch"]
    params = {p["name"] for p in patch["parameters"]}
    assert {"dry_run", "review_fallback", "Idempotency-Key"} <= params
    assert patch["responses"]["422"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "/ErrorEnvelope"
    )
