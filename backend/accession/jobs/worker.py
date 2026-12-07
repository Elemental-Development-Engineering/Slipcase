"""Run jobs: :class:`JobRunner` (one claim → run → record step) and :class:`JobWorker` (the single
in-process background thread started in the app lifespan, plan §3.1/§3.4, brief D11).

Only job types with a registered handler are claimed; others stay ``PENDING`` until a later
version registers one. On start the worker first reclaims expired leases left by a previous
process (restart recovery); it repeats that between jobs, never while a job is in its hands, so
it cannot reclaim the job it is running.
"""

from __future__ import annotations

import logging
import random
import threading
import time
from collections.abc import Callable
from datetime import datetime
from typing import Final, TypeVar

from sqlalchemy.exc import OperationalError

from accession.db.session import Database
from accession.domain.clock import utc_now
from accession.errors import AppError
from accession.jobs import queue
from accession.jobs.actors import InactiveActor, resolve_job_actor
from accession.jobs.handlers import (
    ACTOR_NOT_ALLOWED,
    JobContext,
    JobError,
    JobRegistry,
    JobServices,
    PermanentJobError,
    requires_active_actor,
)
from accession.jobs.model import JobRecord, JobState
from accession.providers import cache as provider_cache
from accession.security.actor import Actor, check_scopes
from accession.storage import is_database_busy

__all__ = ["JobRunner", "JobWorker"]

log = logging.getLogger(__name__)

POLL_INTERVAL_SECONDS: Final = 2.0
RECOVERY_INTERVAL_SECONDS: Final = 60.0
#: How often expired ``provider_cache`` rows are deleted (one cheap indexed ``DELETE``) and
#: metadata candidates are expired and purged (:meth:`JobRunner.purge_candidates`).
CACHE_PURGE_INTERVAL_SECONDS: Final = 3600.0
#: Recording a job's outcome (complete/fail) is tried this often while the database is busy,
#: with an exponential backoff from this delay (0.1 + 0.2 + 0.4 + 0.8 s at most, on top of each
#: try's own 5 s busy timeout).
RECORD_ATTEMPTS: Final = 5
RECORD_BACKOFF_SECONDS: Final = 0.1

_T = TypeVar("_T")


