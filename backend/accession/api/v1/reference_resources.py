"""Media formats, locations, digital providers and series groups, api-contract §8.17-§8.20.

Reads need ``catalog:read``; writes need ``catalog:write``, are idempotent and accept
``?dry_run=true``. Location and provider PATCH need ``If-Match``; media formats have no revision,
so ``If-Match`` there is ``422 precondition_not_supported``. There is no DELETE in M2.
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse, Response

from accession.api.mutation import MutationRequest, outcome_response
from accession.api.v1.catalog import (
    AppSettings,
    IfMatch,
    Limit,
    Offset,
    PipelineDep,
    Reader,
    ReadSession,
    Writer,
    _with_etag,
)
from accession.api.v1.contract import mutation_for, spec
from accession.domain.catalog import ProviderKind, SeriesKind
from accession.domain.formats import FormatKind
from accession.schemas.reference import (
    DigitalProviderCreate,
    DigitalProviderPatch,
    LocationCreate,
    LocationPatch,
    MediaFormatCreate,
    MediaFormatPatch,
)
from accession.services.catalog import reference, views
from accession.services.catalog.commands import not_found

__all__ = ["router"]

router = APIRouter(prefix="/api/v1", tags=["reference"])


# --------------------------------------------------------------------------- media formats


@router.api_route(**spec("GET", "/media-formats"))
def list_media_formats_route(
    _actor: Reader,
    session: ReadSession,
    kind: Annotated[FormatKind | None, Query()] = None,
    built_in: Annotated[Literal["true", "false"] | None, Query()] = None,
    limit: Limit = 50,
    offset: Offset = 0,
) -> JSONResponse:
    """A page of formats by ``sort_order``, then ``code``."""
    page = reference.media_format_page(
        session,
        kind=kind,
        built_in=None if built_in is None else built_in == "true",
        limit=limit,
        offset=offset,
    )
    return JSONResponse(page)


@router.api_route(**spec("POST", "/media-formats"))
def create_media_format_route(
    body: MediaFormatCreate,
    actor: Writer,
    mutation: Annotated[MutationRequest, mutation_for("POST", "/media-formats")],
    settings: AppSettings,
    pipeline: PipelineDep,
) -> Response:
    """A custom format (``CUSTOM_*``). ``Location: /api/v1/media-formats/{code}``."""
    command = reference.AddMediaFormat(settings, body)
    return outcome_response(pipeline.run(command, actor, mutation.options))


@router.api_route(**spec("GET", "/media-formats/{code}"))
def get_media_format_route(code: str, _actor: Reader, session: ReadSession) -> JSONResponse:
    """One format (no ``ETag``: formats have no revision)."""
    body = reference.media_format_view(session, code)
    if body is None:
        raise not_found("media_format", code)
    return JSONResponse(body)


@router.api_route(**spec("PATCH", "/media-formats/{code}"))
def patch_media_format_route(
    code: str,
    body: MediaFormatPatch,
    actor: Writer,
    mutation: Annotated[MutationRequest, mutation_for("PATCH", "/media-formats/{code}")],
    settings: AppSettings,
    pipeline: PipelineDep,
    if_match: IfMatch = None,
) -> Response:
    """Rename or reorder a custom format (built-ins are immutable). Last writer wins."""
    command = reference.UpdateMediaFormat(settings, code, body, if_match=if_match)
    return outcome_response(pipeline.run(command, actor, mutation.options))


# --------------------------------------------------------------------------- locations


@router.api_route(**spec("GET", "/locations"))
def list_locations_route(
    _actor: Reader,
    session: ReadSession,
    settings: AppSettings,
    parent_id: Annotated[
        str | None, Query(description="A location id (direct children) or 'root'.")
    ] = None,
    limit: Limit = 50,
    offset: Offset = 0,
) -> JSONResponse:
    """Locations in tree order (depth-first; siblings by ``sort_order``, name, ``id``)."""
    page = reference.location_page(
        session,
        views.links_for(session, settings),
        parent_id=None if parent_id == "root" else parent_id,
        roots_only=parent_id == "root",
        limit=limit,
        offset=offset,
    )
    return JSONResponse(page)


@router.api_route(**spec("POST", "/locations"))
def create_location_route(
    body: LocationCreate,
    actor: Writer,
    mutation: Annotated[MutationRequest, mutation_for("POST", "/locations")],
    settings: AppSettings,
    pipeline: PipelineDep,
) -> Response:
    """A location (root, or under ``parent_id``). INV-13 is checked over the whole tree."""
    command = reference.AddLocation(settings, body)
    return outcome_response(pipeline.run(command, actor, mutation.options))


@router.api_route(**spec("GET", "/locations/{id}"))
def get_location_route(
    id: str, _actor: Reader, session: ReadSession, settings: AppSettings
) -> JSONResponse:
    """A location with ``ancestors`` (root first) and direct ``children``; ``ETag``."""
    body = reference.location_detail(session, views.links_for(session, settings), id)
    if body is None:
        raise not_found("location", id)
    return _with_etag(body)


@router.api_route(**spec("PATCH", "/locations/{id}"))
def patch_location_route(
    id: str,
    body: LocationPatch,
    actor: Writer,
    mutation: Annotated[MutationRequest, mutation_for("PATCH", "/locations/{id}")],
    settings: AppSettings,
    pipeline: PipelineDep,
    if_match: IfMatch = None,
) -> Response:
    """Rename, move (``parent_id``; ``null`` = root) or edit. A move changes no Holding."""
    command = reference.UpdateLocation(settings, id, body, if_match=if_match)
    return outcome_response(pipeline.run(command, actor, mutation.options))


# --------------------------------------------------------------------------- digital providers


@router.api_route(**spec("GET", "/digital-providers"))
def list_providers_route(
    _actor: Reader,
    session: ReadSession,
    settings: AppSettings,
    kind: Annotated[ProviderKind | None, Query()] = None,
    limit: Limit = 50,
    offset: Offset = 0,
) -> JSONResponse:
    """Providers by label (case-insensitive), then ``id``."""
    page = reference.provider_page(
        session, views.links_for(session, settings), kind=kind, limit=limit, offset=offset
    )
    return JSONResponse(page)


@router.api_route(**spec("POST", "/digital-providers"))
def create_provider_route(
    body: DigitalProviderCreate,
    actor: Writer,
    mutation: Annotated[MutationRequest, mutation_for("POST", "/digital-providers")],
    settings: AppSettings,
    pipeline: PipelineDep,
) -> Response:
    """A storefront, local storage or other provider (where a digital copy is held)."""
    command = reference.AddDigitalProvider(settings, body)
    return outcome_response(pipeline.run(command, actor, mutation.options))


@router.api_route(**spec("GET", "/digital-providers/{id}"))
def get_provider_route(
    id: str, _actor: Reader, session: ReadSession, settings: AppSettings
) -> JSONResponse:
    """One provider; ``ETag: "<revision>"``."""
    body = reference.provider_view(session, views.links_for(session, settings), id)
    if body is None:
        raise not_found("digital_provider", id)
    return _with_etag(body)


@router.api_route(**spec("PATCH", "/digital-providers/{id}"))
def patch_provider_route(
    id: str,
    body: DigitalProviderPatch,
    actor: Writer,
    mutation: Annotated[MutationRequest, mutation_for("PATCH", "/digital-providers/{id}")],
    settings: AppSettings,
    pipeline: PipelineDep,
    if_match: IfMatch = None,
) -> Response:
    """Merge-patch a provider. Changing ``kind`` re-checks no holdings (INV-04)."""
    command = reference.UpdateDigitalProvider(settings, id, body, if_match=if_match)
    return outcome_response(pipeline.run(command, actor, mutation.options))


# --------------------------------------------------------------------------- series groups


@router.api_route(**spec("GET", "/series-groups"))
def list_series_groups_route(
    _actor: Reader,
    session: ReadSession,
    q: Annotated[str | None, Query(max_length=200, description="Name substring.")] = None,
    kind: Annotated[SeriesKind | None, Query()] = None,
    limit: Limit = 50,
    offset: Offset = 0,
) -> JSONResponse:
    """Series groups by name (case-insensitive), ``kind``, ``id``. Created via Work writes."""
    page = reference.series_group_page(session, q=q, kind=kind, limit=limit, offset=offset)
    return JSONResponse(page)
