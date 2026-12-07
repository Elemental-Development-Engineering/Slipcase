"""Job types, states and the immutable job record (domain-model §4.6 ``jobs``, plan §3.4/§10.3)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Final

from slipcase.db.models import Job
from slipcase.domain.state_machine import StateMachine

__all__ = [
    "ACTIVE_STATES",
    "DEFAULT_LEASE_SECONDS",
    "DEFAULT_MAX_ATTEMPTS",
    "JOB_STATE_MACHINE",
    "LAST_ERROR_MAX",
    "PAYLOAD_MAX_BYTES",
    "TERMINAL_STATES",
    "JobRecord",
    "JobState",
    "JobType",
]


class JobType(StrEnum):
    """Initial job types (plan §10.3). Each needs a registered handler to run."""

    METADATA_FETCH = "METADATA_FETCH"
    IMAGE_VARIANTS = "IMAGE_VARIANTS"
    AI_CANDIDATE = "AI_CANDIDATE"
    EXPORT_CREATE = "EXPORT_CREATE"
    BACKUP_CREATE = "BACKUP_CREATE"


class JobState(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


JOB_STATE_MACHINE = StateMachine(
    "job",
    {
        JobState.PENDING: frozenset({JobState.RUNNING, JobState.CANCELLED}),
        JobState.RUNNING: frozenset({JobState.PENDING, JobState.SUCCEEDED, JobState.FAILED}),
        JobState.SUCCEEDED: frozenset(),
        JobState.FAILED: frozenset(),
        JobState.CANCELLED: frozenset(),
    },
)


#: States in which a ``dedupe_key`` is unique per type (the partial UNIQUE index).
ACTIVE_STATES: Final = frozenset({JobState.PENDING, JobState.RUNNING})
TERMINAL_STATES: Final = frozenset({JobState.SUCCEEDED, JobState.FAILED, JobState.CANCELLED})

DEFAULT_MAX_ATTEMPTS: Final = 5
DEFAULT_LEASE_SECONDS: Final = 300
LAST_ERROR_MAX: Final = 2000
#: A job payload is a small request description (ids, options), never data or secrets.
PAYLOAD_MAX_BYTES: Final = 16 * 1024


def legacy_error_code(stored: str | None) -> str | None:
    if stored is None:
        return None
    # Older rows have plain text with a handler prefix.
    message = stored.removeprefix("PermanentJobError: ").removeprefix("RetryableJobError: ")
    if message.startswith("lease expired after attempt "):
        return "interrupted"
    if message.startswith("backup failed: disk_full: "):
        return "disk_full"
    code, sep, _ = message.partition(": ")
    return (
        code if sep and stored.startswith(("PermanentJobError: ", "RetryableJobError: ")) else None
    )


@dataclass(frozen=True, slots=True)
class JobRecord:
    """A snapshot of one ``jobs`` row (payload and result decoded)."""

    id: str
    type: str
    state: JobState
    payload: dict[str, Any]
    actor_kind: str
    actor_id: str
    actor_label: str
    attempts: int
    max_attempts: int
    run_after: str
    lease_expires_at: str | None
    claimed_at: str | None
    last_error: str | None
    result: dict[str, Any] | None
    dedupe_key: str | None
    completed_at: str | None
    created_at: str
    updated_at: str
    error_code: str | None = None

    @classmethod
    def from_row(cls, row: Job) -> JobRecord:
        result = json.loads(row.result) if row.result is not None else None
        error_code = None
        if row.state != JobState.SUCCEEDED and result and "error_code" in result:
            error_code = result["error_code"]
            result = None
        elif row.last_error:
            error_code = legacy_error_code(row.last_error)
        return cls(
            id=row.id,
            type=row.type,
            state=JobState(row.state),
            payload=json.loads(row.payload),
            actor_kind=row.actor_kind,
            actor_id=row.actor_id,
            actor_label=row.actor_label,
            attempts=row.attempts,
            max_attempts=row.max_attempts,
            run_after=row.run_after,
            lease_expires_at=row.lease_expires_at,
            claimed_at=row.claimed_at,
            last_error=row.last_error,
            error_code=error_code,
            result=result,
            dedupe_key=row.dedupe_key,
            completed_at=row.completed_at,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    @property
    def is_terminal(self) -> bool:
        return JOB_STATE_MACHINE.is_terminal(self.state)

    def view(self) -> dict[str, Any]:
        """``JobView`` (api-contract §11.5)."""
        return {
            "id": self.id,
            "type": self.type,
            "state": self.state.value,
            "payload": self.payload,
            "actor": {"kind": self.actor_kind, "id": self.actor_id, "label": self.actor_label},
            "attempts": self.attempts,
            "max_attempts": self.max_attempts,
            "run_after": self.run_after,
            "claimed_at": self.claimed_at,
            "lease_expires_at": self.lease_expires_at,
            "last_error": self.last_error,
            "result": self.result,
            "dedupe_key": self.dedupe_key,
            "completed_at": self.completed_at,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
