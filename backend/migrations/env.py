"""Alembic environment.

Programmatic callers (``accession.db.migrations``) pass an open connection in
``config.attributes["connection"]``; that connection already carries the D11 PRAGMAs and starts
its transaction with ``BEGIN IMMEDIATE``. The ``alembic`` CLI path builds the same engine from
``DATA_DIR``. Each upgrade runs inside one transaction (SQLite has transactional DDL).
"""

from __future__ import annotations

from alembic import context
from sqlalchemy.engine import Connection

from accession.db.models import Base

config = context.config
target_metadata = Base.metadata


def _run(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        transactional_ddl=True,
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connection = config.attributes.get("connection")
    if connection is not None:
        _run(connection)
        return
    from accession.config import load_settings
    from accession.db.engine import WRITE_OPTIONS, create_db_engine

    settings = load_settings()
    engine = create_db_engine(settings.database_path)
    try:
        with engine.execution_options(**WRITE_OPTIONS).connect() as conn:
            _run(conn)
    finally:
        engine.dispose()


if context.is_offline_mode():
    raise SystemExit("Offline (--sql) migrations are not supported.")
run_migrations_online()
