"""Mutation pipeline (ADR-0003 §2, D17-D19): each step, and failures leave no rows."""

from __future__ import annotations

import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

import pytest
from sqlalchemy import text

from accession.db.engine import create_db_engine
from accession.db.models import Work
from accession.db.session import Database
from accession.domain.review import ReviewDecision, ReviewInput
from accession.errors import AppError, FieldError, validation_failed
from accession.security.actor import Actor, Scope
from accession.services.audit import AuditEntry
from accession.services.idempotency import fingerprint
from accession.services.pipeline import (
    Command,
    CommandContext,
    CommandResult,
    MutationOptions,
    Pipeline,
)
from tests.conftest import SeededUser
from tests.factory import agent_actor, count, insert_user, insert_work

OP = "POST /api/v1/test-works"


@dataclass
class Calls:
    executed: int = 0
    pre_states: list[Any] = field(default_factory=list)


class CreateWork(Command):
    name: ClassVar[str] = "CreateTestWork"
    required_scopes: ClassVar[tuple[Scope | str, ...]] = (Scope.CATALOG_WRITE,)

    def __init__(
        self,
        title: str,
        *,
        calls: Calls | None = None,
        fail: str | None = None,
        audit: bool = True,
    ) -> None:
        self.title = title
        self.calls = calls or Calls()
        self.fail = fail
        self.do_audit = audit
        self.work_id = f"w-{title.lower().replace(' ', '-')}"

    def authorize(self, ctx: CommandContext) -> None:
        if self.fail == "authorize":
            raise AppError(403, "PROFILE_FORBIDDEN", "no grant", details={"person_id": "p"})

    def load_pre_state(self, ctx: CommandContext) -> Any:
        return ctx.session.execute(text("SELECT count(*) FROM works")).scalar_one()

    def check_precondition(self, ctx: CommandContext, pre_state: Any) -> None:
        if self.fail == "revision":
            raise AppError(409, "REVISION_CONFLICT", "stale", details={"current_revision": 2})

    def execute(self, ctx: CommandContext, pre_state: Any) -> CommandResult:
        self.calls.executed += 1
        ctx.session.add(
            Work(
                id=self.work_id,
                type="BOOK",
                title=self.title,
                created_by_actor=ctx.actor.label,
                modified_by_actor=ctx.actor.label,
            )
        )
        ctx.session.flush()
        if self.fail == "invariant":
            raise validation_failed([FieldError(("body", "title"), "bad_title", "bad")])
        if self.fail == "constraint":
            ctx.session.add(
                Work(id="w-x", type="NOPE", title="x", created_by_actor="a", modified_by_actor="a")
            )
        if self.fail == "crash":
            raise RuntimeError("boom")
        if self.do_audit:
            ctx.audit(
                AuditEntry(
                    "work.created",
                    "work",
                    self.work_id,
                    f"Created {self.title}",
                    after={"title": self.title, "password": "x"},
                    work_id=self.work_id,
                )
            )
        ctx.touch_work(self.work_id)
        ctx.warn("POSSIBLE_DUPLICATE_WORK", "maybe", {"work_ids": []})
        ctx.after_commit(lambda: self.calls.pre_states.append("committed"))
        return CommandResult(
            body={"work": {"id": self.work_id, "title": self.title}},
            status=201,
            resource_type="work",
            resource_id=self.work_id,
            headers={"Location": f"/api/v1/works/{self.work_id}"},
        )

    def proposal_operation(self, pre_state: Any) -> dict[str, Any]:
        return {
            "command": self.name,
            "target_entity_type": None,
            "target_id": None,
            "expected_revision": None,
            "payload": {"title": self.title},
        }


class AlwaysReview:
    def __init__(self) -> None:
        self.seen: list[ReviewInput] = []

    def evaluate(self, review: ReviewInput) -> ReviewDecision:
        self.seen.append(review)
        return ReviewDecision(
            True, ("UNVERIFIED_RELEASE_MAPPING",), confidence_category="PROBABLE_WORK"
        )


class FakeFiler:
    def file(
        self,
        ctx: CommandContext,
        command: Command,
        decision: ReviewDecision,
        proposal: Mapping[str, Any],
    ) -> CommandResult:
        ctx.proposal_id = "prop-1"
        ctx.audit(AuditEntry("proposal.created", "proposal", "prop-1", "Proposal filed"))
        return CommandResult(
            body={
                "proposal_id": "prop-1",
                "status": "PENDING",
                "origin": "REVIEW_FALLBACK",
                "reasons": list(decision.reasons),
            },
            status=202,
            resource_type="proposal",
            resource_id="prop-1",
        )


