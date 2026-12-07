"""Readiness guard (plan §13.5, D12, api-contract §8.2).

Ready means: the database answers, ``$DATA_DIR`` is writable, and the schema is at the Alembic
head. API routes that need the database call :meth:`Readiness.require_schema` so an old or
unmigrated database gives ``503 SCHEMA_NOT_READY`` instead of SQL errors.
"""

from __future__ import annotations

import logging
import os
import secrets
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, text

from slipcase.db.migrations import current_revision, head_revision
from slipcase.errors import AppError, ErrorCode

__all__ = ["Readiness", "ReadinessReport", "check_storage_writable"]

log = logging.getLogger(__name__)


def check_storage_writable(path: Path) -> bool:
    probe = path / f".readyz-{secrets.token_hex(4)}"
    try:
        fd = os.open(probe, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        probe.unlink()
    except OSError:
        return False
    return True


@dataclass(frozen=True, slots=True)
class ReadinessReport:
    database: str  # "ok" | "error"
    schema: str  # "ok" | "not_at_head" | "unknown"
    storage: str  # "ok" | "error"
    current: str | None
    head: str
    storage_path: str

    @property
    def ready(self) -> bool:
        return self.database == "ok" and self.schema == "ok" and self.storage == "ok"

    @property
    def checks(self) -> dict[str, str]:
        return {"database": self.database, "schema": self.schema, "storage": self.storage}

    def to_error(self) -> AppError:
        """The ``503`` for a report that is not ready (api-contract §8.2).

        ``SCHEMA_NOT_READY`` wins when the schema is known to be wrong. When the database
        cannot even be opened and the data directory is not writable, the storage is the cause
        and the answer is ``STORAGE_UNAVAILABLE`` (R1-11), not a misleading "run migrate".
        """
        headers = {"Retry-After": "10"}
        schema_wrong = self.database == "ok" and self.schema != "ok"
        if schema_wrong or (self.database != "ok" and self.storage == "ok"):
            hint = (
                "Run `slipcase-admin migrate` (or start with AUTO_MIGRATE=true)."
                if schema_wrong
                else "The database could not be opened; run `slipcase-admin doctor`."
            )
            return AppError(
                503,
                ErrorCode.SCHEMA_NOT_READY,
                "The database schema is not ready.",
                details={"checks": self.checks, "current": self.current, "head": self.head},
                hint=hint,
                headers=headers,
            )
        uid, gid = os.geteuid(), os.getegid()
        return AppError(
            503,
            ErrorCode.STORAGE_UNAVAILABLE,
            "The data directory is not writable.",
            details={"checks": self.checks, "path": self.storage_path},
            hint=(
                f"DATA_DIR must be writable by uid {uid} / gid {gid}: e.g. "
                f"`sudo chown -R {uid}:{gid} <host dir mounted at {self.storage_path}>`."
            ),
            headers=headers,
        )


class Readiness:
    """Readiness state shared by ``/readyz`` and the API's schema gate."""

    def __init__(self, engine: Engine, data_dir: Path) -> None:
        self.engine = engine
        self.data_dir = data_dir
        self._schema_ok = False
        self._lock = threading.Lock()

    def check(self) -> ReadinessReport:
        head = head_revision()
        database, schema, current = "ok", "unknown", None
        try:
            with self.engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            current = current_revision(self.engine)
            schema = "ok" if current == head else "not_at_head"
        except Exception:  # any driver/IO failure means "not usable"
            log.warning("database readiness check failed", exc_info=True)
            database = "error"
        db_dir = self.data_dir / "current" / "db"
        writable = check_storage_writable(self.data_dir) and (
            not db_dir.is_dir() or check_storage_writable(db_dir)
        )
        storage = "ok" if writable else "error"
        with self._lock:
            self._schema_ok = schema == "ok" and database == "ok"
        return ReadinessReport(database, schema, storage, current, head, str(self.data_dir))

    def mark_schema_ok(self) -> None:
        with self._lock:
            self._schema_ok = True

    def require_schema(self) -> None:
        """Raise ``503 SCHEMA_NOT_READY`` unless the schema is at head (re-checked while not)."""
        if self._schema_ok:
            return
        report = self.check()
        if not (report.database == "ok" and report.schema == "ok"):
            raise report.to_error()

    def snapshot_state(self) -> dict[str, Any]:
        return {"schema_ok": self._schema_ok}
