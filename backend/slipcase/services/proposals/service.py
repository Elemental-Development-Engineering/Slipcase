"""Proposals: filing, direct submission, decisions and views (ADR-0006 §5-§7, api-contract §13).

Every write here is a pipeline :class:`Command`, so it gets the normal authorise →
idempotency → precondition → invariants → audit → search → idempotency-record order:

* :class:`ProposalFiler` files the ``202`` proposal of ``?review_fallback=proposal`` after the
  pipeline has validated the command and rolled its staged writes back;
* :class:`SubmitProposal` (``POST /proposals``) validates each operation as the submitter would
  run it (inside a SAVEPOINT that is always rolled back), then stores the proposal;
* :class:`ApproveProposal` re-runs every operation through its real command **as the reviewer**,
  after the self-approval, submitter-active and base-revision checks, and records the decision in
  the same transaction; :class:`RejectProposal` and :class:`WithdrawProposal` only decide.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from slipcase.config import Settings
from slipcase.db.models import AgentToken, Proposal, ProposalOperation, User
from slipcase.domain.agent_tokens import TokenStatus, evaluate_token_status
from slipcase.domain.catalog_review import REVIEW_REASONS
from slipcase.domain.clock import new_id, parse_timestamp
from slipcase.domain.identifier_rules import IdentifierRejected, prepare_identifier
from slipcase.domain.proposals import PROPOSAL_STATE_MACHINE, ProposalStatus
from slipcase.domain.review import ReviewDecision, ReviewInput, ReviewPolicy
from slipcase.errors import AppError, ErrorCode, FieldError, validation_failed
from slipcase.schemas.proposals import (
    EditedValue,
    OperationResolution,
    ProposalApprove,
    ProposalCreate,
    ProposalEvidence,
    ProposalQuery,
    ProposalReject,
    ProposalWithdraw,
)
from slipcase.security.actor import (
    Actor,
    ActorKind,
    Role,
    Scope,
    check_scopes,
    insufficient_scope,
    role_capabilities,
)
from slipcase.services.audit import AuditEntry
from slipcase.services.catalog import children, detail, views
from slipcase.services.catalog.commands import check_revision, expected_revision, not_found
from slipcase.services.catalog.identifiers import AttachIdentifier
from slipcase.services.catalog.views import UiLinks
from slipcase.services.pipeline import Command, CommandContext, CommandResult
from slipcase.services.proposals.registry import (
    OPERATION_SPECS,
    REVISIONED,
    Loc,
    Operation,
    base_references,
    build_command,
    current_revision,
    operation_diff,
)

__all__ = [
    "ApproveProposal",
    "ProposalFiler",
    "RejectProposal",
    "SubmitProposal",
    "WithdrawProposal",
    "get_proposal",
    "list_proposals",
    "submission_scope_check",
]

#: Scopes ``proposals:write`` stands in for at submission when the sponsor holds them (P4).
PROPOSABLE_WITH_SPONSOR: frozenset[str] = frozenset({Scope.CATALOG_WRITE.value})


# --------------------------------------------------------------------------- helpers


def submission_scope_check(actor: Actor, scopes: Iterable[Scope | str]) -> None:
    """The submitter's scopes for one operation (api-contract §13.1 P4)."""
    for scope in scopes:
        name = str(scope)
        if actor.has_scope(name):
            continue
        if (
            name in PROPOSABLE_WITH_SPONSOR
            and actor.kind is ActorKind.AGENT
            and actor.role is not None
            and name in role_capabilities(actor.role)
        ):
            continue
        raise insufficient_scope(actor, name)


def _loads(value: str | None, default: Any) -> Any:
    return json.loads(value) if value else default


def _dumps(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)


def _annotate(exc: AppError, seq: int) -> AppError:
    """Add ``operation_seq`` and point body locations into ``operations[i].payload``."""
    exc.details.setdefault("operation_seq", seq)
    prefix: list[str | int] = ["body", "operations", seq - 1]
    for error in exc.details.get("errors", []) if isinstance(exc.details, dict) else []:
        loc = list(error.get("loc", []))
        if loc[:3] == prefix:
            continue
        if loc[:1] == ["body"]:
            error["loc"] = [*prefix, "payload", *loc[1:]]
        elif loc[:1] == ["header"]:
            error["loc"] = [*prefix, "expected_revision"]
    return exc


def _user_ref(session: Session, user_id: str | None) -> dict[str, str] | None:
    if user_id is None:
        return None
    username = session.execute(select(User.username).where(User.id == user_id)).scalar_one_or_none()
    label = f"user:{username}" if username else f"user:{user_id}"
    return {"kind": "user", "id": user_id, "label": label}


def _entity_view(session: Session, links: UiLinks, entity_type: str, entity_id: str) -> Any:
    if entity_type == "work":
        return detail.work_detail(session, links, entity_id)
    if entity_type == "release":
        return detail.release_detail(session, links, entity_id)
    if entity_type == "holding":
        return detail.holding_view(session, links, entity_id)
    return None


def _is_submitter(actor: Actor, row: Proposal) -> bool:
    return row.submitter_actor_kind == actor.kind.value and row.submitter_actor_id == actor.id


def _is_reviewer(actor: Actor) -> bool:
    return actor.kind is ActorKind.USER and actor.has_scope(Scope.PROPOSALS_APPROVE)


def _can_see(actor: Actor, row: Proposal) -> bool:
    return actor.has_scope(Scope.PROPOSALS_APPROVE) or _is_submitter(actor, row)


def _can_decide(actor: Actor, row: Proposal) -> bool:
    if row.status != ProposalStatus.PENDING or not _is_reviewer(actor):
        return False
    return not _is_submitter(actor, row) or actor.role is Role.ADMIN


def _reasons_in_order(reasons: Iterable[str]) -> list[str]:
    seen = set(reasons)
    known = [r for r in REVIEW_REASONS if r in seen]
    return known + sorted(seen - set(known))


def _context(session: Session, actor: Actor) -> CommandContext:
    return CommandContext(
        session=session, actor=actor, request_id=None, dry_run=True, idempotency_key_sha256=None
    )


