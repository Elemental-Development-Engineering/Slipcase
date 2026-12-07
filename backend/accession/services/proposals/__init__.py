"""Proposals and human review (ADR-0006 §5-§7, api-contract §13)."""

from accession.services.proposals.registry import OPERATION_SPECS, OperationSpec
from accession.services.proposals.service import (
    ApproveProposal,
    ProposalFiler,
    RejectProposal,
    SubmitProposal,
    WithdrawProposal,
    get_proposal,
    list_proposals,
)

__all__ = [
    "OPERATION_SPECS",
    "ApproveProposal",
    "OperationSpec",
    "ProposalFiler",
    "RejectProposal",
    "SubmitProposal",
    "WithdrawProposal",
    "get_proposal",
    "list_proposals",
]
