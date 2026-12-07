"""The durable job system (M4-05): dedupe, leased claims, backoff, failure states, redaction,
restart recovery, fencing, re-authorisation of the initiating actor, the worker thread and the
``/jobs`` routes."""

from __future__ import annotations

import json
import random
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from slipcase.config import Settings
from slipcase.db.session import Database
from slipcase.domain.clock import format_timestamp, new_id, parse_timestamp
from slipcase.errors import AppError, ErrorCode
from slipcase.jobs import (
    JobContext,
    JobRegistry,
    JobRunner,
    JobServices,
    JobState,
    JobType,
    JobWorker,
    PermanentJobError,
    RetryableJobError,
    queue,
)
from slipcase.main import create_app, register_housekeeping
from slipcase.providers import cache as provider_cache
from slipcase.security.actor import Actor, Role
from slipcase.services.catalog import candidates
from tests.conftest import SeededUser, SetActor
from tests.factory import insert_user, insert_work, make_settings, user_actor

T0 = datetime(2026, 5, 1, 12, 0, 0, tzinfo=UTC)


class Clock:
    def __init__(self, start: datetime = T0) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now = self.now + timedelta(**delta)


class Handler:
    """A configurable test handler for ``METADATA_FETCH``."""

    job_type: ClassVar[str] = JobType.METADATA_FETCH.value
    lease_seconds: ClassVar[int] = 60
    reclaim_on_expiry: ClassVar[bool] = True
    required_scopes: ClassVar[tuple[str, ...]] = ("catalog:write",)

    def __init__(self, action: Callable[[JobContext], Mapping[str, Any]] | None = None) -> None:
        self.action = action or (lambda ctx: {"ok": True, "echo": dict(ctx.payload)})
        self.calls: list[JobContext] = []

    def run(self, ctx: JobContext) -> Mapping[str, Any]:
        self.calls.append(ctx)
        return self.action(ctx)


class OneShotHandler(Handler):
    job_type: ClassVar[str] = JobType.IMAGE_VARIANTS.value
    reclaim_on_expiry: ClassVar[bool] = False
    required_scopes: ClassVar[tuple[str, ...]] = ()


def _runner(
    db: Database, settings: Settings, *handlers: Handler, clock: Clock | None = None
) -> JobRunner:
    registry = JobRegistry()
    for handler in handlers:
        registry.register(handler)
    return JobRunner(
        JobServices(db=db, settings=settings),
        registry,
        clock=clock or Clock(),
        rng=random.Random(7),
    )


def _enqueue(
    db: Database,
    actor: Actor,
    *,
    job_type: JobType = JobType.METADATA_FETCH,
    payload: Mapping[str, Any] | None = None,
    dedupe_key: str | None = None,
    max_attempts: int = 5,
    now: datetime = T0,
) -> queue.EnqueueResult:
    with db.write() as session:
        return queue.enqueue(
            session,
            job_type=job_type,
            payload=payload or {"work_id": "w-1"},
            actor=actor,
            dedupe_key=dedupe_key,
            max_attempts=max_attempts,
            now=now,
        )


def _job(db: Database, job_id: str) -> queue.JobRecord:
    with db.read() as session:
        record = queue.get_job(session, job_id)
    assert record is not None
    return record


# --------------------------------------------------------------------------- enqueue / dedupe


def test_enqueue_dedupes_active_jobs_by_type_and_key(
    db: Database, settings: Settings, editor: SeededUser
) -> None:
    first = _enqueue(db, editor.actor, dedupe_key="work:w-1")
    again = _enqueue(db, editor.actor, dedupe_key="work:w-1", payload={"other": 1})
    other_type = _enqueue(db, editor.actor, job_type=JobType.IMAGE_VARIANTS, dedupe_key="work:w-1")
    assert first.created and not again.created
    assert again.job.id == first.job.id and again.job.payload == {"work_id": "w-1"}
    assert other_type.created and other_type.job.id != first.job.id

    # While RUNNING it still dedupes; once terminal a new job is created.
    runner = _runner(db, settings, Handler())
    claimed = queue.claim_next(db, types=[JobType.METADATA_FETCH.value], now=T0)
    assert claimed is not None and claimed.id == first.job.id
    assert not _enqueue(db, editor.actor, dedupe_key="work:w-1").created
    assert queue.complete(db, claimed, {"done": True}, now=T0)
    fresh = _enqueue(db, editor.actor, dedupe_key="work:w-1")
    assert fresh.created and fresh.job.id != first.job.id
    assert runner.registry.types() == (JobType.METADATA_FETCH.value,)