def _require_reader(actor: Actor) -> None:
    if not (actor.has_scope(Scope.PROPOSALS_WRITE) or actor.has_scope(Scope.PROPOSALS_APPROVE)):
        raise insufficient_scope(actor, Scope.PROPOSALS_WRITE.value)


def _get_row(session: Session, proposal_id: str) -> Proposal:
    row = session.get(Proposal, proposal_id)
    if row is None:
        raise not_found("proposal", proposal_id)
    return row


def _operations(session: Session, proposal_id: str) -> list[ProposalOperation]:
    return list(
        session.scalars(
            select(ProposalOperation)
            .where(ProposalOperation.proposal_id == proposal_id)
            .order_by(ProposalOperation.seq)
        )
    )


def _stored_operation(row: ProposalOperation) -> Operation:
    return Operation(
        command=row.command,
        target_entity_type=row.target_entity_type,
        target_id=row.target_id,
        expected_revision=row.expected_revision,
        payload=dict(_loads(row.payload, {})),
    )


# --------------------------------------------------------------------------- running operations


@dataclass(slots=True)
class OperationRun:
    op: Operation
    diff: list[dict[str, Any]]
    base_revisions: list[dict[str, Any]]
    result: CommandResult
    reasons: tuple[str, ...]


BaseKey = tuple[str, str]


@dataclass(slots=True)
class PreProposal:
    """What the operations rely on, read before any of them is staged (api-contract §13.1 P5).

    ``revisions`` holds each base entity once, at its revision before the proposal; an
    operation's own ``expected_revision`` stays as sent (a later operation on the same entity
    names the revision the earlier ones leave). ``pre_states`` are each operation's pre-change
    state against that same state, for the diff's ``original``."""

    revisions: dict[BaseKey, int]
    pre_states: list[Any]


def read_pre_proposal(
    ctx: CommandContext, settings: Settings, ops: Sequence[Operation]
) -> PreProposal:
    revisions: dict[BaseKey, int] = {}
    pre_states: list[Any] = []
    for op in ops:
        pre: Any = None
        # A failure here is raised again, with its location, by the operation's real run.
        with contextlib.suppress(AppError):
            pre = build_command(settings, op, ("body",)).load_pre_state(ctx)
        pre_states.append(pre)
        for key in base_references(op, pre):
            if key not in revisions and (rev := current_revision(ctx.session, *key)) is not None:
                revisions[key] = rev
    return PreProposal(revisions, pre_states)


def _target_key(op: Operation | ProposalOperation, refs: Sequence[BaseKey]) -> BaseKey | None:
    """The base an operation's ``expected_revision`` is about: its target, or an identifier's
    owner (``base_references`` lists it first); ``None`` for a create."""
    return refs[0] if op.target_id is not None and refs else None


def proposal_bases(rows: Iterable[ProposalOperation]) -> dict[BaseKey, tuple[int, int]]:
    """Each base entity of a stored proposal once: ``{(type, id): (revision, first seq)}``, the
    revision from the first operation that names it (its revision before the proposal)."""
    bases: dict[BaseKey, tuple[int, int]] = {}
    for row in rows:
        for item in _loads(row.base_revisions, []):
            bases.setdefault((item["entity_type"], item["id"]), (int(item["revision"]), row.seq))
    return bases


def _conflict(
    ctx: CommandContext,
    links: UiLinks,
    seq: int,
    entity_type: str,
    entity_id: str,
    expected: int,
    current: int | None,
) -> AppError:
    return AppError(
        409,
        ErrorCode.REVISION_CONFLICT,
        f"The {entity_type} this proposal relies on was modified after it was filed.",
        details={
            "operation_seq": seq,
            "entity_type": entity_type,
            "entity_id": entity_id,
            "expected_revision": expected,
            "current_revision": current,
            "current": _entity_view(ctx.session, links, entity_type, entity_id),
        },
        hint=(
            "Reload the proposal and check what changed, then approve again naming the "
            "revisions you saw in seen_revisions, or reject the proposal."
        ),
    )


def run_operation(
    ctx: CommandContext,
    settings: Settings,
    links: UiLinks,
    op: Operation,
    seq: int,
    *,
    submitting: bool,
    policy: ReviewPolicy | None = None,
    before: PreProposal | None = None,
) -> OperationRun:
    """Run one operation's real command in ``ctx`` (its writes are staged in the caller's
    transaction). ``submitting`` applies the submitter's scope rule (P4), else the actor needs
    every scope; ``before`` (from :func:`read_pre_proposal`) supplies the base revisions and the
    diff's ``original`` as they were before any operation was staged."""
    loc: Loc = ("body", "operations", seq - 1)
    try:
        command = build_command(settings, op, loc)
        if submitting:
            submission_scope_check(ctx.actor, command.required_scopes)
        else:
            check_scopes(ctx.actor, command.required_scopes)
        command.authorize(ctx)
        pre_state = command.load_pre_state(ctx)
        base_revisions = []
        for key in base_references(op, pre_state):
            rev = before.revisions.get(key) if before is not None else None
            if rev is None:
                rev = current_revision(ctx.session, *key)
            if rev is not None:
                base_revisions.append({"entity_type": key[0], "id": key[1], "revision": rev})
        earlier = before.pre_states[seq - 1] if before is not None else None
        diff = operation_diff(op, pre_state, earlier)
        command.check_precondition(ctx, pre_state)
        first_warning = len(ctx.warnings)
        result = command.execute(ctx, pre_state)
        ctx.session.flush()
    except AppError as exc:
        raise _annotate(exc, seq) from None
    reasons: tuple[str, ...] = ()
    if policy is not None:
        decision = policy.evaluate(
            ReviewInput(
                command.name,
                ctx.actor,
                pre_state,
                command.proposal_operation(pre_state),
                ctx.dry_run,
                tuple(w.code for w in ctx.warnings[first_warning:]),
            )
        )
        reasons = decision.reasons if decision.requires_review else ()
    return OperationRun(op, diff, base_revisions, result, reasons)


