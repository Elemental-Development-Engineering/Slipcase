"""Agent tokens (admin; api-contract §8.10, D24, ADR-0011).

* ``POST /agent-tokens`` — issue. The secret is in this response only. ``Idempotency-Key`` is
  refused (``422 idempotency_not_supported``) so the secret is never stored for replay; a dry
  run returns the same body with ``token: null``.
* ``GET /agent-tokens`` / ``GET /agent-tokens/{id}`` — metadata, never the secret.
* ``POST /agent-tokens/{id}/revoke`` — idempotent; effective on the next request.

M6-07 (indexed in ``M6_AGENT_TOKEN_ROUTES``):

* ``PATCH /agent-tokens/{id}`` — name, description, scopes, grants, default person, expiry.
* ``POST /agent-tokens/{id}/rotate`` — new secret, old one dead; no ``Idempotency-Key``.
* ``GET /agent-tokens/{id}/snippets`` — Hermes / MCP JSON / env-file config, no secret.
* ``GET /agent-tokens/{id}/audit-events`` — what the token did and what was done to it.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Query, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session

from accession.api.deps import get_pipeline, read_session
from accession.api.mutation import MutationRequest, mutation_params, outcome_response
from accession.api.v1.catalog import IfMatch
from accession.api.v1.contract import entry, mutation_for, spec
from accession.config import Settings, effective_base_url
from accession.errors import FieldError, validation_failed
from accession.mcp.mount import effective_mcp_enabled
from accession.schemas.agent_tokens import AgentTokenPatch
from accession.schemas.auth import (
    AgentTokenCreate,
    AgentTokenCreateResponse,
    AgentTokenPage,
    AgentTokenRevoke,
    AgentTokenRevokeResponse,
    AgentTokenView,
    TokenStatusLiteral,
)
from accession.schemas.common import ErrorEnvelope
from accession.security.actor import Actor, Scope, require_scope
from accession.services.agent_snippets import snippet_document
from accession.services.agent_tokens import (
    CreateAgentToken,
    RevokeAgentToken,
    RotateAgentToken,
    TokenAlreadyRevoked,
    TokenGrant,
    TokenSpec,
    TokenStatus,
    UpdateAgentToken,
    get_token_view,
    list_token_audit,
    list_token_views,
    token_not_found,
)
from accession.services.app_settings import stored_base_url
from accession.services.pipeline import Pipeline

__all__ = ["router"]

router = APIRouter(prefix="/api/v1", tags=["agent-tokens"])

ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorEnvelope},
    403: {"model": ErrorEnvelope},
    404: {"model": ErrorEnvelope},
    422: {"model": ErrorEnvelope},
}

AdminActor = Annotated[Actor, Depends(require_scope(Scope.ADMIN))]


def _issuer_id(actor: Actor) -> str:
    if actor.user_id is None:
        raise validation_failed(
            [FieldError(("actor",), "creator_not_admin", "Tokens are issued by an admin user.")]
        )
    return actor.user_id


@router.post(
    "/agent-tokens",
    operation_id="create_agent_token",
    status_code=201,
    response_model=AgentTokenCreateResponse,
    responses=ERRORS,
)
def create_agent_token(
    body: AgentTokenCreate,
    actor: AdminActor,
    mutation: Annotated[
        MutationRequest,
        Depends(mutation_params("POST /api/v1/agent-tokens", idempotent=False)),
    ],
    pipeline: Annotated[Pipeline, Depends(get_pipeline)],
) -> Response:
    """Issue a token for a named agent and sponsoring user. The secret is shown once.

    Scopes must be grantable (never ``admin`` or ``proposals:approve``) and held by the
    sponsor; person grants must be within the sponsor's access; ``default_person_id`` must be
    one of the grants.
    """
    spec = TokenSpec(
        name=body.name,
        description=body.description,
        sponsor_user_id=body.sponsor_user_id,
        scopes=list(dict.fromkeys(body.scopes)),
        person_grants=[TokenGrant(g.person_id, g.permission) for g in body.person_grants],
        default_person_id=body.default_person_id,
        expires_at=body.expires_at,
    )
    command = CreateAgentToken(spec, created_by_user_id=_issuer_id(actor))
    return outcome_response(pipeline.run(command, actor, mutation.options))


@router.get(
    "/agent-tokens",
    operation_id="list_agent_tokens",
    response_model=AgentTokenPage,
    responses=ERRORS,
)
def list_agent_tokens(
    _actor: AdminActor,
    session: Annotated[Session, Depends(read_session)],
    status: Annotated[TokenStatusLiteral | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> JSONResponse:
    """Tokens sorted by ``-created_at, id``; never includes secrets."""
    items, total = list_token_views(
        session,
        status=TokenStatus(status) if status is not None else None,
        limit=limit,
        offset=offset,
    )
    return JSONResponse({"items": items, "total": total, "limit": limit, "offset": offset})


@router.get(
    "/agent-tokens/{id}",
    operation_id="get_agent_token",
    response_model=AgentTokenView,
    responses=ERRORS,
)
def get_agent_token(
    id: str,
    _actor: AdminActor,
    session: Annotated[Session, Depends(read_session)],
) -> JSONResponse:
    view = get_token_view(session, id)
    if view is None:
        raise token_not_found(id)
    return JSONResponse(view)


@router.post(
    "/agent-tokens/{id}/revoke",
    operation_id="revoke_agent_token",
    response_model=AgentTokenRevokeResponse,
    responses=ERRORS,
)
def revoke_agent_token(
    id: str,
    actor: AdminActor,
    mutation: Annotated[
        MutationRequest, Depends(mutation_params("POST /api/v1/agent-tokens/{id}/revoke"))
    ],
    pipeline: Annotated[Pipeline, Depends(get_pipeline)],
    body: Annotated[AgentTokenRevoke | None, Body()] = None,
) -> Response:
    """Revoke (idempotent: an already revoked token returns the same ``200``)."""
    command = RevokeAgentToken(
        id,
        revoked_by_user_id=_issuer_id(actor),
        reason=body.reason if body is not None else None,
    )
    try:
        outcome = pipeline.run(command, actor, mutation.options)
    except TokenAlreadyRevoked as repeat:
        result: dict[str, Any] = {**repeat.view, "warnings": []}
        if mutation.options.dry_run:
            result.update({"dry_run": True, "requires_review": False, "review": None})
        return JSONResponse(result)
    return outcome_response(outcome)


# --------------------------------------------------------------------------- M6-07


@router.api_route(**spec("PATCH", "/agent-tokens/{id}"))
def patch_agent_token(
    id: str,
    body: AgentTokenPatch,
    actor: AdminActor,
    mutation: Annotated[MutationRequest, mutation_for("PATCH", "/agent-tokens/{id}")],
    pipeline: Annotated[Pipeline, Depends(get_pipeline)],
    if_match: IfMatch = None,
) -> Response:
    """Change name, description, scopes, person grants, default person or expiry (only the fields
    sent). Scopes and grants are checked against the sponsor now; ``admin`` and
    ``proposals:approve`` are never grantable. The sponsor cannot change. Takes effect on the
    token's next request."""
    command = UpdateAgentToken(id, body.model_dump(exclude_unset=True), if_match=if_match)
    return outcome_response(pipeline.run(command, actor, mutation.options))