def test_jobs_without_a_dedupe_key_never_collapse(db: Database, editor: SeededUser) -> None:
    a = _enqueue(db, editor.actor)
    b = _enqueue(db, editor.actor)
    assert a.created and b.created and a.job.id != b.job.id


def test_payloads_never_carry_secrets_and_are_bounded(db: Database, editor: SeededUser) -> None:
    with pytest.raises(ValueError, match="secrets"):
        _enqueue(db, editor.actor, payload={"options": {"api_key": "x"}})
    with pytest.raises(ValueError, match="too large"):
        _enqueue(db, editor.actor, payload={"blob": "x" * 20_000})


def test_enqueue_records_the_initiating_actor(db: Database, editor: SeededUser) -> None:
    job = _enqueue(db, editor.actor).job
    assert (job.actor_kind, job.actor_id, job.actor_label) == ("user", editor.id, "user:ben")
    assert job.state is JobState.PENDING and job.attempts == 0
    assert job.run_after == format_timestamp(T0)


# --------------------------------------------------------------------------- claim


def test_claim_leases_the_oldest_due_job_of_a_registered_type(
    db: Database, editor: SeededUser
) -> None:
    later = _enqueue(db, editor.actor, now=T0 + timedelta(seconds=5)).job
    first = _enqueue(db, editor.actor, now=T0).job
    future = _enqueue(db, editor.actor, now=T0 + timedelta(hours=1)).job
    _enqueue(db, editor.actor, job_type=JobType.EXPORT_CREATE)  # no handler: never claimed

    now = T0 + timedelta(minutes=1)
    types = [JobType.METADATA_FETCH.value]
    one = queue.claim_next(db, types=types, lease_seconds=lambda _t: 90, now=now)
    two = queue.claim_next(db, types=types, now=now)
    assert one is not None and two is not None
    assert (one.id, two.id) == (first.id, later.id)
    assert one.state is JobState.RUNNING and one.attempts == 1
    assert one.claimed_at == format_timestamp(now)
    assert one.lease_expires_at == format_timestamp(now + timedelta(seconds=90))
    assert queue.claim_next(db, types=types, now=now) is None  # the future one is not due
    assert queue.claim_next(db, types=[], now=now) is None
    assert _job(db, future.id).state is JobState.PENDING


# --------------------------------------------------------------------------- outcomes


def test_success_records_the_result(db: Database, settings: Settings, editor: SeededUser) -> None:
    handler = Handler()
    runner = _runner(db, settings, handler)
    job = _enqueue(db, editor.actor, payload={"work_id": "w-9"}).job
    record = runner.run_once()
    assert record is not None and record.id == job.id
    assert record.state is JobState.SUCCEEDED
    assert record.result == {"ok": True, "echo": {"work_id": "w-9"}}
    assert record.completed_at is not None and record.lease_expires_at is None
    assert runner.run_once() is None
    (ctx,) = handler.calls
    assert ctx.actor.id == editor.id and ctx.job.attempts == 1


def test_retryable_failure_backs_off_with_jitter_then_fails_at_max_attempts(
    db: Database, settings: Settings, editor: SeededUser
) -> None:
    clock = Clock()

    def boom(_ctx: JobContext) -> Mapping[str, Any]:
        raise RetryableJobError("upstream 503 for https://example.test/?api_key=sekrit")

    runner = _runner(db, settings, Handler(boom), clock=clock)
    job = _enqueue(db, editor.actor, max_attempts=3).job

    delays: list[float] = []
    for attempt in (1, 2):
        record = runner.run_once()
        assert record is not None and record.state is JobState.PENDING
        assert record.attempts == attempt and record.lease_expires_at is None
        assert record.last_error is not None
        assert "sekrit" not in record.last_error and "api_key=[REDACTED]" in record.last_error
        delay = (parse_timestamp(record.run_after) - clock.now).total_seconds()
        expected = 30 * 2 ** (attempt - 1)
        assert expected / 2 <= delay <= expected
        delays.append(delay)
        assert runner.run_once() is None  # not due yet
        clock.advance(seconds=delay + 1)
    final = runner.run_once()
    assert final is not None and final.id == job.id
    assert final.state is JobState.FAILED and final.attempts == 3
    assert final.completed_at is not None
    assert runner.run_once() is None


