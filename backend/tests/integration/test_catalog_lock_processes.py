"""One server per catalog, with real processes (the catalog lock, :mod:`accession.catalog_lock`).

Each test starts real ``python -m accession`` servers and real ``accession-admin`` processes on
one data directory: a second server exits ``75`` with the documented message; restore and
migrate refuse while a server runs; a server refuses while a restore runs; the commands meant to
run next to a live server still do; the lock file never reaches a backup archive and does not
make a fresh data directory look used.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from accession import healthcheck
from accession.catalog_lock import (
    CONTENDED_PAUSE_SECONDS,
    EXIT_CATALOG_IN_USE,
    CatalogInUse,
    CatalogLock,
    catalog_lock_path,
    hold_catalog,
    in_use_message,
)
from accession.config import Settings
from accession.db.session import Database
from accession.services.portability import restore as restore_module
from accession.services.portability.archive import create_backup
from accession.services.portability.gate import MaintenanceGate
from accession.services.portability.restore import restore_archive
from tests.factory import make_settings

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX flock")

BACKEND = Path(__file__).resolve().parents[2]
START_TIMEOUT = 30.0


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _env(settings: Settings, **extra: str) -> dict[str, str]:
    return {
        **os.environ,
        "DATA_DIR": str(settings.data_dir),
        "BACKUP_DIR": str(settings.backup_dir),
        "AUTO_HTTPS": "false",
        "JOBS_ENABLED": "false",
        "LOG_LEVEL": "info",
        "PYTHONUNBUFFERED": "1",
        **extra,
    }


class Server:
    """A real ``python -m accession`` process; stdout (the JSON log) to a file, stderr kept."""

    def __init__(self, settings: Settings, log: Path) -> None:
        self.port = _free_port()
        self.log = log
        self._out = log.open("ab")
        self._err = log.with_suffix(".err").open("w+b")
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "accession"],
            env=_env(settings, PORT=str(self.port)),
            stdout=self._out,
            stderr=self._err,
            cwd=BACKEND,
        )

    def wait_healthy(self) -> None:
        deadline = time.monotonic() + START_TIMEOUT
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise AssertionError(f"server exited {self.proc.returncode}:\n{self.output()}")
            if healthcheck.check(self.port, tls=False):
                return
            time.sleep(0.05)
        raise AssertionError(f"server did not become healthy:\n{self.output()}")

    def wait(self, timeout: float = START_TIMEOUT) -> int:
        return self.proc.wait(timeout=timeout)

    def stderr(self) -> str:
        self._err.flush()
        self._err.seek(0)
        return self._err.read().decode(errors="replace")

    def output(self) -> str:
        return self.log.read_text(errors="replace") + self.stderr()

    def get_json(self, path: str) -> Any:
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=5) as resp:
            return json.loads(resp.read())

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=10)
        self._out.close()
        self._err.close()


@pytest.fixture
def servers() -> Iterator[list[Server]]:
    started: list[Server] = []
    yield started
    for server in started:
        server.stop()


def _start(servers: list[Server], settings: Settings, log: Path) -> Server:
    server = Server(settings, log)
    servers.append(server)
    return server


def _admin(settings: Settings, *argv: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "accession.admin.cli", *argv],
        env=_env(settings),
        capture_output=True,
        text=True,
        cwd=BACKEND,
        timeout=120,
        check=False,
    )


@pytest.fixture
def archive(settings: Settings, db: Database) -> Path:
    """A real backup archive of a migrated catalog (made in-process, before any server)."""
    result = create_backup(
        settings,
        gate=MaintenanceGate(settings.data_dir),
        retention=7,
        trigger="manual",
        created_by="user:ada",
    )
    db.dispose()
    return result.path


def test_a_second_server_on_the_same_catalog_exits_75(
    tmp_path: Path, servers: list[Server]
) -> None:
    settings = make_settings(tmp_path / "one")
    first = _start(servers, settings, tmp_path / "first.log")
    first.wait_healthy()
    second = _start(servers, settings, tmp_path / "second.log")
    began = time.monotonic()
    code = second.wait()
    took = time.monotonic() - began
    assert code == EXIT_CATALOG_IN_USE
    assert second.stderr() == f"Accession did not start: {in_use_message(settings.data_dir)}\n"
    assert "Traceback" not in second.output()
    assert not [line for line in second.log.read_text().splitlines() if '"migrat' in line]
    assert CONTENDED_PAUSE_SECONDS - 0.5 <= took < CONTENDED_PAUSE_SECONDS + 20
    assert healthcheck.check(first.port, tls=False)  # the first one never noticed


def test_restore_and_migrate_refuse_next_to_a_live_server_and_the_rest_work(
    tmp_path: Path, servers: list[Server]
) -> None:
    settings = make_settings(tmp_path / "live")
    server = _start(servers, settings, tmp_path / "server.log")
    server.wait_healthy()
    assert catalog_lock_path(settings.data_dir).exists()

    backup = _admin(settings, "backup", "--json")  # meant to run next to a live server
    assert backup.returncode == 0, backup.stderr
    made = json.loads(backup.stdout)
    archive = Path(made["destination"]) / made["name"]
    with zipfile.ZipFile(archive) as zf:
        names = zf.namelist()
    assert names
    assert not [n for n in names if "lock" in n], names  # never in a backup archive

    for argv in (
        ("restore", str(archive), "--verify-only"),
        ("hosts", "list"),
        ("backup", "--list-kept"),
        ("tokens", "list"),
    ):
        done = _admin(settings, *argv)
        assert done.returncode == 0, (argv, done.stdout, done.stderr)

    expected = f"error: {in_use_message(settings.data_dir)}\n"
    for argv in (("restore", str(archive), "--force"), ("migrate",)):
        refused = _admin(settings, *argv)
        assert refused.returncode == EXIT_CATALOG_IN_USE, (argv, refused.stderr)
        assert refused.stderr == expected
        assert "Traceback" not in refused.stdout + refused.stderr
    assert healthcheck.check(server.port, tls=False)


def test_a_server_refuses_to_start_while_a_restore_runs(
    archive: Path, tmp_path: Path, servers: list[Server], monkeypatch: pytest.MonkeyPatch
) -> None:
    scratch = make_settings(tmp_path / "scratch")
    entered = threading.Event()  # the restore holds its locks once it gets here
    release = threading.Event()
    real = restore_module._restore_verified

    def slow(*args: Any, **kwargs: Any) -> Any:
        entered.set()
        assert release.wait(60)
        return real(*args, **kwargs)

    monkeypatch.setattr(restore_module, "_restore_verified", slow)
    outcome: list[Any] = []
    worker = threading.Thread(
        target=lambda: outcome.append(restore_archive(archive, scratch.data_dir)), daemon=True
    )
    worker.start()
    assert entered.wait(30), "the restore never reached its locked section"
    with pytest.raises(CatalogInUse), hold_catalog(scratch.data_dir):  # it holds the lock
        pass

    refused = _start(servers, scratch, tmp_path / "refused.log")
    assert refused.wait() == EXIT_CATALOG_IN_USE
    assert refused.stderr() == f"Accession did not start: {in_use_message(scratch.data_dir)}\n"

    release.set()
    worker.join(timeout=120)
    assert outcome and outcome[0].counts  # the restore finished
    after = _start(servers, scratch, tmp_path / "after.log")
    after.wait_healthy()  # and once it ended, the server starts


def test_a_data_dir_holding_only_the_lock_file_is_still_fresh(
    archive: Path, tmp_path: Path, servers: list[Server]
) -> None:
    for name in ("restore-target", "server-target"):
        lock = CatalogLock(tmp_path / name / "data")
        assert lock.acquire()
        lock.release()
        root = tmp_path / name / "data"
        assert sorted(str(p.relative_to(root)) for p in root.rglob("*")) == [
            "locks",
            "locks/catalog.lock",
        ]
    # Restore treats it as a clean instance (no --force needed) and leaves the lock file alone.
    target = make_settings(tmp_path / "restore-target")
    report = restore_archive(archive, target.data_dir)
    assert not report.replaced_existing
    assert catalog_lock_path(target.data_dir).exists()
    # A server on it starts the first-run setup.
    fresh = make_settings(tmp_path / "server-target")
    server = _start(servers, fresh, tmp_path / "fresh.log")
    server.wait_healthy()
    assert server.get_json("/api/v1/setup") == {"setup_required": True}
    assert "ACCESSION SETUP CODE" in server.log.read_text()
