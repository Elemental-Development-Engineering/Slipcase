"""Consistent SQLite snapshots and restores (M1-10, ADR-0007 "Backups", plan §13.4).

* Snapshots always use the SQLite **online backup API**, which yields a consistent copy even
  while the live database is in WAL mode and being written. A live DB is never ``cp``-ed.
* The copy drops ``user_sessions`` and ``idempotency_records`` rows (ADR-0007 §4; security.md §6),
  is ``VACUUM``-ed so the dropped bytes do not linger in free pages, is switched to a single-file
  rollback journal, and must pass ``PRAGMA integrity_check`` and ``foreign_key_check`` before it is
  atomically renamed into place with mode 0600.
* A restore writes into a **stopped or disposable** instance only and refuses to replace an
  existing database unless forced.

The full backup archive (DB snapshot + images + manifest + export, M8-02) builds on
:func:`snapshot_database`; see :mod:`accession.services.portability.archive`.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import secrets
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from accession.db.engine import make_private_dirs

__all__ = [
    "COUNTED_TABLES",
    "RestoreResult",
    "SnapshotError",
    "SnapshotResult",
    "restore_snapshot",
    "snapshot_database",
    "verify_database_file",
]

SCRUBBED_TABLES = ("user_sessions", "idempotency_records")
COUNTED_TABLES = (
    "users",
    "people",
    "works",
    "releases",
    "release_contents",
    "holdings",
    "audit_events",
)
SIDE_FILES = ("-wal", "-shm", "-journal")


class SnapshotError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class SnapshotResult:
    path: Path
    size_bytes: int
    sha256: str
    schema_revision: str | None
    counts: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class RestoreResult:
    path: Path
    schema_revision: str | None
    counts: dict[str, int] = field(default_factory=dict)


def _tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {str(r[0]) for r in rows}


def _revision(conn: sqlite3.Connection, tables: set[str]) -> str | None:
    if "alembic_version" not in tables:
        return None
    row = conn.execute("SELECT version_num FROM alembic_version").fetchone()
    return str(row[0]) if row else None


def _counts(conn: sqlite3.Connection, tables: set[str]) -> dict[str, int]:
    return {
        t: int(conn.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0])  # noqa: S608 - fixed names
        for t in COUNTED_TABLES
        if t in tables
    }


def _check(conn: sqlite3.Connection) -> None:
    result = [str(r[0]) for r in conn.execute("PRAGMA integrity_check").fetchall()]
    if result != ["ok"]:
        raise SnapshotError(f"integrity_check failed: {'; '.join(result[:5])}")
    fk = conn.execute("PRAGMA foreign_key_check").fetchall()
    if fk:
        raise SnapshotError(f"foreign_key_check reported {len(fk)} violation(s)")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fsync(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=5.0, isolation_level=None)
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def verify_database_file(path: Path) -> tuple[str | None, dict[str, int]]:
    """Open ``path`` read-only, run the integrity checks, return (schema revision, counts)."""
    if not path.is_file():
        raise SnapshotError(f"{path} does not exist")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, isolation_level=None)
    try:
        try:
            tables = _tables(conn)
        except sqlite3.DatabaseError as exc:
            raise SnapshotError(f"{path} is not a SQLite database: {exc}") from exc
        _check(conn)
        return _revision(conn, tables), _counts(conn, tables)
    finally:
        conn.close()


def snapshot_database(
    source: Path,
    out: Path,
    *,
    overwrite: bool = False,
    scrub: Callable[[sqlite3.Connection], None] | None = None,
) -> SnapshotResult:
    """Write a consistent, scrubbed, verified copy of the live database ``source`` to ``out``.

    ``scrub`` (M8-02, the backup archive) runs on the copy after the standard deletions and
    before ``VACUUM``, so whatever it removes or redacts does not linger in free pages.
    """
    if not source.is_file():
        raise SnapshotError(f"database {source} does not exist")
    out = out.resolve()
    if out.exists() and not overwrite:
        raise SnapshotError(f"{out} already exists")
    make_private_dirs(out.parent)
    tmp = out.with_name(f".{out.name}.partial-{secrets.token_hex(4)}")
    src = _connect(source)
    try:
        dest = _connect(tmp)
        try:
            src.backup(dest)  # one step: a consistent read snapshot of the WAL database
            tables = _tables(dest)
            for table in SCRUBBED_TABLES:
                if table in tables:
                    dest.execute(f'DELETE FROM "{table}"')  # noqa: S608 - fixed names
            if scrub is not None:
                scrub(dest)
            dest.execute("PRAGMA journal_mode=DELETE")
            dest.execute("VACUUM")
            _check(dest)
            revision = _revision(dest, tables)
            counts = _counts(dest, tables)
        finally:
            dest.close()
        _fsync(tmp)
        os.chmod(tmp, 0o600)
        os.replace(tmp, out)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            tmp.unlink()
        raise
    finally:
        src.close()
    return SnapshotResult(out, out.stat().st_size, _sha256(out), revision, counts)


def restore_snapshot(snapshot: Path, target: Path, *, force: bool = False) -> RestoreResult:
    """Restore ``snapshot`` to the database file ``target`` of a stopped or disposable instance.

    Refuses when ``target`` (or a WAL/SHM side file) exists unless ``force`` is true; with
    ``force`` the existing files are replaced. The snapshot is verified before anything changes.
    """
    revision, _ = verify_database_file(snapshot)
    existing = [p for p in (target, *(Path(f"{target}{s}") for s in SIDE_FILES)) if p.exists()]
    if existing and not force:
        raise SnapshotError(
            f"{target} already exists; restore only into a stopped or disposable instance "
            "(pass --force to replace it)"
        )
    make_private_dirs(target.parent)
    tmp = target.with_name(f".{target.name}.restore-{secrets.token_hex(4)}")
    try:
        src = sqlite3.connect(f"file:{snapshot}?mode=ro", uri=True, isolation_level=None)
        try:
            dest = _connect(tmp)
            try:
                src.backup(dest)
                dest.execute("PRAGMA journal_mode=DELETE")
                _check(dest)
                tables = _tables(dest)
                counts = _counts(dest, tables)
            finally:
                dest.close()
        finally:
            src.close()
        _fsync(tmp)
        os.chmod(tmp, 0o600)
        for path in existing:
            path.unlink()
        os.replace(tmp, target)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            tmp.unlink()
        raise
    return RestoreResult(target, revision, counts)