def _discard_staged(ctx: CommandContext) -> None:
    ctx.audit_entries.clear()
    ctx.touched_work_ids.clear()
    ctx.staged_files.clear()
    ctx.after_commit_callbacks.clear()


def _insert_proposal(
    ctx: CommandContext,
    *,
    origin: str,
    rationale: str | None,
    confidence: str | None,
    evidence: Mapping[str, Any],
    reasons: Sequence[str],
    runs: Sequence[tuple[Operation, list[dict[str, Any]], list[dict[str, Any]]]],
) -> Proposal:
    actor = ctx.actor
    if actor.kind not in (ActorKind.USER, ActorKind.AGENT):
        raise insufficient_scope(actor, Scope.PROPOSALS_WRITE.value)
    row = Proposal(
        id=new_id(),
        status=ProposalStatus.PENDING,
        origin=origin,
        submitter_actor_kind=actor.kind.value,
        submitter_actor_id=actor.id,
        submitter_label=actor.label,
        sponsor_user_id=actor.sponsor_user_id if actor.kind is ActorKind.AGENT else None,
        rationale=rationale,
        confidence_category=confidence,
        evidence=_dumps(dict(evidence)),
        review_reasons=_dumps(list(reasons)),
        break_glass=0,
        modified_by_reviewer=0,
        source_request_id=ctx.request_id,
        revision=1,
        created_at=ctx.now,
        updated_at=ctx.now,
    )
    ctx.session.add(row)
    ctx.session.flush()
    _insert_operations(ctx, row.id, runs)
    ctx.proposal_id = row.id
    commands = [op.command for op, _, _ in runs]
    ctx.audit(
        AuditEntry(
            action="proposal.submitted",
            entity_type="proposal",
            entity_id=row.id,
            summary=f"Proposal filed ({origin}): {', '.join(commands)}"[:500],
            after={
                "origin": origin,
                "commands": commands,
                "review_reasons": list(reasons),
                "operations": [op.as_dict() for op, _, _ in runs],
            },
        )
    )
    return row


def _insert_operations(
    ctx: CommandContext,
    proposal_id: str,
    runs: Sequence[tuple[Operation, list[dict[str, Any]], list[dict[str, Any]]]],
) -> None:
    for index, (op, diff, base) in enumerate(runs):
        ctx.session.add(
            ProposalOperation(
                id=new_id(),
                proposal_id=proposal_id,
                seq=index + 1,
                command=op.command,
                target_entity_type=op.target_entity_type,
                target_id=op.target_id,
                expected_revision=op.expected_revision,
                payload=_dumps(op.payload),
                diff=_dumps(diff),
                base_revisions=_dumps(base),
                created_at=ctx.now,
            )
        )
    ctx.session.flush()


def _evidence(value: Any) -> dict[str, Any]:
    """Normalised evidence (P12); anything that does not fit the schema is dropped."""
    try:
        return ProposalEvidence.model_validate(value or {}).model_dump(mode="json")
    except ValueError:
        return ProposalEvidence().model_dump(mode="json")


# --------------------------------------------------------------------------- review fallback