def opts(key: str | None = None, body: Any = None, **kw: Any) -> MutationOptions:
    fp = (
        fingerprint(method="POST", route="/api/v1/test-works", path_params={}, body=body, query={})
        if key
        else None
    )
    return MutationOptions(
        operation=OP, request_id="req_test", idempotency_key=key, fingerprint=fp, **kw
    )


@pytest.fixture
def pipeline(db: Database) -> Pipeline:
    return Pipeline(db)


def _nothing_written(db: Database) -> None:
    assert count(db, "works") == 0
    assert count(db, "audit_events") == 0
    assert count(db, "search_docs") == 0
    assert count(db, "idempotency_records") == 0


def test_happy_path_writes_rows_audit_fts_and_idempotency(
    pipeline: Pipeline, db: Database, editor: SeededUser
) -> None:
    calls = Calls()
    outcome = pipeline.run(CreateWork("Lantern", calls=calls), editor.actor, opts("k1", {"t": 1}))
    assert outcome.status == 201
    assert outcome.headers["Location"] == "/api/v1/works/w-lantern"
    assert outcome.body["warnings"][0]["code"] == "POSSIBLE_DUPLICATE_WORK"
    assert count(db, "works") == 1
    with db.read() as s:
        audit = s.execute(
            text(
                "SELECT actor_kind, actor_id, actor_label, sponsor_user_id, request_id, "
                "idempotency_key_sha256, action, after, command_id FROM audit_events"
            )
        ).one()
        assert (
            s.execute(
                text("SELECT count(*) FROM search_index WHERE search_index MATCH 'lantern'")
            ).scalar_one()
            == 1
        )
        idem = s.execute(
            text(
                "SELECT response_status, operation, resource_type, resource_id FROM "
                "idempotency_records"
            )
        ).one()
    assert (
        audit.actor_kind == "user"
        and audit.actor_id == editor.id
        and audit.actor_label == "user:ben"
    )
    assert audit.sponsor_user_id is None
    assert audit.request_id == "req_test"
    assert audit.idempotency_key_sha256 is not None and len(audit.idempotency_key_sha256) == 64
    assert "password" not in audit.after  # credential keys redacted
    assert tuple(idem) == (201, OP, "work", "w-lantern")
    assert calls.pre_states == ["committed"]


def test_agent_audit_records_sponsor(pipeline: Pipeline, db: Database, editor: SeededUser) -> None:
    agent = agent_actor(editor.id, editor.username, token_id="tok-1")
    pipeline.run(CreateWork("Agent Work"), agent, opts())
    with db.read() as s:
        row = s.execute(
            text("SELECT actor_kind, actor_id, actor_label, sponsor_user_id FROM audit_events")
        ).one()
    assert tuple(row) == ("agent", "tok-1", "agent:malcador", editor.id)


@pytest.mark.parametrize("fail", ["invariant", "constraint", "crash", "authorize", "revision"])
def test_failures_leave_no_rows(
    pipeline: Pipeline, db: Database, editor: SeededUser, fail: str
) -> None:
    calls = Calls()
    with pytest.raises((AppError, RuntimeError)) as exc:
        pipeline.run(
            CreateWork("Broken", calls=calls, fail=fail), editor.actor, opts("k", {"x": 1})
        )
    _nothing_written(db)
    assert calls.pre_states == []  # no after-commit callback
    if fail == "constraint":
        assert isinstance(exc.value, AppError) and exc.value.code == "VALIDATION_FAILED"
        assert exc.value.details["errors"][0]["code"] == "constraint_violation"
    if fail == "revision":
        assert calls.executed == 0  # precondition runs before the command stages anything


def test_missing_scope_is_rejected_before_any_write(pipeline: Pipeline, db: Database) -> None:
    viewer_id = insert_user(db, "vic", "viewer")
    viewer = Actor.for_user(user_id=viewer_id, username="vic", role="viewer")
    calls = Calls()
    with pytest.raises(AppError) as exc:
        pipeline.run(CreateWork("No", calls=calls), viewer, opts())
    assert exc.value.code == "INSUFFICIENT_SCOPE" and exc.value.status == 403
    assert calls.executed == 0
    _nothing_written(db)


def test_read_only_agent_cannot_write(pipeline: Pipeline, db: Database, editor: SeededUser) -> None:
    agent = agent_actor(editor.id, editor.username, scopes=["catalog:read"])
    with pytest.raises(AppError) as exc:
        pipeline.run(CreateWork("No"), agent, opts())
    assert exc.value.details["required_scope"] == "catalog:write"


