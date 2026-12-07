"""Exercise every ordered pair against a specification independent of each transition table."""

from enum import StrEnum
from itertools import product

import pytest

from slipcase.db.readiness import DB_STATUS_MACHINE, SCHEMA_STATUS_MACHINE, DbStatus, SchemaStatus
from slipcase.domain.activity import ACTIVITY_STATE_MACHINE, ActivityState
from slipcase.domain.agent_tokens import TOKEN_STATE_MACHINE, TokenStatus
from slipcase.domain.candidates import CANDIDATE_STATE_MACHINE, CandidateStatus
from slipcase.domain.catalog import (
    HOLDING_STATUS_MACHINE,
    METADATA_STATE_MACHINE,
    HoldingStatus,
    MetadataState,
)
from slipcase.domain.proposals import PROPOSAL_STATE_MACHINE, ProposalStatus
from slipcase.domain.state_machine import InvalidStateTransitionError, StateMachine
from slipcase.images.staging import AI_STAGING_STATE_MACHINE, AiStagingState
from slipcase.jobs.model import JOB_STATE_MACHINE, JobState
from slipcase.providers.throttle import THROTTLE_STATE_MACHINE, ThrottleState
from slipcase.security.setup_code import SETUP_CODE_STATE_MACHINE, SetupCodeState
from slipcase.services.images import IMAGE_VARIANT_STATE_MACHINE, ImageVariantState
from slipcase.services.portability.restore import RESTORE_STATE_MACHINE, RestorePhase


@pytest.mark.parametrize(
    ("machine", "states", "edges"),
    [
        (
            ACTIVITY_STATE_MACHINE,
            ActivityState,
            {
                "WANT_TO_READ": "READING COMPLETED",
                "READING": "PAUSED COMPLETED DID_NOT_FINISH",
                "PAUSED": "READING COMPLETED DID_NOT_FINISH",
                "PLAN_TO_WATCH": "WATCHING COMPLETED",
                "WATCHING": "COMPLETED STOPPED",
            },
        ),
        (
            JOB_STATE_MACHINE,
            JobState,
            {"PENDING": "RUNNING CANCELLED", "RUNNING": "PENDING SUCCEEDED FAILED"},
        ),
        (DB_STATUS_MACHINE, DbStatus, {"OK": "ERROR", "ERROR": "OK"}),
        (
            SCHEMA_STATUS_MACHINE,
            SchemaStatus,
            {"UNKNOWN": "OK NOT_AT_HEAD", "OK": "UNKNOWN NOT_AT_HEAD", "NOT_AT_HEAD": "UNKNOWN OK"},
        ),
        (
            THROTTLE_STATE_MACHINE,
            ThrottleState,
            {
                "OPEN": "MIN_INTERVAL WINDOW_FULL COOLDOWN",
                "MIN_INTERVAL": "OPEN WINDOW_FULL COOLDOWN",
                "WINDOW_FULL": "OPEN MIN_INTERVAL COOLDOWN",
                "COOLDOWN": "OPEN MIN_INTERVAL WINDOW_FULL",
            },
        ),
        (
            IMAGE_VARIANT_STATE_MACHINE,
            ImageVariantState,
            {"PENDING": "READY FAILED", "FAILED": "PENDING"},
        ),
        (PROPOSAL_STATE_MACHINE, ProposalStatus, {"PENDING": "APPROVED REJECTED WITHDRAWN"}),
        (CANDIDATE_STATE_MACHINE, CandidateStatus, {"OPEN": "ACCEPTED DECLINED EXPIRED"}),
        (
            SETUP_CODE_STATE_MACHINE,
            SetupCodeState,
            {"UNISSUED": "ISSUED CONSUMED", "ISSUED": "ISSUED CONSUMED"},
        ),
        (
            AI_STAGING_STATE_MACHINE,
            AiStagingState,
            {
                "STAGED_FOR_SEND": "AWAITING_ATTACH DISCARDED EXPIRED",
                "AWAITING_ATTACH": "ATTACHED DISCARDED EXPIRED",
            },
        ),
        (
            TOKEN_STATE_MACHINE,
            TokenStatus,
            {
                "ACTIVE": "REVOKED EXPIRED SPONSOR_DISABLED NEEDS_ROTATION",
                "NEEDS_ROTATION": "ACTIVE REVOKED EXPIRED SPONSOR_DISABLED",
                "SPONSOR_DISABLED": "ACTIVE REVOKED EXPIRED",
                "EXPIRED": "REVOKED",
            },
        ),
        (
            METADATA_STATE_MACHINE,
            MetadataState,
            {
                "VERIFIED": "PROVISIONAL NEEDS_VERIFICATION",
                "PROVISIONAL": "VERIFIED NEEDS_VERIFICATION",
                "NEEDS_VERIFICATION": "VERIFIED PROVISIONAL",
            },
        ),
        (
            HOLDING_STATUS_MACHINE,
            HoldingStatus,
            {
                "OWNED": "LOST NO_LONGER_OWNED",
                "LOST": "OWNED NO_LONGER_OWNED",
                "NO_LONGER_OWNED": "OWNED LOST",
            },
        ),
        (
            RESTORE_STATE_MACHINE,
            RestorePhase,
            {
                "IDLE": "STAGING REFUSED",
                "STAGING": "VERIFIED FAILED",
                "VERIFIED": "SWAPPED COMPLETED FAILED",
                "SWAPPED": "COMPLETED FAILED",
            },
        ),
    ],
    ids=lambda value: value.name if isinstance(value, StateMachine) else None,
)
def test_transition_matrix[S: StrEnum](
    machine: StateMachine[S], states: type[S], edges: dict[str, str]
) -> None:
    assert set(machine.transitions) == set(states)
    for source, target in product(states, repeat=2):
        expected = frozenset(states[name] for name in edges.get(source.name, "").split())
        assert machine.allowed_next(source) == expected
        assert machine.is_terminal(source) == (not expected)
        assert machine.can_transition(source, target) == (target in expected)
        if target in expected:
            assert machine.assert_transition(source, target) is target
        else:
            with pytest.raises(InvalidStateTransitionError) as exc:
                machine.assert_transition(source, target)
            assert (exc.value.machine, exc.value.current, exc.value.target, exc.value.allowed) == (
                machine.name,
                source,
                target,
                expected,
            )


def test_state_machine_owns_immutable_rules() -> None:
    rules = dict(JOB_STATE_MACHINE.transitions)
    machine = StateMachine("copy", rules)
    rules.clear()
    assert machine.can_transition(JobState.PENDING, JobState.RUNNING)
    with pytest.raises(TypeError):
        machine.transitions[JobState.PENDING] = frozenset()  # type: ignore[index]


def test_consumed_setup_code_cannot_be_issued_again() -> None:
    from slipcase.security.setup_code import SetupCode

    code = SetupCode()
    previous = code.issue()
    code.discard()
    with pytest.raises(InvalidStateTransitionError):
        code.issue()
    assert not code.verify(previous)


def test_image_variant_readiness() -> None:
    from slipcase.services.images import image_variant_state

    assert image_variant_state([], JobState.RUNNING) is ImageVariantState.PENDING
    assert image_variant_state([], JobState.FAILED) is ImageVariantState.FAILED
    assert image_variant_state([{"size": 320}], JobState.SUCCEEDED) is ImageVariantState.READY