def test_retry_after_from_the_handler_is_respected(
    db: Database, settings: Settings, editor: SeededUser
) -> None:
    def limited(_ctx: JobContext) -> Mapping[str, Any]:
        raise RetryableJobError("rate limited", retry_after=900)

    clock = Clock()
    runner = _runner(db, settings, Handler(limited), clock=clock)
    _enqueue(db, editor.actor)
    record = runner.run_once()
    assert record is not None and record.state is JobState.PENDING
    assert (parse_timestamp(record.run_after) - clock.now).total_seconds() >= 900


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (PermanentJobError("work is gone"), JobState.FAILED),
        (AppError(404, ErrorCode.NOT_FOUND, "Work not found."), JobState.FAILED),
        (AppError(503, ErrorCode.PROVIDER_UNAVAILABLE, "down"), JobState.PENDING),
        (RuntimeError("unexpected"), JobState.PENDING),
    ],
)
def test_exception_mapping(
    db: Database, settings: Settings, editor: SeededUser, exc: Exception, expected: JobState
) -> None:
    def raise_it(_ctx: JobContext) -> Mapping[str, Any]:
        raise exc

    runner = _runner(db, settings, Handler(raise_it))
    _enqueue(db, editor.actor)
    record = runner.run_once()
    assert record is not None and record.state is expected
    assert record.last_error is not None and type(exc).__name__ in record.last_error


def test_redact_error_strips_credentials_and_control_characters_and_truncates() -> None:
    text_ = "Bearer abc.def\x00\x1b[31m password=hunter2 " + "x" * 3000
    cleaned = queue.redact_error(text_)
    assert "abc.def" not in cleaned and "hunter2" not in cleaned
    assert "\x00" not in cleaned and "\x1b" not in cleaned
    assert len(cleaned) == 2000 and cleaned.endswith("…")
    assert queue.redact_error("   ") == "error"


def test_retry_delay_is_exponential_capped_and_jittered() -> None:
    rng = random.Random(1)
    for attempt, exp in ((1, 30), (2, 60), (3, 120), (8, 3600), (20, 3600)):
        for _ in range(20):
            assert exp / 2 <= queue.retry_delay(attempt, rng=rng) <= exp
    values = {queue.retry_delay(3, rng=rng) for _ in range(10)}
    assert len(values) > 1  # jittered


# --------------------------------------------------------------------------- restart recovery


def test_restart_recovers_expired_leases(
    db: Database, settings: Settings, editor: SeededUser
) -> None:
    reclaim = _enqueue(db, editor.actor).job
    oneshot = _enqueue(db, editor.actor, job_type=JobType.IMAGE_VARIANTS).job
    exhausted = _enqueue(db, editor.actor, max_attempts=1, payload={"n": 3}).job
    # A previous process claimed all three and died mid-run.
    types = [JobType.METADATA_FETCH.value, JobType.IMAGE_VARIANTS.value]
    claimed = [
        queue.claim_next(db, types=types, lease_seconds=lambda _t: 60, now=T0) for _ in "abc"
    ]
    assert {c.id for c in claimed if c} == {reclaim.id, oneshot.id, exhausted.id}

    clock = Clock(T0 + timedelta(seconds=30))
    handler = Handler()
    runner = _runner(db, settings, handler, OneShotHandler(), clock=clock)
    assert runner.recover() == queue.RecoveryReport()  # leases still valid: nothing touched

    clock.advance(seconds=31)  # the new process starts after the leases expired
    report = runner.recover()
    assert set(report.reclaimed) == {reclaim.id}
    assert set(report.failed) == {oneshot.id, exhausted.id}
    failed = _job(db, oneshot.id)
    assert failed.state is JobState.FAILED and failed.lease_expires_at is None
    assert failed.last_error is not None and "not retried" in failed.last_error
    assert _job(db, exhausted.id).state is JobState.FAILED

    record = runner.run_once()
    assert record is not None and record.id == reclaim.id
    assert record.state is JobState.SUCCEEDED and record.attempts == 2
    assert len(handler.calls) == 1


