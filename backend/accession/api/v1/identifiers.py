"""Identifier routes, api-contract §8.16 (M2-03).

``POST /releases/{id}/identifiers`` and ``POST /works/{id}/identifiers`` attach one identifier
(``201``; an exact re-attach is a ``200`` no-op with ``IDENTIFIER_ALREADY_ATTACHED``),
``DELETE /identifiers/{id}`` removes one (identifiers are immutable: a correction is a delete plus
an add) and ``GET /identifiers/lookup`` applies the domain-model §6 lookup rule. ``If-Match`` on
the writes is optional and checked against the **owner's** revision.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse, Response

from accession.api.mutation import MutationRequest, outcome_response
from accession.api.v1.catalog import AppSettings, IfMatch, PipelineDep, Reader, ReadSession, Writer
from accession.api.v1.contract import WRITE_ERRORS, mutation_for, spec
from accession.domain.catalog import Symbology
from accession.schemas.identifiers import IdentifierAttachRequest, InputScheme
from accession.services.catalog import views
from accession.services.catalog.identifiers import AttachIdentifier, DeleteIdentifier, lookup

__all__ = ["router"]

router = APIRouter(prefix="/api/v1", tags=["identifiers"])


@router.api_route(**spec("GET", "/identifiers/lookup", errors=WRITE_ERRORS))
def lookup_route(
    _actor: Reader,
    session: ReadSession,
    settings: AppSettings,
    value: Annotated[str, Query(min_length=1, max_length=64, description="The code as read.")],
    scheme: Annotated[InputScheme | None, Query(description="Omit to classify.")] = None,
    symbology: Annotated[Symbology | None, Query(description="Scanner symbology.")] = None,
) -> JSONResponse:
    """Classify ``value`` and list the Releases and Works that carry it (unpaginated).
    An unusable code gives ``400 INVALID_IDENTIFIER``; no match is ``200`` with no matches."""
    body = lookup(
        session, views.links_for(session, settings), value=value, scheme=scheme, symbology=symbology
    )
    return JSONResponse(body)


@router.api_route(**spec("POST", "/releases/{id}/identifiers"))
def attach_release_identifier_route(
    id: str,
    body: IdentifierAttachRequest,
    actor: Writer,
    mutation: Annotated[MutationRequest, mutation_for("POST", "/releases/{id}/identifiers")],
    settings: AppSettings,
    pipeline: PipelineDep,
    if_match: IfMatch = None,
) -> Response:
    """Attach a Release identifier (barcode, ISBN, provider id or ``CUSTOM``)."""
    command = AttachIdentifier(settings, "RELEASE", id, body, if_match=if_match)
    return outcome_response(pipeline.run(command, actor, mutation.options))


@router.api_route(**spec("POST", "/works/{id}/identifiers"))
def attach_work_identifier_route(
    id: str,
    body: IdentifierAttachRequest,
    actor: Writer,
    mutation: Annotated[MutationRequest, mutation_for("POST", "/works/{id}/identifiers")],
    settings: AppSettings,
    pipeline: PipelineDep,
    if_match: IfMatch = None,
) -> Response:
    """Attach a Work identifier (Work-owned schemes or ``CUSTOM``)."""
    command = AttachIdentifier(settings, "WORK", id, body, if_match=if_match)
    return outcome_response(pipeline.run(command, actor, mutation.options))


@router.api_route(**spec("DELETE", "/identifiers/{id}"))
def delete_identifier_route(
    id: str,
    actor: Writer,
    mutation: Annotated[MutationRequest, mutation_for("DELETE", "/identifiers/{id}")],
    settings: AppSettings,
    pipeline: PipelineDep,
    if_match: IfMatch = None,
) -> Response:
    """Remove one identifier; returns the removed row and the owner's new revision."""
    command = DeleteIdentifier(settings, id, if_match=if_match)
    return outcome_response(pipeline.run(command, actor, mutation.options))
