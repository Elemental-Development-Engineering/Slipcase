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
from enum import StrEnum
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, ExceptionContext, event, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from slipcase.db.migrations import current_revision, head_revision
from slipcase.domain.state_machine import StateMachine
from slipcase.errors import AppError, ErrorCode

__all__ = [
    "DB_STATUS_MACHINE",
    "SCHEMA_STATUS_MACHINE",
    "DbStatus",
    "Readiness",
    "ReadinessReport",
    "SchemaStatus",
    "check_storage_writable",
]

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


class DbStatus(StrEnum):
    OK = "ok"
    ERROR = "error"


class SchemaStatus(StrEnum):
    UNKNOWN = "unknown"
    OK = "ok"
    NOT_AT_HEAD = "not_at_head"


DB_STATUS_MACHINE = StateMachine(
    "database",
    {
        DbStatus.OK: frozenset({DbStatus.ERROR}),
        DbStatus.ERROR: frozenset({DbStatus.OK}),
    },
)

SCHEMA_STATUS_MACHINE = StateMachine(
    "schema",
    {
        SchemaStatus.UNKNOWN: frozenset({SchemaStatus.OK, SchemaStatus.NOT_AT_HEAD}),
        SchemaStatus.OK: frozenset({SchemaStatus.UNKNOWN, SchemaStatus.NOT_AT_HEAD}),
        SchemaStatus.NOT_AT_HEAD: frozenset({SchemaStatus.UNKNOWN, SchemaStatus.OK}),
    },
)


@dataclass(frozen=True, slots=True)
class ReadinessReport:
    database: DbStatus
    schema: SchemaStatus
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
        self._schema = SchemaStatus.UNKNOWN
        self._database: DbStatus | None = None
        self._lock = threading.Lock()
        event.listen(engine, "handle_error", self._database_error)

    def _database_error(self, context: ExceptionContext) -> None:
        error = context.sqlalchemy_exception
        if isinstance(error, DBAPIError) and not isinstance(error, IntegrityError):
            self._observe(DbStatus.ERROR, SchemaStatus.UNKNOWN)

    def _observe(self, database: DbStatus, schema: SchemaStatus) -> None:
        with self._lock:
            if self._database is None:
                self._database = database
            elif self._database is not database:
                self._database = DB_STATUS_MACHINE.assert_transition(self._database, database)
            if self._schema is not schema:
                self._schema = SCHEMA_STATUS_MACHINE.assert_transition(self._schema, schema)

    def check(self) -> ReadinessReport:
        head = head_revision()
        database, schema, current = DbStatus.OK, SchemaStatus.UNKNOWN, None
        try:
            with self.engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            current = current_revision(self.engine)
            schema = SchemaStatus.OK if current == head else SchemaStatus.NOT_AT_HEAD
        except Exception:  # any driver/IO failure means "not usable"
            log.warning("database readiness check failed", exc_info=True)
            database = DbStatus.ERROR
        db_dir = self.data_dir / "current" / "db"
        writable = check_storage_writable(self.data_dir) and (
            not db_dir.is_dir() or check_storage_writable(db_dir)
        )
        storage = "ok" if writable else "error"
        self._observe(database, schema)
        return ReadinessReport(database, schema, storage, current, head, str(self.data_dir))

    def require_schema(self) -> None:
        """Raise ``503 SCHEMA_NOT_READY`` unless the schema is at head (re-checked while not)."""
        if self._schema is SchemaStatus.OK:
            return
        report = self.check()
        if not (report.database == "ok" and report.schema == "ok"):
            raise report.to_error()

    def snapshot_state(self) -> dict[str, Any]:
        return {"schema_ok": self._schema is SchemaStatus.OK}
