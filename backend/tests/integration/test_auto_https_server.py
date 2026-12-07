"""``python -m accession`` with automatic HTTPS, as a real process (ADR-0014).

Each test starts the server with ``subprocess`` on free ports, talks to it over real sockets
(plain HTTP and TLS) and stops it with a real signal:

* both listeners serve one app: one lifespan (start-up and shutdown run once), one set of
  in-memory rate limiters, sessions that carry over from HTTP to HTTPS;
* the certificate is made once in ``$DATA_DIR/tls`` and reused on restart;
* automatic HTTPS never stops the app: an occupied HTTPS port or an unwritable certificate
  directory gives one warning and HTTP keeps serving;
* an occupied HTTP port still exits ``3``; ``AUTO_HTTPS=false`` and operator certificates keep
  the single-listener behaviour.
"""

from __future__ import annotations

import json
import os
import signal
import socket
import ssl
import stat
import subprocess
import sys
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes

from accession import healthcheck
from accession.config import Settings
from accession.db.session import Database
from accession.security.actor import Role
from accession.security.auto_tls import ensure_certificate
from tests.factory import FIXTURE_PASSWORD, insert_user

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")

START_TIMEOUT = 30.0


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class Server:
    def __init__(self, settings: Settings, log: Path, **env: str) -> None:
        self.http_port = int(env.get("PORT", _free_port()))
        self.https_port = int(env.get("HTTPS_PORT", _free_port()))
        self.log = log
        self.settings = settings
        full = {
            **os.environ,
            "DATA_DIR": str(settings.data_dir),
            "BACKUP_DIR": str(settings.backup_dir),
            "PORT": str(self.http_port),
            "HTTPS_PORT": str(self.https_port),
            "LOG_LEVEL": "info",
            "JOBS_ENABLED": "false",
            "PYTHONUNBUFFERED": "1",
            **env,
        }
        self._out = log.open("ab")
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "accession"],
            env=full,
            stdout=self._out,
            stderr=subprocess.STDOUT,
            cwd=Path(__file__).resolve().parents[2],
        )

    @property
    def http(self) -> str:
        return f"http://127.0.0.1:{self.http_port}"

    @property
    def https(self) -> str:
        return f"https://127.0.0.1:{self.https_port}"

    def wait_healthy(self, *, https: bool = True) -> None:
        deadline = time.monotonic() + START_TIMEOUT
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise AssertionError(f"server exited {self.proc.returncode}:\n{self.text()}")
            http_ok = healthcheck.check(self.http_port, tls=False)
            https_ok = not https or (
                healthcheck.check(self.https_port, tls=True)
                and bool(self.events("startup.auto_https"))
            )
            if http_ok and https_ok:
                return
            time.sleep(0.05)
        raise AssertionError(f"server did not become healthy:\n{self.text()}")

    def stop(self, sig: int = signal.SIGTERM) -> int:
        if self.proc.poll() is None:
            self.proc.send_signal(sig)
        try:
            return self.proc.wait(timeout=20)
        finally:
            self._out.close()

    def kill(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=10)
        self._out.close()

    def text(self) -> str:
        return self.log.read_text(errors="replace")

    def records(self) -> list[dict[str, Any]]:
        out = []
        for line in self.text().splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out

    def events(self, name: str) -> list[dict[str, Any]]:
        return [r for r in self.records() if r.get("event") == name]

    def messages(self, text: str) -> list[dict[str, Any]]:
        return [r for r in self.records() if text in str(r.get("msg", ""))]


@pytest.fixture
def servers(tmp_path: Path) -> Iterator[list[Server]]:
    started: list[Server] = []
    yield started
    for server in started:
        server.kill()


def _start(servers: list[Server], settings: Settings, tmp_path: Path, **env: str) -> Server:
    server = Server(settings, tmp_path / f"server-{len(servers)}.log", **env)
    servers.append(server)
    return server


def _trusting(cert: Path) -> ssl.SSLContext:
    """A client context that trusts exactly the server's self-signed certificate (as a phone
    does after the person accepts it), with normal hostname checking."""
    return ssl.create_default_context(cafile=str(cert))


def _listening(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _login(client: httpx.Client, origin: str, username: str, password: str) -> httpx.Response:
    return client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
        headers={"Origin": origin},
    )


