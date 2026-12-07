"""``$DATA_DIR`` at start-up and at runtime (R1-11) and the shared-filesystem warning (I-02)."""

from __future__ import annotations

import json
import logging
import os
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import accession.__main__ as entry
from accession.config import Settings
from accession.main import create_app
from accession.storage import DataDirError, preflight_data_dir
from tests.factory import make_settings

not_root = pytest.mark.skipif(os.geteuid() == 0, reason="root ignores permissions")


@pytest.fixture
def restore_logging() -> Iterator[None]:
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield
    for handler in list(root.handlers):
        root.removeHandler(handler)
    for handler in handlers:
        root.addHandler(handler)
    root.setLevel(level)
    logging.getLogger("alembic").setLevel(logging.NOTSET)


def _blocked_settings(tmp_path: Path) -> Settings:
    """``DATA_DIR`` under a regular file: cannot be created, even by root."""
    (tmp_path / "not-a-dir").write_text("x")
    return make_settings(tmp_path / "not-a-dir")


# --------------------------------------------------------------------------- preflight


def test_preflight_creates_private_dirs(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    preflight_data_dir(settings)
    assert settings.database_path.parent.is_dir()
    assert oct(settings.data_dir.stat().st_mode & 0o777) == oct(0o700)


def test_preflight_fails_when_data_dir_cannot_be_created(tmp_path: Path) -> None:
    settings = _blocked_settings(tmp_path)
    with pytest.raises(DataDirError) as info:
        preflight_data_dir(settings)
    assert str(tmp_path / "not-a-dir") in str(info.value)


@not_root
def test_preflight_fails_on_read_only_data_dir(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    (settings.data_dir / "db").mkdir(parents=True)
    settings.data_dir.chmod(0o500)
    try:
        with pytest.raises(DataDirError) as info:
            preflight_data_dir(settings)
    finally:
        settings.data_dir.chmod(0o700)
    assert info.value.path == settings.data_dir


@not_root
def test_preflight_fails_on_unwritable_database_file(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.database_path.parent.mkdir(parents=True)
    settings.database_path.write_bytes(b"")
    settings.database_path.chmod(0o400)
    try:
        with pytest.raises(DataDirError) as info:
            preflight_data_dir(settings)
    finally:
        settings.database_path.chmod(0o600)
    assert info.value.path == settings.database_path


# --------------------------------------------------------------------------- fail fast


def _env(monkeypatch: pytest.MonkeyPatch, settings: Settings, level: str = "info") -> None:
    monkeypatch.setenv("DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("BACKUP_DIR", str(settings.backup_dir))
    monkeypatch.setenv("LOG_LEVEL", level)


@pytest.mark.parametrize("level", ["info", "critical"])
def test_server_exits_non_zero_with_one_clear_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    restore_logging: None,
    level: str,
) -> None:
    settings = _blocked_settings(tmp_path)
    _env(monkeypatch, settings, level)

    def no_serve(*_a: Any, **_k: Any) -> None:
        raise AssertionError("must not start serving")

    monkeypatch.setattr(entry.uvicorn, "run", no_serve)
    assert entry.main() == entry.EXIT_DATA_DIR != 0
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line]
    assert len(lines) == 1, lines
    record = lines[0]
    assert record["event"] == "startup.data_dir_unwritable" and record["level"] == "critical"
    uid, gid = os.geteuid(), os.getegid()
    assert str(tmp_path / "not-a-dir") in record["msg"]
    assert f"uid {uid}" in record["msg"] and f"chown -R {uid}:{gid}" in record["msg"]


def test_server_serves_after_a_good_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restore_logging: None
) -> None:
    settings = make_settings(tmp_path)
    _env(monkeypatch, settings)
    monkeypatch.setenv("AUTO_HTTPS", "false")  # one listener: uvicorn.run as before
    served: list[Any] = []
    monkeypatch.setattr(entry.uvicorn, "run", lambda app, **_k: served.append(app))
    assert entry.main() == 0
    assert served and served[0].state.data_dir_checked is True
    assert settings.database_path.parent.is_dir()


def test_server_hands_automatic_https_to_the_dual_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restore_logging: None
) -> None:
    """ADR-0014: with AUTO_HTTPS on (the default) the certificate is made after the preflight
    and both listeners run in one DualServer; uvicorn.run is not used."""
    settings = make_settings(tmp_path)
    _env(monkeypatch, settings)
    monkeypatch.setenv("HTTPS_PORT", "18443")

    def no_uvicorn_run(*_a: Any, **_k: Any) -> None:
        raise AssertionError("uvicorn.run must not be used with automatic HTTPS")

    runs: list[Any] = []

    def fake_run(self: Any) -> int:
        runs.append(self)
        return 0

    monkeypatch.setattr(entry.uvicorn, "run", no_uvicorn_run)
    monkeypatch.setattr(entry.DualServer, "run", fake_run)
    assert entry.main() == 0
    (dual,) = runs
    assert dual.app.state.data_dir_checked is True
    assert dual.http_port == 8080 and dual.https.port == 18443
    assert dual.https.certificate.cert_path == settings.data_dir / "tls" / "cert.pem"


