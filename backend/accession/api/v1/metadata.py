"""Metadata routes, api-contract §11.1-§11.4 (M4-04).

* ``GET /metadata/candidates`` / ``GET /metadata/candidates/{id}`` (``catalog:read``): staged
  candidates; the detail adds a merge ``preview``.
* ``POST /metadata/search`` (``catalog:read``, rate-limited per actor, outbound): synchronous with
  a time budget; stages and returns candidates. A ``POST`` read: no idempotency, no dry run.
* ``POST /metadata/candidates/{id}/accept`` / ``/decline`` (``catalog:write``; pipeline,
  ``Idempotency-Key``, ``?dry_run``): apply chosen fields / set the candidate aside. Audited.
* ``POST /works/{id}/enrich`` (``catalog:write``; pipeline): queue ``METADATA_FETCH`` → ``202``
  with the job and ``Location: /api/v1/jobs/{id}``.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Body, Query, Request
from fastapi.responses import JSONResponse, Response

from accession.api.deps import get_db, get_readiness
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
from accession.schemas.metadata import (
    CandidateAcceptRequest,
    CandidateStatus,
    EnrichRequest,
    MetadataSearchRequest,
)
from accession.security.actor import Actor
from accession.security.throttle import SlidingWindowLimiter, rate_limited
from accession.services import metadata
from accession.services.catalog import candidates

__all__ = ["SEARCH_LIMIT", "SEARCH_WINDOW", "router"]

router = APIRouter(prefix="/api/v1", tags=["metadata"], route_class=CatalogRoute)

#: ``POST /metadata/search``: at most this many calls per actor per window (seconds).
SEARCH_LIMIT = 30
SEARCH_WINDOW = 60.0


def _search_limiter(request: Request) -> SlidingWindowLimiter:
    state = request.app.state
    limiter: SlidingWindowLimiter | None = getattr(state, "metadata_search_limiter", None)
    if limiter is None:
        limiter = SlidingWindowLimiter(SEARCH_LIMIT, SEARCH_WINDOW)
        request.app.state.metadata_search_limiter = limiter
    return limiter


def _actor_key(actor: Actor) -> str:
    return f"{actor.kind.value}:{actor.id}"


@router.api_route(**spec("GET", "/metadata/candidates"))
def list_candidates_route(
    _actor: Reader,
    session: ReadSession,
    work_id: Annotated[str | None, Query(description="Matched Work.")] = None,
    release_id: Annotated[str | None, Query(description="Matched Release.")] = None,
    status: Annotated[CandidateStatus | None, Query(description="Effective status.")] = None,
    job_id: Annotated[str | None, Query(description="The job that staged them.")] = None,
    limit: Annotated[int, Query(ge=1, le=200, description="Page size (default 50).")] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> JSONResponse:
    """Staged candidates, newest first."""
    rows, total = candidates.list_candidates(
        session,
        work_id=work_id,
        release_id=release_id,
        status=status,
        job_id=job_id,
        limit=limit,
        offset=offset,
    )
    return JSONResponse(
        {
            "items": [candidates.candidate_view(r) for r in rows],
            "total": total,
            "limit": limit,
            "offset": offset,
        }
    )


@router.api_route(**spec("GET", "/metadata/candidates/{id}"))
def get_candidate_route(id: str, _actor: Reader, session: ReadSession) -> JSONResponse:
    """One candidate with a per-field merge preview against its matched Work/Release."""
    return JSONResponse(metadata.candidate_detail(session, id))


@router.api_route(**spec("POST", "/metadata/search"))
def search_route(body: MetadataSearchRequest, request: Request, actor: Reader) -> JSONResponse:
    """Search the enabled providers for Works (synchronous, ≤8 s). Stages the answers as
    candidates. ``503 PROVIDER_UNAVAILABLE`` when no provider is enabled or every one failed;
    ``429 RATE_LIMITED`` over 30 searches a minute per actor."""
    limiter = _search_limiter(request)
    key = _actor_key(actor)
    retry = limiter.retry_after(key)
    if retry is not None:
        raise rate_limited(retry, "Too many metadata searches; try again later.")
    limiter.hit(key)
    get_readiness(request).require_schema()
    result = metadata.search(get_db(request), get_provider_service(request.app), body, actor=actor)
    return JSONResponse(result)


@router.api_route(**spec("POST", "/metadata/candidates/{id}/accept"))
def accept_candidate_route(
    id: str,
    body: CandidateAcceptRequest,
    actor: Writer,
    mutation: Annotated[MutationRequest, mutation_for("POST", "/metadata/candidates/{id}/accept")],
    settings: AppSettings,
    pipeline: PipelineDep,
) -> Response:
    """Apply the chosen suggested fields to the matched Work/Release (and only those)."""
    command = metadata.AcceptCandidate(settings, id, body)
    return outcome_response(pipeline.run(command, actor, mutation.options))


@router.api_route(**spec("POST", "/metadata/candidates/{id}/decline"))
def decline_candidate_route(
    id: str,
    actor: Writer,
    mutation: Annotated[MutationRequest, mutation_for("POST", "/metadata/candidates/{id}/decline")],
    settings: AppSettings,
    pipeline: PipelineDep,
) -> Response:
    """Set the candidate aside; nothing else changes."""
    command = metadata.DeclineCandidate(settings, id)
    return outcome_response(pipeline.run(command, actor, mutation.options))


@router.api_route(**spec("POST", "/works/{id}/enrich"))
def enrich_work_route(
    id: str,
    request: Request,
    actor: Writer,
    mutation: Annotated[MutationRequest, mutation_for("POST", "/works/{id}/enrich")],
    settings: AppSettings,
    pipeline: PipelineDep,
    body: Annotated[EnrichRequest | None, Body()] = None,
) -> Response:
    """Queue a ``METADATA_FETCH`` job for the Work (one active job per Work)."""
    command = metadata.EnrichWork(
        settings,
        id,
        body,
        get_provider_service(request.app),
        notify=request.app.state.job_worker.notify,
    )
    return outcome_response(pipeline.run(command, actor, mutation.options))