class ProposalFiler:
    """The pipeline's ``review_fallback=proposal`` filer (api-contract §6.2, §13.4)."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def accepts(self, command_name: str) -> bool:
        return command_name in OPERATION_SPECS

    def file(
        self,
        ctx: CommandContext,
        command: Command,
        decision: ReviewDecision,
        proposal: Mapping[str, Any],
    ) -> CommandResult:
        op = Operation.from_mapping(proposal["operations"][0])
        # The staged writes are rolled back: rebuild the command from the stored operation (so
        # approval can) and read the pre-change state again for the diff and base revisions.
        rebuilt = build_command(self.settings, op, ("body",))
        pre_state = rebuilt.load_pre_state(ctx)
        base = [
            {"entity_type": t, "id": i, "revision": rev}
            for t, i in base_references(op, pre_state)
            if (rev := current_revision(ctx.session, t, i)) is not None
        ]
        row = _insert_proposal(
            ctx,
            origin="REVIEW_FALLBACK",
            rationale=proposal.get("rationale"),
            confidence=proposal.get("confidence_category"),
            evidence=_evidence(proposal.get("evidence")),
            reasons=list(decision.reasons),
            runs=[(op, operation_diff(op, pre_state), base)],
        )
        links = views.links_for(ctx.session, self.settings)
        body = {
            "proposal_id": row.id,
            "status": ProposalStatus.PENDING,
            "origin": "REVIEW_FALLBACK",
            "reasons": list(decision.reasons),
            "ui_url": links.review(row.id),
            "warnings": [w.as_dict() for w in ctx.warnings],
        }
        return CommandResult(
            body=body,
            status=202,
            resource_type="proposal",
            resource_id=row.id,
            headers={"Location": f"/api/v1/proposals/{row.id}"},
        )


# --------------------------------------------------------------------------- commands


class _ProposalCommand(Command):
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._links: UiLinks | None = None

    def links(self, ctx: CommandContext) -> UiLinks:
        if self._links is None:
            self._links = views.links_for(ctx.session, self.settings)
        return self._links

    def _result(self, ctx: CommandContext, row: Proposal, status: int = 200) -> CommandResult:
        body = proposal_view(ctx.session, self.settings, self.links(ctx), ctx.actor, row)
        headers = {"Location": f"/api/v1/proposals/{row.id}"} if status == 201 else {}
        return CommandResult(
            body=body,
            status=status,
            resource_type="proposal",
            resource_id=row.id,
            headers=headers,
        )


class SubmitProposal(_ProposalCommand):
    """``POST /api/v1/proposals`` (api-contract §13.4)."""

    name: ClassVar[str] = "SubmitProposal"
    required_scopes: ClassVar[tuple[Scope | str, ...]] = (Scope.PROPOSALS_WRITE,)

    def __init__(self, settings: Settings, body: ProposalCreate, policy: ReviewPolicy) -> None:
        super().__init__(settings)
        self.body = body
        self.policy = policy

    def execute(self, ctx: CommandContext, pre_state: Any) -> CommandResult:
        links = self.links(ctx)
        staged = ctx.session.begin_nested()
        runs: list[OperationRun] = []
        ops = [Operation.from_mapping(i.model_dump(mode="json")) for i in self.body.operations]
        try:
            before = read_pre_proposal(ctx, self.settings, ops)
            for index, op in enumerate(ops):
                runs.append(
                    run_operation(
                        ctx,
                        self.settings,
                        links,
                        op,
                        index + 1,
                        submitting=True,
                        policy=self.policy,
                        before=before,
                    )
                )
        finally:
            staged.rollback()  # validation only: the operations are applied at approval
            _discard_staged(ctx)
        reasons = _reasons_in_order(r for run in runs for r in run.reasons)
        row = _insert_proposal(
            ctx,
            origin="DIRECT",
            rationale=self.body.rationale,
            confidence=self.body.confidence_category,
            evidence=self.body.evidence.model_dump(mode="json"),
            reasons=reasons,
            runs=[(run.op, run.diff, run.base_revisions) for run in runs],
        )
        return self._result(ctx, row, 201)


@dataclass(frozen=True, slots=True)
class DecisionPreState:
    proposal_id: str
    revision: int


class _Decision(_ProposalCommand):
    """Shared load/precondition of approve, reject and withdraw."""

    verb: ClassVar[str]

    def __init__(
        self,
        settings: Settings,
        proposal_id: str,
        expected: int | None,
        if_match: str | None,
    ) -> None:
        super().__init__(settings)
        self.proposal_id = proposal_id
        self.body_expected = expected
        self.if_match = if_match

    def visible(self, actor: Actor, row: Proposal) -> bool:
        return _can_see(actor, row)

    def load_pre_state(self, ctx: CommandContext) -> DecisionPreState:
        row = _get_row(ctx.session, self.proposal_id)
        if not self.visible(ctx.actor, row):
            raise not_found("proposal", self.proposal_id)
        # A decided proposal is 409 for everyone who can see it, before who-may-decide: the
        # submitter re-approving their own decided proposal learns it is decided (R1-16).
        if row.status != ProposalStatus.PENDING:
            raise AppError(
                409,
                ErrorCode.PROPOSAL_NOT_PENDING,
                f"The proposal is {row.status.lower()}; only a pending proposal can be "
                f"{self.verb}.",
                details={"status": row.status},
                hint="GET the proposal to see its decision.",
            )
        self.check_actor(ctx, row)
        return DecisionPreState(row.id, row.revision)

    def check_actor(self, ctx: CommandContext, row: Proposal) -> None:
        """Who may decide (raise ``AppError``)."""

    def check_precondition(self, ctx: CommandContext, pre_state: DecisionPreState) -> None:
        expected = expected_revision(self.if_match, self.body_expected)
        check_revision(
            "proposal",
            expected,
            pre_state.revision,
            lambda: proposal_view(
                ctx.session,
                self.settings,
                self.links(ctx),
                ctx.actor,
                _get_row(ctx.session, self.proposal_id),
            ),
            required=False,
        )

    def _decide(
        self,
        ctx: CommandContext,
        row: Proposal,
        status: ProposalStatus,
        note: str | None,
        *,
        reviewer: bool,
    ) -> None:
        row.status = PROPOSAL_STATE_MACHINE.assert_transition(ProposalStatus(row.status), status)
        row.review_note = note
        if reviewer:
            row.reviewer_user_id = ctx.actor.id
            row.reviewed_at = ctx.now
        else:
            row.withdrawn_at = ctx.now
        row.revision = row.revision + 1
        row.updated_at = ctx.now
        ctx.proposal_id = row.id


def _self_decision(actor: Actor, row: Proposal) -> AppError:
    return AppError(
        403,
        ErrorCode.SELF_APPROVAL_FORBIDDEN,
        "You submitted this proposal; another reviewer must decide it.",
        details={"proposal_id": row.id},
        hint="Withdraw it instead, or ask another reviewer.",
    )


def _reviewer_only(actor: Actor) -> None:
    if actor.kind is not ActorKind.USER:
        # Tokens never hold proposals:approve (ADR-0006 §3); a system actor never reviews.
        raise insufficient_scope(actor, Scope.PROPOSALS_APPROVE.value)


def submitter_inactive_reason(session: Session, row: Proposal, now: str) -> str | None:
    """Why the submitter can no longer stand behind the proposal (ADR-0006 §6), else None."""
    if row.submitter_actor_kind == "agent":
        pair = session.execute(
            select(AgentToken, User)
            .join(User, User.id == AgentToken.sponsor_user_id)
            .where(AgentToken.id == row.submitter_actor_id)
        ).one_or_none()
        if pair is None:
            return "revoked"
        status = evaluate_token_status(pair[0], pair[1], parse_timestamp(now))
        return None if status is TokenStatus.ACTIVE else status.value.lower()
    active = session.execute(
        select(User.is_active).where(User.id == row.submitter_actor_id)
    ).scalar_one_or_none()
    return None if active else "user_disabled"


#: Merge-patch commands: a field kept ``"current"`` is simply not sent.
UPDATE_COMMANDS: frozenset[str] = frozenset({"UpdateWork", "UpdateRelease", "UpdateHolding"})


@dataclass(frozen=True, slots=True)
class OperationPlan:
    """A filed operation after the reviewer's resolutions: its payload, or why it is skipped."""

    seq: int
    op: Operation
    skip: str | None


def _resolution_errors(
    filed: Mapping[int, Operation], body: ProposalApprove
) -> tuple[dict[int, OperationResolution], list[FieldError]]:
    chosen: dict[int, OperationResolution] = {}
    errors: list[FieldError] = []
    for index, res in enumerate(body.resolutions):
        loc: Loc = ("body", "resolutions", index)
        op = filed.get(res.seq)
        if op is None:
            errors.append(
                FieldError((*loc, "seq"), "unknown_operation", f"No operation {res.seq}.")
            )
            continue
        if res.seq in chosen:
            message = f"Operation {res.seq} is named twice."
            errors.append(FieldError((*loc, "seq"), "duplicate_operation", message))
            continue
        chosen[res.seq] = res
        for key, choice in res.fields.items():
            if key not in op.payload:
                message = f"Operation {res.seq} does not set {key!r}."
                errors.append(FieldError((*loc, "fields", key), "unknown_field", message))
            elif choice == "current" and op.command not in UPDATE_COMMANDS:
                message = f"{op.command} has no current value to keep; skip the operation instead."
                errors.append(
                    FieldError((*loc, "fields", key), "resolution_not_applicable", message)
                )
    return chosen, errors


