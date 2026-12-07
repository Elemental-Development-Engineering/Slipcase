"""Unit-of-work helpers (ADR-0004 §3).

* :meth:`Database.read` — a short read transaction (deferred ``BEGIN``), always rolled back.
* :meth:`Database.write` — a write transaction that starts with ``BEGIN IMMEDIATE`` (so the writer
  lock is taken up front and idempotency checks serialise, D17), commits on success and rolls back
  on any exception.
* :func:`savepoint` — a ``SAVEPOINT`` inside a write transaction for staged writes (ADR-0003 §2.5).

No provider or network call may happen while one of these is open.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Engine
from sqlalchemy.orm import Session, SessionTransaction

from accession.db.engine import WRITE_OPTIONS

__all__ = ["Database", "savepoint"]


class Database:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.write_engine = engine.execution_options(**WRITE_OPTIONS)

    def read_session(self) -> Session:
        return Session(bind=self.engine, expire_on_commit=False, autoflush=True)

    def write_session(self) -> Session:
        return Session(bind=self.write_engine, expire_on_commit=False, autoflush=True)

    @contextmanager
    def read(self) -> Iterator[Session]:
        session = self.read_session()
        try:
            yield session
        finally:
            session.rollback()
            session.close()

    @contextmanager
    def write(self) -> Iterator[Session]:
        session = self.write_session()
        try:
            yield session
            session.commit()
        except BaseException:
            session.rollback()
            raise
        finally:
            session.close()

    def dispose(self) -> None:
        self.engine.dispose()


@contextmanager
def savepoint(session: Session) -> Iterator[SessionTransaction]:
    """Run a block inside ``SAVEPOINT``; released on success, rolled back on exception."""
    nested = session.begin_nested()
    try:
        yield nested
    except BaseException:
        if nested.is_active:
            nested.rollback()
        raise
    else:
        if nested.is_active:
            nested.commit()
