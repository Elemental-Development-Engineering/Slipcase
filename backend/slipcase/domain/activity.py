"""Reading/viewing activity vocabulary and the session state machine (domain-model §3, §4.5).

Pure (no DB, no HTTP). The service (:mod:`slipcase.services.activity`) loads the stored row,
computes "today" in the household time zone and calls these checks:

* INV-14/15: a state belongs to its activity type, and the activity type follows the Work type
  (BOOK → ``READ``; FILM, TV_SERIES → ``WATCH``);
* INV-16/32: ``completed_on`` only on terminal states, never before ``started_on``, no
  ``started_on`` on a planned session, no date more than one day after today; the server never
  fills a date in;
* INV-32: after creation, ``state`` moves only along :data:`TRANSITIONS`; terminal states are
  final (a reread/rewatch is a new session);
* INV-33: TV activity is series-level (:func:`tracking_level`).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, timedelta
from enum import StrEnum
from types import MappingProxyType
from typing import Final, Literal

from slipcase.domain.state_machine import StateMachine
from slipcase.errors import FieldError

__all__ = [
    "ACTIVITY_STATES",
    "ACTIVITY_STATE_MACHINE",
    "ACTIVITY_TYPES",
    "ACTIVITY_TYPE_OF_WORK",
    "OPEN_STATES",
    "PLANNED_STATES",
    "READ_STATES",
    "TERMINAL_STATES",
    "TRANSITIONS",
    "WATCH_STATES",
    "ActivityState",
    "ActivityType",
    "TrackingLevel",
    "allowed_transitions",
    "current_order_sql",
    "date_errors",
    "is_open",
    "session_rule_errors",
    "states_for",
    "tracking_level",
    "transition_error",
]


class ActivityType(StrEnum):
    READ = "READ"
    WATCH = "WATCH"


class ActivityState(StrEnum):
    WANT_TO_READ = "WANT_TO_READ"
    READING = "READING"
    PAUSED = "PAUSED"
    PLAN_TO_WATCH = "PLAN_TO_WATCH"
    WATCHING = "WATCHING"
    COMPLETED = "COMPLETED"
    DID_NOT_FINISH = "DID_NOT_FINISH"
    STOPPED = "STOPPED"


TrackingLevel = Literal["WORK", "SERIES"]

ACTIVITY_TYPES: Final = frozenset(ActivityType)
ACTIVITY_STATES: Final = frozenset(ActivityState)
#: Display order of each type's states (domain-model §3).
READ_STATES: Final = ("WANT_TO_READ", "READING", "PAUSED", "COMPLETED", "DID_NOT_FINISH")
WATCH_STATES: Final = ("PLAN_TO_WATCH", "WATCHING", "COMPLETED", "STOPPED")
TERMINAL_STATES: Final = frozenset({"COMPLETED", "DID_NOT_FINISH", "STOPPED"})
PLANNED_STATES: Final = frozenset({"WANT_TO_READ", "PLAN_TO_WATCH"})
OPEN_STATES: Final = ACTIVITY_STATES - TERMINAL_STATES

ACTIVITY_TYPE_OF_WORK: Final[Mapping[str, ActivityType]] = MappingProxyType(
    {"BOOK": ActivityType.READ, "FILM": ActivityType.WATCH, "TV_SERIES": ActivityType.WATCH}
)

ACTIVITY_STATE_MACHINE = StateMachine(
    "activity",
    {
        ActivityState.WANT_TO_READ: frozenset({ActivityState.READING, ActivityState.COMPLETED}),
        ActivityState.READING: frozenset(
            {ActivityState.PAUSED, ActivityState.COMPLETED, ActivityState.DID_NOT_FINISH}
        ),
        ActivityState.PAUSED: frozenset(
            {ActivityState.READING, ActivityState.COMPLETED, ActivityState.DID_NOT_FINISH}
        ),
        ActivityState.PLAN_TO_WATCH: frozenset({ActivityState.WATCHING, ActivityState.COMPLETED}),
        ActivityState.WATCHING: frozenset({ActivityState.COMPLETED, ActivityState.STOPPED}),
        ActivityState.COMPLETED: frozenset(),
        ActivityState.DID_NOT_FINISH: frozenset(),
        ActivityState.STOPPED: frozenset(),
    },
)

# Preserve the contract's per-type grouping and display order.
TRANSITIONS: Final[Mapping[str, Mapping[str, tuple[str, ...]]]] = MappingProxyType(
    {
        kind: MappingProxyType(
            {
                state: tuple(
                    target
                    for target in states
                    if ACTIVITY_STATE_MACHINE.can_transition(
                        ActivityState(state), ActivityState(target)
                    )
                )
                for state in states
            }
        )
        for kind, states in (("READ", READ_STATES), ("WATCH", WATCH_STATES))
    }
)

#: Dates after today + this are rejected (INV-16: clock skew and time zones get one day).
FUTURE_TOLERANCE: Final = timedelta(days=1)

Loc = tuple[str | int, ...]


def current_order_sql(alias: str = "a") -> str:
    """INV-18 as an ``ORDER BY`` (row 1 is the person's current session for a Work): the open
    session if there is one (INV-31 allows at most one), else the latest by
    ``COALESCE(started_on, completed_on, date(created_at))``, ``created_at``, ``id``. Open first
    keeps a separate past session logged with ``alongside_open`` from hiding the open one."""
    a = alias
    terminal = ", ".join(f"'{s}'" for s in sorted(TERMINAL_STATES))
    return (
        f"({a}.state IN ({terminal})) ASC, "
        f"COALESCE({a}.started_on, {a}.completed_on, substr({a}.created_at, 1, 10)) DESC, "
        f"{a}.created_at DESC, {a}.id DESC"
    )


def states_for(activity_type: str) -> tuple[str, ...]:
    return READ_STATES if activity_type == "READ" else WATCH_STATES


def is_open(state: str) -> bool:
    return state not in TERMINAL_STATES


def tracking_level(work_type: str) -> TrackingLevel:
    """INV-33: a TV session is about the series as a whole, never about episodes."""
    return "SERIES" if work_type == "TV_SERIES" else "WORK"


def allowed_transitions(activity_type: str, state: str) -> tuple[str, ...]:
    return TRANSITIONS.get(activity_type, {}).get(state, ())


def transition_error(
    activity_type: str, current: str, requested: str, loc: Loc = ("body", "state")
) -> FieldError | None:
    """``None`` when ``current → requested`` is allowed (the same state is a no-op)."""
    if requested == current:
        return None
    allowed = allowed_transitions(activity_type, current)
    if requested in allowed:
        return None
    if not allowed:
        message = (
            f"{current} is final; start a new session to read or watch it again."
            if current == "COMPLETED"
            else f"{current} is final; start a new session to try again."
        )
    else:
        message = f"From {current} the session can move to {', '.join(allowed)}, not {requested}."
    return FieldError(loc, "invalid_state_transition", message)


def date_errors(field: str, value: str | None, today: date, loc: Loc) -> list[FieldError]:
    """INV-16: a recorded date is at most one day after ``today`` (household time zone)."""
    if value is None:
        return []
    if date.fromisoformat(value) > today + FUTURE_TOLERANCE:
        return [FieldError(loc, "date_in_future", f"{field} is in the future.")]
    return []


def session_rule_errors(
    activity_type: str,
    state: str,
    started_on: str | None,
    completed_on: str | None,
    *,
    today: date,
    loc: Loc = ("body",),
) -> list[FieldError]:
    """The row-level rules a session must satisfy after a create or a patch."""
    errors: list[FieldError] = []
    if state not in states_for(activity_type):
        verb = "read" if activity_type == "READ" else "watched"
        errors.append(
            FieldError(
                (*loc, "state"),
                "state_not_valid_for_work_type",
                f"{state} is not a state for a Work that is {verb}; use one of "
                f"{', '.join(states_for(activity_type))}.",
            )
        )
        return errors
    if completed_on is not None and state not in TERMINAL_STATES:
        errors.append(
            FieldError(
                (*loc, "completed_on"),
                "completed_on_requires_terminal_state",
                "Only a finished, abandoned or stopped session has an end date.",
            )
        )
    if started_on is not None and state in PLANNED_STATES:
        errors.append(
            FieldError(
                (*loc, "started_on"),
                "started_on_not_allowed_for_planned_state",
                f"A {state} session has not started; drop started_on or start it.",
            )
        )
    if started_on is not None and completed_on is not None and completed_on < started_on:
        errors.append(
            FieldError(
                (*loc, "completed_on"),
                "completed_before_started",
                "completed_on is before started_on.",
            )
        )
    errors += date_errors("started_on", started_on, today, (*loc, "started_on"))
    errors += date_errors("completed_on", completed_on, today, (*loc, "completed_on"))
    return errors