def test_lifespan_fails_when_data_dir_is_unusable(tmp_path: Path) -> None:
    """Other ASGI runners: the lifespan raises, so Uvicorn reports start-up failure and exits."""
    app = create_app(_blocked_settings(tmp_path), web_dir=tmp_path / "web")
    with pytest.raises(DataDirError), TestClient(app, base_url="http://localhost"):
        pass


# --------------------------------------------------------------------------- runtime


def test_readyz_reports_storage_when_data_dir_disappears(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    app = create_app(settings, web_dir=tmp_path / "web")
    with TestClient(app, base_url="http://localhost") as c:
        assert c.get("/readyz").status_code == 200
        shutil.rmtree(settings.data_dir)
        settings.data_dir.write_text("not a directory")  # the DB cannot be reopened either
        app.state.db.engine.dispose()
        r = c.get("/readyz")
    assert r.status_code == 503
    error = r.json()["error"]
    assert error["code"] == "STORAGE_UNAVAILABLE"
    assert error["details"]["checks"] == {
        "database": "error",
        "schema": "unknown",
        "storage": "error",
    }
    assert error["details"]["path"] == str(settings.data_dir)
    assert "migrate" not in error["hint"] and "chown" in error["hint"]


# --------------------------------------------------------------------------- I-02


def test_startup_warns_once_about_shared_filesystems(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import accession.main as main_module

    monkeypatch.setattr(main_module, "filesystem_type", lambda _path: "fakeowner")
    caplog.set_level(logging.WARNING, logger="accession.main")
    app = create_app(make_settings(tmp_path), web_dir=tmp_path / "web")
    with TestClient(app, base_url="http://localhost") as c:
        c.get("/readyz")
        c.get("/api/v1/version")
    warnings = [
        r for r in caplog.records if getattr(r, "event", None) == "startup.data_dir_filesystem"
    ]
    assert len(warnings) == 1
    assert "fakeowner" in warnings[0].getMessage()
    assert "named volume" in warnings[0].getMessage()


def test_doctor_warns_about_docker_desktop_bind_mounts(
    settings: Settings,
    db: object,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from accession.admin import cli
    from accession.admin.commands import doctor

    _env(monkeypatch, settings)
    monkeypatch.setattr(doctor, "filesystem_type", lambda _path: "virtiofs")
    assert cli.main(["doctor", "--json"]) == 0  # a warning never fails doctor
    checks = {c["name"]: c for c in json.loads(capsys.readouterr().out)}
    check = checks["data_dir_filesystem"]
    assert check["status"] == "warn"
    assert "virtiofs" in check["message"] and "named volume" in check["message"]
