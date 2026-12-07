"""Immutable transition rules shared by domain workflows."""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType


class InvalidStateTransitionError(ValueError):
    def __init__(
        self, machine: str, current: StrEnum, target: StrEnum, allowed: frozenset[StrEnum]
    ) -> None:
        self.machine = machine
        self.current = current
        self.target = target
        self.allowed = allowed
        super().__init__(f"invalid {machine} transition {current} -> {target}")


@dataclass(frozen=True, slots=True)
class StateMachine[S: StrEnum]:
    name: str
    transitions: Mapping[S, frozenset[S]]

    def __post_init__(self) -> None:
        object.__setattr__(self, "transitions", MappingProxyType(dict(self.transitions)))

    def can_transition(self, current: S, target: S) -> bool:
        return target in self.allowed_next(current)

    def allowed_next(self, current: S) -> frozenset[S]:
        return self.transitions[current]

    def is_terminal(self, state: S) -> bool:
        return not self.allowed_next(state)

    def assert_transition(self, current: S, target: S) -> S:
        if not self.can_transition(current, target):
            raise InvalidStateTransitionError(
                self.name, current, target, self.allowed_next(current)
            )
        return target
