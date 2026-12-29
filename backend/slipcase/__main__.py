"""Run the HTTP server under exclusive catalog ownership."""

from __future__ import annotations

import logging
import sys

import uvicorn

from slipcase import catalog_lock
from slipcase.catalog_layout import bootstrap_catalog
from slipcase.catalog_lock import EXIT_CATALOG_IN_USE, CatalogInUse, CatalogLock
from slipcase.config import ConfigError, Settings, load_settings
from slipcase.log import configure_logging, log_always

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
    from slipcase.storage import DataDirError, require_data_root

    lock = CatalogLock(settings.data_dir)
    try:
        require_data_root(settings.data_dir)
        lock.acquire()
    except DataDirError as exc:
        print(str(exc), file=sys.stderr, flush=True)
        return EXIT_DATA_DIR
    except CatalogInUse as exc:
        print(f"Slipcase did not start: {exc}", file=sys.stderr, flush=True)
        catalog_lock.pause_before_exit()
        return EXIT_CATALOG_IN_USE
    except OSError as exc:
        error = DataDirError(settings.data_dir, lock.path, exc.strerror or type(exc).__name__)
        log_always(
            log,
            logging.CRITICAL,
            str(error),
            extra={"event": "startup.data_dir_unwritable", "path": str(lock.path)},
        )
        return EXIT_DATA_DIR
    try:
        try:
            bootstrap_catalog(settings.data_dir)
            check_data_dir(settings)
        except (DataDirError, OSError) as exc:
            if isinstance(exc, OSError):
                log.critical("cannot open catalog: %s", exc)
            return EXIT_DATA_DIR
        return _serve(settings)  # the lock is held for the life of the process
    finally:
        lock.release()


def _serve(settings: Settings) -> int:
    from slipcase.main import create_app

    app = create_app(settings)
    app.state.catalog_lock = None  # main owns the lock until Uvicorn exits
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