def test_a_reclaimed_attempt_cannot_overwrite_the_newer_outcome(
    db: Database, settings: Settings, editor: SeededUser
) -> None:
    job = _enqueue(db, editor.actor).job
    types = [JobType.METADATA_FETCH.value]
    stale = queue.claim_next(db, types=types, lease_seconds=lambda _t: 10, now=T0)
    assert stale is not None
    later = T0 + timedelta(seconds=11)
    queue.recover_expired(db, reclaimable=lambda _t: True, now=later)
    fresh = queue.claim_next(db, types=types, now=later)
    assert fresh is not None and fresh.attempts == 2

    assert not queue.complete(db, stale, {"stale": True}, now=later)
    assert queue.fail(db, stale, "stale", retryable=True, now=later) is None
    assert not queue.extend_lease(db, stale, 60, now=later)
    assert queue.extend_lease(db, fresh, 60, now=later)
    assert queue.complete(db, fresh, {"fresh": True}, now=later)
    record = _job(db, job.id)
    assert record.result == {"fresh": True} and record.state is JobState.SUCCEEDED


def test_heartbeat_extends_the_lease(db: Database, settings: Settings, editor: SeededUser) -> None:
    clock = Clock()
    seen: dict[str, Any] = {}

    def long_running(ctx: JobContext) -> Mapping[str, Any]:
        clock.advance(seconds=50)
        assert ctx.heartbeat(120)
        seen["lease"] = _job(db, ctx.job.id).lease_expires_at
        return {}

    runner = _runner(db, settings, Handler(long_running), clock=clock)
    _enqueue(db, editor.actor)
    record = runner.run_once()
    assert record is not None and record.state is JobState.SUCCEEDED
    assert seen["lease"] == format_timestamp(T0 + timedelta(seconds=170))


def test_cancel_only_touches_pending_jobs(db: Database, editor: SeededUser) -> None:
    job = _enqueue(db, editor.actor).job
    with db.write() as session:
        assert queue.cancel(session, job.id)
        assert not queue.cancel(session, job.id)
    assert _job(db, job.id).state is JobState.CANCELLED


# --------------------------------------------------------------------------- actors


def _agent_token(
    db: Database, sponsor_id: str, scopes: list[str], *, revoked: bool = False
) -> Actor:
    token_id = new_id()
    with db.write() as session:
        session.execute(
            text(
                "INSERT INTO agent_tokens (id, public_id, secret_sha256, name, sponsor_user_id, "
                "scopes, created_by_user_id, revoked_at, revoked_by_user_id) VALUES (:id, :p, :s, "
                "'malcador', :u, :scopes, :u, :r, :rb)"
            ),
            {
                "id": token_id,
                "p": token_id.replace("-", "")[:12],
                "s": "0" * 64,
                "u": sponsor_id,
                "scopes": json.dumps(scopes),
                "r": format_timestamp(T0) if revoked else None,
                "rb": sponsor_id if revoked else None,
            },
        )
    return Actor.for_agent(
        token_id=token_id,
        name="malcador",
        token_scopes=scopes,
        sponsor_user_id=sponsor_id,
        sponsor_username="ben",
        sponsor_role=Role.EDITOR,
    )


def test_jobs_run_as_the_initiating_actor_with_current_permissions(
    db: Database, settings: Settings, editor: SeededUser
) -> None:
    handler = Handler()
    runner = _runner(db, settings, handler)
    agent = _agent_token(db, editor.id, ["catalog:read", "catalog:write"])
    _enqueue(db, agent)
    record = runner.run_once()
    assert record is not None and record.state is JobState.SUCCEEDED
    (ctx,) = handler.calls
    assert ctx.actor.kind.value == "agent" and ctx.actor.id == agent.id
    assert ctx.actor.label == "agent:malcador"
    assert "admin" not in ctx.actor.scopes  # never escalated


def test_a_job_never_gains_a_scope_the_actor_lacks(
    db: Database, settings: Settings, editor: SeededUser
) -> None:
    handler = Handler()
    runner = _runner(db, settings, handler)
    reader_agent = _agent_token(db, editor.id, ["catalog:read"])
    _enqueue(db, reader_agent)
    record = runner.run_once()
    assert record is not None and record.state is JobState.FAILED
    assert record.last_error is not None and "catalog:write" in record.last_error
    assert handler.calls == []


@pytest.mark.parametrize("change", ["disable", "demote"])
def test_a_user_who_lost_access_cannot_run_their_queued_job(
    db: Database, settings: Settings, change: str
) -> None:
    user_id = insert_user(db, "cara", Role.EDITOR)
    handler = Handler()
    runner = _runner(db, settings, handler)
    _enqueue(db, user_actor(user_id, "cara", Role.EDITOR))
    sql = (
        "UPDATE users SET is_active = 0 WHERE id = :id"
        if change == "disable"
        else "UPDATE users SET role = 'viewer' WHERE id = :id"
    )
    with db.write() as session:
        session.execute(text(sql), {"id": user_id})
    record = runner.run_once()
    assert record is not None and record.state is JobState.FAILED and record.attempts == 1
    assert handler.calls == []
    assert record.last_error is not None
    assert ("user_disabled" if change == "disable" else "catalog:write") in record.last_error


