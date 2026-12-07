"""Serve one app on HTTP and on automatic HTTPS from one process (ADR-0014).

:class:`DualServer` runs two ``uvicorn.Server`` listeners on **one** asyncio event loop over the
**same** ASGI app object, so there is one copy of everything the app keeps in memory (setup
code, rate limiters, the job worker, the MCP session manager, the database engine). Uvicorn ties
the ASGI lifespan and signal handling to each ``Server``; here both belong to the coordinator
instead:

* **Lifespan, once.** One ``LifespanOn`` runs the app's start-up before either socket is opened
  and its shutdown after both listeners have stopped and drained. Each listener gets a no-op
  lifespan that only shares the real one's ``state``.
* **Signals, once.** The coordinator installs the SIGINT/SIGTERM handlers (as Uvicorn does) and
  sets ``should_exit`` on every listener; a second SIGINT forces exit. After shutdown the
  captured signals are re-raised with the previous handlers, exactly as ``uvicorn.run`` does, so
  the process ends the same way it did with one listener.
* **Exit codes.** A failed start-up (lifespan error, HTTP port unavailable) returns ``3`` as
  ``uvicorn.run`` does. The HTTPS listener can never stop the app: if its port cannot be bound
  or the certificate cannot be loaded, one warning is logged and HTTP keeps serving.

``python -m accession`` uses this only for automatic HTTPS; every other configuration still goes
through ``uvicorn.run`` unchanged.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
import socket
import threading
from collections.abc import Callable, Generator
from dataclasses import dataclass
from types import FrameType
from typing import Any

import uvicorn
from uvicorn.lifespan.on import LifespanOn

from accession.security.auto_tls import CertificateInfo

__all__ = ["EXIT_STARTUP_FAILURE", "DualServer", "HttpsListener", "uvicorn_options"]

log = logging.getLogger("accession.serve")

#: ``uvicorn.run``'s status for a failed start-up.
EXIT_STARTUP_FAILURE = 3
HANDLED_SIGNALS = (signal.SIGINT, signal.SIGTERM)
#: All interfaces inside the container; exposure is decided by the published ports.
LISTEN_HOST = "0.0.0.0"  # noqa: S104


def uvicorn_options() -> dict[str, Any]:
    """Options every listener shares (the same ones ``python -m accession`` always used)."""
    return {
        "workers": 1,
        "proxy_headers": False,  # ProxyHeadersMiddleware, from TRUSTED_PROXIES only
        "forwarded_allow_ips": "",
        "access_log": False,
        "log_config": None,
        "server_header": False,
    }


@dataclass(frozen=True, slots=True)
class HttpsListener:
    """What the automatic HTTPS listener needs: its port and the certificate to serve."""

    port: int
    certificate: CertificateInfo


class _SharedLifespan:
    """Stands in for each listener's lifespan: the coordinator runs the real one once."""

    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state
        self.should_exit = False

    async def startup(self) -> None:
        return None

    async def shutdown(self) -> None:
        return None


class _Listener(uvicorn.Server):
    """A Uvicorn server whose signals belong to :class:`DualServer`."""

    @contextlib.contextmanager
    def capture_signals(self) -> Generator[None]:
        yield


