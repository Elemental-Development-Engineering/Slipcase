"""FastAPI dependencies shared by routers."""

from __future__ import annotations

from collections.abc import Iterator

from fastapi import Request
from sqlalchemy.orm import Session

from accession.config import Settings
from accession.db.readiness import Readiness
from accession.db.session import Database
from accession.services.pipeline import Pipeline

__all__ = ["get_db", "get_pipeline", "get_readiness", "get_settings", "read_session"]


def get_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_db(request: Request) -> Database:
    db: Database = request.app.state.db
    return db


def get_readiness(request: Request) -> Readiness:
    readiness: Readiness = request.app.state.readiness
    return readiness


def get_pipeline(request: Request) -> Pipeline:
    pipeline: Pipeline = request.app.state.pipeline
    return pipeline


def read_session(request: Request) -> Iterator[Session]:
    """A read transaction for one request; ``503 SCHEMA_NOT_READY`` unless at head."""
    get_readiness(request).require_schema()
    with get_db(request).read() as session:
        yield session
