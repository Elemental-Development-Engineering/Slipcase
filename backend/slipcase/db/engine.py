"""SQLite engine with the connection rules of brief D11 / ADR-0004 §2-3.

Every connection gets ``foreign_keys=ON``, ``journal_mode=WAL``, ``busy_timeout=5000`` and
``synchronous=NORMAL``. The pysqlite driver's own implicit transaction handling is switched off
(``isolation_level = None``) and SQLAlchemy's ``begin`` event emits the ``BEGIN`` itself:
``BEGIN IMMEDIATE`` when the connection carries the execution option
``slipcase_begin="IMMEDIATE"`` (see :data:`WRITE_OPTIONS`), plain ``BEGIN`` otherwise. That makes
SAVEPOINTs (``Session.begin_nested``) and transactional DDL work as documented.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from sqlalchemy import URL, Engine, create_engine, event

__all__ = [
    "BEGIN_OPTION",
    "WRITE_OPTIONS",
    "apply_pragmas",
    "create_db_engine",
    "make_private_dirs",
]

BEGIN_OPTION = "slipcase_begin"
WRITE_OPTIONS: dict[str, Any] = {BEGIN_OPTION: "IMMEDIATE"}
BUSY_TIMEOUT_MS = 5000

PRAGMAS = (
    "PRAGMA trusted_schema = OFF",
    "PRAGMA foreign_keys=ON",
    "PRAGMA journal_mode=WAL",
    f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}",
    "PRAGMA synchronous=NORMAL",
)


def make_private_dirs(path: Path) -> None:
    """Create ``path`` and any missing parents with mode 0700 (``Path.mkdir`` would give the
    parents the default mode). Existing directories are left alone."""
    missing: list[Path] = []
    current = path
    while not current.exists():
        missing.append(current)
        if current.parent == current:
            break
        current = current.parent
    for directory in reversed(missing):
        directory.mkdir(mode=0o700, exist_ok=True)


def apply_pragmas(dbapi_connection: sqlite3.Connection) -> None:
    """Apply the D11 PRAGMAs to a raw sqlite3 connection (also used by the snapshot code)."""
    cursor = dbapi_connection.cursor()
    try:
        for pragma in PRAGMAS:
            cursor.execute(pragma)
    finally:
        cursor.close()


def create_db_engine(path: Path, *, create_dirs: bool = True) -> Engine:
    """Open a catalog engine at ``path`` (``$DATA_DIR/current/db/catalog.sqlite3``)."""
    if create_dirs:
        make_private_dirs(path.parent)
    url = URL.create("sqlite+pysqlite", database=str(path))
    engine = create_engine(
        url,
        connect_args={"check_same_thread": False, "timeout": BUSY_TIMEOUT_MS / 1000},
    )

    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_connection: sqlite3.Connection, _record: Any) -> None:
        dbapi_connection.isolation_level = None
        apply_pragmas(dbapi_connection)

    @event.listens_for(engine, "begin")
    def _on_begin(conn: Any) -> None:
        mode = conn.get_execution_options().get(BEGIN_OPTION, "DEFERRED")
        if mode not in ("DEFERRED", "IMMEDIATE", "EXCLUSIVE"):
            raise ValueError(f"unsupported begin mode {mode!r}")
        conn.exec_driver_sql(f"BEGIN {mode}")

    return engine
