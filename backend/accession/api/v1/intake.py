"""Scan intake routes, api-contract §9 (M3-04, M3-06, M3-09).

``POST /intake/resolve`` and ``POST /intake/resolve-batch`` are reads (``catalog:read``): they
take no ``Idempotency-Key`` and never change canonical data. Since M4, resolve may stage
provider ``candidates`` (non-canonical rows, no audit) in a short write after its read
transaction has closed; resolve-batch stays local-only. ``POST /intake/commit``
(``catalog:write``) runs :class:`~accession.services.intake.CommitIntake` through the mutation
pipeline; it requires an ``Idempotency-Key`` (except on ``?dry_run=true``).
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from accession.api.deps import get_db, get_readiness
from accession.api.errors import request_id_from_scope
from accession.api.mutation import MutationRequest, outcome_response
from accession.api.v1.catalog import (
    AppSettings,
    CatalogRoute,
    PipelineDep,
    Reader,
    ReadSession,
    Writer,
)
from accession.api.v1.contract import mutation_for, spec
from accession.providers import get_provider_service
from accession.schemas.intake import IntakeCommitRequest, ResolveBatchRequest, ResolveRequest
from accession.services import intake, metadata
from accession.services.catalog import views

__all__ = ["router"]

router = APIRouter(prefix="/api/v1", tags=["intake"], route_class=CatalogRoute)


@router.api_route(**spec("POST", "/intake/resolve"))
def resolve_route(
    body: ResolveRequest,
    request: Request,
    actor: Reader,
    settings: AppSettings,
) -> JSONResponse:
    """Classify a scanned or typed code and list **every** local match. When no local Release
    matches and a metadata provider is enabled (M4), provider answers are staged as
    ``candidates`` (a provider failure is a ``PROVIDER_UNAVAILABLE`` warning, never an error).
    ``match_status`` is ``OWNED``, ``KNOWN_RELEASE``, ``CANDIDATES`` or ``NONE``.
    A wrong check digit or unsupported input gives ``400 INVALID_IDENTIFIER``."""
    get_readiness(request).require_schema()
    db = get_db(request)
    with db.read() as session:  # closed before any provider call
        result = intake.resolve(session, views.links_for(session, settings), body)
    result = metadata.resolve_candidates(
        db, get_provider_service(request.app), result, actor=actor, work_type=body.media_hint
    )
    return JSONResponse(result)


@router.api_route(**spec("POST", "/intake/resolve-batch"))
def resolve_batch_route(
    body: ResolveBatchRequest,
    request: Request,
    _actor: Reader,
    session: ReadSession,
    settings: AppSettings,
) -> JSONResponse:
    """Resolve 1-50 codes. Always ``200``: each item is a resolve result or ``{"error": …}``
    (the error the single route would return), in input order. Never writes."""
    links = views.links_for(session, settings)
    rid = request_id_from_scope(request.scope)
    return JSONResponse(intake.resolve_batch(session, links, body, rid))


@router.api_route(**spec("POST", "/intake/commit"))
def commit_route(
    body: IntakeCommitRequest,
    actor: Writer,
    mutation: Annotated[MutationRequest, mutation_for("POST", "/intake/commit")],
    settings: AppSettings,
    pipeline: PipelineDep,
) -> Response:
    """Add a scanned item: the ``catalog-entries`` body plus ``scan``, in one transaction.
    The server classifies the scan and stores it on the Release (new: in its identifiers;
    existing: attached unless already there). The code already on another Release gives
    ``409 POSSIBLE_DUPLICATE`` unless ``acknowledge_duplicates``. Needs ``Idempotency-Key``."""
    command = intake.CommitIntake(settings, body)
    return outcome_response(pipeline.run(command, actor, mutation.options))
