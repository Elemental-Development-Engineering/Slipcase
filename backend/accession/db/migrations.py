"""Alembic helpers: locate the scripts, read the schema status, upgrade with a snapshot (D12).

Migration scripts live in ``backend/migrations`` next to the ``accession`` package (source tree
and editable installs). Wheel builds also ship them as ``accession/_migrations`` (see
``pyproject.toml``); both locations are searched.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import OperationalError

from accession.db.engine import WRITE_OPTIONS, make_private_dirs
from accession.db.snapshot import SnapshotResult, snapshot_database
from accession.domain.clock import utc_now

__all__ = [
    "MigrationResult",
    "SchemaStatus",
    "alembic_config",
    "current_revision",
    "has_user_tables",
    "head_revision",
    "migrations_dir",
    "schema_status",
    "upgrade_to_head",
]

log = logging.getLogger(__name__)


def migrations_dir() -> Path:
    package = Path(__file__).resolve().parent.parent
    for candidate in (package.parent / "migrations", package / "_migrations"):
        if (candidate / "env.py").is_file():
            return candidate
    raise RuntimeError(f"Alembic migrations not found next to {package}")


def alembic_config() -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(migrations_dir()))
    return cfg


@lru_cache(maxsize=1)
def head_revision() -> str:
    head = ScriptDirectory.from_config(alembic_config()).get_current_head()
    if head is None:
        raise RuntimeError("no Alembic head revision")
    return head


def current_revision(engine: Engine) -> str | None:
    """The DB's Alembic revision with one plain ``SELECT`` (I-03).

    ``/readyz`` and ``/api/v1/version`` call this per request, so it must not build an Alembic
    ``MigrationContext`` (which also logs two INFO lines each time). ``None`` means the
    ``alembic_version`` table does not exist yet (empty database).
    """
    with engine.connect() as conn:
        try:
            rows = conn.execute(text("SELECT version_num FROM alembic_version")).all()
        except OperationalError as exc:
            if "no such table" in str(exc.orig):
                return None
            raise
    if len(rows) > 1:  # the history is linear; several heads mean a broken version table
        raise RuntimeError(f"alembic_version has {len(rows)} rows")
    return str(rows[0][0]) if rows else None


def has_user_tables(engine: Engine) -> bool:
    with engine.connect() as conn:
        return bool(inspect(conn).get_table_names())


@dataclass(frozen=True, slots=True)
class SchemaStatus:
    current: str | None
    head: str

    @property
    def at_head(self) -> bool:
        return self.current == self.head


def schema_status(engine: Engine) -> SchemaStatus:
    return SchemaStatus(current=current_revision(engine), head=head_revision())


@contextmanager
def _alembic_info_logs() -> Iterator[None]:
    """Let Alembic's INFO lines ("Running upgrade …") through while a migration runs (only when
    the configured log level shows INFO).

    :func:`accession.log.configure_logging` holds the ``alembic`` logger at WARNING otherwise.
    """
    logger = logging.getLogger("alembic")
    saved = logger.level
    if saved > logging.INFO and logging.getLogger().getEffectiveLevel() <= logging.INFO:
        logger.setLevel(logging.INFO)
    try:
        yield
    finally:
        logger.setLevel(saved)


@dataclass(frozen=True, slots=True)
class MigrationResult:
    from_revision: str | None
    to_revision: str
    snapshot: SnapshotResult | None

    @property
    def changed(self) -> bool:
        return self.from_revision != self.to_revision


def snapshot_name(revision: str | None) -> str:
    stamp = utc_now().strftime("%Y%m%dT%H%M%SZ")
    return f"pre-migration-{revision or 'empty'}-{stamp}.sqlite3"


def _snapshot_path(directory: Path, revision: str | None) -> Path:
    """A new file name: a restart within the same second as a failed upgrade (M8-04 rehearsal)
    must not be refused because the previous attempt's snapshot already has the name."""
    first = directory / snapshot_name(revision)
    candidate, n = first, 1
    while candidate.exists():
        n += 1
        candidate = first.with_name(f"{first.stem}-{n}{first.suffix}")
    return candidate


def upgrade_to_head(engine: Engine, *, db_path: Path, snapshot_dir: Path | None) -> MigrationResult:
    """Upgrade to head. When the DB has tables and is behind, snapshot it first (D12).

    The snapshot goes to ``snapshot_dir`` (``$BACKUP_DIR`` when it is mounted, else
    ``$DATA_DIR/backups``); a failed snapshot aborts the migration.
    """
    status = schema_status(engine)
    if status.at_head:
        return MigrationResult(status.current, status.head, None)
    snapshot: SnapshotResult | None = None
    if snapshot_dir is not None and db_path.exists() and has_user_tables(engine):
        make_private_dirs(snapshot_dir)
        snapshot = snapshot_database(db_path, _snapshot_path(snapshot_dir, status.current))
        log.info(
            "pre-migration snapshot written",
            extra={"event": "db.snapshot", "snapshot": str(snapshot.path)},
        )
    cfg = alembic_config()
    with _alembic_info_logs(), engine.execution_options(**WRITE_OPTIONS).connect() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")
        conn.commit()
    log.info(
        "database migrated",
        extra={
            "event": "db.migrated",
            "from_revision": status.current or "empty",
            "to_revision": status.head,
        },
    )
    return MigrationResult(status.current, status.head, snapshot)
