"""The change feed, api-contract §13.6 (M6-10)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse

from slipcase.api.v1.catalog import AppSettings, ReadSession
from slipcase.api.v1.contract import spec
from slipcase.schemas.proposals import ChangesQuery
from slipcase.security.actor import Actor, Scope, require_scope
from slipcase.services.changes import change_feed

__all__ = ["router"]

router = APIRouter(prefix="/api/v1", tags=["changes"])

Reader = Annotated[Actor, Depends(require_scope(Scope.CATALOG_READ))]


@router.api_route(**spec("GET", "/changes"))
def changes_route(
    query: Annotated[ChangesQuery, Query()],
    actor: Reader,
    session: ReadSession,
    settings: AppSettings,
) -> JSONResponse:
    """Committed changes after ``cursor``, oldest first, as pointers (field names, never
    values). Activity events need ``activity:read`` and a ``view`` grant on the person; user,
    token and settings events are admin-only. Poll with ``next_cursor`` (opaque)."""
    return JSONResponse(change_feed(session, settings, actor, query))
