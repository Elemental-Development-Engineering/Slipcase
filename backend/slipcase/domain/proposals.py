from enum import StrEnum

from slipcase.domain.state_machine import StateMachine


class ProposalStatus(StrEnum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    WITHDRAWN = "WITHDRAWN"


PROPOSAL_STATE_MACHINE = StateMachine(
    "proposal",
    {
        ProposalStatus.PENDING: frozenset(
            {ProposalStatus.APPROVED, ProposalStatus.REJECTED, ProposalStatus.WITHDRAWN}
        ),
        ProposalStatus.APPROVED: frozenset(),
        ProposalStatus.REJECTED: frozenset(),
        ProposalStatus.WITHDRAWN: frozenset(),
    },
)
