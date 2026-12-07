"""One server per catalog: the catalog lock (``$DATA_DIR/locks/catalog.lock``).

Only one process may own a catalog at a time: the server (``python -m accession``), a restore
(``accession-admin restore`` and ``restore-snapshot``) or a migration (``accession-admin
migrate``). Each takes an exclusive, non-blocking ``flock`` on this file before it writes
anything, and holds it until it ends. The kernel releases the lock when the process exits or is
killed, so there is never a stale lock to clear by hand; the file itself is never deleted, and
its contents (pid, host name, start time, for a person looking at it) are never read by the app.

* **In use** (``EWOULDBLOCK``/``EAGAIN``): :class:`CatalogInUse`. The server prints one plain
  line on stderr, waits :data:`CONTENDED_PAUSE_SECONDS` (so a ``restart: unless-stopped``
  container does not spin) and exits :data:`EXIT_CATALOG_IN_USE`; ``accession-admin`` prints
  ``error: <the same text>`` and exits with the same status at once.
* **The filesystem cannot lock** (``ENOLCK``, ``ENOTSUP``/``EOPNOTSUPP``, ``ENOSYS``; some
  network and virtualised filesystems): one warning, and the caller carries on unprotected.
  Refusing to run there would be worse than the risk.
* Anything else (the file cannot be created or opened) is raised by :meth:`CatalogLock.acquire`
  as the ``OSError`` it is, and by :func:`hold_catalog` as :class:`CatalogLockError` (one plain
  line, never a traceback, in ``accession-admin``).

Taken only by those entry points, never by :func:`accession.main.create_app` or its lifespan
(the in-process test apps), the health check, or the admin commands meant to run next to a live
server (``backup``, ``export``, ``snapshot``, ``hosts``, ``tokens``, ``doctor`` …). The M8-03
instance lock (:class:`accession.services.portability.gate.InstanceLock`) still covers the
in-process app against a restore.

The file lives in ``$DATA_DIR/locks/`` with the other advisory locks: backups, exports and
restores never read or replace that directory, and the "is this a fresh catalog" checks look at
``db/`` and ``images/`` only.
"""

from __future__ import annotations

import errno
import fcntl
import logging
import os
import signal
import socket
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType, TracebackType
from typing import Final

from accession.db.engine import make_private_dirs

__all__ = [
    "CONTENDED_PAUSE_SECONDS",
    "EXIT_CATALOG_IN_USE",
    "CatalogInUse",
    "CatalogLock",
    "CatalogLockError",
    "catalog_lock_path",
    "hold_catalog",
    "in_use_message",
    "pause_before_exit",
]

log = logging.getLogger(__name__)

#: Exit status when another process owns the catalog (``EX_TEMPFAIL``: try again later).
EXIT_CATALOG_IN_USE: Final = 75
#: How long the refused server waits before it exits, so a restart loop is slow, not hot.
CONTENDED_PAUSE_SECONDS: Final = 5.0

_CONTENDED: Final = frozenset({errno.EWOULDBLOCK, errno.EAGAIN})
_UNSUPPORTED: Final = frozenset({errno.ENOLCK, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS})


def catalog_lock_path(data_dir: Path) -> Path:
    return data_dir / "locks" / "catalog.lock"


def in_use_message(data_dir: Path) -> str:
    """The one message for a catalog in use (the server, restore and migrate all print it)."""
    return (
        f"another Accession server or a restore is using the catalog in {data_dir}. "
        "Stop the other one first (find it with `docker ps`), then try again."
    )


class CatalogInUse(Exception):
    """Another process holds the catalog lock; ``str()`` is :func:`in_use_message`."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        super().__init__(in_use_message(data_dir))


class CatalogLockError(Exception):
    """The catalog lock cannot be taken at all (``locks/`` or the file cannot be made or
    opened); ``str()`` is one plain line. Nothing has been changed."""

    def __init__(self, data_dir: Path, cause: OSError) -> None:
        self.data_dir = data_dir
        reason = cause.strerror or str(cause)
        super().__init__(
            f"cannot take the catalog lock {catalog_lock_path(data_dir)} ({reason}); "
            "nothing was changed"
        )


class CatalogLock:
    """An exclusive ``flock`` on :func:`catalog_lock_path`, held from :meth:`acquire` until
    :meth:`release` (or the end of the process). Also a context manager."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.path = catalog_lock_path(data_dir)
        self._fd: int | None = None

    def acquire(self) -> bool:
        """``True`` once held; ``False`` when this filesystem cannot lock (one warning logged;
        carry on). :class:`CatalogInUse` when another process holds it; ``OSError`` when the
        file cannot be created or opened."""
        if self._fd is not None:
            return True
        make_private_dirs(self.path.parent)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(fd)
            if exc.errno in _CONTENDED:
                raise CatalogInUse(self.data_dir) from None
            if exc.errno in _UNSUPPORTED:
                log.warning(
                    "the filesystem of %s cannot lock files (%s), so Accession cannot make sure "
                    "no other server or restore uses this catalog at the same time; carrying on",
                    self.data_dir,
                    errno.errorcode.get(exc.errno or 0, exc.errno),
                    extra={
                        "event": "catalog_lock.unsupported",
                        "path": str(self.path),
                        "detail": {"errno": errno.errorcode.get(exc.errno or 0)},
                    },
                )
                return False
            raise
        self._fd = fd
        _note_holder(fd)
        return True

    def release(self) -> None:
        if self._fd is not None:
            os.close(self._fd)  # closing the descriptor releases the flock
            self._fd = None

    def __enter__(self) -> CatalogLock:
        self.acquire()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.release()


def _note_holder(fd: int) -> None:
    """Who holds it, for a person reading the file. Best effort; nothing reads it back."""
    started = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    text = f"pid {os.getpid()} host {socket.gethostname()} since {started}\n"
    try:
        os.ftruncate(fd, 0)
        os.pwrite(fd, text.encode(), 0)
    except OSError:
        pass


@contextmanager
def hold_catalog(data_dir: Path) -> Iterator[None]:
    """Hold the catalog lock for a block (restore, restore-snapshot, migrate).

    :class:`CatalogInUse` when another process holds it; :class:`CatalogLockError` when it cannot
    be taken at all. An ``OSError`` from the block itself is not changed."""
    lock = CatalogLock(data_dir)
    try:
        lock.acquire()
    except OSError as exc:
        raise CatalogLockError(data_dir, exc) from exc
    try:
        yield
    finally:
        lock.release()


class _StopPause(Exception):
    pass


def _stop_pause(signum: int, frame: FrameType | None) -> None:
    raise _StopPause


def pause_before_exit() -> None:
    """Wait :data:`CONTENDED_PAUSE_SECONDS`, ending at once on SIGTERM/SIGINT (``docker
    stop``: as PID 1 the process would otherwise ignore SIGTERM for the whole pause)."""
    if threading.current_thread() is not threading.main_thread():
        time.sleep(CONTENDED_PAUSE_SECONDS)
        return
    handled = (signal.SIGTERM, signal.SIGINT)
    previous = {sig: signal.signal(sig, _stop_pause) for sig in handled}
    try:
        time.sleep(CONTENDED_PAUSE_SECONDS)
    except _StopPause:
        pass
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    sys.stderr.flush()
