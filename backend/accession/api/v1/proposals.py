"""Proposals and human review, api-contract §13.3-§13.5 (M6-05, M6-06).

Submitting needs ``proposals:write`` (§13.1 P4); reading shows a caller its own proposals, or
every proposal with ``proposals:approve`` (P10); approve and reject need ``proposals:approve``
and a human (tokens never hold it); withdraw is the submitter's. Every write is idempotent,
takes ``?dry_run=true`` and runs through the mutation pipeline; decisions take an optional
``If-Match`` on the proposal's own revision (P19).
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse, Response

from accession.api.mutation import MutationRequest, outcome_response
from accession.api.v1.catalog import AppSettings, IfMatch, PipelineDep, ReadSession, _with_etag
from accession.api.v1.contract import mutation_for, spec
from accession.schemas.proposals import (
    ProposalApprove,
    ProposalCreate,
    ProposalQuery,
    ProposalReject,
    ProposalWithdraw,
)
from accession.security.actor import Actor, Scope, current_actor, require_scope
from accession.services import proposals

__all__ = ["router"]

router = APIRouter(prefix="/api/v1", tags=["proposals"])

Authenticated = Annotated[Actor, Depends(current_actor)]
Submitter = Annotated[Actor, Depends(require_scope(Scope.PROPOSALS_WRITE))]
Reviewer = Annotated[Actor, Depends(require_scope(Scope.PROPOSALS_APPROVE))]


@router.api_route(**spec("POST", "/proposals"))
def submit_proposal_route(
    body: ProposalCreate,
    actor: Submitter,
    mutation: Annotated[MutationRequest, mutation_for("POST", "/proposals")],
    settings: AppSettings,
    pipeline: PipelineDep,
) -> Response:
    """File a proposal directly (``origin: DIRECT``). Each operation is validated in order as if
    the caller made it (a failure is that call's error plus ``details.operation_seq``), then
    rolled back; only the proposal is stored. ``Location: /api/v1/proposals/{id}``."""
    command = proposals.SubmitProposal(settings, body, pipeline.review_policy)
    return outcome_response(pipeline.run(command, actor, mutation.options))


@router.api_route(**spec("GET", "/proposals"))
def list_proposals_route(
    query: Annotated[ProposalQuery, Query()],
    actor: Authenticated,
    session: ReadSession,
    settings: AppSettings,
) -> JSONResponse:
    """Proposals the caller may see: all with ``proposals:approve``, else its own.

    Recipes: the review queue ``status=PENDING&sort=created_at``; an agent's pending proposals
    ``status=PENDING&mine=true``."""
    return JSONResponse(proposals.list_proposals(session, settings, actor, query))


@router.api_route(**spec("GET", "/proposals/{id}"))
def get_proposal_route(
    id: str,
    actor: Authenticated,
    session: ReadSession,
    settings: AppSettings,
) -> JSONResponse:
    """One proposal with its side-by-side diff (``original``/``current``/``proposed``),
    evidence, base revisions and staleness, plus ``ETag``; ``404`` when not visible."""
    return _with_etag(proposals.get_proposal(session, settings, actor, id))


@router.api_route(**spec("POST", "/proposals/{id}/approve"))
def approve_proposal_route(
    id: str,
    body: ProposalApprove,
    actor: Reviewer,
    mutation: Annotated[MutationRequest, mutation_for("POST", "/proposals/{id}/approve")],
    settings: AppSettings,
    pipeline: PipelineDep,
    if_match: IfMatch = None,
) -> Response:
    """Approve and apply in one transaction, re-validated as the reviewer. The server applies
    the filed operations against the records as they are, with the reviewer's ``resolutions``
    (keep the current value, edit, skip); every base must be at its ``seen_revisions`` entry (a
    moved one must be named), else ``409 REVISION_CONFLICT`` and the proposal stays
    ``PENDING``."""
    command = proposals.ApproveProposal(settings, id, body, if_match)
    return outcome_response(pipeline.run(command, actor, mutation.options))


@router.api_route(**spec("POST", "/proposals/{id}/reject"))
def reject_proposal_route(
    id: str,
    body: ProposalReject,
    actor: Reviewer,
    mutation: Annotated[MutationRequest, mutation_for("POST", "/proposals/{id}/reject")],
    settings: AppSettings,
    pipeline: PipelineDep,
    if_match: IfMatch = None,
) -> Response:
    """Reject with an optional ``note``; nothing else changes."""
    command = proposals.RejectProposal(settings, id, body, if_match)
    return outcome_response(pipeline.run(command, actor, mutation.options))


@router.api_route(**spec("POST", "/proposals/{id}/withdraw"))
def withdraw_proposal_route(
    id: str,
    body: ProposalWithdraw,
    actor: Submitter,
    mutation: Annotated[MutationRequest, mutation_for("POST", "/proposals/{id}/withdraw")],
    settings: AppSettings,
    pipeline: PipelineDep,
    if_match: IfMatch = None,
) -> Response:
    """Withdraw your own pending proposal (needs ``proposals:write``; anyone else who can see
    it gets ``403 INSUFFICIENT_SCOPE``, ``required_scope: "submitter"``)."""
    command = proposals.WithdrawProposal(settings, id, body, if_match)
    return outcome_response(pipeline.run(command, actor, mutation.options))