def test_a_revoked_token_cannot_run_its_queued_job(
    db: Database, settings: Settings, editor: SeededUser
) -> None:
    handler = Handler()
    runner = _runner(db, settings, handler)
    _enqueue(db, _agent_token(db, editor.id, ["catalog:write"], revoked=True))
    record = runner.run_once()
    assert record is not None and record.state is JobState.FAILED
    assert record.last_error is not None and "revoked" in record.last_error
    assert handler.calls == []


class DerivedOnlyHandler(OneShotHandler):
    requires_active_actor: ClassVar[bool] = False


def test_only_a_handler_that_opts_out_runs_for_a_lapsed_actor(
    db: Database, settings: Settings, editor: SeededUser
) -> None:
    strict, relaxed = Handler(), DerivedOnlyHandler()
    runner = _runner(db, settings, strict, relaxed)
    revoked = _agent_token(db, editor.id, [], revoked=True)
    _enqueue(db, revoked, job_type=JobType.METADATA_FETCH)
    _enqueue(db, revoked, job_type=JobType.IMAGE_VARIANTS)
    by_type = {r.type: r for r in runner.drain()}
    assert by_type[JobType.METADATA_FETCH.value].state is JobState.FAILED
    assert strict.calls == []
    ok = by_type[JobType.IMAGE_VARIANTS.value]
    assert ok.state is JobState.SUCCEEDED
    (ctx,) = relaxed.calls
    assert ctx.actor.kind.value == "system" and not ctx.actor.scopes  # never the lapsed actor


def test_an_opted_out_handler_still_refuses_an_unknown_actor(
    db: Database, settings: Settings
) -> None:
    relaxed = DerivedOnlyHandler()
    runner = _runner(db, settings, relaxed)
    _enqueue(db, Actor.system("rogue"), job_type=JobType.IMAGE_VARIANTS)
    (record,) = runner.drain()
    assert record.state is JobState.FAILED and relaxed.calls == []


def test_only_known_system_actors_may_own_jobs(db: Database, settings: Settings) -> None:
    handler = OneShotHandler()
    runner = _runner(db, settings, handler)
    _enqueue(db, Actor.system("admin-cli"), job_type=JobType.IMAGE_VARIANTS)
    _enqueue(db, Actor.system("rogue"), job_type=JobType.IMAGE_VARIANTS)
    states = sorted(r.state.value for r in runner.drain())
    assert states == ["FAILED", "SUCCEEDED"]


# --------------------------------------------------------------------------- the worker thread