def resolve_operations(
    rows: Sequence[ProposalOperation], ops: Sequence[Operation], body: ProposalApprove
) -> tuple[list[OperationPlan], bool]:
    """Apply ``body.resolutions`` to the filed operations (api-contract §13.5): ``"current"``
    leaves a field out, ``{"edited": v}`` replaces its value, ``skip`` leaves the operation out.
    ``422`` for a resolution naming no operation or payload field of the proposal, or
    ``"current"`` on an operation that is not an update; ``422 nothing_to_apply`` when the
    reviewer's choices leave nothing. Returns the plans and whether the reviewer changed
    anything."""
    chosen, errors = _resolution_errors(
        {row.seq: op for row, op in zip(rows, ops, strict=True)}, body
    )
    if errors:
        raise validation_failed(errors, reason=errors[0].code)
    plans: list[OperationPlan] = []
    modified = False
    for row, op in zip(rows, ops, strict=True):
        res = chosen.get(row.seq)
        if res is None:
            plans.append(OperationPlan(row.seq, op, None))
            continue
        if res.skip:
            modified = True
            plans.append(OperationPlan(row.seq, op, "SKIPPED_BY_REVIEWER"))
            continue
        payload = dict(op.payload)
        for key, choice in res.fields.items():
            if choice == "current":
                del payload[key]
                modified = True
            elif isinstance(choice, EditedValue):
                modified = modified or _dumps(choice.edited) != _dumps(op.payload[key])
                payload[key] = choice.edited
        kept = op.command in UPDATE_COMMANDS and not payload
        resolved = dataclasses.replace(op, payload=payload)
        plans.append(OperationPlan(row.seq, resolved, "KEPT_CURRENT" if kept else None))
    if plans and all(p.skip is not None for p in plans):
        raise validation_failed(
            [
                FieldError(
                    ("body", "resolutions"),
                    "nothing_to_apply",
                    "Every operation is skipped or kept as it is; reject the proposal instead.",
                )
            ],
            reason="nothing_to_apply",
        )
    return plans, modified


class ApproveProposal(_Decision):
    """``POST /api/v1/proposals/{id}/approve`` (api-contract §6.3, §13.5)."""

    name: ClassVar[str] = "ApproveProposal"
    verb: ClassVar[str] = "approved"
    required_scopes: ClassVar[tuple[Scope | str, ...]] = (Scope.PROPOSALS_APPROVE,)

    def __init__(
        self, settings: Settings, proposal_id: str, body: ProposalApprove, if_match: str | None
    ) -> None:
        super().__init__(settings, proposal_id, body.expected_revision, if_match)
        self.body = body

    def authorize(self, ctx: CommandContext) -> None:
        _reviewer_only(ctx.actor)

    def check_actor(self, ctx: CommandContext, row: Proposal) -> None:
        actor = ctx.actor
        own = _is_submitter(actor, row)
        if self.body.break_glass:
            if actor.role is not Role.ADMIN or not own:
                raise validation_failed(
                    [
                        FieldError(
                            ("body", "break_glass"),
                            "break_glass_not_allowed",
                            "break_glass is only for an admin approving their own proposal.",
                        )
                    ],
                    reason="break_glass_not_allowed",
                )
            if not (self.body.note or "").strip():
                raise validation_failed(
                    [
                        FieldError(
                            ("body", "note"),
                            "break_glass_requires_note",
                            "Approving your own proposal needs a note saying why.",
                        )
                    ],
                    reason="break_glass_requires_note",
                )
        elif own:
            raise _self_decision(actor, row)

    def execute(self, ctx: CommandContext, pre_state: DecisionPreState) -> CommandResult:
        session = ctx.session
        row = _get_row(session, pre_state.proposal_id)
        reason = submitter_inactive_reason(session, row, ctx.now)
        if reason is not None:
            raise AppError(
                409,
                ErrorCode.PROPOSAL_SUBMITTER_INACTIVE,
                "The submitter of this proposal is no longer active.",
                details={"proposal_id": row.id, "reason": reason},
                hint="Reject the proposal, or make the change yourself.",
            )
        links = self.links(ctx)
        stored = _operations(session, row.id)
        filed_ops = [_stored_operation(op) for op in stored]
        plans, modified = resolve_operations(stored, filed_ops, self.body)
        ctx.proposal_id = row.id
        # Never re-base silently (P5, R1-15): before anything is applied, every base is where the
        # reviewer saw it. A base that moved since filing counts only when it is named in
        # seen_revisions at its revision now, and naming it is the acknowledgement.
        seen: dict[BaseKey, int] = {
            (s.entity_type, s.id): s.revision for s in self.body.seen_revisions
        }
        for (entity_type, entity_id), (revision, seq) in proposal_bases(stored).items():
            want = seen.get((entity_type, entity_id), revision)
            current = current_revision(session, entity_type, entity_id)
            if current != want:
                raise _conflict(ctx, links, seq, entity_type, entity_id, want, current)
        applied: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        for op_row, plan in zip(stored, plans, strict=True):
            outcome = (
                {"seq": plan.seq, "reason": plan.skip}
                if plan.skip is not None
                else self._apply(ctx, links, plan)
            )
            (skipped if "reason" in outcome else applied).append(outcome)
            op_row.result = _dumps(outcome)
        resolutions = [r.model_dump(mode="json") for r in self.body.resolutions]
        seen_revisions = [s.model_dump(mode="json") for s in self.body.seen_revisions]
        self._decide(ctx, row, ProposalStatus.APPROVED, self.body.note, reviewer=True)
        row.break_glass = 1 if self.body.break_glass else 0
        row.modified_by_reviewer = 1 if modified else 0
        row.applied_result = _dumps(
            {"operations": applied, "skipped": skipped, "resolutions": resolutions}
        )
        session.flush()
        after: dict[str, Any] = {
            "status": ProposalStatus.APPROVED,
            "break_glass": self.body.break_glass,
            "modified_by_reviewer": modified,
            "resolutions": resolutions,
            "seen_revisions": seen_revisions,
            "operations": applied,
            "skipped": skipped,
        }
        summary = "Proposal approved" + (" with changes" if modified else "")
        if skipped:
            summary += f" ({len(skipped)} of {len(plans)} skipped)"
        if self.body.break_glass:
            summary += " (break-glass self-approval)"
        ctx.audit(
            AuditEntry(
                action="proposal.approved",
                entity_type="proposal",
                entity_id=row.id,
                summary=f"{summary}; submitted by {row.submitter_label}",
                before={"status": ProposalStatus.PENDING},
                after=after,
            )
        )
        return self._result(ctx, row)

    def _apply(self, ctx: CommandContext, links: UiLinks, plan: OperationPlan) -> dict[str, Any]:
        """Apply one resolved operation against the record as it is now, inside the approval
        transaction (so after the earlier operations): the live revision is its
        ``expected_revision``, fields the record already has are left out, and an operation that
        is already true is skipped. Returns its applied or skipped entry (§13.5)."""
        op, seq = plan.op, plan.seq
        session = ctx.session
        # R4-05: the reviewer must be allowed to run the operation before anything decides it
        # is a skip (ALREADY_DELETED, NO_CHANGE), so a skip never reports on an operation the
        # reviewer could not have performed. run_operation repeats the check for applied ones.
        try:
            reviewer_command = build_command(self.settings, op, ("body", "operations", seq - 1))
            check_scopes(ctx.actor, reviewer_command.required_scopes)
            reviewer_command.authorize(ctx)
        except AppError as exc:
            raise _annotate(exc, seq) from None
        if op.target_id is not None:
            if op.command == "DeleteIdentifier":
                identifier = detail.identifier_by_id(session, op.target_id)
                if identifier is None:
                    return {"seq": seq, "reason": "ALREADY_DELETED"}
                owner = (
                    ("work", identifier.work_id)
                    if identifier.work_id is not None
                    else ("release", identifier.release_id)
                )
                live = current_revision(session, *owner)
            else:
                live = current_revision(session, str(op.target_entity_type), op.target_id)
            # A target that is gone fails in its real command (404, with operation_seq).
            op = dataclasses.replace(op, expected_revision=live or op.expected_revision)
        if op.command in UPDATE_COMMANDS:
            try:
                command = build_command(self.settings, op, ("body", "operations", seq - 1))
                changed = command.load_pre_state(ctx).catalog_change.changed_fields
            except AppError as exc:
                raise _annotate(exc, seq) from None
            if not changed:
                return {"seq": seq, "reason": "NO_CHANGE"}
            op = dataclasses.replace(
                op, payload={k: v for k, v in op.payload.items() if k in changed}
            )
        run = run_operation(ctx, self.settings, links, op, seq, submitting=False)
        if not run.result.mutated:
            reason = "ALREADY_ATTACHED" if op.command == "AttachIdentifier" else "NO_CHANGE"
            return {"seq": seq, "reason": reason}
        return {
            "seq": seq,
            "status": run.result.status,
            "resource_type": run.result.resource_type,
            "resource_id": run.result.resource_id,
            "expected_revision": op.expected_revision,
            "payload": op.payload,
        }


