"""One server per catalog: the catalog lock (``$DATA_DIR/locks/catalog.lock``).

Only one process may own a catalog at a time: the server (``python -m slipcase``), a restore
(``slipcase-admin restore`` and ``restore-snapshot``) or a migration (``slipcase-admin
migrate``). Each takes an exclusive, non-blocking ``flock`` on this file before it writes
anything, and holds it until it ends. The kernel releases the lock when the process exits or is
killed, so there is never a stale lock to clear by hand; the file itself is never deleted, and
its contents (pid, host name, start time, for a person looking at it) are never read by the app.

* **In use** (``EWOULDBLOCK``/``EAGAIN``): :class:`CatalogInUse`. The server prints one plain
  line on stderr, waits :data:`CONTENDED_PAUSE_SECONDS` (so a ``restart: unless-stopped``
  container does not spin) and exits :data:`EXIT_CATALOG_IN_USE`; ``slipcase-admin`` prints
  ``error: <the same text>`` and exits with the same status at once.
* **The filesystem cannot lock** (``ENOLCK``, ``ENOTSUP``/``EOPNOTSUPP``, ``ENOSYS``; some
  network and virtualised filesystems): one warning, and the caller carries on unprotected.
  Refusing to run there would be worse than the risk.
* Anything else (the file cannot be created or opened) is raised by :meth:`CatalogLock.acquire`
  as the ``OSError`` it is, and by :func:`hold_catalog` as :class:`CatalogLockError` (one plain
  line, never a traceback, in ``slipcase-admin``).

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
from functools import lru_cache
from pathlib import Path
from types import FrameType, TracebackType
from typing import Final

from slipcase.db.engine import make_private_dirs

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


@lru_cache(maxsize=128)
def _warn_unsupported(data_dir: Path) -> None:
    log.warning(
        "the filesystem of %s cannot lock files; carrying on without advisory locking",
        data_dir,
        extra={"event": "catalog_lock.unsupported", "path": str(data_dir)},
    )


def lock_unsupported(exc: OSError, data_dir: Path) -> bool:
    if exc.errno not in _UNSUPPORTED:
        return False
    _warn_unsupported(data_dir)
    return True


def catalog_lock_path(data_dir: Path) -> Path:
    return data_dir / "locks" / "catalog.lock"


def in_use_message(data_dir: Path) -> str:
    """The one message for a catalog in use (the server, restore and migrate all print it)."""
    return (
        f"another Slipcase server or a restore is using the catalog in {data_dir}. "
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

    def __init__(self, data_dir: Path, *, shared: bool = False) -> None:
        self.shared = shared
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
            mode = fcntl.LOCK_SH if self.shared else fcntl.LOCK_EX
            fcntl.flock(fd, mode | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(fd)
            if exc.errno in _CONTENDED:
                raise CatalogInUse(self.data_dir) from None
            if lock_unsupported(exc, self.data_dir):
                return False
            raise
        self._fd = fd
        if not self.shared:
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