def _bind(port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((LISTEN_HOST, port))
        sock.set_inheritable(True)
    except OSError:
        sock.close()
        raise
    return sock


class DualServer:
    """See the module docstring. ``on_https_started`` is called once the HTTPS socket serves."""

    def __init__(
        self,
        app: Any,
        *,
        http_port: int,
        https: HttpsListener | None,
        on_https_started: Callable[[HttpsListener, int], None] | None = None,
        host: str = LISTEN_HOST,
    ) -> None:
        self.app = app
        self.host = host
        self.http_port = http_port
        self.https = https
        self.on_https_started = on_https_started
        self.listeners: list[_Listener] = []
        self.should_exit = False
        self.force_exit = False
        self._captured_signals: list[int] = []
        #: Set once start-up has finished (both listeners serving, or HTTPS given up).
        self.started = threading.Event()
        self.https_port: int | None = None

    # ------------------------------------------------------------------ signals

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        self._captured_signals.append(sig)
        if self.should_exit and sig == signal.SIGINT:
            self.force_exit = True
        else:
            self.should_exit = True
        for listener in self.listeners:
            listener.should_exit = True
            listener.force_exit = listener.force_exit or self.force_exit

    def request_exit(self) -> None:
        """Stop as SIGTERM would, without a signal (tests, embedding)."""
        self.should_exit = True
        for listener in self.listeners:
            listener.should_exit = True

    @contextlib.contextmanager
    def _capture_signals(self) -> Generator[None]:
        if threading.current_thread() is not threading.main_thread():
            yield
            return
        original = {sig: signal.signal(sig, self.handle_exit) for sig in HANDLED_SIGNALS}
        try:
            yield
        finally:
            for sig, handler in original.items():
                signal.signal(sig, handler)
        for captured in reversed(self._captured_signals):
            signal.raise_signal(captured)

    def run(self) -> int:
        """Serve until a signal; return the process exit status."""
        try:
            with self._capture_signals():
                return asyncio.run(self.serve())
        except KeyboardInterrupt:  # a re-raised SIGINT, as uvicorn.run swallows it
            return 0 if self.started.is_set() else EXIT_STARTUP_FAILURE

    # ------------------------------------------------------------------ serving

    def _config(self, port: int, **extra: Any) -> uvicorn.Config:
        return uvicorn.Config(
            self.app, host=self.host, port=port, lifespan="off", **uvicorn_options(), **extra
        )

    async def serve(self) -> int:
        http_config = self._config(self.http_port)
        http_config.load()
        lifespan = LifespanOn(
            uvicorn.Config(self.app, lifespan="on", **uvicorn_options())  # the app's lifespan
        )
        await lifespan.startup()
        if lifespan.should_exit:
            return EXIT_STARTUP_FAILURE
        shared = _SharedLifespan(lifespan.state)
        http = _Listener(http_config)
        http.lifespan = shared
        self.listeners.append(http)
        if self.should_exit:
            http.should_exit = True
        try:
            try:
                await http.startup()  # binds PORT; on failure Uvicorn logs it and exits 3
            except SystemExit:
                return EXIT_STARTUP_FAILURE
            https = await self._start_https(shared)
            self.started.set()
            await self._main_loop()
            await asyncio.gather(*(s.shutdown(sockets=None) for s in self.listeners))
            if https is not None:
                https.close()
        finally:
            if not self.force_exit:
                await lifespan.shutdown()
        return 0

    async def _start_https(self, shared: _SharedLifespan) -> socket.socket | None:
        plan = self.https
        if plan is None or self.should_exit:
            return None
        sock: socket.socket | None = None
        try:
            config = self._config(
                plan.port,
                ssl_certfile=str(plan.certificate.cert_path),
                ssl_keyfile=str(plan.certificate.key_path),
            )
            config.load()  # builds the SSL context: a bad certificate fails here
            sock = _bind(plan.port)
            listener = _Listener(config)
            listener.lifespan = shared
            await listener.startup(sockets=[sock])
        except (OSError, ValueError, SystemExit) as exc:
            if sock is not None:
                sock.close()
            log.warning(
                "automatic HTTPS is off: could not serve HTTPS on port %s (%s); "
                "HTTP keeps working on port %s",
                plan.port,
                exc,
                self.http_port,
                extra={
                    "event": "startup.auto_https_unavailable",
                    "detail": {"port": plan.port, "error": str(exc)},
                },
            )
            return None
        self.listeners.append(listener)
        self.https_port = int(sock.getsockname()[1])
        if self.on_https_started is not None:
            self.on_https_started(plan, self.https_port)
        return sock

    async def _main_loop(self) -> None:
        counter = 0
        while True:
            for listener in self.listeners:
                await listener.on_tick(counter)  # refreshes the Date header once a second
            if self.should_exit or any(s.should_exit for s in self.listeners):
                self.request_exit()
                return
            counter = (counter + 1) % 864000
            await asyncio.sleep(0.1)
