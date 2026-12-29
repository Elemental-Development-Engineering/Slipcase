"""The data directory: start-up preflight (R1-11) and filesystem classification (I-02).

* :func:`preflight_data_dir` runs at startup. If ``$DATA_DIR`` or ``$DATA_DIR/current/db``
  cannot be created or written (or an existing database file is not writable), it raises
  :class:`DataDirError` whose message names the path, the process's effective UID/GID and the
  fix. ``python -m slipcase`` logs that one message and exits non-zero, so a mis-owned bind
  mount shows up as a restarting container instead of a "healthy" one with no setup code.
* :func:`filesystem_type` reads the filesystem type of a path from Linux mountinfo, and
  :func:`filesystem_warning` explains why SQLite WAL is unsafe there: WAL shared memory is not
  coherent across processes on Docker Desktop's shared folders (virtiofs, gRPC FUSE,
  ``fakeowner``, 9p, ...) or on network filesystems. Used by ``slipcase-admin doctor`` and as a
  one-time start-up warning.
* :func:`is_disk_full` / :func:`disk_full` (M8-08): a write that finds the volume full
  (``ENOSPC``/``EDQUOT`` from a file write, ``SQLITE_FULL`` from the database) is answered
  ``503 STORAGE_UNAVAILABLE`` with ``reason: disk_full`` instead of a bare ``500``. Nothing was
  kept: the transaction rolled back and a staged image file was removed, so the client may retry
  with the same ``Idempotency-Key`` once space is freed.
"""

from __future__ import annotations

import errno
import os
import sqlite3
from pathlib import Path
from typing import Final, Literal

from joinery.db.engine import make_private_dirs

from slipcase.config import Settings
from slipcase.db.readiness import check_storage_writable
from slipcase.errors import AppError, ErrorCode

__all__ = [
    "SHARED_FOLDER_FS",
    "DataDirError",
    "FilesystemKind",
    "chown_hint",
    "classify_filesystem",
    "database_busy",
    "disk_full",
    "filesystem_type",
    "filesystem_warning",
    "is_database_busy",
    "is_disk_full",
    "preflight_data_dir",
    "require_data_root",
    "storage_error",
]

#: ``errno`` values of a write that found no space (quota included).
DISK_FULL_ERRNOS: Final = frozenset({errno.ENOSPC, errno.EDQUOT})

#: Host-folder sharing filesystems of Docker Desktop and desktop VMs (macOS/Windows hosts).
SHARED_FOLDER_FS = frozenset(
    {
        "fakeowner",  # Docker Desktop for Mac (virtiofs with ownership emulation)
        "virtiofs",
        "fuse.grpcfuse",  # Docker Desktop gRPC FUSE
        "grpcfuse",
        "osxfs",  # legacy Docker for Mac
        "9p",  # WSL2 / Plan 9 shares
        "drvfs",  # WSL Windows drives
        "vboxsf",  # VirtualBox shared folders
        "vmhgfs",
        "fuse.vmhgfs-fuse",  # VMware shared folders
        "prl_fs",  # Parallels shared folders
    }
)
_NETWORK_FS = frozenset({"sshfs", "afpfs", "davfs", "ceph", "glusterfs", "lustre", "gpfs"})
_NETWORK_PREFIXES = ("nfs", "cifs", "smb")  # nfs, nfs4, cifs, smb3, smbfs, ...

FilesystemKind = Literal["shared_folder", "network"]


def filesystem_type(path: Path, mountinfo: Path = Path("/proc/self/mountinfo")) -> str | None:
    """Filesystem type of ``path`` from Linux mountinfo (None when unknown/not Linux)."""
    try:
        lines = mountinfo.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    target = str(path.resolve())
    best: tuple[int, str] | None = None
    for line in lines:
        left, sep, right = line.partition(" - ")
        if not sep:
            continue
        fields = left.split()
        if len(fields) < 5:
            continue
        mount_point = fields[4].replace("\\040", " ")
        if (
            target == mount_point
            or target.startswith(mount_point.rstrip("/") + "/")
            or mount_point == "/"
        ):
            fs_type = right.split()[0] if right.split() else ""
            if best is None or len(mount_point) > best[0]:
                best = (len(mount_point), fs_type)
    return None if best is None else best[1]


def classify_filesystem(fs_type: str) -> FilesystemKind | None:
    """``shared_folder`` / ``network`` when SQLite WAL is unsafe on ``fs_type``, else None."""
    fs = fs_type.strip().lower()
    if fs in SHARED_FOLDER_FS:
        return "shared_folder"
    if fs in _NETWORK_FS or fs.startswith(_NETWORK_PREFIXES) or fs.startswith("fuse"):
        return "network"  # any other FUSE filesystem: no WAL shared-memory guarantees
    return None


def filesystem_warning(path: Path, fs_type: str) -> str | None:
    """Operator-facing warning for ``path`` on ``fs_type``, or None when it is local disk."""
    kind = classify_filesystem(fs_type)
    if kind is None:
        return None
    if kind == "shared_folder":
        what = "a host shared folder (e.g. a Docker Desktop bind mount)"
    else:
        what = "a network or FUSE filesystem"
    return (
        f"{path} is on {fs_type}, {what}: SQLite WAL needs a local filesystem, or writes by "
        "one process can be invisible to another (e.g. the server vs. `docker exec "
        "slipcase-admin`). On Docker Desktop (macOS/Windows) use a named volume for /data "
        "instead of a bind mount; elsewhere put DATA_DIR on local disk."
    )


