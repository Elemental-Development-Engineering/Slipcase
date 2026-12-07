"""The maintenance gate and the instance lock (ADR-0007 "Archive procedure" step 1; plan §13.4).

Both are advisory ``flock`` locks on files under ``$DATA_DIR/locks/``, so they work across
processes as well as threads: the server, a ``docker compose run … accession-admin`` container
and the job worker thread all see the same locks (one host kernel, one ``/data`` volume). A lock
is released when its file descriptor is closed, which the kernel also does when a process dies,
so a crash never leaves a stale lock behind.

**Maintenance gate.** Every real (non-dry-run) mutation holds the gate *shared* for its whole
pipeline run, file writes and after-commit retirements included (:meth:`MaintenanceGate.mutation`).
A backup holds it *exclusive* (:meth:`MaintenanceGate.hold`) while it snapshots the database and
copies the image files that snapshot references, so no image the snapshot names can be retired
under it and no half-finished upload can be referenced. Writer preference comes from a second
"intent" lock: the backup takes the intent lock first, after which new mutations are refused at
once with ``503 MAINTENANCE_IN_PROGRESS`` (``Retry-After``) while the ones already running drain.
Reads never touch the gate.

**Instance lock.** The server holds ``instance.lock`` shared for its lifetime; ``accession-admin
restore`` takes it exclusive and so refuses to run while an app process uses the same data
directory (and a server cannot start while a restore runs). Taken in the app's lifespan, it covers
in-process apps too; ``python -m accession`` also holds the exclusive catalog lock
(:mod:`accession.catalog_lock`), which keeps a second server off the catalog. Both refuse with
the same message (:func:`accession.catalog_lock.in_use_message`).
"""

from __future__ import annotations

import fcntl
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Final

from accession.catalog_lock import in_use_message
from accession.db.engine import make_private_dirs
from accession.errors import AppError, ErrorCode

__all__ = [
    "DEFAULT_RETRY_AFTER_SECONDS",
    "GateTimeout",
    "InstanceBusy",
    "InstanceLock",
    "MaintenanceGate",
    "lock_dir",
    "maintenance_in_progress",
]

#: ``Retry-After`` sent with ``503 MAINTENANCE_IN_PROGRESS``.
DEFAULT_RETRY_AFTER_SECONDS: Final = 10
_POLL_SECONDS: Final = 0.05


def lock_dir(data_dir: Path) -> Path:
    return data_dir / "locks"


class GateTimeout(RuntimeError):
    """The gate could not be taken in time (mutations kept running, or another backup holds it)."""


class InstanceBusy(RuntimeError):
    """The data directory is in use by another process (a running app, or a restore)."""


def maintenance_in_progress(retry_after: int = DEFAULT_RETRY_AFTER_SECONDS) -> AppError:
    return AppError(
        503,
        ErrorCode.MAINTENANCE_IN_PROGRESS,
        "A backup is in progress; changes are paused for a moment.",
        details={"retry_after_seconds": retry_after},
        hint=f"Reads still work. Retry the same request after {retry_after} seconds.",
        headers={"Retry-After": str(retry_after)},
    )


def _open(path: Path) -> int:
    make_private_dirs(path.parent)
    return os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)


def _try(fd: int, mode: int) -> bool:
    try:
        fcntl.flock(fd, mode | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


class MaintenanceGate:
    """See the module docstring. One instance per data directory is enough; it holds no state
    between calls (every call opens its own descriptors)."""

    def __init__(self, data_dir: Path, *, retry_after: int = DEFAULT_RETRY_AFTER_SECONDS) -> None:
        self.gate_path = lock_dir(data_dir) / "maintenance.lock"
        self.intent_path = lock_dir(data_dir) / "maintenance-intent.lock"
        self.retry_after = retry_after

    @contextmanager
    def mutation(self) -> Iterator[None]:
        """Hold the gate shared for one mutation; ``503 MAINTENANCE_IN_PROGRESS`` when a backup
        holds it or is waiting for it."""
        intent = _open(self.intent_path)
        try:
            if not _try(intent, fcntl.LOCK_SH):
                raise maintenance_in_progress(self.retry_after)
        finally:
            os.close(intent)
        gate = _open(self.gate_path)
        try:
            if not _try(gate, fcntl.LOCK_SH):
                raise maintenance_in_progress(self.retry_after)
            yield
        finally:
            os.close(gate)

    @contextmanager
    def hold(self, *, timeout: float = 60.0) -> Iterator[None]:
        """Hold the gate exclusive: refuse new mutations, wait up to ``timeout`` seconds for the
        running ones to finish, then yield. :class:`GateTimeout` if that does not happen."""
        intent = _open(self.intent_path)
        try:
            if not _try(intent, fcntl.LOCK_EX):
                raise GateTimeout("another maintenance task holds the gate")
            gate = _open(self.gate_path)
            try:
                deadline = time.monotonic() + timeout
                while not _try(gate, fcntl.LOCK_EX):
                    if time.monotonic() >= deadline:
                        raise GateTimeout(
                            f"running changes did not finish within {timeout:g} seconds"
                        )
                    time.sleep(_POLL_SECONDS)
                yield
            finally:
                os.close(gate)
        finally:
            os.close(intent)

    def is_held(self) -> bool:
        """True while a backup holds (or waits for) the gate."""
        intent = _open(self.intent_path)
        try:
            return not _try(intent, fcntl.LOCK_SH)
        finally:
            os.close(intent)


class InstanceLock:
    """``$DATA_DIR/locks/instance.lock``: shared for a running app, exclusive for a restore."""

    def __init__(self, data_dir: Path) -> None:
        self.path = lock_dir(data_dir) / "instance.lock"
        self._fd: int | None = None

    def acquire_shared(self) -> None:
        """Called by the server at start-up; :class:`InstanceBusy` while a restore runs."""
        if self._fd is not None:
            return
        fd = _open(self.path)
        if not _try(fd, fcntl.LOCK_SH):
            os.close(fd)
            raise InstanceBusy(in_use_message(self.path.parent.parent))
        self._fd = fd

    def release(self) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None

    @contextmanager
    def exclusive(self) -> Iterator[None]:
        """Held by ``accession-admin restore``; :class:`InstanceBusy` while an app runs."""
        fd = _open(self.path)
        try:
            if not _try(fd, fcntl.LOCK_EX):
                raise InstanceBusy(in_use_message(self.path.parent.parent))
            yield
        finally:
            os.close(fd)
