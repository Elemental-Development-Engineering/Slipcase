"""The activity state machine and session rules (domain-model §4.5, INV-14-16, INV-32, INV-33).

Every (type, from, to) pair is checked: the allowed ones pass, every other one is refused with
``invalid_state_transition``, the same state is a no-op, and terminal states are final.
"""

from __future__ import annotations

from datetime import date

import pytest

from accession.domain import activity as rules

TODAY = date(2026, 11, 7)

#: domain-model §4.5, written out independently of ``rules.TRANSITIONS``.
ALLOWED: dict[str, set[tuple[str, str]]] = {
    "READ": {
        ("WANT_TO_READ", "READING"),
        ("WANT_TO_READ", "COMPLETED"),
        ("READING", "PAUSED"),
        ("READING", "COMPLETED"),
        ("READING", "DID_NOT_FINISH"),
        ("PAUSED", "READING"),
        ("PAUSED", "COMPLETED"),
        ("PAUSED", "DID_NOT_FINISH"),
    },
    "WATCH": {
        ("PLAN_TO_WATCH", "WATCHING"),
        ("PLAN_TO_WATCH", "COMPLETED"),
        ("WATCHING", "COMPLETED"),
        ("WATCHING", "STOPPED"),
    },
}

ALL_PAIRS = [
    (kind, current, requested)
    for kind in ("READ", "WATCH")
    for current in rules.states_for(kind)
    for requested in sorted(rules.ACTIVITY_STATES)
]


@pytest.mark.parametrize(("kind", "current", "requested"), ALL_PAIRS)
def test_every_transition_is_allowed_or_refused(kind: str, current: str, requested: str) -> None:
    error = rules.transition_error(kind, current, requested)
    if requested == current:
        assert error is None  # the same state is a no-op
    elif (current, requested) in ALLOWED[kind]:
        assert error is None
        assert requested in rules.allowed_transitions(kind, current)
    else:
        assert error is not None
        assert error.code == "invalid_state_transition"
        assert error.loc == ("body", "state")
        assert requested not in rules.allowed_transitions(kind, current)


def test_the_table_matches_the_domain_model_exactly() -> None:
    for kind, pairs in ALLOWED.items():
        table = {(s, t) for s in rules.states_for(kind) for t in rules.allowed_transitions(kind, s)}
        assert table == pairs


@pytest.mark.parametrize("terminal", sorted(rules.TERMINAL_STATES))
def test_terminal_states_are_final(terminal: str) -> None:
    for kind in ("READ", "WATCH"):
        if terminal not in rules.states_for(kind):
            continue
        assert rules.allowed_transitions(kind, terminal) == ()
        error = rules.transition_error(kind, terminal, rules.states_for(kind)[0])
        assert error is not None and "new session" in error.message


def test_states_belong_to_their_activity_type() -> None:
    assert set(rules.READ_STATES) & set(rules.WATCH_STATES) == {"COMPLETED"}
    assert rules.ACTIVITY_TYPE_OF_WORK == {"BOOK": "READ", "FILM": "WATCH", "TV_SERIES": "WATCH"}
    for kind, wrong in (("READ", "WATCHING"), ("WATCH", "READING"), ("WATCH", "DID_NOT_FINISH")):
        errors = rules.session_rule_errors(kind, wrong, None, None, today=TODAY)
        assert [e.code for e in errors] == ["state_not_valid_for_work_type"]


def test_tv_is_series_level() -> None:
    assert rules.tracking_level("TV_SERIES") == "SERIES"
    assert rules.tracking_level("FILM") == rules.tracking_level("BOOK") == "WORK"


def _codes(kind: str, state: str, started: str | None, completed: str | None) -> list[str]:
    return [e.code for e in rules.session_rule_errors(kind, state, started, completed, today=TODAY)]


def test_no_date_is_ever_required() -> None:
    for kind in ("READ", "WATCH"):
        for state in rules.states_for(kind):
            assert _codes(kind, state, None, None) == [], state


def test_date_rules() -> None:
    assert _codes("READ", "READING", None, "2026-01-02") == ["completed_on_requires_terminal_state"]
    assert _codes("READ", "WANT_TO_READ", "2026-01-02", None) == [
        "started_on_not_allowed_for_planned_state"
    ]
    assert _codes("WATCH", "PLAN_TO_WATCH", "2026-01-02", None) == [
        "started_on_not_allowed_for_planned_state"
    ]
    assert _codes("READ", "COMPLETED", "2026-02-01", "2026-01-31") == ["completed_before_started"]
    assert _codes("READ", "COMPLETED", "2026-02-01", "2026-02-01") == []
    assert _codes("READ", "DID_NOT_FINISH", None, "2026-02-01") == []
    assert _codes("WATCH", "STOPPED", "2026-02-01", "2026-03-01") == []
    # one day of tolerance for clock skew and time zones, then date_in_future
    assert _codes("READ", "READING", "2026-11-08", None) == []
    assert _codes("READ", "READING", "2026-11-09", None) == ["date_in_future"]
    assert _codes("READ", "COMPLETED", None, "2027-01-01") == ["date_in_future"]


def test_open_and_planned_sets() -> None:
    assert {"WANT_TO_READ", "READING", "PAUSED", "PLAN_TO_WATCH", "WATCHING"} == rules.OPEN_STATES
    assert rules.PLANNED_STATES <= rules.OPEN_STATES
    assert all(rules.is_open(s) for s in rules.OPEN_STATES)
    assert not any(rules.is_open(s) for s in rules.TERMINAL_STATES)