def chown_hint(data_dir: Path) -> str:
    uid, gid = os.geteuid(), os.getegid()
    return (
        f"give uid {uid} / gid {gid} the host directory mounted at {data_dir}, e.g. "
        f"`sudo chown -R {uid}:{gid} <host dir>`; for a named volume, run the one-time chown in "
        "docs/deployment.md §2 step 1a"
    )


class DataDirError(Exception):
    """The data directory cannot be used; ``str()`` is the one-line operator message."""

    def __init__(self, data_dir: Path, path: Path, reason: str) -> None:
        self.data_dir = data_dir
        self.path = path
        self.reason = reason
        if path.is_symlink():
            super().__init__(
                f"Cannot start: {path} is a symbolic link. "
                "Use a real directory for DATA_DIR and its database directory."
            )
            return
        super().__init__(
            f"Cannot start: {path} is not writable ({reason}) by the server process "
            f"(uid {os.geteuid()}, gid {os.getegid()}). DATA_DIR is {data_dir}. "
            f"Fix: {chown_hint(data_dir)}, then restart the container."
        )


def _reason(exc: OSError) -> str:
    return exc.strerror or exc.__class__.__name__


def require_data_root(data_dir: Path) -> None:
    """Check before creating locks or promoting a generation under this root."""
    if data_dir.is_symlink():
        raise DataDirError(data_dir, data_dir, "symbolic link")


def preflight_data_dir(settings: Settings) -> None:
    """Create ``$DATA_DIR/current/db`` (mode 0700) and prove both directories are writable.

    Raises :class:`DataDirError`. An existing database file (and its ``-wal``/``-shm``) must
    also be readable and writable, or SQLite would fail on the first write.
    """
    data_dir = settings.data_dir
    require_data_root(data_dir)
    db_dir = data_dir / "current" / "db"
    try:
        if data_dir.is_dir() and not os.access(data_dir, os.W_OK):
            raise DataDirError(data_dir, data_dir, "cannot create files")
        db_dir = settings.database_path.parent
        make_private_dirs(db_dir)
    except OSError as exc:
        failed = Path(exc.filename) if exc.filename else db_dir
        raise DataDirError(data_dir, failed, _reason(exc)) from exc
    for directory in (data_dir, db_dir):
        if not check_storage_writable(directory):
            raise DataDirError(data_dir, directory, "cannot create files")
    db = settings.database_path
    for path in (db, db.with_name(db.name + "-wal"), db.with_name(db.name + "-shm")):
        if path.exists() and not os.access(path, os.R_OK | os.W_OK):
            raise DataDirError(data_dir, path, "file not readable and writable")


def is_disk_full(exc: BaseException) -> bool:
    """Whether ``exc`` (or the driver error it wraps) says the volume or database is full."""
    # SQLAlchemy's DBAPIError keeps the driver error in ``orig``. The context chain matters too:
    # SQLite may roll the whole transaction back on SQLITE_FULL, so the error that surfaces is
    # the failed ``ROLLBACK TO SAVEPOINT`` raised while handling the full one.
    seen: set[int] = set()
    pending: list[BaseException] = [exc]
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, sqlite3.Error):
            if getattr(current, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL:
                return True
        elif isinstance(current, OSError) and current.errno in DISK_FULL_ERRNOS:
            return True
        for linked in (getattr(current, "orig", None), current.__cause__, current.__context__):
            if isinstance(linked, BaseException):
                pending.append(linked)
    return False


def disk_full() -> AppError:
    """``503 STORAGE_UNAVAILABLE`` (``reason: disk_full``); never names a path."""
    return AppError(
        503,
        ErrorCode.STORAGE_UNAVAILABLE,
        "The data volume is full; nothing was saved.",
        details={"reason": "disk_full"},
        hint="Free space on the volume that holds DATA_DIR, then retry with the same "
        "Idempotency-Key.",
        headers={"Retry-After": "60"},
    )


#: Primary SQLite result codes of a lock that could not be taken (``SQLITE_BUSY``/``LOCKED``).
_BUSY_CODES: Final = frozenset({sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED})


def is_database_busy(exc: BaseException) -> bool:
    """Whether ``exc`` (or the driver error it wraps) is a writer lock held past the busy
    timeout: ``SQLITE_BUSY``/``SQLITE_LOCKED``, or the driver's ``database is locked`` text."""
    seen: set[int] = set()
    pending: list[BaseException] = [exc]
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, sqlite3.Error):
            code = getattr(current, "sqlite_errorcode", None)
            if code is not None and (code & 0xFF) in _BUSY_CODES:
                return True
            if "database is locked" in str(current):
                return True
        for linked in (getattr(current, "orig", None), current.__cause__, current.__context__):
            if isinstance(linked, BaseException):
                pending.append(linked)
    return False


def database_busy() -> AppError:
    """``503 STORAGE_UNAVAILABLE`` (``reason: database_busy``); never names a path or SQL."""
    return AppError(
        503,
        ErrorCode.STORAGE_UNAVAILABLE,
        "The database is busy; nothing was saved.",
        details={"reason": "database_busy"},
        hint="Another process held the database write lock too long. Retry the same request "
        "with the same Idempotency-Key.",
        headers={"Retry-After": "1"},
    )


def storage_error(exc: BaseException) -> AppError | None:
    """The ``503`` a database error maps to (full volume, busy lock), or ``None`` for others."""
    if is_disk_full(exc):
        return disk_full()
    if is_database_busy(exc):
        return database_busy()
    return None
