"""The mutation pipeline (ADR-0003 §2 and "Pipeline notes", brief D17-D19, api-contract §5-§6).

Every canonical write — REST, MCP, jobs, proposal approval, ``accession-admin`` — runs a
:class:`Command` through :meth:`Pipeline.run`, in this normative order, inside **one**
``BEGIN IMMEDIATE`` transaction:

1. authenticate — done by the caller (``current_actor``); the pipeline receives the actor;
2. authorise — the command's ``required_scopes`` (and ``proposals:write`` for
   ``review_fallback=proposal``), then :meth:`Command.authorize` for profile grants etc.;
3. idempotency lookup — same key + same fingerprint → replay the stored status/body
   (``Idempotent-Replayed: true``); same key + different fingerprint → ``409 IDEMPOTENCY_MISMATCH``.
   A replay stops the pipeline (no revision check, no review, no second proposal);
4. revision precondition — :meth:`Command.check_precondition` (``428`` / ``409``);
5. domain invariants — :meth:`Command.execute` validates and **stages** its writes inside a
   ``SAVEPOINT`` (``422`` on failure). Staged steps must not touch the filesystem;
6. ``ReviewPolicy`` — evaluated against the **pre-change state** (:meth:`Command.load_pre_state`,
   read before staging). If review is required the SAVEPOINT is rolled back (with the
   command's staged file writes and ``after_commit`` callbacks, which belong to it), then either
   ``403 REVIEW_REQUIRED`` (with ``details.proposal``) or, with ``review_fallback=proposal``,
   the registered :class:`ProposalFiler` files the proposal (``202``; M6 seam);
7. audit rows (actor + sponsor attribution; at least one per committed mutation, INV-27);
8. ``search_index`` update for every touched Work (skipped on the ``202`` path);
9. idempotency record insert (2xx outcomes only);
10. staged file writes (:meth:`CommandContext.stage_file`) run just before the commit, so a new
    file exists before the row that names it is committed (ADR-0007 rule 5); if a write or the
    commit fails, the files already written are undone. Then commit, then the ``after_commit``
    callbacks (cache invalidation, retiring replaced files).

A dry run skips steps 3, 7 and 9, runs the others, then rolls everything back and answers
``200`` with ``dry_run``/``requires_review``/``review`` added to the body (D18). Any error rolls
the whole transaction back, so a failed command leaves no rows.

M8-02: with a :class:`~accession.services.portability.gate.MaintenanceGate`, every real run holds
the backup gate shared from before step 2 until after the ``after_commit`` callbacks; while a
backup holds it the run fails at once with ``503 MAINTENANCE_IN_PROGRESS`` (``Retry-After``).
Dry runs and ``maintenance_exempt`` commands do not take it.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, ClassVar, Literal, Protocol

from fastapi import FastAPI
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from accession.db.readiness import Readiness
from accession.db.session import Database
from accession.domain.clock import new_id, utc_now_iso
from accession.domain.review import NeverRequireReview, ReviewDecision, ReviewInput, ReviewPolicy
from accession.errors import AppError, ErrorCode, FieldError, validation_failed
from accession.security.actor import Actor, Scope, check_scopes
from accession.services import idempotency
from accession.services.audit import AuditEntry, write_audit_events
from accession.services.portability.gate import MaintenanceGate
from accession.services.search_index import refresh_works

__all__ = [
    "LOCATION_TEMPLATES",
    "Command",
    "CommandContext",
    "CommandResult",
    "MutationOptions",
    "MutationOutcome",
    "MutationWarning",
    "Pipeline",
    "ProposalFiler",
    "SearchIndexer",
    "get_pipeline",
    "set_proposal_filer",
    "set_review_policy",
]

log = logging.getLogger(__name__)

#: ``Location`` header templates for replayed ``201``/``202`` responses, by resource type.
LOCATION_TEMPLATES: dict[str, str] = {
    "work": "/api/v1/works/{id}",
    "release": "/api/v1/releases/{id}",
    "holding": "/api/v1/holdings/{id}",
    "identifier": "/api/v1/identifiers/{id}",
    "media_format": "/api/v1/media-formats/{id}",
    "location": "/api/v1/locations/{id}",
    "digital_provider": "/api/v1/digital-providers/{id}",
    "proposal": "/api/v1/proposals/{id}",
    "agent_token": "/api/v1/agent-tokens/{id}",
    "job": "/api/v1/jobs/{id}",
    "metadata_candidate": "/api/v1/metadata/candidates/{id}",
    "image": "/api/v1/images/{id}",
    "person": "/api/v1/people/{id}",
    "user": "/api/v1/users/{id}",
    "activity_session": "/api/v1/activity-sessions/{id}",
}


@dataclass(frozen=True, slots=True)
class MutationWarning:
    """A typed warning (api-contract §3.1): harmless ambiguity, reported rather than raised."""

    code: str
    message: str
    details: Mapping[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "details": dict(self.details)}


class CommandContext:
    """Per-command state handed to :class:`Command` hooks."""

    def __init__(
        self,
        *,
        session: Session,
        actor: Actor,
        request_id: str | None,
        dry_run: bool,
        idempotency_key_sha256: str | None,
    ) -> None:
        self.session = session
        self.actor = actor
        self.request_id = request_id
        self.dry_run = dry_run
        self.idempotency_key_sha256 = idempotency_key_sha256
        self.command_id = new_id()
        self.now = utc_now_iso()
        self.audit_entries: list[AuditEntry] = []
        self.touched_work_ids: set[str] = set()
        self.warnings: list[MutationWarning] = []
        self.after_commit_callbacks: list[Callable[[], None]] = []
        self.staged_files: list[tuple[Callable[[], None], Callable[[], None]]] = []
        self.proposal_id: str | None = None

    def audit(self, entry: AuditEntry) -> None:
        """Record an audit row; written by the pipeline at the audit step (never on dry runs)."""
        self.audit_entries.append(entry)

    def touch_work(self, *work_ids: str) -> None:
        """Mark Works whose search document must be rewritten in this transaction."""
        self.touched_work_ids.update(work_ids)

    def warn(self, code: str, message: str, details: Mapping[str, Any] | None = None) -> None:
        self.warnings.append(MutationWarning(code, message, dict(details or {})))

    def after_commit(self, callback: Callable[[], None]) -> None:
        """Run ``callback`` after a successful real commit (never on dry runs or errors)."""
        self.after_commit_callbacks.append(callback)

    def stage_file(self, write: Callable[[], None], undo: Callable[[], None]) -> None:
        """Run ``write`` just before the real commit (never on dry runs, replays or errors);
        ``undo`` runs if that write succeeded but a later write or the commit failed."""
        self.staged_files.append((write, undo))


@dataclass(slots=True)
class CommandResult:
    """What :meth:`Command.execute` returns.

    ``mutated=False`` marks a true no-op (e.g. a PATCH whose values equal the current ones,
    R1-21): nothing was staged, so the pipeline writes no audit row and no search update; the
    idempotency record is still stored so a retry replays the same response.
    """

    body: dict[str, Any]
    status: int = 200
    resource_type: str | None = None
    resource_id: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    mutated: bool = True


class Command(ABC):
    """A domain command. Subclasses implement :meth:`execute`; the other hooks are optional.

    ``name`` is the registry name used in proposal operations (e.g. ``CreateCatalogEntry``).
    """

    name: ClassVar[str]
    required_scopes: ClassVar[tuple[Scope | str, ...]] = ()
    #: True for a command that changes no canonical row or file and may run while a backup
    #: holds the maintenance gate (queuing the backup itself, M8-02).
    maintenance_exempt: ClassVar[bool] = False

    def authorize(self, ctx: CommandContext) -> None:  # noqa: B027 - optional hook
        """Extra authorisation inside the transaction (e.g. profile grants). Raise ``AppError``."""

    def load_pre_state(self, ctx: CommandContext) -> Any:
        """Read the state the change is judged against (before staged writes)."""
        return None

    def check_precondition(self, ctx: CommandContext, pre_state: Any) -> None:  # noqa: B027
        """Revision check: raise ``428 PRECONDITION_REQUIRED`` or ``409 REVISION_CONFLICT``."""

    @abstractmethod
    def execute(self, ctx: CommandContext, pre_state: Any) -> CommandResult:
        """Validate invariants and stage writes (inside a SAVEPOINT). Raise ``AppError`` (422)."""

    def proposal_operation(self, pre_state: Any) -> dict[str, Any]:
        """The operation body a proposal would carry (api-contract §6.2)."""
        return {
            "command": self.name,
            "target_entity_type": None,
            "target_id": None,
            "expected_revision": None,
            "payload": {},
        }


class ProposalFiler(Protocol):
    """Files a proposal for ``review_fallback=proposal`` (M6). Returns the ``202`` result and
    records its own audit entries on ``ctx``; it must not change canonical rows.

    A filer may also define ``accepts(command_name) -> bool``: a command it does not accept
    cannot be proposed, so ``details.proposal`` is ``null`` and ``review_fallback=proposal``
    still answers ``403 REVIEW_REQUIRED`` (api-contract §13.1 P3).
    """

    def file(
        self,
        ctx: CommandContext,
        command: Command,
        decision: ReviewDecision,
        proposal: Mapping[str, Any],
    ) -> CommandResult: ...


class SearchIndexer(Protocol):
    def __call__(self, session: Session, work_ids: Iterable[str]) -> None: ...


@dataclass(frozen=True, slots=True)
class MutationOptions:
    operation: str  # "<METHOD> <route template>", e.g. "PATCH /api/v1/settings"
    request_id: str | None = None
    idempotency_key: str | None = None
    fingerprint: str | None = None
    dry_run: bool = False
    review_fallback: Literal["proposal"] | None = None


@dataclass(frozen=True, slots=True)
class MutationOutcome:
    status: int
    body: Any
    headers: dict[str, str] = field(default_factory=dict)
    replayed: bool = False


def _constraint_error(exc: IntegrityError) -> AppError:
    log.warning("constraint violation in command", extra={"detail": str(exc.orig)[:200]})
    return validation_failed(
        [FieldError(("body",), "constraint_violation", "The change violates a data constraint.")]
    )


class Pipeline:
    def __init__(
        self,
        db: Database,
        *,
        readiness: Readiness | None = None,
        review_policy: ReviewPolicy | None = None,
        proposal_filer: ProposalFiler | None = None,
        search_indexer: SearchIndexer = refresh_works,
        gate: MaintenanceGate | None = None,
    ) -> None:
        self.db = db
        self.readiness = readiness
        #: M8-02: real mutations hold the backup maintenance gate shared (ADR-0007 step 1).
        self.gate = gate
        self.review_policy: ReviewPolicy = review_policy or NeverRequireReview()
        self.proposal_filer = proposal_filer
        self.search_indexer = search_indexer

    # ------------------------------------------------------------------ public API

    def run(self, command: Command, actor: Actor, options: MutationOptions) -> MutationOutcome:
        if self.readiness is not None:
            self.readiness.require_schema()
        if self.gate is None or options.dry_run or command.maintenance_exempt:
            return self._run(command, actor, options)
        # The whole run, file writes and after-commit retirements included, so a backup never
        # sees a row whose file is not written yet or a file retired under its snapshot.
        with self.gate.mutation():
            return self._run(command, actor, options)

    def _run(self, command: Command, actor: Actor, options: MutationOptions) -> MutationOutcome:
        # 2. authorise (scopes need no DB, so they are checked before taking the writer lock)
        check_scopes(actor, command.required_scopes)
        if options.review_fallback == "proposal":
            check_scopes(actor, (Scope.PROPOSALS_WRITE,))
        key_sha = None
        if options.idempotency_key is not None and not options.dry_run:
            idempotency.validate_key(options.idempotency_key)
            if options.fingerprint is None:
                raise ValueError("an idempotency key needs a request fingerprint")
            key_sha = idempotency.hash_key(options.idempotency_key)

        session = self.db.write_session()
        ctx = CommandContext(
            session=session,
            actor=actor,
            request_id=options.request_id,
            dry_run=options.dry_run,
            idempotency_key_sha256=key_sha,
        )
        committed = False
        written: list[Callable[[], None]] = []
        try:
            command.authorize(ctx)
            # 3. idempotency lookup
            if key_sha is not None:
                stored = idempotency.lookup(session, actor, options.operation, key_sha)
                if stored is not None:
                    if stored.fingerprint != options.fingerprint:
                        raise AppError(
                            409,
                            ErrorCode.IDEMPOTENCY_MISMATCH,
                            "This Idempotency-Key was already used for a different request.",
                            details={"original_request_id": stored.request_id},
                            hint="Use a new Idempotency-Key for a different request.",
                        )
                    session.rollback()
                    return self._replay(stored)
            outcome = self._execute(command, ctx, options, key_sha)
            if options.dry_run:
                session.rollback()
                return outcome
            for write, undo in ctx.staged_files:
                write()
                written.append(undo)
            session.commit()
            committed = True
        except IntegrityError as exc:
            session.rollback()
            raise _constraint_error(exc) from exc
        except BaseException:
            session.rollback()
            raise
        finally:
            session.close()
            if not committed:
                for undo in reversed(written):
                    try:
                        undo()
                    except Exception:
                        log.exception("undoing a staged file write failed")
        if committed:
            for callback in ctx.after_commit_callbacks:
                try:
                    callback()
                except Exception:
                    log.exception("after-commit callback failed")
        return outcome

    # ------------------------------------------------------------------ steps 4-9

    def _execute(
        self,
        command: Command,
        ctx: CommandContext,
        options: MutationOptions,
        key_sha: str | None,
    ) -> MutationOutcome:
        session = ctx.session
        pre_state = command.load_pre_state(ctx)
        # 4. revision precondition
        command.check_precondition(ctx, pre_state)
        # 5. domain invariants, writes staged in a SAVEPOINT
        staged = session.begin_nested()
        try:
            result = command.execute(ctx, pre_state)
            session.flush()
        except BaseException:
            if staged.is_active:
                staged.rollback()
            raise
        # 6. review policy on the pre-change state
        operation = command.proposal_operation(pre_state)
        decision = self.review_policy.evaluate(
            ReviewInput(
                command.name,
                ctx.actor,
                pre_state,
                operation,
                options.dry_run,
                tuple(w.code for w in ctx.warnings),
            )
        )
        filed = False
        if decision.requires_review:
            staged.rollback()  # discard the staged canonical writes
            ctx.audit_entries.clear()
            ctx.touched_work_ids.clear()
            # The side effects the command staged belong to the discarded writes: a file written
            # or retired now would describe rows that never commit. A proposal filer may stage
            # its own after this point.
            ctx.staged_files.clear()
            ctx.after_commit_callbacks.clear()
            proposable = self._proposable(command.name)
            proposal = self._proposal_body(decision, operation) if proposable else None
            if options.dry_run:
                return self._dry_run_outcome(result, ctx, decision, proposal)
            if (
                options.review_fallback != "proposal"
                or self.proposal_filer is None
                or proposal is None
            ):
                raise AppError(
                    403,
                    ErrorCode.REVIEW_REQUIRED,
                    "This change needs human review.",
                    details={"reasons": list(decision.reasons), "proposal": proposal},
                    hint=(
                        "POST details.proposal to /api/v1/proposals, or retry with "
                        "?review_fallback=proposal."
                        if proposal is not None
                        else "This change cannot be filed as a proposal; ask a person with "
                        "the capability to make it."
                    ),
                )
            result = self.proposal_filer.file(ctx, command, decision, proposal)
            filed = True
        else:
            staged.commit()  # RELEASE SAVEPOINT
        if options.dry_run:
            # Dry run: no audit, but the FTS step still runs before the rollback (D18).
            self.search_indexer(session, ctx.touched_work_ids)
            return self._dry_run_outcome(result, ctx, decision, None)
        # 7. audit (a no-op commits no mutation, so INV-27 asks for no row)
        if result.mutated:
            if not ctx.audit_entries:
                raise RuntimeError(f"command {command.name} committed no audit entry (INV-27)")
            write_audit_events(
                session,
                ctx.audit_entries,
                actor=ctx.actor,
                command_id=ctx.command_id,
                request_id=ctx.request_id,
                idempotency_key_sha256=key_sha,
                proposal_id=ctx.proposal_id,
                occurred_at=ctx.now,
            )
        elif ctx.audit_entries or ctx.touched_work_ids:
            raise RuntimeError(f"command {command.name} reported a no-op but staged changes")
        # 8. search index (no canonical rows change on the 202 path)
        if not filed and result.mutated:
            self.search_indexer(session, ctx.touched_work_ids)
        body = self._with_warnings(result.body, ctx)
        # 9. idempotency record
        if key_sha is not None and options.fingerprint is not None:
            idempotency.store(
                session,
                actor=ctx.actor,
                operation=options.operation,
                key_sha256=key_sha,
                request_fingerprint=options.fingerprint,
                status=result.status,
                body=body,
                resource_type=result.resource_type,
                resource_id=result.resource_id,
                request_id=ctx.request_id,
            )
        return MutationOutcome(result.status, body, dict(result.headers))

    # ------------------------------------------------------------------ helpers

    def _proposable(self, command_name: str) -> bool:
        accepts = getattr(self.proposal_filer, "accepts", None)
        return True if accepts is None else bool(accepts(command_name))

    @staticmethod
    def _with_warnings(body: dict[str, Any], ctx: CommandContext) -> dict[str, Any]:
        out = dict(body)
        if "warnings" not in out:
            out["warnings"] = [w.as_dict() for w in ctx.warnings]
        return out

    def _dry_run_outcome(
        self,
        result: CommandResult,
        ctx: CommandContext,
        decision: ReviewDecision,
        proposal: dict[str, Any] | None,
    ) -> MutationOutcome:
        body = self._with_warnings(result.body, ctx)
        body["dry_run"] = True
        body["requires_review"] = decision.requires_review
        body["review"] = (
            {"reasons": list(decision.reasons), "proposal": proposal}
            if decision.requires_review
            else None
        )
        return MutationOutcome(200, body, {})

    @staticmethod
    def _proposal_body(decision: ReviewDecision, operation: Mapping[str, Any]) -> dict[str, Any]:
        if decision.proposal is not None:
            return dict(decision.proposal)
        return {
            "rationale": None,
            "confidence_category": decision.confidence_category,
            "evidence": dict(decision.evidence),
            "operations": [dict(operation)],
        }

    @staticmethod
    def _replay(stored: idempotency.StoredResponse) -> MutationOutcome:
        headers = {"Idempotent-Replayed": "true"}
        if stored.status in (201, 202) and stored.resource_type in LOCATION_TEMPLATES:
            headers["Location"] = LOCATION_TEMPLATES[stored.resource_type].format(
                id=stored.resource_id
            )
        return MutationOutcome(stored.status, stored.body, headers, replayed=True)


# --------------------------------------------------------------------------- app registration


def get_pipeline(app: Any) -> Pipeline:
    pipeline: Pipeline = app.state.pipeline
    return pipeline


def set_review_policy(app: FastAPI, policy: ReviewPolicy) -> None:
    get_pipeline(app).review_policy = policy


def set_proposal_filer(app: FastAPI, filer: ProposalFiler) -> None:
    get_pipeline(app).proposal_filer = filer