def test_missing_audit_entry_is_an_internal_error(
    pipeline: Pipeline, db: Database, editor: SeededUser
) -> None:
    with pytest.raises(RuntimeError, match="INV-27"):
        pipeline.run(CreateWork("Silent", audit=False), editor.actor, opts())
    _nothing_written(db)


# --------------------------------------------------------------------------- idempotency


def test_replay_returns_stored_response_without_re_executing(
    pipeline: Pipeline, db: Database, editor: SeededUser
) -> None:
    calls = Calls()
    first = pipeline.run(CreateWork("Once", calls=calls), editor.actor, opts("same", {"t": "Once"}))
    second = pipeline.run(
        CreateWork("Once", calls=calls), editor.actor, opts("same", {"t": "Once"})
    )
    assert calls.executed == 1
    assert second.replayed and second.headers["Idempotent-Replayed"] == "true"
    assert second.headers["Location"] == "/api/v1/works/w-once"
    assert second.status == first.status == 201
    assert second.body == first.body
    assert count(db, "works") == 1 and count(db, "audit_events") == 1


def test_same_key_different_payload_conflicts(
    pipeline: Pipeline, db: Database, editor: SeededUser
) -> None:
    pipeline.run(CreateWork("A"), editor.actor, opts("k", {"t": "A"}))
    with pytest.raises(AppError) as exc:
        pipeline.run(CreateWork("B"), editor.actor, opts("k", {"t": "B"}))
    assert exc.value.status == 409 and exc.value.code == "IDEMPOTENCY_MISMATCH"
    assert exc.value.details == {"original_request_id": "req_test"}
    assert count(db, "works") == 1


def test_idempotency_is_scoped_by_actor(
    pipeline: Pipeline, db: Database, editor: SeededUser, admin: SeededUser
) -> None:
    pipeline.run(CreateWork("Ed"), editor.actor, opts("k", {"t": 1}))
    outcome = pipeline.run(CreateWork("Ad"), admin.actor, opts("k", {"t": 1}))
    assert not outcome.replayed
    assert count(db, "works") == 2 and count(db, "idempotency_records") == 2


def test_errors_are_not_stored_so_a_corrected_retry_runs(
    pipeline: Pipeline, db: Database, editor: SeededUser
) -> None:
    with pytest.raises(AppError):
        pipeline.run(CreateWork("Retry", fail="invariant"), editor.actor, opts("k", {"t": 1}))
    outcome = pipeline.run(CreateWork("Retry"), editor.actor, opts("k", {"t": 1}))
    assert outcome.status == 201 and not outcome.replayed


def test_expired_record_is_ignored(pipeline: Pipeline, db: Database, editor: SeededUser) -> None:
    pipeline.run(CreateWork("Old"), editor.actor, opts("k", {"t": 1}))
    with db.write() as s:
        s.execute(text("UPDATE idempotency_records SET expires_at = '2000-01-01T00:00:00.000Z'"))
    outcome = pipeline.run(CreateWork("New"), editor.actor, opts("k", {"t": 2}))
    assert not outcome.replayed and count(db, "idempotency_records") == 1


def test_concurrent_identical_requests_create_one_row(
    settings: Any, db: Database, editor: SeededUser
) -> None:
    path = Path(db.engine.url.database or "")
    results: list[Any] = []
    errors: list[BaseException] = []
    barrier = threading.Barrier(4)

    def worker() -> None:
        local = Database(create_db_engine(path))
        try:
            barrier.wait()
            results.append(
                Pipeline(local).run(CreateWork("Race"), editor.actor, opts("race", {"t": "Race"}))
            )
        except BaseException as exc:
            errors.append(exc)
        finally:
            local.dispose()

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert count(db, "works") == 1
    assert sum(1 for r in results if not r.replayed) == 1
    assert {r.body["work"]["id"] for r in results} == {"w-race"}


# --------------------------------------------------------------------------- dry run


def test_dry_run_commits_nothing_and_skips_idempotency(
    pipeline: Pipeline, db: Database, editor: SeededUser
) -> None:
    calls = Calls()
    outcome = pipeline.run(
        CreateWork("Dry", calls=calls), editor.actor, opts("dry-key", {"t": 1}, dry_run=True)
    )
    assert outcome.status == 200
    assert outcome.body["dry_run"] is True
    assert outcome.body["requires_review"] is False and outcome.body["review"] is None
    assert outcome.body["work"]["id"] == "w-dry"
    assert calls.executed == 1 and calls.pre_states == []
    _nothing_written(db)
    real = pipeline.run(CreateWork("Dry"), editor.actor, opts("dry-key", {"t": 1}))
    assert real.status == 201 and not real.replayed  # the dry run did not consume the key