def test_one_process_serves_one_app_on_http_and_https(
    settings: Settings, db: Database, tmp_path: Path, servers: list[Server]
) -> None:
    insert_user(db, "ada", Role.ADMIN)
    db.dispose()
    server = _start(
        servers,
        settings,
        tmp_path,
        HTTPS_HOSTS="nas.lan,192.168.1.20",
        PUBLISHED_HTTPS_PORT="18443",
    )
    server.wait_healthy()
    tls_dir = settings.data_dir / "tls"
    cert_path = tls_dir / "cert.pem"
    assert stat.S_IMODE(tls_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE((tls_dir / "key.pem").stat().st_mode) == 0o600

    # The certificate verifies (SAN 127.0.0.1, serverAuth) once it is trusted, and is the one
    # whose fingerprint the log announced.
    (started,) = server.events("startup.auto_https")
    cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    fingerprint = ":".join(f"{b:02X}" for b in cert.fingerprint(hashes.SHA256()))
    assert started["detail"]["fingerprint_sha256"] == fingerprint
    assert fingerprint in started["msg"]
    assert started["detail"]["port"] == server.https_port
    with (
        httpx.Client(base_url=server.http) as plain,
        httpx.Client(base_url=server.https, verify=_trusting(cert_path)) as secure,
    ):
        peer = secure.get("/healthz")
        assert peer.status_code == 200
        assert "strict-transport-security" not in peer.headers  # never HSTS on a self-signed cert

        expected = {"auto_https": True, "https_port": 18443}
        assert plain.get("/api/v1/connection").json() == expected
        assert secure.get("/api/v1/connection").json() == expected

        # Sessions: an http login works on the https address (the browser sends the plain
        # cookie there too); an https login gets the __Host- Secure cookie.
        r = _login(plain, server.http, "ada", FIXTURE_PASSWORD)
        assert r.status_code == 200, r.text
        sid = plain.cookies.get("accession_session")
        assert sid and "Secure" not in r.headers["set-cookie"]
        me = secure.get("/api/v1/auth/me", headers={"Cookie": f"accession_session={sid}"})
        assert me.status_code == 200 and me.json()["user"]["username"] == "ada"
        r = _login(secure, server.https, "ada", FIXTURE_PASSWORD)
        assert r.status_code == 200, r.text
        assert r.headers["set-cookie"].startswith("__Host-accession_session=")
        assert "Secure" in r.headers["set-cookie"]

        # One in-memory login throttle for both listeners: 5 failures per username + client IP,
        # split across them, and the sixth is refused on either.
        for client, origin in [(plain, server.http)] * 3 + [(secure, server.https)] * 2:
            assert _login(client, origin, "nobody", "wrong-password-123").status_code == 401
        assert _login(secure, server.https, "nobody", "wrong-password-123").status_code == 429
        assert _login(plain, server.http, "nobody", "wrong-password-123").status_code == 429

    status = server.stop(signal.SIGTERM)
    # As with uvicorn.run: the captured SIGTERM is re-raised after a graceful shutdown.
    assert status == -signal.SIGTERM
    assert len(server.messages("Waiting for application startup")) == 1
    assert len(server.messages("Application startup complete")) == 1
    assert len(server.messages("Application shutdown complete")) == 1
    assert not _listening(server.http_port) and not _listening(server.https_port)


def test_restart_reuses_the_certificate(
    settings: Settings, db: Database, tmp_path: Path, servers: list[Server]
) -> None:
    db.dispose()
    first = _start(servers, settings, tmp_path)
    first.wait_healthy()
    assert len(first.events("startup.auto_https_certificate")) == 1  # made on first start
    fp1 = first.events("startup.auto_https")[0]["detail"]["fingerprint_sha256"]
    assert first.stop(signal.SIGINT) == 0  # a re-raised SIGINT ends quietly, as before
    second = _start(servers, settings, tmp_path)
    second.wait_healthy()
    assert second.events("startup.auto_https_certificate") == []  # reused
    assert second.events("startup.auto_https")[0]["detail"]["fingerprint_sha256"] == fp1
    with httpx.Client(base_url=second.http) as plain:
        assert plain.get("/api/v1/connection").json() == {
            "auto_https": True,
            "https_port": second.https_port,  # PUBLISHED_HTTPS_PORT unset: the port itself
        }


def test_an_occupied_https_port_leaves_http_serving(
    settings: Settings, db: Database, tmp_path: Path, servers: list[Server]
) -> None:
    db.dispose()
    with socket.socket() as blocker:
        blocker.bind(("0.0.0.0", 0))
        blocker.listen(1)
        busy = blocker.getsockname()[1]
        server = _start(servers, settings, tmp_path, HTTPS_PORT=str(busy))
        server.wait_healthy(https=False)
        deadline = time.monotonic() + 10
        while not server.events("startup.auto_https_unavailable") and time.monotonic() < deadline:
            time.sleep(0.05)
        (warning,) = server.events("startup.auto_https_unavailable")
        assert warning["level"] == "warning" and str(busy) in warning["msg"]
        assert "HTTP keeps working" in warning["msg"]
        with httpx.Client(base_url=server.http) as plain:
            assert plain.get("/api/v1/connection").json() == {
                "auto_https": False,
                "https_port": None,
            }
            assert plain.get("/readyz").status_code == 200
        assert server.stop(signal.SIGTERM) == -signal.SIGTERM
    assert len(server.messages("Application shutdown complete")) == 1


def test_an_unwritable_certificate_directory_leaves_http_serving(
    settings: Settings, db: Database, tmp_path: Path, servers: list[Server]
) -> None:
    db.dispose()
    (settings.data_dir / "tls").write_text("not a directory")
    server = _start(servers, settings, tmp_path)
    server.wait_healthy(https=False)
    (warning,) = server.events("startup.auto_https_unavailable")
    assert "tls" in warning["msg"]
    assert not _listening(server.https_port)
    with httpx.Client(base_url=server.http) as plain:
        assert plain.get("/api/v1/connection").json()["auto_https"] is False
    server.stop()


def test_an_occupied_http_port_still_fails_start_up(
    settings: Settings, db: Database, tmp_path: Path, servers: list[Server]
) -> None:
    db.dispose()
    with socket.socket() as blocker:
        blocker.bind(("0.0.0.0", 0))
        blocker.listen(1)
        busy = blocker.getsockname()[1]
        server = _start(servers, settings, tmp_path, PORT=str(busy))
        assert server.proc.wait(timeout=START_TIMEOUT) == 3
    assert not _listening(server.https_port)
    assert len(server.messages("Application shutdown complete")) == 1


def test_auto_https_off_serves_http_only(
    settings: Settings, db: Database, tmp_path: Path, servers: list[Server]
) -> None:
    db.dispose()
    server = _start(servers, settings, tmp_path, AUTO_HTTPS="false")
    server.wait_healthy(https=False)
    assert not _listening(server.https_port)
    assert not (settings.data_dir / "tls").exists()
    with httpx.Client(base_url=server.http) as plain:
        assert plain.get("/api/v1/connection").json()["auto_https"] is False
    assert server.stop() == -signal.SIGTERM


def test_operator_certificate_keeps_the_single_tls_port(
    settings: Settings, db: Database, tmp_path: Path, servers: list[Server]
) -> None:
    db.dispose()
    own = tmp_path / "operator"
    own.mkdir()
    cert = ensure_certificate(own, (), now=datetime.now(UTC))
    server = _start(
        servers,
        settings,
        tmp_path,
        TLS_CERT_FILE=str(cert.cert_path),
        TLS_KEY_FILE=str(cert.key_path),
    )
    deadline = time.monotonic() + START_TIMEOUT
    while not healthcheck.check(server.http_port, tls=True):
        assert time.monotonic() < deadline, server.text()
        assert server.proc.poll() is None, server.text()
        time.sleep(0.05)
    assert healthcheck.check(server.http_port, tls=False) is False  # PORT speaks TLS only
    assert not _listening(server.https_port)
    assert not (settings.data_dir / "tls").exists()
    with httpx.Client(base_url=f"https://127.0.0.1:{server.http_port}", verify=False) as c:
        assert c.get("/api/v1/connection").json() == {"auto_https": False, "https_port": None}
    server.stop()
