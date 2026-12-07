"""Catalog routes, api-contract §7 (§8.5-§8.9, M2 §8.12-§8.15).

``POST /catalog-entries``, ``POST /works``, ``GET/PATCH /works/{id}``,
``GET /works/{id}/releases``, ``POST /releases``, ``GET/PATCH /releases/{id}``,
``GET /releases/{id}/holdings``, ``POST /holdings`` and ``GET/PATCH /holdings/{id}``
(``GET /works`` and ``GET /search`` are in :mod:`accession.api.v1.search`). M2 routes take
their status and models from the route index (:mod:`accession.api.v1.contract`). Reads need
``catalog:read``; writes need ``catalog:write``, accept ``Idempotency-Key`` and ``?dry_run=true``
and run through the mutation pipeline. PATCH needs ``If-Match: "<revision>"`` or body
``expected_revision`` (``428``/``409``); single-resource GETs return ``ETag``.
"""

from __future__ import annotations

from collections.abc import Callable, Coroutine, Iterable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute
from sqlalchemy.orm import Session

from accession.api.deps import get_pipeline, get_settings, read_session
from accession.api.mutation import MutationRequest, outcome_response
from accession.api.v1.contract import mutation_for, spec
from accession.config import Settings
from accession.domain.catalog import HOLDING_STATUSES, OWNERSHIP_KINDS
from accession.errors import FieldError, validation_failed
from accession.schemas.catalog import (
    CatalogEntryRequest,
    HoldingCreateRequest,
    HoldingPatch,
    ReleaseCreateRequest,
    ReleasePatch,
    WorkCreateRequest,
    WorkPatch,
)
from accession.security.actor import Actor, Scope, require_scope
from accession.services import activity
from accession.services.catalog import detail, views
from accession.services.catalog.commands import (
    AddHolding,
    AddRelease,
    AddWork,
    CreateCatalogEntry,
    UpdateHolding,
    UpdateRelease,
    UpdateWork,
    not_found,
)
from accession.services.pipeline import Pipeline

__all__ = ["router"]

_UNION_FIELDS = frozenset({"work", "release"})
_UNION_TAGS = frozenset({"new", "existing"})


def _strip_union_tags(loc: Iterable[Any]) -> tuple[Any, ...]:
    """``["body","work","new","title"]`` → ``["body","work","title"]`` (Pydantic puts the
    discriminator value of ``work``/``release`` in ``loc``; clients address the field)."""
    parts = tuple(loc)
    if (
        len(parts) >= 4
        and parts[0] == "body"
        and parts[1] in _UNION_FIELDS
        and parts[2] in _UNION_TAGS
    ):
        return (*parts[:2], *parts[3:])
    return parts


class CatalogRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def route_handler(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError as exc:
                errors = [{**e, "loc": _strip_union_tags(e.get("loc", ()))} for e in exc.errors()]
                raise RequestValidationError(errors, body=exc.body) from exc

        return route_handler


router = APIRouter(prefix="/api/v1", tags=["catalog"], route_class=CatalogRoute)

Reader = Annotated[Actor, Depends(require_scope(Scope.CATALOG_READ))]
Writer = Annotated[Actor, Depends(require_scope(Scope.CATALOG_WRITE))]
ReadSession = Annotated[Session, Depends(read_session)]
AppSettings = Annotated[Settings, Depends(get_settings)]
PipelineDep = Annotated[Pipeline, Depends(get_pipeline)]
IfMatch = Annotated[
    str | None,
    Header(alias="If-Match", description='The current revision, quoted: "3".'),
]
Limit = Annotated[int, Query(ge=1, le=200, description="Page size (default 50, max 200).")]
Offset = Annotated[int, Query(ge=0)]
TypeFilter = Annotated[str | None, Query(description="Comma list of work types, e.g. BOOK,FILM.")]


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


def _with_etag(body: dict[str, Any]) -> JSONResponse:
    return JSONResponse(body, headers={"ETag": f'"{body["revision"]}"'})


# --------------------------------------------------------------------------- composite


@router.api_route(**spec("POST", "/catalog-entries"))
def create_catalog_entry(
    body: CatalogEntryRequest,
    actor: Writer,
    mutation: Annotated[MutationRequest, mutation_for("POST", "/catalog-entries")],
    settings: AppSettings,
    pipeline: PipelineDep,
) -> Response:
    """Create or link a Work, a Release and an optional Holding in one transaction (D20).

    Valid combinations: work new + release new; work existing + release new; work existing +
    release existing (the Release must contain the Work; needs ``holding``); work omitted +
    release existing (needs ``holding``). ``additional_works`` adds more contents (combos);
    a new Release with an exact identifier match gives ``409 POSSIBLE_DUPLICATE`` unless
    ``acknowledge_duplicates``. ``Location`` points to the Holding, or to the Release when no
    Holding was added. A failure creates nothing.
    """
    command = CreateCatalogEntry(settings, body)
    return outcome_response(pipeline.run(command, actor, mutation.options))


# --------------------------------------------------------------------------- works


@router.api_route(**spec("POST", "/works"))
def create_work_route(
    body: WorkCreateRequest,
    actor: Writer,
    mutation: Annotated[MutationRequest, mutation_for("POST", "/works")],
    settings: AppSettings,
    pipeline: PipelineDep,
) -> Response:
    """A Work with no Releases (INV-02) plus creators, series and Work identifiers.
    ``Location: /api/v1/works/{id}``."""
    command = AddWork(settings, body)
    return outcome_response(pipeline.run(command, actor, mutation.options))


@router.api_route(**spec("GET", "/works/{id}"))
def get_work_route(
    id: str,
    actor: Reader,
    session: ReadSession,
    settings: AppSettings,
) -> JSONResponse:
    """A Work with creators, series, identifiers, Release summaries, holdings and (TV)
    ``season_summary``; ``ETag: "<revision>"``. ``activity`` lists the reading/viewing summary
    of each person the caller may view (``null`` without ``activity:read``); activity never
    changes the Work's revision."""
    links = views.links_for(session, settings)
    body = detail.work_detail(session, links, id)
    if body is None:
        raise not_found("work", id)
    body["activity"] = activity.work_activity(session, links, actor, id)
    return _with_etag(body)


@router.api_route(**spec("GET", "/works/{id}/releases"))
def list_work_releases_route(
    id: str,
    _actor: Reader,
    session: ReadSession,
    settings: AppSettings,
    sort: Annotated[detail.ReleaseSort, Query()] = "release_year",
    limit: Limit = 50,
    offset: Offset = 0,
) -> JSONResponse:
    """A page of the Work's ``ReleaseSummary`` items (``WorkDetail.releases`` order)."""
    page = detail.work_releases_page(
        session, views.links_for(session, settings), id, sort=sort, limit=limit, offset=offset
    )
    if page is None:
        raise not_found("work", id)
    return JSONResponse(page)


@router.api_route(**spec("PATCH", "/works/{id}"))
def patch_work_route(
    id: str,
    body: WorkPatch,
    actor: Writer,
    mutation: Annotated[MutationRequest, mutation_for("PATCH", "/works/{id}")],
    settings: AppSettings,
    pipeline: PipelineDep,
    if_match: IfMatch = None,
) -> Response:
    """Merge-patch a Work (scalars, ``creators``, ``series``, ``type``). Needs ``If-Match`` or
    ``expected_revision``."""
    command = UpdateWork(settings, id, body, if_match=if_match)
    return outcome_response(pipeline.run(command, actor, mutation.options))


# --------------------------------------------------------------------------- releases


@router.api_route(**spec("POST", "/releases"))
def create_release_route(
    body: ReleaseCreateRequest,
    actor: Writer,
    mutation: Annotated[MutationRequest, mutation_for("POST", "/releases")],
    settings: AppSettings,
    pipeline: PipelineDep,
) -> Response:
    """A Release of existing Works with contents, coverage, formats and identifiers. An exact
    identifier match on another Release gives ``409 POSSIBLE_DUPLICATE`` unless
    ``acknowledge_duplicates`` (never merged silently)."""
    command = AddRelease(settings, body)
    return outcome_response(pipeline.run(command, actor, mutation.options))


@router.api_route(**spec("GET", "/releases/{id}"))
def get_release_route(
    id: str,
    _actor: Reader,
    session: ReadSession,
    settings: AppSettings,
) -> JSONResponse:
    """A Release with formats, contents (coverage), identifiers and holdings;
    ``ETag: "<revision>"``."""
    body = detail.release_detail(session, views.links_for(session, settings), id)
    if body is None:
        raise not_found("release", id)
    return _with_etag(body)


@router.api_route(**spec("GET", "/releases/{id}/holdings"))
def list_release_holdings_route(
    id: str,
    _actor: Reader,
    session: ReadSession,
    settings: AppSettings,
    status: Annotated[str | None, Query(description="Comma list, e.g. OWNED,LOST.")] = None,
    ownership_kind: Annotated[str | None, Query(description="Comma list of kinds.")] = None,
    limit: Limit = 50,
    offset: Offset = 0,
) -> JSONResponse:
    """A page of full ``Holding`` objects, by ``created_at`` then ``id``."""
    page = detail.release_holdings_page(
        session,
        views.links_for(session, settings),
        id,
        statuses=_comma_list("status", status, HOLDING_STATUSES),
        kinds=_comma_list("ownership_kind", ownership_kind, OWNERSHIP_KINDS),
        limit=limit,
        offset=offset,
    )
    if page is None:
        raise not_found("release", id)
    return JSONResponse(page)


@router.api_route(**spec("PATCH", "/releases/{id}"))
def patch_release_route(
    id: str,
    body: ReleasePatch,
    actor: Writer,
    mutation: Annotated[MutationRequest, mutation_for("PATCH", "/releases/{id}")],
    settings: AppSettings,
    pipeline: PipelineDep,
    if_match: IfMatch = None,
) -> Response:
    """Merge-patch a Release: scalars, ``formats`` and ``contents`` (with coverage), each a
    whole-list replacement. Needs ``If-Match`` or ``expected_revision``."""
    command = UpdateRelease(settings, id, body, if_match=if_match)
    return outcome_response(pipeline.run(command, actor, mutation.options))


# --------------------------------------------------------------------------- holdings


@router.api_route(**spec("POST", "/holdings"))
def create_holding_route(
    body: HoldingCreateRequest,
    actor: Writer,
    mutation: Annotated[MutationRequest, mutation_for("POST", "/holdings")],
    settings: AppSettings,
    pipeline: PipelineDep,
) -> Response:
    """Add a copy of an existing Release (location or digital provider by ownership kind).
    Warns ``ALREADY_OWNED`` when owned copies exist."""
    command = AddHolding(settings, body)
    return outcome_response(pipeline.run(command, actor, mutation.options))


@router.api_route(**spec("GET", "/holdings/{id}"))
def get_holding_route(
    id: str,
    _actor: Reader,
    session: ReadSession,
    settings: AppSettings,
) -> JSONResponse:
    """A Holding; ``ETag: "<revision>"``."""
    body = detail.holding_view(session, views.links_for(session, settings), id)
    if body is None:
        raise not_found("holding", id)
    return _with_etag(body)


@router.api_route(**spec("PATCH", "/holdings/{id}"))
def patch_holding_route(
    id: str,
    body: HoldingPatch,
    actor: Writer,
    mutation: Annotated[MutationRequest, mutation_for("PATCH", "/holdings/{id}")],
    settings: AppSettings,
    pipeline: PipelineDep,
    if_match: IfMatch = None,
) -> Response:
    """Merge-patch a Holding (status, condition, owner, dates, purchase, notes, release,
    ownership kind, location, provider). A move changes only the Holding. Holdings are never
    deleted: retire one with ``status``."""
    command = UpdateHolding(settings, id, body, if_match=if_match)
    return outcome_response(pipeline.run(command, actor, mutation.options))