def test_dry_run_reports_invariant_errors_before_review(db: Database, editor: SeededUser) -> None:
    pipeline = Pipeline(db, review_policy=AlwaysReview())
    with pytest.raises(AppError) as exc:
        pipeline.run(CreateWork("Bad", fail="invariant"), editor.actor, opts(dry_run=True))
    assert exc.value.code == "VALIDATION_FAILED"


# --------------------------------------------------------------------------- review policy


def test_review_required_rolls_back_and_returns_403_with_proposal(
    db: Database, editor: SeededUser
) -> None:
    insert_work(db, "Existing")
    policy = AlwaysReview()
    pipeline = Pipeline(db, review_policy=policy)
    with pytest.raises(AppError) as exc:
        pipeline.run(CreateWork("Needs Review"), editor.actor, opts("k", {"t": 1}))
    err = exc.value
    assert err.status == 403 and err.code == "REVIEW_REQUIRED"
    assert err.details["reasons"] == ["UNVERIFIED_RELEASE_MAPPING"]
    proposal = err.details["proposal"]
    assert proposal["confidence_category"] == "PROBABLE_WORK"
    assert proposal["operations"][0]["command"] == "CreateTestWork"
    assert "review_fallback=proposal" in (err.hint or "")
    assert policy.seen[0].pre_state == 1  # pre-change state: the staged Work is not counted
    assert count(db, "works") == 1 and count(db, "audit_events") == 0
    assert count(db, "idempotency_records") == 0


def test_dry_run_that_needs_review_answers_200(db: Database, editor: SeededUser) -> None:
    pipeline = Pipeline(db, review_policy=AlwaysReview())
    outcome = pipeline.run(CreateWork("Maybe"), editor.actor, opts(dry_run=True))
    assert outcome.status == 200
    assert outcome.body["requires_review"] is True
    assert outcome.body["review"]["reasons"] == ["UNVERIFIED_RELEASE_MAPPING"]
    assert outcome.body["review"]["proposal"]["operations"][0]["payload"] == {"title": "Maybe"}
    assert count(db, "works") == 0


def test_review_fallback_requires_proposals_write(db: Database) -> None:
    agent = agent_actor(insert_user(db, "spon", "editor"), "spon", scopes=["catalog:write"])
    pipeline = Pipeline(db, review_policy=AlwaysReview(), proposal_filer=FakeFiler())
    with pytest.raises(AppError) as exc:
        pipeline.run(CreateWork("X"), agent, opts(review_fallback="proposal"))
    assert exc.value.code == "INSUFFICIENT_SCOPE"
    assert exc.value.details["required_scope"] == "proposals:write"


def test_review_fallback_without_a_filer_still_returns_403(
    db: Database, editor: SeededUser
) -> None:
    pipeline = Pipeline(db, review_policy=AlwaysReview())
    with pytest.raises(AppError) as exc:
        pipeline.run(CreateWork("X"), editor.actor, opts(review_fallback="proposal"))
    assert exc.value.code == "REVIEW_REQUIRED"


def test_review_fallback_files_proposal_202_and_replays(db: Database, editor: SeededUser) -> None:
    pipeline = Pipeline(db, review_policy=AlwaysReview(), proposal_filer=FakeFiler())
    first = pipeline.run(
        CreateWork("Proposed"), editor.actor, opts("k", {"t": 1}, review_fallback="proposal")
    )
    assert first.status == 202 and first.body["proposal_id"] == "prop-1"
    assert count(db, "works") == 0  # staged canonical writes discarded
    assert count(db, "search_docs") == 0  # the 202 path never touches search_index
    with db.read() as s:
        row = s.execute(text("SELECT action, proposal_id FROM audit_events")).one()
    assert tuple(row) == ("proposal.created", "prop-1")
    replay = pipeline.run(
        CreateWork("Proposed"), editor.actor, opts("k", {"t": 1}, review_fallback="proposal")
    )
    assert replay.replayed and replay.status == 202
    assert replay.headers["Location"] == "/api/v1/proposals/prop-1"
    assert count(db, "audit_events") == 1  # no second proposal


def test_schema_gate_blocks_mutations_when_not_at_head(tmp_path: Path, editor: SeededUser) -> None:
    from accession.db.readiness import Readiness

    empty = Database(create_db_engine(tmp_path / "empty.sqlite3"))
    try:
        pipeline = Pipeline(empty, readiness=Readiness(empty.engine, tmp_path))
        with pytest.raises(AppError) as exc:
            pipeline.run(CreateWork("X"), editor.actor, opts())
        assert exc.value.code == "SCHEMA_NOT_READY" and exc.value.status == 503
        assert exc.value.details["head"] == "db006_proposals"
    finally:
        empty.dispose()