class RejectProposal(_Decision):
    """``POST /api/v1/proposals/{id}/reject`` (api-contract §13.5)."""

    name: ClassVar[str] = "RejectProposal"
    verb: ClassVar[str] = "rejected"
    required_scopes: ClassVar[tuple[Scope | str, ...]] = (Scope.PROPOSALS_APPROVE,)

    def __init__(
        self, settings: Settings, proposal_id: str, body: ProposalReject, if_match: str | None
    ) -> None:
        super().__init__(settings, proposal_id, body.expected_revision, if_match)
        self.body = body

    def authorize(self, ctx: CommandContext) -> None:
        _reviewer_only(ctx.actor)

    def check_actor(self, ctx: CommandContext, row: Proposal) -> None:
        if _is_submitter(ctx.actor, row):
            raise _self_decision(ctx.actor, row)

    def execute(self, ctx: CommandContext, pre_state: DecisionPreState) -> CommandResult:
        row = _get_row(ctx.session, pre_state.proposal_id)
        self._decide(ctx, row, ProposalStatus.REJECTED, self.body.note, reviewer=True)
        ctx.session.flush()
        ctx.audit(
            AuditEntry(
                action="proposal.rejected",
                entity_type="proposal",
                entity_id=row.id,
                summary=f"Proposal rejected; submitted by {row.submitter_label}",
                before={"status": ProposalStatus.PENDING},
                after={"status": ProposalStatus.REJECTED, "note": self.body.note},
            )
        )
        return self._result(ctx, row)


class WithdrawProposal(_Decision):
    """``POST /api/v1/proposals/{id}/withdraw`` (the submitter only; api-contract §13.5)."""

    name: ClassVar[str] = "WithdrawProposal"
    verb: ClassVar[str] = "withdrawn"
    #: Only a submitter can withdraw, and submitting needs ``proposals:write``.
    required_scopes: ClassVar[tuple[Scope | str, ...]] = (Scope.PROPOSALS_WRITE,)

    def __init__(
        self, settings: Settings, proposal_id: str, body: ProposalWithdraw, if_match: str | None
    ) -> None:
        super().__init__(settings, proposal_id, body.expected_revision, if_match)
        self.body = body

    def check_actor(self, ctx: CommandContext, row: Proposal) -> None:
        if not _is_submitter(ctx.actor, row):
            raise AppError(
                403,
                ErrorCode.INSUFFICIENT_SCOPE,
                "Only the submitter can withdraw a proposal.",
                details={
                    "required_scope": "submitter",
                    "effective_scopes": sorted(ctx.actor.scopes),
                },
                hint="Reject it instead if you are a reviewer.",
            )

    def execute(self, ctx: CommandContext, pre_state: DecisionPreState) -> CommandResult:
        row = _get_row(ctx.session, pre_state.proposal_id)
        self._decide(ctx, row, ProposalStatus.WITHDRAWN, self.body.note, reviewer=False)
        ctx.session.flush()
        ctx.audit(
            AuditEntry(
                action="proposal.withdrawn",
                entity_type="proposal",
                entity_id=row.id,
                summary="Proposal withdrawn by its submitter",
                before={"status": ProposalStatus.PENDING},
                after={"status": ProposalStatus.WITHDRAWN, "note": self.body.note},
            )
        )
        return self._result(ctx, row)


