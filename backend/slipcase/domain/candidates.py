from enum import StrEnum

from slipcase.domain.state_machine import StateMachine


class CandidateStatus(StrEnum):
    OPEN = "OPEN"
    ACCEPTED = "ACCEPTED"
    DECLINED = "DECLINED"
    EXPIRED = "EXPIRED"


CANDIDATE_STATE_MACHINE = StateMachine(
    "candidate",
    {
        CandidateStatus.OPEN: frozenset(
            {CandidateStatus.ACCEPTED, CandidateStatus.DECLINED, CandidateStatus.EXPIRED}
        ),
        CandidateStatus.ACCEPTED: frozenset(),
        CandidateStatus.DECLINED: frozenset(),
        CandidateStatus.EXPIRED: frozenset(),
    },
)
