"""The durable job queue on the ``jobs`` table (plan §3.4, §10.3; domain-model §4.6).

All state changes are short ``BEGIN IMMEDIATE`` transactions, so a claim is atomic and two
claimers can never lease the same job. Handlers run **outside** any transaction.

* :func:`enqueue` — inside the caller's write transaction (a command can enqueue atomically with
  its own writes, plan §10.3). With a ``dedupe_key`` an active (``PENDING``/``RUNNING``) job of
  the same type and key is returned instead of a new one; the partial UNIQUE index backs this.
* :func:`claim_next` — lease the oldest due ``PENDING`` job: ``RUNNING``, ``attempts + 1``,
  ``claimed_at``, ``lease_expires_at``. The attempt number is the fencing token: :func:`complete`
  and :func:`fail` only touch the row while it is still ``RUNNING`` under that attempt, so a
  worker whose lease was reclaimed cannot overwrite the newer outcome.
* :func:`fail` — retry with exponential backoff and jitter (``PENDING`` again, ``run_after`` in
  the future) while ``attempts < max_attempts``, else ``FAILED``. ``last_error`` is scrubbed
  (security.md §7) and truncated to 2000 characters.
* :func:`recover_expired` — after a restart (or between jobs) every ``RUNNING`` job whose lease
  expired is returned to ``PENDING`` when its type is reclaimable and attempts remain, else
  ``FAILED`` (plan §3.4 "reclaimed or safely failed according to type").
* :func:`cancel` — a ``PENDING`` job becomes ``CANCELLED``.
"""

from __future__ import annotations

import json
import random
import re
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from slipcase.db.models import Job
from slipcase.db.session import Database
from slipcase.domain.clock import format_timestamp, new_id, utc_now
from slipcase.jobs.model import (
    ACTIVE_STATES,
    DEFAULT_LEASE_SECONDS,
    DEFAULT_MAX_ATTEMPTS,
    JOB_STATE_MACHINE,
    LAST_ERROR_MAX,
    PAYLOAD_MAX_BYTES,
    JobRecord,
    JobState,
    JobType,
)
from slipcase.log import scrub
from slipcase.security.actor import Actor
from slipcase.services.audit import CREDENTIAL_KEYS

__all__ = [
    "EnqueueResult",
    "RecoveryReport",
    "cancel",
    "claim_next",
    "complete",
    "enqueue",
    "extend_lease",
    "fail",
    "get_job",
    "list_jobs",
    "record_completed_job",
    "recover_expired",
    "redact_error",
    "retry_delay",
]

#: Backoff after attempt ``n``: ``min(cap, base · 2^(n-1))``, half fixed and half jittered.
BACKOFF_BASE_SECONDS = 30.0
BACKOFF_CAP_SECONDS = 3600.0

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


@dataclass(frozen=True, slots=True)
class EnqueueResult:
    job: JobRecord
    #: False when an active job with the same ``(type, dedupe_key)`` was returned instead.
    created: bool


@dataclass(frozen=True, slots=True)
class RecoveryReport:
    reclaimed: tuple[str, ...] = ()
    failed: tuple[str, ...] = ()


def _ts(value: datetime) -> str:
    return format_timestamp(value)


def redact_error(text: str) -> str:
    """``last_error`` text: credentials masked, control characters removed, ≤2000 chars."""
    cleaned = _CONTROL.sub(" ", scrub(text)).strip() or "error"
    if len(cleaned) > LAST_ERROR_MAX:
        cleaned = cleaned[: LAST_ERROR_MAX - 1] + "…"
    return cleaned


def retry_delay(
    attempt: int,
    *,
    base: float = BACKOFF_BASE_SECONDS,
    cap: float = BACKOFF_CAP_SECONDS,
    rng: random.Random | None = None,
) -> float:
    """Seconds before retry number ``attempt`` (≥1): exponential, capped, with equal jitter."""
    exp = min(cap, base * (2 ** max(0, attempt - 1)))
    chooser = rng or random.SystemRandom()
    return float(exp / 2 + chooser.uniform(0, exp / 2))


