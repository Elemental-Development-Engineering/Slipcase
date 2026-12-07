"""Advisory cross-process locks for catalog mutations and backups.

Every real (non-dry-run) mutation holds the gate *shared* for its whole
pipeline run, file writes and after-commit retirements included (:meth:`MaintenanceGate.mutation`).
A backup holds it *exclusive* (:meth:`MaintenanceGate.hold`) while it snapshots the database and
copies the image files that snapshot references, so no image the snapshot names can be retired
under it and no half-finished upload can be referenced. Writer preference comes from a second
"intent" lock: the backup takes the intent lock first, after which new mutations are refused at
once with ``503 MAINTENANCE_IN_PROGRESS`` (``Retry-After``) while the ones already running drain.
Reads never touch the gate.
"""

from __future__ import annotations

import fcntl
import os
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Final

from slipcase.catalog_lock import lock_unsupported
from slipcase.db.engine import make_private_dirs
from slipcase.errors import AppError, ErrorCode

__all__ = [
    "DEFAULT_RETRY_AFTER_SECONDS",
    "GateTimeout",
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


def _try(fd: int, mode: int, data_dir: Path) -> bool:
    try:
        fcntl.flock(fd, mode | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    except OSError as exc:
        if not lock_unsupported(exc, data_dir):
            raise
    return True


class MaintenanceGate:
    """See the module docstring. One instance per data directory is enough; it holds no state
    between calls (every call opens its own descriptors)."""

    def __init__(self, data_dir: Path, *, retry_after: int = DEFAULT_RETRY_AFTER_SECONDS) -> None:
        self.data_dir = data_dir
        self.gate_path = lock_dir(data_dir) / "maintenance.lock"
        self.intent_path = lock_dir(data_dir) / "maintenance-intent.lock"
        self.retry_after = retry_after

    @contextmanager
    def mutation(self) -> Iterator[None]:
        """Hold the gate shared for one mutation; ``503 MAINTENANCE_IN_PROGRESS`` when a backup
        holds it or is waiting for it."""
        with ExitStack() as stack:
            intent = _open(self.intent_path)
            try:
                if not _try(intent, fcntl.LOCK_SH, self.data_dir):
                    raise maintenance_in_progress(self.retry_after)
                gate = _open(self.gate_path)
                stack.callback(os.close, gate)
                if not _try(gate, fcntl.LOCK_SH, self.data_dir):
                    raise maintenance_in_progress(self.retry_after)
            finally:
                os.close(intent)
            yield

    @contextmanager
    def hold(self, *, timeout: float = 60.0) -> Iterator[None]:
        """Hold the gate exclusive: refuse new mutations, wait up to ``timeout`` seconds for the
        running ones to finish, then yield. :class:`GateTimeout` if that does not happen."""
        intent = _open(self.intent_path)
        try:
            if not _try(intent, fcntl.LOCK_EX, self.data_dir):
                raise GateTimeout("another maintenance task holds the gate")
            gate = _open(self.gate_path)
            try:
                deadline = time.monotonic() + timeout
                while not _try(gate, fcntl.LOCK_EX, self.data_dir):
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
            return not _try(intent, fcntl.LOCK_SH, self.data_dir)
        finally:
            os.close(intent)
