"""Job handler contract and registry (plan §3.4, §10.3).

A handler is registered per :class:`~slipcase.jobs.model.JobType`. It runs **outside** any
database transaction (provider calls and file work must never hold the writer lock) and opens its
own short transactions through ``ctx.services.db`` or runs domain commands through
``ctx.services.pipeline`` **as** ``ctx.actor`` — the initiating actor, re-authorised with its
current permissions (``required_scopes`` is checked before ``run``). Handlers must be idempotent
and bounded: a job may run more than once (a retry, or a reclaimed lease after a crash), so a
retry must never duplicate a Holding, an image or a candidate.

Outcomes:

* return a JSON-serialisable mapping → ``SUCCEEDED`` with that ``result``;
* raise :class:`RetryableJobError` (optionally with ``retry_after`` seconds) → retried with
  backoff while attempts remain, else ``FAILED``;
* raise :class:`PermanentJobError` → ``FAILED`` at once;
* any other exception → treated as retryable (and logged); an ``AppError`` with a 4xx status is
  permanent (the request itself is wrong), a 5xx one retryable.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, ClassVar, Final, Protocol

from slipcase.config import Settings
from slipcase.db.session import Database
from slipcase.jobs.model import DEFAULT_LEASE_SECONDS, JobRecord
from slipcase.security.actor import Actor

if TYPE_CHECKING:
    from slipcase.providers.service import ProviderService
    from slipcase.services.pipeline import Pipeline

__all__ = [
    "ACTOR_NOT_ALLOWED",
    "JobContext",
    "JobError",
    "JobHandler",
    "JobRegistry",
    "JobServices",
    "PermanentJobError",
    "RetryableJobError",
]


#: Prefix of ``last_error`` for the two real actor failures (inactive actor, lost capability);
#: the AI analysis view recognises only this marker, never the exception text.
ACTOR_NOT_ALLOWED: Final = "actor_not_allowed"


class JobError(Exception):
    retryable: ClassVar[bool] = True

    def __init__(
        self, message: str, *, retry_after: float | None = None, code: str | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.retry_after = retry_after


class RetryableJobError(JobError):
    """A transient failure (provider outage, timeout, lock): retry with backoff."""

    retryable: ClassVar[bool] = True


class PermanentJobError(JobError):
    """The job can never succeed (missing target, bad payload, actor lost a scope)."""

    retryable: ClassVar[bool] = False


@dataclass(slots=True)
class JobServices:
    """What handlers may use. ``extras`` lets later milestones add services without changes."""

    db: Database
    settings: Settings
    pipeline: Pipeline | None = None
    providers: ProviderService | None = None
    extras: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class JobContext:
    job: JobRecord
    actor: Actor
    services: JobServices
    clock: Callable[[], datetime]
    #: Extend the lease by N seconds; returns False once the lease has been lost.
    heartbeat: Callable[[int], bool]

    @property
    def payload(self) -> Mapping[str, Any]:
        return self.job.payload


class JobHandler(Protocol):
    """One job type's implementation (see the module docstring)."""

    job_type: ClassVar[str]
    #: Lease length; a handler running longer must call ``ctx.heartbeat``.
    lease_seconds: ClassVar[int]
    #: An expired lease (crash/restart mid-run) puts the job back to ``PENDING`` when True,
    #: or fails it when False (for work that is not safe to repeat blindly).
    reclaim_on_expiry: ClassVar[bool]
    #: Capabilities the initiating actor must still hold when the job runs.
    required_scopes: ClassVar[tuple[str, ...]]

    def run(self, ctx: JobContext) -> Mapping[str, Any]: ...


def requires_active_actor(handler: object) -> bool:
    """Whether the job fails (permanently) when its initiating actor is disabled, revoked or
    expired by the time it runs. True unless the handler sets the optional
    ``requires_active_actor: ClassVar[bool] = False``.

    The opt-out is for handlers that only derive files from an already-authorised upload and
    write no catalog data (``IMAGE_VARIANTS``). Such a handler then runs as a scope-less system
    actor, never as the lapsed actor and never with more than the actor had.
    """
    return getattr(handler, "requires_active_actor", True) is not False


class JobRegistry:
    """Handlers by job type. ``create_app`` registers the built-in ones."""

    def __init__(self) -> None:
        self._handlers: dict[str, JobHandler] = {}

    def register(self, handler: JobHandler) -> None:
        if handler.job_type in self._handlers:
            raise ValueError(f"a handler for {handler.job_type} is already registered")
        self._handlers[handler.job_type] = handler

    def replace(self, handler: JobHandler) -> None:
        """Swap a handler (tests)."""
        self._handlers[handler.job_type] = handler

    def get(self, job_type: str) -> JobHandler | None:
        return self._handlers.get(job_type)

    def types(self) -> tuple[str, ...]:
        return tuple(sorted(self._handlers))

    def lease_seconds(self, job_type: str) -> int:
        handler = self._handlers.get(job_type)
        return handler.lease_seconds if handler is not None else DEFAULT_LEASE_SECONDS

    def reclaimable(self, job_type: str) -> bool:
        handler = self._handlers.get(job_type)
        return handler.reclaim_on_expiry if handler is not None else False
