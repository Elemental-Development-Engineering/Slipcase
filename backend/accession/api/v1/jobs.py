"""Job routes, api-contract §11.5 (M4-05).

``GET /jobs/{id}`` is visible to the job's initiating actor (same kind and id), to admins, and to
an actor holding the per-type read scopes in ``_SUBJECTS`` while the job's subject exists
(:func:`can_read_job`, section 11.5). For ``METADATA_FETCH`` that is whoever could queue it now:
``catalog:write`` on an existing Work (enrich dedupes on the Work across actors and hands a caller
someone else's active job, ``created: false``, so that caller must be able to poll it). For
``IMAGE_VARIANTS`` it is ``catalog:read`` on an existing image, a deliberate relaxation because
queuing needs ``images:write`` but the image view already exposes ``variants_job_id`` to readers.
Anyone else gets ``404`` (the id's existence is not disclosed). ``GET /jobs`` lists every job and
is admin-only. Jobs are created by the routes that queue work (``POST /works/{id}/enrich``,
``POST /images``), never directly.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Final

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from accession.api.v1.catalog import ReadSession, _comma_list
from accession.api.v1.contract import spec
from accession.db.models import Image, Work
from accession.jobs import queue
from accession.jobs.model import JobRecord, JobState, JobType
from accession.security.actor import Actor, Scope, current_actor, require_scope
from accession.services.catalog.commands import not_found
from accession.services.metadata import EnrichWork

__all__ = ["can_read_job", "router"]

router = APIRouter(prefix="/api/v1", tags=["jobs"])

Authenticated = Annotated[Actor, Depends(current_actor)]
Admin = Annotated[Actor, Depends(require_scope(Scope.ADMIN))]

_STATES = frozenset(s.value for s in JobState)
_TYPES = frozenset(t.value for t in JobType)


#: Per job type: the payload key naming its subject, the table that subject is in, and the
#: scopes an actor needs to read another actor's job for it. ``METADATA_FETCH`` is readable by
#: anyone who could queue it now (enrich's own scopes, ``catalog:write``, with the Work existing).
#: ``IMAGE_VARIANTS`` is readable by anyone with ``catalog:read`` while the image exists: a
#: deliberate relaxation of the queuing rule (queuing needs ``images:write``), because the image
#: view already exposes ``variants_job_id`` to them. A type not listed here is readable by its
#: actor and admins only.
_SUBJECTS: Final[Mapping[str, tuple[str, type[Work] | type[Image], tuple[Scope | str, ...]]]] = {
    JobType.METADATA_FETCH.value: ("work_id", Work, EnrichWork.required_scopes),
    JobType.IMAGE_VARIANTS.value: ("image_id", Image, (Scope.CATALOG_READ,)),
}


def can_read_job(session: Session, actor: Actor, job: JobRecord) -> bool:
    """The §11.5 read rule: the job's actor, an admin, or an actor holding the type's read scopes
    (see ``_SUBJECTS``: the queuing scopes for ``METADATA_FETCH``, ``catalog:read`` for
    ``IMAGE_VARIANTS``) while the job's subject still exists."""
    if (job.actor_kind, job.actor_id) == (actor.kind.value, actor.id):
        return True
    if actor.has_scope(Scope.ADMIN):
        return True
    subject = _SUBJECTS.get(job.type)
    if subject is None:
        return False
    key, model, scopes = subject
    subject_id = job.payload.get(key)
    if not isinstance(subject_id, str) or not all(actor.has_scope(s) for s in scopes):
        return False
    return session.get(model, subject_id) is not None


@router.api_route(**spec("GET", "/jobs/{id}"))
def get_job_route(id: str, actor: Authenticated, session: ReadSession) -> JSONResponse:
    """One job: its state, attempts, redacted ``last_error`` and ``result``."""
    job = queue.get_job(session, id)
    if job is None or not can_read_job(session, actor, job):
        raise not_found("job", id)
    return JSONResponse(job.view())


@router.api_route(**spec("GET", "/jobs"))
def list_jobs_route(
    _actor: Admin,
    session: ReadSession,
    state: Annotated[str | None, Query(description="Comma list, e.g. PENDING,FAILED.")] = None,
    type: Annotated[str | None, Query(description="Comma list, e.g. METADATA_FETCH.")] = None,
    limit: Annotated[int, Query(ge=1, le=200, description="Page size (default 50).")] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> JSONResponse:
    """Every job, newest first (admin)."""
    records, total = queue.list_jobs(
        session,
        states=_comma_list("state", state, _STATES),
        types=_comma_list("type", type, _TYPES),
        limit=limit,
        offset=offset,
    )
    return JSONResponse(
        {"items": [r.view() for r in records], "total": total, "limit": limit, "offset": offset}
    )
