"""``python -m accession``: run the single Uvicorn process (plan §3.1, D11, D29, ADR-0014).

Listens on ``0.0.0.0:$PORT``. Serves HTTPS itself on that port when ``TLS_CERT_FILE`` and
``TLS_KEY_FILE`` are both set. Otherwise, with ``AUTO_HTTPS`` on (the default), the same process
also serves the same app over HTTPS on ``0.0.0.0:$HTTPS_PORT`` (8443) with a self-signed
certificate kept in ``$DATA_DIR/tls/`` (:mod:`accession.serve`, :mod:`accession.security.auto_tls`).
Automatic HTTPS never stops the app from starting: if the certificate cannot be made or the port
cannot be used, one warning is logged and HTTP keeps serving. Forwarded headers are handled by
``ProxyHeadersMiddleware`` from ``TRUSTED_PROXIES`` only, so Uvicorn's own proxy-header support
is switched off. One worker, no reload.

One server per catalog: before anything else writes to ``$DATA_DIR`` (the app, its migrations,
its jobs), the process takes the catalog lock (:mod:`accession.catalog_lock`) and holds it until
it exits. Here, not in :func:`accession.main.create_app` or the lifespan, so in-process test apps
and the health check never take it.

Exit status: ``2`` for a configuration error, ``1`` when ``$DATA_DIR`` (or ``$DATA_DIR/db``)
cannot be created or written — one log line names the path, the effective UID/GID and the
``chown`` fix — ``75`` when another Accession server or a restore is using the catalog (one plain
line on stderr, after a 5-second pause), ``77`` when the restore journal says a restore started and
did not finish (checked after the lock; the same one line and pause:
:func:`accession.services.portability.journal.unfinished_message`), and ``3`` (Uvicorn) when
another start-up step fails.
"""

from __future__ import annotations

import logging
import sys

import uvicorn
from fastapi import FastAPI

from accession import catalog_lock
from accession.catalog_lock import EXIT_CATALOG_IN_USE, CatalogInUse, CatalogLock
from accession.config import ConfigError, Settings, load_settings
from accession.log import configure_logging, log_always
from accession.security.auto_tls import (
    AutoHttpsStatus,
    CertificateError,
    container_hostname,
    ensure_certificate,
)
from accession.serve import DualServer, HttpsListener, uvicorn_options
from accession.services.portability import journal

#: Exit status when ``$DATA_DIR`` cannot be created or written (2 is a configuration error).
EXIT_DATA_DIR = 1

log = logging.getLogger("accession.serve")


def _https_listener(settings: Settings) -> HttpsListener | None:
    """The automatic HTTPS listener to start, or ``None`` (with one warning) when the
    certificate cannot be made."""
    if settings.https_hosts_ignored:
        log.warning(
            "HTTPS_HOSTS: left out of the HTTPS certificate: %s",
            "; ".join(f"{item!r} ({why})" for item, why in settings.https_hosts_ignored),
            extra={
                "event": "startup.auto_https_hosts_ignored",
                "detail": {"ignored": [item for item, _ in settings.https_hosts_ignored]},
            },
        )
    try:
        certificate = ensure_certificate(
            settings.data_dir, settings.https_names, hostname=container_hostname()
        )
    except CertificateError as exc:
        log.warning(
            "automatic HTTPS is off: %s; HTTP keeps working on port %s",
            exc,
            settings.port,
            extra={"event": "startup.auto_https_unavailable", "detail": {"error": str(exc)}},
        )
        return None
    if certificate.generated:
        log.info(
            "made a new self-signed HTTPS certificate (%s)",
            certificate.reason,
            extra={"event": "startup.auto_https_certificate", "path": str(certificate.cert_path)},
        )
    return HttpsListener(port=settings.https_port, certificate=certificate)


def _serve_auto_https(app: FastAPI, settings: Settings, listener: HttpsListener) -> int:
    """HTTP and automatic HTTPS from one process (:class:`accession.serve.DualServer`)."""

    def started(plan: HttpsListener, port: int) -> None:
        cert = plan.certificate
        status = AutoHttpsStatus(
            port=port, published_port=settings.published_https_port or port, certificate=cert
        )
        app.state.auto_https = status  # GET /api/v1/connection reads it
        log.info(
            "automatic HTTPS on port %s (published as %s); certificate SHA-256 fingerprint %s, "
            "valid until %s, names %s",
            port,
            status.published_port,
            cert.fingerprint_sha256,
            cert.not_after.date().isoformat(),
            ", ".join([*cert.dns_names, *cert.ip_addresses]),
            extra={
                "event": "startup.auto_https",
                "detail": {
                    "port": port,
                    "published_port": status.published_port,
                    "fingerprint_sha256": cert.fingerprint_sha256,
                    "not_after": cert.not_after.isoformat(),
                },
            },
        )

    return DualServer(app, http_port=settings.port, https=listener, on_https_started=started).run()


def main() -> int:
    try:
        settings = load_settings()
        settings.check_runtime_files()
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    configure_logging(settings.log_level)
    from accession.main import check_data_dir
    from accession.storage import DataDirError

    try:
        check_data_dir(settings)  # logs the one-line fix; a restart loop is visible (R1-11)
    except DataDirError:
        return EXIT_DATA_DIR
    lock = CatalogLock(settings.data_dir)
    try:
        lock.acquire()
    except CatalogInUse as exc:
        print(f"Accession did not start: {exc}", file=sys.stderr, flush=True)
        catalog_lock.pause_before_exit()
        return EXIT_CATALOG_IN_USE
    except OSError as exc:
        error = DataDirError(settings.data_dir, lock.path, exc.strerror or type(exc).__name__)
        log_always(log, logging.CRITICAL, str(error), extra={"path": str(lock.path)})
        return EXIT_DATA_DIR
    unfinished = journal.read_journal(settings.data_dir)
    if unfinished.state == "started":  # the catalog may be half restored: never serve it
        lock.release()
        message = journal.unfinished_message(settings.data_dir, unfinished)
        print(f"Accession did not start: {message}", file=sys.stderr, flush=True)
        catalog_lock.pause_before_exit()
        return journal.EXIT_RESTORE_INCOMPLETE
    try:
        return _serve(settings)  # the lock is held for the life of the process
    finally:
        lock.release()


def _serve(settings: Settings) -> int:
    from accession.main import create_app

    app = create_app(settings)
    app.state.data_dir_checked = True
    if settings.auto_https_active:
        listener = _https_listener(settings)
        if listener is not None:
            return _serve_auto_https(app, settings, listener)
    tls: dict[str, str] = {}
    if settings.tls_cert_file is not None and settings.tls_key_file is not None:
        tls = {
            "ssl_certfile": str(settings.tls_cert_file),
            "ssl_keyfile": str(settings.tls_key_file),
        }
    uvicorn.run(
        app,
        host="0.0.0.0",  # noqa: S104 - container-internal listener; exposure is set by compose
        port=settings.port,
        **uvicorn_options(),
        **tls,  # type: ignore[arg-type]
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