def _check_payload(payload: Mapping[str, Any]) -> str:
    def walk(value: Any) -> None:
        if isinstance(value, Mapping):
            for key, item in value.items():
                if str(key).lower() in CREDENTIAL_KEYS:
                    raise ValueError(f"job payloads never carry secrets (key {key!r})")
                walk(item)
        elif isinstance(value, list | tuple):
            for item in value:
                walk(item)

    walk(payload)
    encoded = json.dumps(dict(payload), sort_keys=True, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > PAYLOAD_MAX_BYTES:
        raise ValueError("job payload is too large")
    return encoded


def enqueue(
    session: Session,
    *,
    job_type: JobType | str,
    payload: Mapping[str, Any],
    actor: Actor,
    dedupe_key: str | None = None,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    run_after: datetime | None = None,
    now: datetime | None = None,
) -> EnqueueResult:
    """Add a job in the caller's write transaction (``BEGIN IMMEDIATE`` serialises dedupe).

    The job runs as ``actor`` (stored as kind/id/label) and is re-authorised when it runs; it
    never gains capabilities the actor does not have at that moment.
    """
    kind = JobType(job_type).value
    encoded = _check_payload(payload)
    if dedupe_key is not None:
        existing = session.execute(
            select(Job).where(
                Job.type == kind,
                Job.dedupe_key == dedupe_key,
                Job.state.in_([s.value for s in ACTIVE_STATES]),
            )
        ).scalar_one_or_none()
        if existing is not None:
            return EnqueueResult(JobRecord.from_row(existing), created=False)
    moment = now or utc_now()
    stamp = _ts(moment)
    row = Job(
        id=new_id(),
        type=kind,
        state=JobState.PENDING.value,
        payload=encoded,
        actor_kind=actor.kind.value,
        actor_id=actor.id,
        actor_label=actor.label,
        attempts=0,
        max_attempts=max_attempts,
        run_after=_ts(run_after) if run_after is not None else stamp,
        dedupe_key=dedupe_key,
        created_at=stamp,
        updated_at=stamp,
    )
    session.add(row)
    session.flush()
    return EnqueueResult(JobRecord.from_row(row), created=True)


def record_completed_job(
    session: Session,
    *,
    job_type: JobType,
    actor: Actor,
    payload: Mapping[str, Any],
    started_at: datetime,
    result: Mapping[str, Any] | None,
    error: str | None,
    error_code: str | None = None,
) -> str:
    """Record an externally executed job atomically, without claiming unrelated queue work."""
    queued = enqueue(
        session, job_type=job_type, actor=actor, payload=payload, max_attempts=1, now=started_at
    )
    row = session.get(Job, queued.job.id)
    assert row is not None
    row.state = JOB_STATE_MACHINE.assert_transition(JobState(row.state), JobState.RUNNING)
    row.claimed_at = _ts(started_at)
    row.attempts = 1
    target = JobState.SUCCEEDED if error is None else JobState.FAILED
    row.state = JOB_STATE_MACHINE.assert_transition(JobState(row.state), target)
    row.completed_at = row.updated_at = _ts(utc_now())
    row.result = json.dumps(dict(result), sort_keys=True) if result is not None else None
    if error is not None:
        row.last_error = redact_error(error)
        row.result = json.dumps({"error_code": error_code})
    return row.id


def get_job(session: Session, job_id: str) -> JobRecord | None:
    row = session.get(Job, job_id)
    return JobRecord.from_row(row) if row is not None else None


def list_jobs(
    session: Session,
    *,
    states: Collection[str] | None = None,
    types: Collection[str] | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[JobRecord], int]:
    """Newest first (``created_at`` DESC, ``id`` DESC); ``total`` is exact."""
    query = select(Job)
    count = select(func.count()).select_from(Job)
    if states:
        query = query.where(Job.state.in_(list(states)))
        count = count.where(Job.state.in_(list(states)))
    if types:
        query = query.where(Job.type.in_(list(types)))
        count = count.where(Job.type.in_(list(types)))
    rows = session.execute(
        query.order_by(Job.created_at.desc(), Job.id.desc()).limit(limit).offset(offset)
    ).scalars()
    total = int(session.execute(count).scalar_one())
    return [JobRecord.from_row(r) for r in rows], total


def claim_next(
    db: Database,
    *,
    types: Collection[str],
    lease_seconds: Callable[[str], int] | None = None,
    now: datetime | None = None,
) -> JobRecord | None:
    """Lease the oldest due ``PENDING`` job of one of ``types`` (``None`` when none is due)."""
    if not types:
        return None
    moment = now or utc_now()
    stamp = _ts(moment)
    with db.write() as session:
        row = session.execute(
            select(Job)
            .where(
                Job.state == JobState.PENDING.value,
                Job.run_after <= stamp,
                Job.type.in_(list(types)),
                Job.attempts < Job.max_attempts,
            )
            .order_by(Job.run_after, Job.created_at, Job.id)
            .limit(1)
        ).scalar_one_or_none()
        if row is None:
            return None
        seconds = lease_seconds(row.type) if lease_seconds is not None else DEFAULT_LEASE_SECONDS
        row.state = JOB_STATE_MACHINE.assert_transition(JobState(row.state), JobState.RUNNING)
        row.attempts = row.attempts + 1
        row.claimed_at = stamp
        row.lease_expires_at = _ts(moment + timedelta(seconds=seconds))
        row.updated_at = stamp
        session.flush()
        return JobRecord.from_row(row)


def _fenced(job: JobRecord) -> Any:
    return (
        Job.id == job.id,
        Job.state == JobState.RUNNING.value,
        Job.attempts == job.attempts,
    )


def extend_lease(
    db: Database, job: JobRecord, seconds: int, *, now: datetime | None = None
) -> bool:
    """Heartbeat for a long handler; False when the lease was already lost."""
    moment = now or utc_now()
    with db.write() as session:
        result = session.execute(
            update(Job)
            .where(*_fenced(job))
            .values(
                lease_expires_at=_ts(moment + timedelta(seconds=seconds)), updated_at=_ts(moment)
            )
        )
        return bool(getattr(result, "rowcount", 0))


def complete(
    db: Database, job: JobRecord, result: Mapping[str, Any], *, now: datetime | None = None
) -> bool:
    """``RUNNING`` → ``SUCCEEDED`` with ``result``; False when the lease was lost meanwhile."""
    stamp = _ts(now or utc_now())
    with db.write() as session:
        outcome = session.execute(
            update(Job)
            .where(*_fenced(job))
            .values(
                state=JOB_STATE_MACHINE.assert_transition(job.state, JobState.SUCCEEDED),
                result=json.dumps(dict(result), sort_keys=True),
                lease_expires_at=None,
                completed_at=stamp,
                updated_at=stamp,
            )
        )
        return bool(getattr(outcome, "rowcount", 0))


def fail(
    db: Database,
    job: JobRecord,
    error: str,
    *,
    retryable: bool,
    error_code: str | None = None,
    retry_after: float | None = None,
    now: datetime | None = None,
    rng: random.Random | None = None,
) -> JobState | None:
    """Record a failed attempt: back to ``PENDING`` (later) or ``FAILED``.

    Returns the new state, or ``None`` when the lease was lost meanwhile (nothing written).
    """
    moment = now or utc_now()
    stamp = _ts(moment)
    message = redact_error(error)
    if retryable and job.attempts < job.max_attempts:
        delay = retry_delay(job.attempts, rng=rng)
        if retry_after is not None:
            delay = max(delay, retry_after)
        values: dict[str, Any] = {
            "run_after": _ts(moment + timedelta(seconds=delay)),
            "lease_expires_at": None,
            "last_error": message,
            "updated_at": stamp,
        }
        new_state = JobState.PENDING
    else:
        values = {
            "lease_expires_at": None,
            "last_error": message,
            "completed_at": stamp,
            "updated_at": stamp,
        }
        new_state = JobState.FAILED
    values["result"] = json.dumps({"error_code": error_code})
    values["state"] = JOB_STATE_MACHINE.assert_transition(job.state, new_state)
    with db.write() as session:
        outcome = session.execute(update(Job).where(*_fenced(job)).values(**values))
        return new_state if getattr(outcome, "rowcount", 0) else None


def recover_expired(
    db: Database,
    *,
    reclaimable: Callable[[str], bool],
    now: datetime | None = None,
) -> RecoveryReport:
    """Return expired ``RUNNING`` leases to ``PENDING`` (or ``FAILED``), e.g. after a restart."""
    moment = now or utc_now()
    stamp = _ts(moment)
    reclaimed: list[str] = []
    failed: list[str] = []
    with db.write() as session:
        rows = session.execute(
            select(Job)
            .where(Job.state == JobState.RUNNING.value, Job.lease_expires_at < stamp)
            .order_by(Job.lease_expires_at, Job.id)
        ).scalars()
        for row in rows:
            row.lease_expires_at = None
            row.updated_at = stamp
            if reclaimable(row.type) and row.attempts < row.max_attempts:
                row.state = JOB_STATE_MACHINE.assert_transition(
                    JobState(row.state), JobState.PENDING
                )
                row.run_after = stamp
                row.last_error = redact_error(
                    f"lease expired after attempt {row.attempts} (worker stopped or timed out); "
                    "retrying"
                )
                reclaimed.append(row.id)
            else:
                row.state = JOB_STATE_MACHINE.assert_transition(
                    JobState(row.state), JobState.FAILED
                )
                row.completed_at = stamp
                row.last_error = redact_error(
                    f"lease expired after attempt {row.attempts} (worker stopped or timed out); "
                    "not retried"
                )
                failed.append(row.id)
            row.result = json.dumps({"error_code": "interrupted"})
        session.flush()
    return RecoveryReport(tuple(reclaimed), tuple(failed))


def cancel(session: Session, job_id: str, *, now: datetime | None = None) -> bool:
    """``PENDING`` → ``CANCELLED`` in the caller's transaction; False if not pending."""
    stamp = _ts(now or utc_now())
    outcome = session.execute(
        update(Job)
        .where(Job.id == job_id, Job.state == JobState.PENDING.value)
        .values(
            state=JOB_STATE_MACHINE.assert_transition(JobState.PENDING, JobState.CANCELLED),
            completed_at=stamp,
            updated_at=stamp,
        )
    )
    return bool(getattr(outcome, "rowcount", 0))