def _wait_for(predicate: Callable[[], bool], timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def test_lifespan_starts_and_stops_the_worker_when_enabled(
    tmp_path: Path, migrated_template: Path
) -> None:
    from tests.factory import create_test_database

    settings = make_settings(tmp_path, jobs_enabled=True)
    db = create_test_database(settings, migrated_template)
    user_id = insert_user(db, "dee", Role.EDITOR)
    db.dispose()
    app = create_app(settings, web_dir=tmp_path / "web")
    handler = Handler()
    app.state.job_registry.replace(handler)  # stands in for the built-in METADATA_FETCH
    with TestClient(app, base_url="http://localhost:8080"):
        worker = app.state.job_worker
        assert worker.running
        app_db: Database = app.state.db
        job = _enqueue(app_db, user_actor(user_id, "dee", Role.EDITOR), now=datetime.now(UTC)).job
        worker.notify()
        assert _wait_for(lambda: _job(app_db, job.id).state is JobState.SUCCEEDED)
    assert not worker.running


def test_worker_is_not_started_when_disabled(app: FastAPI, client: TestClient) -> None:
    assert not app.state.settings.jobs_enabled
    assert not app.state.job_worker.running


def _cache_keys(db: Database) -> list[str]:
    with db.read() as session:
        rows = session.execute(text("SELECT cache_key FROM provider_cache ORDER BY cache_key"))
        return [r[0] for r in rows]


def test_runner_purges_expired_provider_cache_rows(db: Database, settings: Settings) -> None:
    from slipcase.providers.cache import ProviderCacheStore

    clock = Clock()
    store = ProviderCacheStore(db, clock=clock)
    store.put("mock", "short", outcome="NOT_FOUND", ttl_seconds=60, http_status=404)
    store.put("mock", "long", outcome="FOUND", ttl_seconds=3600, http_status=200, payload={"a": 1})

    def purge_cache() -> int:
        with db.write() as session:
            return provider_cache.purge_expired(session, now=clock())

    assert purge_cache() == 0 and _cache_keys(db) == ["long", "short"]
    clock.advance(seconds=61)
    assert purge_cache() == 1 and _cache_keys(db) == ["long"]


def _stage(db: Database, item: str, at: datetime) -> str:
    from slipcase.providers.base import Provenance, ProviderCandidate, SuggestedField
    from slipcase.services.catalog.candidates import stage_candidates

    candidate = ProviderCandidate(
        provider="mock",
        provider_item_id=item,
        candidate_kind="WORK",
        confidence="TITLE_ONLY",
        suggested={"work.title": SuggestedField(item, f"title: {item}", "TITLE_ONLY")},
        provenance=Provenance("mock", format_timestamp(at), "https://x.test/", None, ""),
    )
    with db.write() as session:
        (row,) = stage_candidates(session, [candidate], actor_label="user:ada", now=at)
        return row.id


def _candidates(db: Database) -> dict[str, str]:
    with db.read() as session:
        rows = session.execute(text("SELECT provider_item_id, status FROM metadata_candidates"))
        return {r[0]: r[1] for r in rows}


def test_runner_expires_and_purges_metadata_candidates(db: Database, settings: Settings) -> None:
    clock = Clock()
    for item in ("fresh", "overdue", "overdue2", "declined-old", "accepted-recent"):
        _stage(db, item, T0)
    clock.advance(days=-200)  # staged long ago: expired well past the 90-day retention
    _stage(db, "ancient", clock.now)
    clock.now = T0
    with db.write() as session:
        old, recent = format_timestamp(T0 - timedelta(days=91)), format_timestamp(T0)
        session.execute(
            text(
                "UPDATE metadata_candidates SET status = 'DECLINED', decided_at = :at,"
                " decided_by_actor = 'user:ada' WHERE provider_item_id = 'declined-old'"
            ),
            {"at": old},
        )
        session.execute(
            text(
                "UPDATE metadata_candidates SET status = 'ACCEPTED', decided_at = :at,"
                " decided_by_actor = 'user:ada' WHERE provider_item_id = 'accepted-recent'"
            ),
            {"at": recent},
        )
        session.execute(
            text(
                "UPDATE metadata_candidates SET expires_at = :at"
                " WHERE provider_item_id IN ('overdue', 'overdue2')"
            ),
            {"at": format_timestamp(T0 - timedelta(days=1))},
        )

    def purge_candidates() -> tuple[int, int]:
        with db.write() as session:
            return candidates.expire_and_purge(session, now=clock())

    # "ancient" (expired 170 days ago) and "declined-old" (decided 91 days ago) are deleted;
    # the overdue OPEN rows become EXPIRED; the fresh and the recent decision stay.
    assert purge_candidates() == (3, 2)
    assert _candidates(db) == {
        "fresh": "OPEN",
        "overdue": "EXPIRED",
        "overdue2": "EXPIRED",
        "accepted-recent": "ACCEPTED",
    }
    # 91 days on: the overdue rows (expired T0-1d) and the decision (T0) pass the retention;
    # "fresh" (expires T0+30d) has only just expired.
    clock.advance(days=91)
    assert purge_candidates() == (1, 3)
    assert _candidates(db) == {"fresh": "EXPIRED"}
    clock.advance(days=30)  # 90 days after "fresh" expired
    assert purge_candidates() == (0, 1) and _candidates(db) == {}


def test_worker_loop_purges_the_cache_on_start_and_on_its_interval(
    db: Database, settings: Settings
) -> None:
    from slipcase.providers.cache import ProviderCacheStore

    store = ProviderCacheStore(db, clock=lambda: datetime(2020, 1, 1, tzinfo=UTC))  # long expired
    store.put("mock", "gone", outcome="NOT_FOUND", ttl_seconds=60, http_status=404)
    _stage(db, "stale", datetime(2020, 1, 1, tzinfo=UTC))  # expired and past the retention
    worker = JobWorker(
        _runner(db, settings, clock=lambda: datetime.now(UTC)),
        poll_interval=0.01,
    )
    register_housekeeping(worker, settings, purge_interval=0.05)
    worker.start()
    try:
        assert _wait_for(lambda: _cache_keys(db) == [])
        assert _wait_for(lambda: _candidates(db) == {})  # the same tick handles candidates
        store.put("mock", "gone-too", outcome="NOT_FOUND", ttl_seconds=60, http_status=404)
        assert _wait_for(lambda: _cache_keys(db) == [])  # the periodic tick, not just start-up
    finally:
        worker.stop()


# --------------------------------------------------------------------------- busy database


def _busy() -> Any:
    import sqlite3

    from sqlalchemy.exc import OperationalError

    return OperationalError("BEGIN IMMEDIATE", None, sqlite3.OperationalError("database is locked"))


def test_a_busy_claim_logs_one_warning_and_the_next_poll_runs_the_job(
    db: Database,
    settings: Settings,
    editor: SeededUser,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    handler = Handler()
    runner = _runner(db, settings, handler, clock=lambda: datetime.now(UTC))
    job = _enqueue(db, editor.actor).job
    real_claim = queue.claim_next
    attempts = {"n": 0}

    def flaky(*args: Any, **kwargs: Any) -> Any:
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise _busy()
        return real_claim(*args, **kwargs)

    monkeypatch.setattr(queue, "claim_next", flaky)
    worker = JobWorker(runner, poll_interval=0.01)
    with caplog.at_level("WARNING"):
        worker.start()
        try:
            assert _wait_for(lambda: _job(db, job.id).state is JobState.SUCCEEDED)
        finally:
            worker.stop()
    busy = [r for r in caplog.records if getattr(r, "event", "") == "jobs.database_busy"]
    assert len(busy) == 1 and busy[0].levelname == "WARNING" and busy[0].exc_info is None
    assert not [r for r in caplog.records if r.exc_info]  # no traceback anywhere
    assert len(handler.calls) == 1


def test_a_busy_heartbeat_warns_and_keeps_the_lease(
    db: Database,
    settings: Settings,
    editor: SeededUser,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    seen: dict[str, Any] = {}

    def beat(ctx: JobContext) -> Mapping[str, Any]:
        monkeypatch.setattr(queue, "extend_lease", lambda *a, **k: (_ for _ in ()).throw(_busy()))
        seen["held"] = ctx.heartbeat(120)
        return {}

    runner = _runner(db, settings, Handler(beat))
    _enqueue(db, editor.actor)
    with caplog.at_level("WARNING"):
        record = runner.run_once()
    assert seen["held"] is True
    assert record is not None and record.state is JobState.SUCCEEDED
    assert [
        r.levelname for r in caplog.records if getattr(r, "event", "") == "jobs.database_busy"
    ] == ["WARNING"]
    assert not [r for r in caplog.records if r.exc_info]


@pytest.mark.parametrize("outcome", ["complete", "fail"])
def test_a_busy_lock_while_recording_the_outcome_is_retried_not_lost(
    db: Database,
    settings: Settings,
    editor: SeededUser,
    monkeypatch: pytest.MonkeyPatch,
    outcome: str,
) -> None:
    def run(_ctx: JobContext) -> Mapping[str, Any]:
        if outcome == "fail":
            raise PermanentJobError("nope")
        return {"done": True}

    runner = _runner(db, settings, Handler(run))
    slept: list[float] = []
    runner.sleep = slept.append
    real = getattr(queue, outcome)
    calls = {"n": 0}

    def busy_twice(*args: Any, **kwargs: Any) -> Any:
        calls["n"] += 1
        if calls["n"] <= 2:
            raise _busy()
        return real(*args, **kwargs)

    monkeypatch.setattr(queue, outcome, busy_twice)
    job = _enqueue(db, editor.actor).job
    record = runner.run_once()
    assert record is not None and record.id == job.id
    assert record.state is (JobState.SUCCEEDED if outcome == "complete" else JobState.FAILED)
    assert calls["n"] == 3 and slept == [0.1, 0.2]

    # bounded: a lock that never clears still surfaces after RECORD_ATTEMPTS tries
    calls["n"] = -100
    runner.sleep = lambda _s: None
    _enqueue(db, editor.actor, dedupe_key="second")
    with pytest.raises(OperationalError):
        runner.run_once()
    assert calls["n"] == -100 + 5


# --------------------------------------------------------------------------- routes


def test_job_detail_is_visible_to_its_initiator_and_admins(
    app: FastAPI,
    client: TestClient,
    db: Database,
    set_actor: SetActor,
    admin: SeededUser,
    editor: SeededUser,
) -> None:
    job = _enqueue(db, editor.actor, dedupe_key="work:w-1").job
    set_actor(editor.actor)
    own = client.get(f"/api/v1/jobs/{job.id}")
    assert own.status_code == 200
    body = own.json()
    assert body["id"] == job.id and body["state"] == "PENDING"
    assert body["actor"] == {"kind": "user", "id": editor.id, "label": "user:ben"}
    assert set(body) == set(job.view())

    other_id = insert_user(db, "eve", Role.EDITOR)
    set_actor(user_actor(other_id, "eve", Role.EDITOR))
    hidden = client.get(f"/api/v1/jobs/{job.id}")
    assert hidden.status_code == 404 and hidden.json()["error"]["code"] == "NOT_FOUND"
    assert client.get("/api/v1/jobs/nope").status_code == 404

    set_actor(admin.actor)
    assert client.get(f"/api/v1/jobs/{job.id}").json() == body


def test_other_actors_read_a_job_only_if_they_could_queue_it_for_its_subject_now(
    client: TestClient,
    db: Database,
    set_actor: SetActor,
    editor: SeededUser,
) -> None:
    work_id = insert_work(db, "Dune")
    fetch = _enqueue(db, editor.actor, payload={"work_id": work_id}, dedupe_key=f"work:{work_id}")
    gone = _enqueue(db, editor.actor, payload={"work_id": new_id()}).job
    other = _enqueue(db, editor.actor, job_type=JobType.AI_CANDIDATE, payload={"work_id": work_id})
    member_id = insert_user(db, "eve", Role.EDITOR)
    set_actor(user_actor(member_id, "eve", Role.EDITOR))
    assert client.get(f"/api/v1/jobs/{fetch.job.id}").status_code == 200  # could enrich it
    assert client.get(f"/api/v1/jobs/{gone.id}").status_code == 404  # the Work is gone
    assert client.get(f"/api/v1/jobs/{other.job.id}").status_code == 404  # no subject rule
    viewer_id = insert_user(db, "vic", Role.VIEWER)
    set_actor(user_actor(viewer_id, "vic", Role.VIEWER))
    assert client.get(f"/api/v1/jobs/{fetch.job.id}").status_code == 404  # no catalog:write


def test_job_list_is_admin_only_and_filters(
    client: TestClient,
    db: Database,
    set_actor: SetActor,
    admin: SeededUser,
    editor: SeededUser,
) -> None:
    a = _enqueue(db, editor.actor, now=T0).job
    b = _enqueue(db, editor.actor, job_type=JobType.IMAGE_VARIANTS, now=T0 + timedelta(seconds=1))
    set_actor(editor.actor)
    assert client.get("/api/v1/jobs").status_code == 403

    set_actor(admin.actor)
    page = client.get("/api/v1/jobs").json()
    assert [j["id"] for j in page["items"]] == [b.job.id, a.id]
    assert (page["total"], page["limit"], page["offset"]) == (2, 50, 0)
    only = client.get("/api/v1/jobs", params={"type": "IMAGE_VARIANTS", "state": "PENDING"}).json()
    assert [j["id"] for j in only["items"]] == [b.job.id] and only["total"] == 1
    assert (
        client.get("/api/v1/jobs", params={"limit": 1, "offset": 1}).json()["items"][0]["id"]
        == a.id
    )
    bad = client.get("/api/v1/jobs", params={"state": "DONE"})
    assert bad.status_code == 422
    assert bad.json()["error"]["details"]["errors"][0]["code"] == "invalid_state"


def test_notifications_do_not_advance_periodic_deadlines(db: Database, settings: Settings) -> None:
    now = 0.0
    ticks: list[float] = []
    runner = _runner(db, settings)
    worker = JobWorker(runner, poll_interval=1.0, clock=lambda: now)
    worker.register_periodic("probe", 5, lambda: ticks.append(now))
    polls = 0

    def step():
        nonlocal polls, now
        polls += 1
        if polls == 10:
            now = 5.0
        if polls == 11:
            worker._stop.set()
        worker.notify()
        return None

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(runner, "run_once", step)
        worker._loop()
    assert ticks == [0.0, 5.0]