@router.api_route(**spec("POST", "/agent-tokens/{id}/rotate"))
def rotate_agent_token(
    id: str,
    actor: AdminActor,
    mutation: Annotated[
        MutationRequest,
        Depends(
            mutation_params(entry("POST", "/agent-tokens/{id}/rotate").operation, idempotent=False)
        ),
    ],
    pipeline: Annotated[Pipeline, Depends(get_pipeline)],
) -> Response:
    """A new secret (and public id) on the same token; the old one fails on its next request.
    The new token is in this response only (``null`` on a dry run); no ``Idempotency-Key``."""
    return outcome_response(pipeline.run(RotateAgentToken(id), actor, mutation.options))


@router.api_route(**spec("GET", "/agent-tokens/{id}/snippets"))
def agent_token_snippets(
    id: str,
    request: Request,
    _actor: AdminActor,
    session: Annotated[Session, Depends(read_session)],
) -> JSONResponse:
    """Copy-paste connection config built from the base URL (this request's origin when none is
    configured). Snippets reference ``${ACCESSION_TOKEN}``; they never contain the secret."""
    view = get_token_view(session, id)
    if view is None:
        raise token_not_found(id)
    settings: Settings = request.app.state.settings
    configured = effective_base_url(settings, stored_base_url(session))
    base_url = configured or str(request.base_url).rstrip("/")
    return JSONResponse(
        snippet_document(
            view,
            base_url,
            configured=configured is not None,
            mcp_enabled=effective_mcp_enabled(request.app),
        )
    )


@router.api_route(**spec("GET", "/agent-tokens/{id}/audit-events"))
def agent_token_audit_events(
    id: str,
    _actor: AdminActor,
    session: Annotated[Session, Depends(read_session)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> JSONResponse:
    """Audit events the token caused (``by_token``) or that changed it (``about_token``),
    newest first."""
    if get_token_view(session, id) is None:
        raise token_not_found(id)
    items, total = list_token_audit(session, id, limit=limit, offset=offset)
    return JSONResponse({"items": items, "total": total, "limit": limit, "offset": offset})
