"""Activity sessions and a person's activity page, api-contract §12.4-§12.5 (M5-02..M5-06).

Reads need ``activity:read`` plus a ``view`` grant; writes need ``activity:write`` plus an
``edit`` grant, are idempotent, accept ``?dry_run=true`` and run through the mutation pipeline.
One session the caller cannot view is ``404``; a person's page is ``403 PROFILE_FORBIDDEN``;
cross-person lists leave out people the caller cannot view (§12.1 A5).
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse, Response

from accession.api.mutation import MutationRequest, outcome_response
from accession.api.v1.catalog import AppSettings, IfMatch, PipelineDep, ReadSession, _with_etag
from accession.api.v1.contract import WRITE_ERRORS, mutation_for, spec
from accession.schemas.activity import (
    ActivityQuery,
    ActivitySessionCreate,
    ActivitySessionCreateResponse,
    ActivitySessionPatch,
    PersonActivityQuery,
)
from accession.security.actor import Actor, Scope, require_scope
from accession.services import activity
from accession.services.catalog import views

__all__ = ["router"]

router = APIRouter(prefix="/api/v1", tags=["activity"])

ActivityReader = Annotated[Actor, Depends(require_scope(Scope.ACTIVITY_READ))]
ActivityWriter = Annotated[Actor, Depends(require_scope(Scope.ACTIVITY_WRITE))]


@router.api_route(**spec("GET", "/activity-sessions"))
def list_activity_sessions_route(
    query: Annotated[ActivityQuery, Query()],
    actor: ActivityReader,
    session: ReadSession,
    settings: AppSettings,
) -> JSONResponse:
    """Sessions of the people the caller may view (others are left out silently).

    Recipes: currently reading ``state=READING&current=true``; completed this year
    ``state=COMPLETED&completed_year=<year>``; a person's timeline ``person_id=<id>``.
    """
    page = activity.session_page(session, views.links_for(session, settings), actor, query)
    return JSONResponse(page)


_CREATE_RESPONSES = {
    **WRITE_ERRORS,
    200: {
        "model": ActivitySessionCreateResponse,
        "description": "`complete_open` moved the person's open session to the requested "
        "terminal state (`moved_open_session: true`; no `Location`).",
    },
}


@router.api_route(**spec("POST", "/activity-sessions", errors=_CREATE_RESPONSES))
def create_activity_session_route(
    body: ActivitySessionCreate,
    actor: ActivityWriter,
    mutation: Annotated[MutationRequest, mutation_for("POST", "/activity-sessions")],
    settings: AppSettings,
    pipeline: PipelineDep,
) -> Response:
    """Log a reading or viewing session (owned or not). ``person_id`` defaults to the token's
    default person, else the caller's linked person. An open session for the same person and
    Work gives ``409 ACTIVE_SESSION_EXISTS``, unless ``complete_open`` (move that session to
    the terminal ``state``: ``200``, ``moved_open_session: true``) or ``alongside_open`` (log a
    separate terminal session); a reread is a new session once the last is terminal.
    ``201``, ``Location: /api/v1/activity-sessions/{id}``."""
    command = activity.CreateActivitySession(settings, body)
    return outcome_response(pipeline.run(command, actor, mutation.options))


@router.api_route(**spec("GET", "/activity-sessions/{id}"))
def get_activity_session_route(
    id: str,
    actor: ActivityReader,
    session: ReadSession,
    settings: AppSettings,
) -> JSONResponse:
    """One session with ``allowed_transitions`` and ``ETag``; ``404`` when not viewable."""
    body = activity.readable_session(session, views.links_for(session, settings), actor, id)
    return _with_etag(body)


@router.api_route(**spec("PATCH", "/activity-sessions/{id}"))
def patch_activity_session_route(
    id: str,
    body: ActivitySessionPatch,
    actor: ActivityWriter,
    mutation: Annotated[MutationRequest, mutation_for("PATCH", "/activity-sessions/{id}")],
    settings: AppSettings,
    pipeline: PipelineDep,
    if_match: IfMatch = None,
) -> Response:
    """Move ``state`` along the state machine or correct dates/context (``If-Match``
    required). The server never fills a date in; terminal states are final."""
    command = activity.UpdateActivitySession(settings, id, body, if_match=if_match)
    return outcome_response(pipeline.run(command, actor, mutation.options))


@router.api_route(**spec("GET", "/people/{id}/activity"))
def person_activity_route(
    id: str,
    query: Annotated[PersonActivityQuery, Query()],
    actor: ActivityReader,
    session: ReadSession,
    settings: AppSettings,
) -> JSONResponse:
    """A person's sessions (filtered by the query) plus an unfiltered summary: current counts,
    completed this year (household time zone) and the session count."""
    page = activity.person_activity_page(
        session, settings, views.links_for(session, settings), actor, id, query
    )
    return JSONResponse(page)