class JobRunner:
    """Claims and runs due jobs synchronously (the worker thread and tests use it)."""

    def __init__(
        self,
        services: JobServices,
        registry: JobRegistry,
        *,
        clock: Callable[[], datetime] = utc_now,
        rng: random.Random | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.services = services
        self.registry = registry
        self.clock = clock
        self.rng = rng
        self.sleep = sleep

    @property
    def db(self) -> Database:
        return self.services.db

    def recover(self) -> queue.RecoveryReport:
        report = queue.recover_expired(
            self.db, reclaimable=self.registry.reclaimable, now=self.clock()
        )
        if report.reclaimed or report.failed:
            log.warning(
                "recovered expired job leases",
                extra={
                    "event": "jobs.recovered",
                    "detail": {"reclaimed": list(report.reclaimed), "failed": list(report.failed)},
                },
            )
        return report

    def purge_provider_cache(self) -> int:
        """Delete expired ``provider_cache`` rows (housekeeping); returns how many."""
        with self.db.write() as session:
            purged = provider_cache.purge_expired(session, now=self.clock())
        if purged:
            log.info("purged expired provider cache rows", extra={"detail": purged})
        return purged

    def purge_candidates(self) -> tuple[int, int]:
        """Mark overdue OPEN candidates ``EXPIRED`` and delete decided/expired ones past the
        retention (housekeeping, same tick as the cache purge); ``(expired, deleted)``."""
        # Imported here: the catalog services import this package's models, so a module-level
        # import would make ``accession.jobs`` and ``accession.services.catalog`` a cycle.
        from accession.services.catalog import candidates as metadata_candidates

        with self.db.write() as session:
            counts = metadata_candidates.expire_and_purge(session, now=self.clock())
        if any(counts):
            log.info(
                "expired and purged metadata candidates",
                extra={"detail": {"expired": counts[0], "deleted": counts[1]}},
            )
        return counts

    def purge_ai_staging(self) -> int:
        """Remove staged AI photos no longer needed, and any past their 24 h TTL (M7, I19)."""
        from accession.services import ai_staging  # services import this package (a cycle)

        return ai_staging.purge_staging(self.db, self.services.settings)

    def schedule_backups(self) -> JobRecord | None:
        """Queue a scheduled ``BACKUP_CREATE`` when ``BACKUP_SCHEDULE`` says one is due (M8-02)."""
        if self.registry.get("BACKUP_CREATE") is None:
            return None
        from accession.services.portability import backups  # services import this package

        job = backups.schedule_due_backup(self.db, self.services.settings, now=self.clock())
        if job is not None:
            log.info(
                "scheduled backup queued", extra={"event": "backup.scheduled", "detail": job.id}
            )
        return job

    def run_once(self) -> JobRecord | None:
        """Claim one due job and run it; the job as stored afterwards, or ``None`` if none."""
        job = queue.claim_next(
            self.db,
            types=self.registry.types(),
            lease_seconds=self.registry.lease_seconds,
            now=self.clock(),
        )
        if job is None:
            return None
        self._run(job)
        with self.db.read() as session:
            return queue.get_job(session, job.id)

    def drain(self, max_jobs: int = 100) -> list[JobRecord]:
        """Run due jobs until none is left (or ``max_jobs``); for tests and the CLI."""
        done: list[JobRecord] = []
        for _ in range(max_jobs):
            record = self.run_once()
            if record is None:
                break
            done.append(record)
        return done

    # ------------------------------------------------------------------ one job

    def _record(self, job: JobRecord, what: str, write: Callable[[], _T]) -> _T:
        """Run ``write`` (recording a job's outcome), retrying briefly while the database is busy.

        The outcome must not be lost to a writer lock held a moment too long: a finished job whose
        completion escaped would later be failed by lease recovery although it succeeded."""
        for attempt in range(1, RECORD_ATTEMPTS + 1):
            try:
                return write()
            except OperationalError as exc:
                if not is_database_busy(exc) or attempt == RECORD_ATTEMPTS:
                    raise
                log.warning(
                    "recording a job outcome found the database busy; retrying",
                    extra={
                        "event": "jobs.database_busy",
                        "detail": {"id": job.id, "record": what, "attempt": attempt},
                    },
                )
                self.sleep(RECORD_BACKOFF_SECONDS * 2 ** (attempt - 1))
        raise AssertionError("unreachable")  # pragma: no cover

    def _fail(self, job: JobRecord, exc: BaseException, *, retryable: bool) -> None:
        retry_after = exc.retry_after if isinstance(exc, JobError) else None
        state = self._record(
            job,
            "fail",
            lambda: queue.fail(
                self.db,
                job,
                f"{type(exc).__name__}: {exc}",
                retryable=retryable,
                retry_after=retry_after,
                now=self.clock(),
                rng=self.rng,
            ),
        )
        if state is None:
            log.warning("job lease lost before failure was recorded", extra={"detail": job.id})
        else:
            log.info(
                "job attempt failed",
                extra={
                    "event": "jobs.failed",
                    "detail": {"id": job.id, "type": job.type, "state": state.value},
                },
            )

    def _run(self, job: JobRecord) -> None:
        handler = self.registry.get(job.type)
        if handler is None:  # pragma: no cover - claim_next only claims registered types
            self._fail(job, PermanentJobError("no handler for this job type"), retryable=False)
            return
        try:
            try:
                with self.db.read() as session:
                    actor = resolve_job_actor(session, job.actor_kind, job.actor_id)
            except InactiveActor as exc:
                if requires_active_actor(handler) or not exc.lapsed:
                    raise
                # Opted out (derived files only, no catalog writes): run with no capabilities.
                actor = Actor.system(handler.job_type, scopes=())
            check_scopes(actor, handler.required_scopes)
        except InactiveActor as exc:
            self._fail(job, PermanentJobError(f"{ACTOR_NOT_ALLOWED}: {exc}"), retryable=False)
            return
        except AppError as exc:  # INSUFFICIENT_SCOPE: the actor lost a capability
            failure = PermanentJobError(f"{ACTOR_NOT_ALLOWED}: {exc.message}")
            self._fail(job, failure, retryable=False)
            return

        def heartbeat(seconds: int) -> bool:
            try:
                return queue.extend_lease(self.db, job, seconds, now=self.clock())
            except OperationalError as exc:
                if not is_database_busy(exc):
                    raise
                # The writer lock was held past the busy timeout. The lease has not lapsed
                # (it is renewed well before its end), so keep working; the next beat retries.
                log.warning(
                    "job heartbeat found the database busy; retrying at the next beat",
                    extra={"event": "jobs.database_busy", "detail": {"id": job.id}},
                )
                return True

        ctx = JobContext(
            job=job, actor=actor, services=self.services, clock=self.clock, heartbeat=heartbeat
        )
        try:
            result = handler.run(ctx)
        except JobError as exc:
            self._fail(job, exc, retryable=exc.retryable)
            return
        except AppError as exc:
            self._fail(job, exc, retryable=exc.status >= 500)
            return
        except OperationalError as exc:
            if not is_database_busy(exc):
                log.exception(
                    "job handler raised", extra={"detail": {"id": job.id, "type": job.type}}
                )
            else:
                log.warning(
                    "job handler found the database busy; the attempt will be retried",
                    extra={"event": "jobs.database_busy", "detail": {"id": job.id}},
                )
            self._fail(job, exc, retryable=True)
            return
        except Exception as exc:
            log.exception("job handler raised", extra={"detail": {"id": job.id, "type": job.type}})
            self._fail(job, exc, retryable=True)
            return
        completed = self._record(
            job, "complete", lambda: queue.complete(self.db, job, result, now=self.clock())
        )
        if not completed:
            log.warning("job lease lost before completion was recorded", extra={"detail": job.id})


class JobWorker:
    """The single background thread (``JOBS_ENABLED=true``). ``notify()`` wakes it early."""

    def __init__(
        self,
        runner: JobRunner,
        *,
        poll_interval: float = POLL_INTERVAL_SECONDS,
        recovery_interval: float = RECOVERY_INTERVAL_SECONDS,
        purge_interval: float = CACHE_PURGE_INTERVAL_SECONDS,
    ) -> None:
        self.runner = runner
        self.purge_interval = purge_interval
        self.poll_interval = poll_interval
        self.recovery_interval = recovery_interval
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.running:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="accession-jobs", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 10.0) -> None:
        """Ask the loop to finish after its current job; the lease covers an unfinished one."""
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout)
        self._thread = None

    def notify(self) -> None:
        self._wake.set()

    def _loop(self) -> None:
        elapsed = self.recovery_interval  # recover first, at start-up
        purge_elapsed = self.purge_interval  # and purge the provider cache at start-up
        while not self._stop.is_set():
            try:
                if elapsed >= self.recovery_interval:
                    self.runner.recover()
                    self.runner.schedule_backups()
                    elapsed = 0.0
                if purge_elapsed >= self.purge_interval:
                    purge_elapsed = 0.0  # a failing purge is retried next interval, not each tick
                    self.runner.purge_provider_cache()
                    self.runner.purge_candidates()
                    self.runner.purge_ai_staging()
                record = self.runner.run_once()
            except OperationalError as exc:
                if is_database_busy(exc):  # claim/recover/purge hit a held lock: next poll
                    log.warning(
                        "job worker step found the database busy; retrying at the next poll",
                        extra={"event": "jobs.database_busy"},
                    )
                else:
                    log.exception("job worker step failed")
                record = None
            except Exception:
                log.exception("job worker step failed")
                record = None
            if record is not None and record.state is not JobState.RUNNING:
                continue  # more work may be due; do not sleep
            self._wake.wait(self.poll_interval)
            self._wake.clear()
            elapsed += self.poll_interval
            purge_elapsed += self.poll_interval
