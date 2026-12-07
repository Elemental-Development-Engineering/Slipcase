"""``GET /api/v1/reference-data`` and ``GET /api/v1/agent-guide`` (api-contract §8.21, §8.22).

Reference data needs ``catalog:read``. The agent guide is open to any authenticated actor: it
is authored Markdown with a strong ``ETag`` and ``304`` on a matching ``If-None-Match``.
``/api/*`` keeps ``Cache-Control: no-store`` (§1); the ETag only saves the body transfer.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session

from accession.api.deps import read_session
from accession.schemas.common import ErrorEnvelope
from accession.schemas.reference import ReferenceData
from accession.security.actor import Actor, Scope, current_actor, require_scope
from accession.services.agent_guide import GUIDE_MEDIA_TYPE, load_agent_guide
from accession.services.reference_data import reference_data

__all__ = ["etag_matches", "router"]

router = APIRouter(prefix="/api/v1", tags=["agents"])

Reader = Annotated[Actor, Depends(require_scope(Scope.CATALOG_READ))]
AnyActor = Annotated[Actor, Depends(current_actor)]
ReadSession = Annotated[Session, Depends(read_session)]

_ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorEnvelope},
    403: {"model": ErrorEnvelope},
}


@router.get("/reference-data", response_model=ReferenceData, responses=_ERRORS)
def reference_data_route(actor: Reader, session: ReadSession) -> JSONResponse:
    """Formats, locations, providers, people (with the caller's grant on each), the caller's
    default person and the closed vocabularies: everything needed to turn names into IDs."""
    return JSONResponse(reference_data(session, actor))


def etag_matches(if_none_match: str | None, etag: str) -> bool:
    """``If-None-Match`` (weak comparison, RFC 9110 §13.1.2) against the unquoted ``etag``."""
    if if_none_match is None:
        return False
    for candidate in if_none_match.split(","):
        value = candidate.strip()
        if value == "*":
            return True
        if value.startswith("W/"):
            value = value[2:]
        if value == f'"{etag}"':
            return True
    return False


@router.get(
    "/agent-guide",
    response_class=Response,
    responses={
        200: {
            "content": {"text/markdown": {"schema": {"type": "string"}}},
            "description": "The agent guide (Markdown), with a strong ETag.",
        },
        304: {"description": "Not modified (If-None-Match matched the ETag)."},
        401: {"model": ErrorEnvelope},
    },
)
def agent_guide_route(
    _actor: AnyActor,
    if_none_match: Annotated[
        str | None, Header(alias="If-None-Match", description="A previously returned ETag.")
    ] = None,
) -> Response:
    """How to use Accession safely as an agent: the Work/Release/Holding model, identifiers,
    dry runs, idempotency, revisions, review and scopes. Also the MCP resource
    ``accession://agent-guide``."""
    body, etag = load_agent_guide()
    headers = {"ETag": f'"{etag}"'}
    if etag_matches(if_none_match, etag):
        return Response(status_code=304, headers=headers)
    return Response(content=body, media_type=GUIDE_MEDIA_TYPE, headers=headers)