# --------------------------------------------------------------------------- views


@dataclass(frozen=True, slots=True)
class _Now:
    """An operation's fields as the record has them now, and whether it already holds them all."""

    values: dict[str, Any] | None
    already: bool


def _attached_now(session: Session, command: AttachIdentifier) -> bool:
    """The identifier ``command`` would attach is already on its owner (attaching is a no-op)."""
    try:
        prepared = prepare_identifier(children.to_domain(command.request), command.owner_kind)
    except IdentifierRejected:
        return False
    return (
        children.same_owner_row(session, prepared, command.owner_kind, command.owner_id) is not None
    )


def _current_values(session: Session, settings: Settings, actor: Actor, op: Operation) -> _Now:
    """Current values of the fields an update or identifier change would change (``values``
    ``None``: unknown), and whether the record already has them (R3-02): every field of an
    update equal (as the command compares them), the identifier of an attach on its owner (its
    ``current`` is then the proposed identifier), the identifier of a delete gone."""
    spec = OPERATION_SPECS.get(op.command)
    if spec is None or spec.is_create:
        return _Now(None, False)
    gone = op.target_id is not None and detail.identifier_by_id(session, op.target_id) is None
    if op.command == "DeleteIdentifier" and gone:
        return _Now({"identifier": None}, True)
    try:
        command = build_command(settings, op, ("body",))
        pre_state = command.load_pre_state(_context(session, actor))
    except AppError:
        return _Now(None, False)
    if isinstance(command, AttachIdentifier):
        attached = _attached_now(session, command)
        return _Now({"identifiers": dict(op.payload) if attached else None}, attached)
    values = {d["field"]: d["original"] for d in operation_diff(op, pre_state)}
    changed = getattr(getattr(pre_state, "catalog_change", None), "changed_fields", None)
    return _Now(values, op.command in UPDATE_COMMANDS and not changed)


def _touches(earlier: ProposalOperation, op: Operation) -> bool:
    """An earlier operation of the proposal changes what ``op`` sets, so whether ``op`` is
    already applied cannot be read off the record as it is now: an update on the same record
    setting one of its fields, or any earlier identifier change for an identifier change."""
    identifier_ops = ("AttachIdentifier", "DeleteIdentifier")
    if op.command in identifier_ops:
        return earlier.command in identifier_ops
    same = (earlier.target_entity_type, earlier.target_id) == (op.target_entity_type, op.target_id)
    overlap = set(_loads(earlier.payload, {})) & set(op.payload)
    return same and earlier.command in UPDATE_COMMANDS and bool(overlap)


@dataclass(slots=True)
class _BaseNow:
    revision: int
    current_revision: int | None
    seq: int

    @property
    def moved(self) -> bool:
        return self.current_revision != self.revision


def _bases_now(session: Session, rows: Sequence[ProposalOperation]) -> dict[BaseKey, _BaseNow]:
    """The proposal's bases (each once, at its pre-proposal revision) with their revision now."""
    return {
        key: _BaseNow(revision, current_revision(session, *key), seq)
        for key, (revision, seq) in proposal_bases(rows).items()
    }


def _operation_view(
    session: Session,
    settings: Settings,
    actor: Actor,
    row: ProposalOperation,
    pending: bool,
    bases: Mapping[BaseKey, _BaseNow],
    earlier: Sequence[ProposalOperation] = (),
) -> dict[str, Any]:
    op = _stored_operation(row)
    base = []
    for item in _loads(row.base_revisions, []):
        state = bases[(item["entity_type"], item["id"])]
        base.append(
            {
                "entity_type": item["entity_type"],
                "id": item["id"],
                "revision": state.revision,
                "current_revision": state.current_revision,
            }
        )
    stale = pending and any(b["current_revision"] != b["revision"] for b in base)
    target_type = op.target_entity_type
    if target_type is not None and target_type in REVISIONED and op.target_id is not None:
        target_now = current_revision(session, target_type, op.target_id)
    elif op.target_id is not None and base:
        target_now = base[0]["current_revision"]
    else:
        target_now = None
    now_state = _current_values(session, settings, actor, op) if pending else _Now(None, False)
    now = now_state.values
    already = now_state.already and not any(_touches(e, op) for e in earlier)
    diff = [
        {
            "field": d["field"],
            "original": d.get("original"),
            "current": None if now is None else now.get(d["field"]),
            "proposed": d.get("proposed"),
        }
        for d in _loads(row.diff, [])
    ]
    return {
        "seq": row.seq,
        "command": row.command,
        "target_entity_type": row.target_entity_type,
        "target_id": row.target_id,
        "expected_revision": row.expected_revision,
        "current_revision": target_now,
        "stale": stale,
        "payload": op.payload,
        "diff": diff,
        "base_revisions": base,
        "already_applied": already,
        "result": _loads(row.result, None),
    }


def _submitter_ref(row: Proposal) -> dict[str, str]:
    return {
        "kind": row.submitter_actor_kind,
        "id": row.submitter_actor_id,
        "label": row.submitter_label,
    }


def _entity_url(links: UiLinks, entity_type: str, entity_id: str) -> str | None:
    if entity_type == "work":
        return links.work(entity_id)
    if entity_type == "release":
        return links.release(entity_id)
    if entity_type == "holding":
        return links.holding(entity_id)
    return None


