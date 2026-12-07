"""Backups as jobs: ``BACKUP_CREATE``, the schedule, and the ``/admin/backups`` view (M8-02;
api-contract §15.1).

* :class:`BackupCreateHandler` runs :func:`.archive.create_backup` as the requesting actor (who
  must still be an admin when it runs). It is not reclaimed after a crash (a backup that died is
  not blindly repeated; the schedule queues the next one) and has 3 attempts with backoff for
  transient failures (the gate could not be taken, the destination is full or unreachable).
* :class:`QueueBackup` is the pipeline command behind ``POST /admin/backups``: one active backup
  at a time (dedupe key ``backup``), ``202`` with the job. It changes no canonical row (no audit,
  no reindex) and is exempt from the maintenance gate, so asking while a backup runs returns that
  backup. Its dry run reports the plan (destination, retention effect, estimated size, counts)
  without a gate, a snapshot or any file (ADR-0007 §6, D18).
* :func:`schedule_due_backup` is called by the job worker every minute: with
  ``BACKUP_SCHEDULE`` ``hourly``/``daily``/``weekly`` it queues a backup (as ``system:scheduler``)
  once the newest backup job of any trigger is that old, so a manual backup also resets the
  clock. ``off`` never queues one.
* :func:`record_cli_backup` stores an ``accession-admin backup`` run as a finished
  ``BACKUP_CREATE`` job, so Settings shows it as the last backup too.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any, ClassVar, Final

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from accession.config import Settings
from accession.db.models import Job
from accession.db.session import Database
from accession.db.snapshot import SnapshotError
from accession.domain.clock import format_timestamp, new_id, parse_timestamp, utc_now
from accession.jobs import queue
from accession.jobs.handlers import JobContext, RetryableJobError
from accession.jobs.model import JobRecord, JobState, JobType
from accession.jobs.queue import redact_error
from accession.security.actor import Actor, Scope
from accession.services.pipeline import Command, CommandContext, CommandResult
from accession.services.portability.archive import (
    INSTANCE_ID_FILE,
    ArchiveError,
    create_backup,
    list_archives,
    plan_backup,
    shares_data_disk,
)
from accession.services.portability.gate import GateTimeout, MaintenanceGate
from accession.storage import is_disk_full

__all__ = [
    "BACKUP_DEDUPE_KEY",
    "DISK_FULL_ERROR",
    "SCHEDULE_INTERVALS",
    "BackupCreateHandler",
    "QueueBackup",
    "backup_status",
    "record_cli_backup",
    "schedule_due_backup",
]

#: ``last_error`` of a backup that found the destination or the data volume full (no path named).
DISK_FULL_ERROR: Final = (
    "backup failed: disk_full: the backup destination or the data volume is full"
)
BACKUP_DEDUPE_KEY: Final = "backup"
BACKUP_MAX_ATTEMPTS: Final = 3
SCHEDULER_ACTOR: Final = "scheduler"
SCHEDULE_INTERVALS: Final[dict[str, timedelta]] = {
    "hourly": timedelta(hours=1),
    "daily": timedelta(days=1),
    "weekly": timedelta(days=7),
}
#: How many archives ``GET /admin/backups`` lists.
LISTED_ARCHIVES: Final = 50


def _gate(ctx: JobContext) -> MaintenanceGate:
    gate = ctx.services.extras.get("maintenance_gate")
    if isinstance(gate, MaintenanceGate):
        return gate
    return MaintenanceGate(ctx.services.settings.data_dir)


class BackupCreateHandler:
    job_type: ClassVar[str] = JobType.BACKUP_CREATE.value
    lease_seconds: ClassVar[int] = 600
    reclaim_on_expiry: ClassVar[bool] = False
    required_scopes: ClassVar[tuple[str, ...]] = (Scope.ADMIN.value,)

    def run(self, ctx: JobContext) -> Mapping[str, Any]:
        settings = ctx.services.settings
        trigger = str(ctx.payload.get("trigger", "manual"))
        try:
            result = create_backup(
                settings,
                gate=_gate(ctx),
                retention=settings.backup_retention,
                trigger=trigger,
                created_by=ctx.actor.label,
                progress=lambda: ctx.heartbeat(self.lease_seconds),
            )
        except GateTimeout as exc:
            raise RetryableJobError(f"maintenance gate: {exc}", retry_after=60) from exc
        except (ArchiveError, SnapshotError, OSError, sqlite3.Error) as exc:
            if is_disk_full(exc):  # the same reason a full volume gives a request (M8-08)
                raise RetryableJobError(DISK_FULL_ERROR, retry_after=3600) from exc
            raise RetryableJobError(f"backup failed: {exc}") from exc
        return result.view()


class QueueBackup(Command):
    """``POST /api/v1/admin/backups``: queue ``BACKUP_CREATE`` (or report the plan)."""

    name: ClassVar[str] = "QueueBackup"
    required_scopes: ClassVar[tuple[Scope | str, ...]] = (Scope.ADMIN,)
    maintenance_exempt: ClassVar[bool] = True

    def __init__(self, settings: Settings, *, notify: Any = None) -> None:
        self.settings = settings
        self.notify = notify

    def execute(self, ctx: CommandContext, pre_state: Any) -> CommandResult:
        if ctx.dry_run:
            plan = plan_backup(self.settings, retention=self.settings.backup_retention)
            for problem in plan.warnings:
                ctx.warn("BACKUP_INSTANCE_ID", problem, {"file": INSTANCE_ID_FILE})
            return CommandResult(
                body={"job": None, "created": False, "plan": plan.view()}, mutated=False
            )
        result = queue.enqueue(
            ctx.session,
            job_type=JobType.BACKUP_CREATE,
            payload={"trigger": "manual"},
            actor=ctx.actor,
            dedupe_key=BACKUP_DEDUPE_KEY,
            max_attempts=BACKUP_MAX_ATTEMPTS,
        )
        if self.notify is not None:
            ctx.after_commit(self.notify)
        job = result.job
        return CommandResult(
            body={"job": job.view(), "created": result.created, "plan": None},
            status=202,
            resource_type="job",
            resource_id=job.id,
            headers={"Location": f"/api/v1/jobs/{job.id}"},
            mutated=False,
        )


def _latest_created(session: Session) -> datetime | None:
    stamp = session.execute(
        select(func.max(Job.created_at)).where(
            Job.type == JobType.BACKUP_CREATE.value, Job.state != JobState.CANCELLED.value
        )
    ).scalar_one_or_none()
    return parse_timestamp(stamp) if stamp else None


def next_due(settings: Settings, session: Session) -> datetime | None:
    interval = SCHEDULE_INTERVALS.get(settings.backup_schedule)
    if interval is None:
        return None
    latest = _latest_created(session)
    return utc_now() if latest is None else latest + interval


def schedule_due_backup(
    db: Database, settings: Settings, *, now: datetime | None = None
) -> JobRecord | None:
    """Queue a scheduled backup when one is due (see the module docstring); the new job."""
    interval = SCHEDULE_INTERVALS.get(settings.backup_schedule)
    if interval is None:
        return None
    moment = now or utc_now()
    with db.write() as session:
        latest = _latest_created(session)
        if latest is not None and moment - latest < interval:
            return None
        result = queue.enqueue(
            session,
            job_type=JobType.BACKUP_CREATE,
            payload={"trigger": "scheduled"},
            actor=Actor.system(SCHEDULER_ACTOR),
            dedupe_key=BACKUP_DEDUPE_KEY,
            max_attempts=BACKUP_MAX_ATTEMPTS,
            now=moment,
        )
        return result.job if result.created else None


def record_cli_backup(
    db: Database,
    *,
    started_at: datetime,
    result: Mapping[str, Any] | None,
    error: str | None,
) -> str:
    """Store an ``accession-admin backup`` run as a finished ``BACKUP_CREATE`` job (its id)."""
    stamp = format_timestamp(utc_now())
    job_id = new_id()
    with db.write() as session:
        session.add(
            Job(
                id=job_id,
                type=JobType.BACKUP_CREATE.value,
                state=(JobState.SUCCEEDED if error is None else JobState.FAILED).value,
                payload=json.dumps({"trigger": "cli"}),
                actor_kind="system",
                actor_id="admin-cli",
                actor_label="system:admin-cli",
                attempts=1,
                max_attempts=1,
                run_after=format_timestamp(started_at),
                claimed_at=format_timestamp(started_at),
                last_error=redact_error(error) if error is not None else None,
                result=json.dumps(dict(result), sort_keys=True) if result is not None else None,
                completed_at=stamp,
                created_at=format_timestamp(started_at),
                updated_at=stamp,
            )
        )
    return job_id


def _run_view(record: JobRecord) -> dict[str, Any]:
    return {
        "job_id": record.id,
        "state": record.state.value,
        "trigger": str(record.payload.get("trigger", "manual")),
        "requested_by": record.actor_label,
        "requested_at": record.created_at,
        "started_at": record.claimed_at,
        "finished_at": record.completed_at,
        "result": record.result if record.state is JobState.SUCCEEDED else None,
        "error": record.last_error if record.state is JobState.FAILED else None,
    }


def _latest(session: Session, *states: JobState) -> JobRecord | None:
    row = session.execute(
        select(Job)
        .where(Job.type == JobType.BACKUP_CREATE.value, Job.state.in_([s.value for s in states]))
        .order_by(func.coalesce(Job.completed_at, Job.updated_at).desc(), Job.id.desc())
        .limit(1)
    ).scalar_one_or_none()
    return JobRecord.from_row(row) if row is not None else None


def backup_status(
    settings: Settings, session: Session, *, gate: MaintenanceGate | None = None
) -> dict[str, Any]:
    """``GET /api/v1/admin/backups`` (``BackupStatus``)."""
    destination = settings.backup_destination()
    on_data_disk = shares_data_disk(settings, destination)
    success = _latest(session, JobState.SUCCEEDED)
    failure = _latest(session, JobState.FAILED)
    if (
        failure is not None
        and success is not None
        and (failure.completed_at or "") < (success.completed_at or "")
    ):
        failure = None  # only a failure since the last success is news
    active = _latest(session, JobState.PENDING, JobState.RUNNING)
    due = next_due(settings, session)
    warnings: list[dict[str, Any]] = []
    if on_data_disk:
        warnings.append(
            {
                "code": "BACKUP_SHARES_DATA_DISK",
                "message": "Backups are written to the same disk as the live data; mount "
                "/backups on another device or copy the archives off this host.",
                "details": {"destination": str(destination)},
            }
        )
    if settings.backup_schedule == "off":
        warnings.append(
            {
                "code": "BACKUP_SCHEDULE_OFF",
                "message": "Scheduled backups are off (BACKUP_SCHEDULE=off).",
                "details": {},
            }
        )
    elif not settings.jobs_enabled:
        warnings.append(
            {
                "code": "BACKUP_JOBS_DISABLED",
                "message": "JOBS_ENABLED=false: neither scheduled nor requested backups run.",
                "details": {},
            }
        )
    if failure is not None:
        warnings.append(
            {
                "code": "BACKUP_FAILED",
                "message": "The most recent backup failed.",
                "details": {
                    "job_id": failure.id,
                    "reason": "disk_full"
                    if DISK_FULL_ERROR in (failure.last_error or "")
                    else "error",
                },
            }
        )
    if success is not None and (success.result or {}).get("problems"):
        warnings.append(
            {
                "code": "BACKUP_IMAGE_PROBLEMS",
                "message": "The last backup found image files that are missing or damaged.",
                "details": {"count": len((success.result or {}).get("problems", []))},
            }
        )
    if success is not None and (success.result or {}).get("warnings"):
        warnings.append(
            {
                "code": "BACKUP_PRUNE_FAILED",
                "message": "The last backup was written, but deleting old archives failed or was "
                "skipped.",
                "details": {"warnings": list((success.result or {}).get("warnings", []))},
            }
        )
    archives = list_archives(destination)
    return {
        "destination": str(destination),
        "shares_data_disk": on_data_disk,
        "schedule": settings.backup_schedule,
        "schedule_source": "env" if settings.is_env_set("backup_schedule") else "default",
        "retention": settings.backup_retention,
        "retention_source": "env" if settings.is_env_set("backup_retention") else "default",
        "next_due_at": format_timestamp(due) if due is not None else None,
        "maintenance_in_progress": gate.is_held() if gate is not None else False,
        "active": _run_view(active) if active is not None else None,
        "last_success": _run_view(success) if success is not None else None,
        "last_failure": _run_view(failure) if failure is not None else None,
        "archives": [a.view() for a in archives[:LISTED_ARCHIVES]],
        "archive_count": len(archives),
        "warnings": warnings,
    }
