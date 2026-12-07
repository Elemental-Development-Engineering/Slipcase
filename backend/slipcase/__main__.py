"""Run one Uvicorn listener on PORT, optionally with operator-provided TLS.

One server per catalog: before anything else writes to ``$DATA_DIR`` (the app, its migrations,
its jobs), the process takes the catalog lock (:mod:`slipcase.catalog_lock`) and holds it until
it exits. Here, not in :func:`slipcase.main.create_app` or the lifespan, so in-process test apps
and the health check never take it.

Exit status: ``2`` for a configuration error, ``1`` when ``$DATA_DIR`` (or ``$DATA_DIR/db``)
cannot be created or written — one log line names the path, the effective UID/GID and the
``chown`` fix — ``75`` when another Slipcase server or a restore is using the catalog (one plain
line on stderr, after a 5-second pause), ``77`` when the restore journal says a restore started and
did not finish (checked after the lock; the same one line and pause:
:func:`slipcase.services.portability.journal.unfinished_message`), and ``3`` (Uvicorn) when
another start-up step fails.
"""

from __future__ import annotations

import logging
import sys

import uvicorn

from slipcase import catalog_lock
from slipcase.catalog_lock import EXIT_CATALOG_IN_USE, CatalogInUse, CatalogLock
from slipcase.config import ConfigError, Settings, load_settings
from slipcase.log import configure_logging, log_always
from slipcase.services.portability import journal

#: Exit status when ``$DATA_DIR`` cannot be created or written (2 is a configuration error).
EXIT_DATA_DIR = 1

log = logging.getLogger("slipcase.serve")


def main() -> int:
    try:
        settings = load_settings()
        settings.check_runtime_files()
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    configure_logging(settings.log_level)
    from slipcase.main import check_data_dir
    from slipcase.storage import DataDirError

    try:
        check_data_dir(settings)  # logs the one-line fix; a restart loop is visible (R1-11)
    except DataDirError:
        return EXIT_DATA_DIR
    lock = CatalogLock(settings.data_dir)
    try:
        lock.acquire()
    except CatalogInUse as exc:
        print(f"Slipcase did not start: {exc}", file=sys.stderr, flush=True)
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
        print(f"Slipcase did not start: {message}", file=sys.stderr, flush=True)
        catalog_lock.pause_before_exit()
        return journal.EXIT_RESTORE_INCOMPLETE
    try:
        return _serve(settings)  # the lock is held for the life of the process
    finally:
        lock.release()


def _serve(settings: Settings) -> int:
    from slipcase.main import create_app

    app = create_app(settings)
    app.state.data_dir_checked = True
    uvicorn.run(
        app,
        host="0.0.0.0",  # noqa: S104 - container-internal listener; exposure is set by compose
        port=settings.port,
        workers=1,
        proxy_headers=False,
        forwarded_allow_ips="",
        access_log=False,
        log_config=None,
        server_header=False,
        ssl_certfile=str(settings.tls_cert_file) if settings.tls_cert_file else None,
        ssl_keyfile=str(settings.tls_key_file) if settings.tls_key_file else None,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