def _moved_bases(
    links: UiLinks, rows: Sequence[ProposalOperation], bases: Mapping[BaseKey, _BaseNow]
) -> list[dict[str, Any]]:
    """Bases that moved since filing (api-contract §13.3), each once, with the operations that
    rely on it; ``needs_acknowledgement`` when one relies on it without editing it."""
    seqs: dict[BaseKey, list[int]] = {}
    untargeted: set[BaseKey] = set()
    for row in rows:
        refs = [(b["entity_type"], b["id"]) for b in _loads(row.base_revisions, [])]
        target = _target_key(row, refs)
        for key in refs:
            seqs.setdefault(key, []).append(row.seq)
            if key != target:
                untargeted.add(key)
    return [
        {
            "entity_type": key[0],
            "id": key[1],
            "revision": state.revision,
            "current_revision": state.current_revision,
            "operation_seqs": seqs.get(key, []),
            "needs_acknowledgement": key in untargeted,
            "ui_url": _entity_url(links, *key),
        }
        for key, state in bases.items()
        if state.moved
    ]


def proposal_view(
    session: Session, settings: Settings, links: UiLinks, actor: Actor, row: Proposal
) -> dict[str, Any]:
    pending = row.status == ProposalStatus.PENDING
    rows = _operations(session, row.id)
    bases = _bases_now(session, rows)
    operations = [
        _operation_view(session, settings, actor, op, pending, bases, rows[:index])
        for index, op in enumerate(rows)
    ]
    moved = _moved_bases(links, rows, bases) if pending else []
    evidence = _evidence(_loads(row.evidence, {}))
    for item in evidence["identifiers"]:
        item.setdefault("symbology", None)
        item.setdefault("scheme", None)
    return {
        "id": row.id,
        "status": row.status,
        "origin": row.origin,
        "submitter": _submitter_ref(row),
        "sponsor": _user_ref(session, row.sponsor_user_id),
        "rationale": row.rationale,
        "confidence_category": row.confidence_category,
        "evidence": evidence,
        "review_reasons": _loads(row.review_reasons, []),
        "operations": operations,
        "stale": any(op["stale"] for op in operations),
        "moved_bases": moved,
        "reviewer": _user_ref(session, row.reviewer_user_id),
        "reviewed_at": row.reviewed_at,
        "review_note": row.review_note,
        "break_glass": bool(row.break_glass),
        "modified_by_reviewer": bool(row.modified_by_reviewer),
        "applied_result": _loads(row.applied_result, None),
        "withdrawn_at": row.withdrawn_at,
        "source_request_id": row.source_request_id,
        "revision": row.revision,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "can_decide": _can_decide(actor, row),
        "can_withdraw": pending and _is_submitter(actor, row),
        "ui_url": links.review(row.id),
    }


def get_proposal(
    session: Session, settings: Settings, actor: Actor, proposal_id: str
) -> dict[str, Any]:
    """``GET /api/v1/proposals/{id}``: ``404`` unless the caller may see it (P10)."""
    _require_reader(actor)
    row = session.get(Proposal, proposal_id)
    if row is None or not _can_see(actor, row):
        raise not_found("proposal", proposal_id)
    return proposal_view(session, settings, views.links_for(session, settings), actor, row)


def _status_filter(value: str | None) -> list[str] | None:
    if value is None:
        return None
    items = [v.strip().upper() for v in value.split(",") if v.strip()]
    allowed = tuple(ProposalStatus)
    unknown = [v for v in items if v not in allowed]
    if unknown:
        raise validation_failed(
            [
                FieldError(
                    ("query", "status"),
                    "invalid_status",
                    f"Unknown status {unknown[0]!r}; use one of {', '.join(allowed)}.",
                )
            ]
        )
    return items or None


def _summary(
    session: Session, links: UiLinks, row: Proposal, ops: list[ProposalOperation]
) -> dict[str, Any]:
    pending = row.status == ProposalStatus.PENDING
    stale = pending and any(b.moved for b in _bases_now(session, ops).values())
    return {
        "id": row.id,
        "status": row.status,
        "origin": row.origin,
        "submitter": _submitter_ref(row),
        "sponsor": _user_ref(session, row.sponsor_user_id),
        "rationale": row.rationale,
        "confidence_category": row.confidence_category,
        "review_reasons": _loads(row.review_reasons, []),
        "commands": [op.command for op in ops],
        "operation_count": len(ops),
        "stale": stale,
        "reviewer": _user_ref(session, row.reviewer_user_id),
        "reviewed_at": row.reviewed_at,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "ui_url": links.review(row.id),
    }


def list_proposals(
    session: Session, settings: Settings, actor: Actor, query: ProposalQuery
) -> dict[str, Any]:
    """``GET /api/v1/proposals`` (api-contract §13.3; visibility P10)."""
    _require_reader(actor)
    stmt = select(Proposal)
    if query.mine or not actor.has_scope(Scope.PROPOSALS_APPROVE):
        stmt = stmt.where(
            Proposal.submitter_actor_kind == actor.kind.value,
            Proposal.submitter_actor_id == actor.id,
        )
    statuses = _status_filter(query.status)
    if statuses:
        stmt = stmt.where(Proposal.status.in_(statuses))
    if query.origin is not None:
        stmt = stmt.where(Proposal.origin == query.origin)
    if query.command is not None or query.target_id is not None:
        sub = select(ProposalOperation.proposal_id)
        if query.command is not None:
            sub = sub.where(ProposalOperation.command == query.command)
        if query.target_id is not None:
            sub = sub.where(ProposalOperation.target_id == query.target_id)
        stmt = stmt.where(Proposal.id.in_(sub))
    total = int(session.execute(select(func.count()).select_from(stmt.subquery())).scalar_one())
    order = Proposal.created_at.asc() if query.sort == "created_at" else Proposal.created_at.desc()
    tiebreak = Proposal.id.asc() if query.sort == "created_at" else Proposal.id.desc()
    rows = list(
        session.scalars(stmt.order_by(order, tiebreak).limit(query.limit).offset(query.offset))
    )
    links = views.links_for(session, settings)
    items = [_summary(session, links, row, _operations(session, row.id)) for row in rows]
    return {"items": items, "total": total, "limit": query.limit, "offset": query.offset}
