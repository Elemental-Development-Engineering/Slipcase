"""``GET /api/v1/search`` and ``GET /api/v1/works`` (api-contract §8.6, §8.12, §8.23).

Both need ``catalog:read`` and return a page (§4) of ``WorkSummary``. ``/search`` takes the
:class:`~accession.schemas.search.SearchQuery` model, so an unknown query parameter is
``422 extra_forbidden`` and a misspelt filter can never silently widen a result.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from accession.api.deps import get_settings, read_session
from accession.config import Settings
from accession.domain.catalog import METADATA_STATES, WORK_TYPES
from accession.errors import FieldError, validation_failed
from accession.schemas.catalog import WorkPage
from accession.schemas.common import ErrorEnvelope
from accession.schemas.search import SearchQuery
from accession.security.actor import Actor, Scope, require_scope
from accession.services import activity
from accession.services import search as search_service
from accession.services.catalog.views import links_for

__all__ = ["router"]

router = APIRouter(prefix="/api/v1", tags=["search"])

Reader = Annotated[Actor, Depends(require_scope(Scope.CATALOG_READ))]
ReadSession = Annotated[Session, Depends(read_session)]
AppSettings = Annotated[Settings, Depends(get_settings)]

_ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorEnvelope},
    403: {"model": ErrorEnvelope},
    422: {"model": ErrorEnvelope},
}
_SEARCH_ERRORS: dict[int | str, dict[str, Any]] = {
    **_ERRORS,
    400: {"model": ErrorEnvelope},
    404: {"model": ErrorEnvelope},
}


def _comma_list(name: str, value: str | None, allowed: frozenset[str]) -> list[str] | None:
    if value is None:
        return None
    items = [v.strip() for v in value.split(",") if v.strip()]
    unknown = [v for v in items if v not in allowed]
    if unknown:
        raise validation_failed(
            [
                FieldError(
                    ("query", name),
                    f"invalid_{name}",
                    f"Unknown {name} {unknown[0]!r}; use one of {', '.join(sorted(allowed))}.",
                )
            ]
        )
    return items or None


@router.get("/works", response_model=WorkPage, responses=_ERRORS)
def list_works_route(
    _actor: Reader,
    session: ReadSession,
    settings: AppSettings,
    type: Annotated[
        str | None, Query(description="Comma list of work types, e.g. BOOK,FILM.")
    ] = None,
    metadata_state: Annotated[str | None, Query(description="Comma list of states.")] = None,
    sort: Annotated[search_service.WorkListSort, Query()] = "title",
    limit: Annotated[int, Query(ge=1, le=200, description="Page size (default 50, max 200).")] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> JSONResponse:
    """A page of ``WorkSummary``. ``sort=title`` orders by ``COALESCE(sort_title, title)``
    (case-insensitive), then ``id``. Use ``/search`` for text and ownership filters."""
    page = search_service.list_works(
        session,
        links_for(session, settings),
        types=_comma_list("type", type, WORK_TYPES),
        states=_comma_list("metadata_state", metadata_state, METADATA_STATES),
        sort=sort,
        limit=limit,
        offset=offset,
    )
    return JSONResponse(page)


@router.get("/search", response_model=WorkPage, responses=_SEARCH_ERRORS)
def search_route(
    query: Annotated[SearchQuery, Query()],
    actor: Reader,
    session: ReadSession,
    settings: AppSettings,
) -> JSONResponse:
    """Search Works by text and filters (api-contract §8.23).

    ``q`` tokens are prefix-matched over title, creators, series, release names and
    identifiers (a barcode also matches its canonical forms); all tokens must match. Holding
    filters (``ownership_kind``, ``location_id`` with descendants, ``digital_provider_id`` and
    an owned-scoped ``format``) must hold for the same ``OWNED`` copy. ``owned_formats_only``
    means "owned only in these formats": ``type=FILM&owned_formats_only=DVD`` is "films owned
    only on DVD". Unknown parameters give ``422``. ``matched_on`` lists the document columns
    a ``q`` token matched. ``activity_person_id`` (+ ``activity_state``, the person's current
    status) needs ``activity:read`` and a ``view`` grant on the person (§12.5).
    """
    # Checked again by the service (INV-34); here it fails before any catalog lookups.
    activity.check_search_access(session, actor, query.activity_person_id)
    page = search_service.search(session, links_for(session, settings), query, actor)
    return JSONResponse(page)
