"""Create and update Holdings and their ownership and activity context."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from slipcase.config import Settings
from slipcase.db.models import (
    ActivitySession,
    DigitalProvider,
    Holding,
    Location,
    Person,
)
from slipcase.domain.catalog import (
    HoldingStatus,
)
from slipcase.domain.catalog_review import CatalogChange
from slipcase.domain.clock import new_id
from slipcase.domain.formats import (
    ownership_kind_format_errors,
)
from slipcase.domain.identifier_rules import matches_evidence
from slipcase.domain.inventory import placement_errors
from slipcase.errors import FieldError
from slipcase.schemas.catalog import (
    ClaimEvidence,
    HoldingCreateRequest,
    HoldingFields,
    HoldingPatch,
)
from slipcase.services.audit import AuditEntry
from slipcase.services.catalog import detail
from slipcase.services.catalog.command_base import (
    CatalogCommand,
    Loc,
    UpdatePreState,
    _bump,
    _changed,
    _create_operation,
    _get_release,
    _invalid,
    _nothing_to_do,
    _patch_changes,
    _raise_if,
    _UpdateCommand,
    _values,
    created,
    not_found,
)
from slipcase.services.pipeline import CommandContext, CommandResult

HOLDING_FIELDS: tuple[str, ...] = (
    "release_id",
    "ownership_kind",
    "owner_person_id",
    "location_id",
    "digital_provider_id",
    "status",
    "condition",
    "acquired_on",
    "purchase_amount_minor",
    "currency_code",
    "notes",
)


def _holding_rule_errors(state: Mapping[str, Any], loc: Loc) -> list[FieldError]:
    """INV-04 and INV-06 on the resulting row (place and condition fit the kind; amount and
    currency together)."""
    errors = placement_errors(
        state["ownership_kind"],
        state.get("location_id"),
        state.get("digital_provider_id"),
        state.get("condition"),
        loc,
    )
    amount, currency = state.get("purchase_amount_minor"), state.get("currency_code")
    if (amount is None) != (currency is None):
        missing = "currency_code" if currency is None else "purchase_amount_minor"
        errors.append(
            FieldError(
                (*loc, missing),
                "purchase_amount_and_currency_together",
                "Give the purchase amount and its currency together, or neither.",
            )
        )
    return errors


def _require_person(session: Session, person_id: str | None) -> None:
    if person_id is not None and session.get(Person, person_id) is None:
        raise not_found("person", person_id)


def _require_place(session: Session, location_id: str | None, provider_id: str | None) -> None:
    if location_id is not None and session.get(Location, location_id) is None:
        raise not_found("location", location_id)
    if provider_id is not None and session.get(DigitalProvider, provider_id) is None:
        raise not_found("digital_provider", provider_id)


def _owned_count(session: Session, release_id: str) -> int:
    return int(
        session.execute(
            text("SELECT count(*) FROM holdings WHERE release_id = :id AND status = 'OWNED'"),
            {"id": release_id},
        ).scalar_one()
    )


def _format_kinds(session: Session, release_id: str) -> list[str]:
    return list(
        session.execute(
            text(
                "SELECT mf.kind FROM release_formats rf JOIN media_formats mf "
                "ON mf.code = rf.format_code WHERE rf.release_id = :id"
            ),
            {"id": release_id},
        ).scalars()
    )


def _evidence_matches(session: Session, evidence: ClaimEvidence | None, release_id: str) -> bool:
    """``EXACT_IDENTIFIER`` evidence: a submitted code matches an identifier on the Release."""
    if evidence is None or not evidence.identifiers:
        return False
    stored = detail.stored_identifiers(session, release_id=release_id)
    return matches_evidence([e.model_dump() for e in evidence.identifiers], stored)


def _stage_holding(
    ctx: CommandContext, release_id: str, data: HoldingFields, work_id: str | None
) -> Holding:
    values = {f: getattr(data, f) for f in HOLDING_FIELDS if f != "release_id"}
    holding = Holding(
        id=new_id(),
        release_id=release_id,
        revision=1,
        created_by_actor=ctx.actor.label,
        modified_by_actor=ctx.actor.label,
        created_at=ctx.now,
        updated_at=ctx.now,
        **values,
    )
    ctx.session.add(holding)
    ctx.session.flush()
    ctx.audit(
        AuditEntry(
            action="holding.created",
            entity_type="holding",
            entity_id=holding.id,
            summary=f"Holding added ({holding.ownership_kind}, {holding.status})",
            after={"release_id": release_id, **values},
            work_id=work_id,
        )
    )
    return holding


def _holding_create_errors(
    data: HoldingFields, format_kinds: Sequence[str], loc: Loc
) -> list[FieldError]:
    return _holding_rule_errors(data.model_dump(), loc) + ownership_kind_format_errors(
        data.ownership_kind, format_kinds, (*loc, "ownership_kind")
    )


def _warn_already_owned(ctx: CommandContext, owned: int) -> None:
    if owned > 0:
        copies = "copy" if owned == 1 else "copies"
        ctx.warn(
            "ALREADY_OWNED",
            f"This release already has {owned} owned {copies}.",
            {"owned_count": owned},
        )


def _sessions_for_holding(session: Session, holding_id: str) -> list[ActivitySession]:
    """INV-17: the activity sessions whose copy context is ``holding_id``."""
    return list(
        session.scalars(
            select(ActivitySession)
            .where(ActivitySession.holding_id == holding_id)
            .order_by(ActivitySession.id)
        )
    )


@dataclass(frozen=True, slots=True)
class HoldingPreState:
    release_id: str
    work_ids: tuple[str, ...]
    owned_count: int
    format_kinds: list[str]
    catalog_change: CatalogChange


class AddHolding(CatalogCommand):
    """``POST /api/v1/holdings`` (api-contract §8.8, §8.14)."""

    name: ClassVar[str] = "AddHolding"

    def __init__(self, settings: Settings, request: HoldingCreateRequest) -> None:
        super().__init__(settings)
        self.request = request

    def load_pre_state(self, ctx: CommandContext) -> HoldingPreState:
        session = ctx.session
        release = _get_release(session, self.request.release_id)
        _require_person(session, self.request.owner_person_id)
        _require_place(session, self.request.location_id, self.request.digital_provider_id)
        change = CatalogChange(
            adds_holding=True,
            target_release_state=release.metadata_state,
            exact_identifier_evidence=_evidence_matches(session, self.request.evidence, release.id),
        )
        return HoldingPreState(
            release.id,
            tuple(detail.release_work_ids(session, release.id)),
            _owned_count(session, release.id),
            _format_kinds(session, release.id),
            change,
        )

    def proposal_operation(self, pre_state: Any) -> dict[str, Any]:
        return _create_operation(
            self.name, self.request.model_dump(mode="json", exclude_unset=True)
        )

    def execute(self, ctx: CommandContext, pre_state: HoldingPreState) -> CommandResult:
        _raise_if(_holding_create_errors(self.request, pre_state.format_kinds, ("body",)))
        work_id = pre_state.work_ids[0] if pre_state.work_ids else None
        holding = _stage_holding(ctx, pre_state.release_id, self.request, work_id)
        _warn_already_owned(ctx, pre_state.owned_count)
        body = detail.holding_view(ctx.session, self.links(ctx), holding.id)
        assert body is not None
        return created("holding", body, holding.id)


class UpdateHolding(_UpdateCommand):
    """``PATCH /api/v1/holdings/{id}`` (api-contract §8.8, §8.14). Holdings are never deleted
    (INV-07). ``ownership_kind`` may change whenever the resulting row satisfies INV-04/05/06;
    moving a copy (``location_id``) changes only the Holding."""

    name: ClassVar[str] = "UpdateHolding"
    entity: ClassVar[str] = "holding"
    patch: HoldingPatch

    def __init__(
        self,
        settings: Settings,
        holding_id: str,
        patch: HoldingPatch,
        *,
        if_match: str | None = None,
    ) -> None:
        super().__init__(settings, holding_id, if_match)
        self.patch = patch

    def current_view(self, ctx: CommandContext) -> dict[str, Any] | None:
        return detail.holding_view(ctx.session, self.links(ctx), self.entity_id)

    def load_pre_state(self, ctx: CommandContext) -> UpdatePreState:
        holding = ctx.session.get(Holding, self.entity_id)
        if holding is None:
            raise not_found("holding", self.entity_id)
        values = _values(holding, HOLDING_FIELDS)
        changes = _patch_changes(self.patch)
        changed = _changed(values, changes)
        change = CatalogChange(
            updates="holding",
            changed_fields=changed,
            retires_holding="status" in changed and holding.status == HoldingStatus.OWNED,
            remaps_holding="release_id" in changed,
        )
        return UpdatePreState(holding.id, holding.revision, values, changes, change)

    def execute(self, ctx: CommandContext, pre_state: UpdatePreState) -> CommandResult:
        changes, changed = pre_state.changes, pre_state.catalog_change.changed_fields
        if not changes:
            raise _nothing_to_do()
        session = ctx.session
        referencing: list[ActivitySession] = []
        if "release_id" in changed:
            _get_release(session, changes["release_id"])
            # INV-17: sessions naming this copy follow it to the new Release, which must
            # contain each one's Work.
            referencing = _sessions_for_holding(session, self.entity_id)
            contained = set(detail.release_work_ids(session, changes["release_id"]))
            if any(s.work_id not in contained for s in referencing):
                # security.md T13: no session or person ids and no count, since the caller
                # may hold no profile grants; only the Holding and the requested Release.
                error = _invalid(
                    ("body", "release_id"),
                    "holding_referenced_by_activity_for_other_work",
                    "Reading or viewing history names this copy for a Work the new Release "
                    "does not contain; someone allowed to edit that history must correct it "
                    "first.",
                )
                error.details["holding_id"] = self.entity_id
                error.details["release_id"] = changes["release_id"]
                raise error
        if "owner_person_id" in changes:
            _require_person(session, changes["owner_person_id"])
        _require_place(session, changes.get("location_id"), changes.get("digital_provider_id"))
        result = {**pre_state.values, **changes}
        errors = _holding_rule_errors(result, ("body",))
        if "ownership_kind" in changed or "release_id" in changed:
            loc: Loc = ("body", "ownership_kind" if "ownership_kind" in changed else "release_id")
            kinds = _format_kinds(session, result["release_id"])
            errors += ownership_kind_format_errors(result["ownership_kind"], kinds, loc)
        _raise_if(errors)
        if (unchanged := self._unchanged(ctx, pre_state)) is not None:
            return unchanged
        holding = session.get(Holding, self.entity_id)
        assert holding is not None
        before = self._apply(ctx, holding, pre_state, HOLDING_FIELDS)
        after = {k: getattr(holding, k) for k in before}
        for activity in referencing:
            old_release = activity.release_id
            activity.release_id = holding.release_id
            _bump(ctx, activity)
            ctx.audit(
                AuditEntry(
                    action="activity_session.updated",
                    entity_type="activity_session",
                    entity_id=activity.id,
                    summary="Edition context follows its copy to another Release",
                    before={"release_id": old_release},
                    after={"release_id": holding.release_id},
                    work_id=activity.work_id,
                    person_id=activity.person_id,
                )
            )
        if "status" in changed:
            summary = f"Holding status {before['status']} → {after['status']}"
        else:
            summary = f"Holding updated: {', '.join(before)}"
        work_ids = detail.release_work_ids(session, holding.release_id)
        ctx.audit(
            AuditEntry(
                action="holding.updated",
                entity_type="holding",
                entity_id=holding.id,
                summary=summary,
                before=before,
                after=after,
                work_id=work_ids[0] if work_ids else None,
            )
        )
        body = self.current_view(ctx)
        assert body is not None
        return CommandResult(body=body, resource_type="holding", resource_id=holding.id)
