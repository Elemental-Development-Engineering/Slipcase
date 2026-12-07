"""Create and update Works, their creators, identifiers and series."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, ClassVar

from sqlalchemy import text
from sqlalchemy.orm import Session

from slipcase.config import Settings
from slipcase.db.models import (
    Work,
)
from slipcase.domain.catalog import (
    normalize_title,
)
from slipcase.domain.catalog_review import CatalogChange
from slipcase.domain.clock import new_id
from slipcase.domain.identifier_rules import WORK_SCHEME_TYPES
from slipcase.domain.works import all_seasons_known_after_type_change, work_type_change_errors
from slipcase.errors import FieldError
from slipcase.schemas.catalog import (
    WorkFields,
    WorkPatch,
)
from slipcase.services.audit import AuditEntry
from slipcase.services.catalog import children, detail, provenance
from slipcase.services.catalog.children import IdentifierPlan
from slipcase.services.catalog.command_base import (
    CatalogCommand,
    Loc,
    UpdatePreState,
    _bump,
    _changed,
    _create_operation,
    _Created,
    _get_release,
    _get_work,
    _initial_provenance,
    _patch_changes,
    _raise_if,
    _UpdateCommand,
    _values,
    created,
)
from slipcase.services.pipeline import CommandContext, CommandResult

WORK_FIELDS: tuple[str, ...] = (
    "type",
    "title",
    "sort_title",
    "description",
    "original_year",
    "primary_language",
    "metadata_state",
)


def _possible_duplicates(session: Session, work_type: str, title: str) -> list[str]:
    """Same-type Works whose normalised title matches (warning ``POSSIBLE_DUPLICATE_WORK``)."""
    key = normalize_title(title)
    if not key:
        return []
    rows = session.execute(text("SELECT id, title FROM works WHERE type = :t"), {"t": work_type})
    return sorted(str(r.id) for r in rows if normalize_title(r.title) == key)


def _work_field_errors(data: WorkFields, loc: Loc) -> list[FieldError]:
    """Creators, series and identifier owner rules of a new Work."""
    return (
        children.creator_input_errors(data.creators, (*loc, "creators"))
        + children.series_input_errors(data.series, (*loc, "series"))
        + children.identifier_owner_errors(
            data.identifiers, "WORK", data.type, (*loc, "identifiers")
        )
    )


def _plan_work_identifiers(data: WorkFields, loc: Loc) -> list[IdentifierPlan]:
    return children.plan_identifiers(data.identifiers, "WORK", (*loc, "identifiers"))


def _stage_work(
    ctx: CommandContext,
    data: WorkFields,
    id_plans: Sequence[IdentifierPlan],
    provenance_overrides: Mapping[str, Mapping[str, Any]] | None = None,
) -> Work:
    values = {f: getattr(data, f) for f in WORK_FIELDS}
    work = Work(
        id=new_id(),
        revision=1,
        created_by_actor=ctx.actor.label,
        modified_by_actor=ctx.actor.label,
        created_at=ctx.now,
        updated_at=ctx.now,
        field_provenance=_initial_provenance(
            ctx,
            {**values, "creators": data.creators},
            provenance.WORK_TRACKED,
            provenance_overrides,
        ),
        **values,
    )
    ctx.session.add(work)
    ctx.session.flush()
    ctx.audit(
        AuditEntry(
            action="work.created",
            entity_type="work",
            entity_id=work.id,
            summary=f"Work created: {work.title}",
            after={
                **values,
                "creators": [c.model_dump() for c in data.creators],
                "series": [s.model_dump() for s in data.series],
            },
            work_id=work.id,
        )
    )
    children.stage_creators(ctx, work.id, data.creators)
    children.stage_series(ctx, work.id, data.series)
    children.stage_identifiers(ctx, id_plans, owner="WORK", owner_id=work.id, audit_work_id=work.id)
    ctx.touch_work(work.id)
    return work


def _warn_duplicates(ctx: CommandContext, work_type: str, title: str) -> None:
    matches = _possible_duplicates(ctx.session, work_type, title)
    if matches:
        ctx.warn(
            "POSSIBLE_DUPLICATE_WORK",
            "A Work of this type with the same title already exists.",
            {"work_ids": matches},
        )


class AddWork(CatalogCommand):
    """``POST /api/v1/works``: a Work with no Releases (INV-02), with creators, series and
    Work identifiers (api-contract §8.12)."""

    name: ClassVar[str] = "AddWork"

    def __init__(self, settings: Settings, data: WorkFields) -> None:
        super().__init__(settings)
        self.data = data

    def load_pre_state(self, ctx: CommandContext) -> Any:
        return _Created(CatalogChange(creates_work=True))

    def proposal_operation(self, pre_state: Any) -> dict[str, Any]:
        return _create_operation(self.name, self.data.model_dump(mode="json", exclude_unset=True))

    def execute(self, ctx: CommandContext, pre_state: Any) -> CommandResult:
        _raise_if(_work_field_errors(self.data, ("body",)))
        plans = _plan_work_identifiers(self.data, ("body",))
        _warn_duplicates(ctx, self.data.type, self.data.title)
        work = _stage_work(ctx, self.data, plans)
        body = detail.work_detail(ctx.session, self.links(ctx), work.id)
        assert body is not None
        return created("work", body, work.id)


def _activity_count(session: Session, work_id: str) -> int:
    return int(
        session.execute(
            text("SELECT count(*) FROM activity_sessions WHERE work_id = :id"), {"id": work_id}
        ).scalar_one()
    )


class UpdateWork(_UpdateCommand):
    """``PATCH /api/v1/works/{id}`` (api-contract §8.6, §8.12): scalars, ``creators`` and
    ``series`` (whole sets) and ``type`` (INV-24)."""

    name: ClassVar[str] = "UpdateWork"
    entity: ClassVar[str] = "work"
    patch: WorkPatch

    def __init__(
        self, settings: Settings, work_id: str, patch: WorkPatch, *, if_match: str | None = None
    ) -> None:
        super().__init__(settings, work_id, if_match)
        self.patch = patch

    def current_view(self, ctx: CommandContext) -> dict[str, Any] | None:
        return detail.work_detail(ctx.session, self.links(ctx), self.entity_id)

    def load_pre_state(self, ctx: CommandContext) -> UpdatePreState:
        work = _get_work(ctx.session, self.entity_id)
        values = _values(work, WORK_FIELDS)
        values["creators"] = children.creators_of(ctx.session, work.id)
        values["series"] = children.series_of(ctx.session, work.id)
        changes = _patch_changes(self.patch)
        changed = set(_changed(values, {k: v for k, v in changes.items() if k != "series"}))
        if "series" in changes and children.series_set(changes["series"]) != children.series_set(
            values["series"]
        ):
            changed.add("series")
        change = CatalogChange(updates="work", changed_fields=frozenset(changed))
        return UpdatePreState(work.id, work.revision, values, changes, change)

    def _type_errors(self, ctx: CommandContext, current: str, requested: str) -> list[FieldError]:
        session = ctx.session
        coverage = session.execute(
            text(
                "SELECT count(*) FROM release_season_coverage c JOIN release_contents rc "
                "ON rc.id = c.release_content_id WHERE rc.work_id = :id"
            ),
            {"id": self.entity_id},
        ).scalar_one()
        errors = work_type_change_errors(
            current,
            requested,
            activity_session_count=_activity_count(session, self.entity_id),
            season_coverage_count=int(coverage),
        )
        schemes = session.execute(
            text("SELECT DISTINCT scheme FROM identifiers WHERE work_id = :id ORDER BY scheme"),
            {"id": self.entity_id},
        ).scalars()
        for scheme in schemes:
            expected = WORK_SCHEME_TYPES.get(scheme)
            if expected is not None and expected != requested:
                errors.append(
                    FieldError(
                        ("body", "type"),
                        "identifier_scheme_incompatible_with_work_type",
                        f"The Work has a {scheme} identifier, which identifies a {expected}; "
                        "remove it first.",
                    )
                )
        return errors

    def _retype_contents(self, ctx: CommandContext, current: str, requested: str) -> None:
        """INV-24: entering or leaving ``TV_SERIES`` rewrites ``all_seasons_known`` on every
        content row of the Work; each affected Release is bumped and audited."""
        rewrite, value = all_seasons_known_after_type_change(current, requested)
        if not rewrite:
            return
        session = ctx.session
        rows = list(
            session.execute(
                text(
                    "SELECT id, release_id, all_seasons_known FROM release_contents "
                    "WHERE work_id = :id ORDER BY release_id"
                ),
                {"id": self.entity_id},
            )
        )
        for row in rows:
            session.execute(
                text("UPDATE release_contents SET all_seasons_known = :v WHERE id = :id"),
                {"v": value, "id": row.id},
            )
            release = _get_release(session, row.release_id)
            _bump(ctx, release)
            ctx.audit(
                AuditEntry(
                    action="release.updated",
                    entity_type="release",
                    entity_id=release.id,
                    summary="Release updated: contents (work type changed)",
                    before={
                        "contents": [
                            {"work_id": self.entity_id, "all_seasons_known": row.all_seasons_known}
                        ]
                    },
                    after={"contents": [{"work_id": self.entity_id, "all_seasons_known": value}]},
                    work_id=self.entity_id,
                )
            )

    def execute(self, ctx: CommandContext, pre_state: UpdatePreState) -> CommandResult:
        changes, changed = pre_state.changes, pre_state.catalog_change.changed_fields
        errors: list[FieldError] = []
        if "creators" in changes:
            errors += children.creator_input_errors(self.patch.creators or [], ("body", "creators"))
        if "series" in changes:
            errors += children.series_input_errors(self.patch.series or [], ("body", "series"))
        current_type = pre_state.values["type"]
        if "type" in changed:
            errors += self._type_errors(ctx, current_type, changes["type"])
        _raise_if(errors)
        if (unchanged := self._unchanged(ctx, pre_state)) is not None:
            return unchanged
        work = _get_work(ctx.session, self.entity_id)
        before = self._apply(ctx, work, pre_state, WORK_FIELDS)
        if "creators" in changed:
            children.stage_creators(ctx, work.id, self.patch.creators or [])
        if "series" in changed:
            children.stage_series(ctx, work.id, self.patch.series or [])
        after = {k: getattr(work, k) for k in before if k in WORK_FIELDS}
        if "creators" in changed:
            after["creators"] = children.creators_of(ctx.session, work.id)
        if "series" in changed:
            after["series"] = children.series_of(ctx.session, work.id)
        ctx.audit(
            AuditEntry(
                action="work.updated",
                entity_type="work",
                entity_id=work.id,
                summary=f"Work updated: {', '.join(before)}",
                before=before,
                after=after,
                work_id=work.id,
            )
        )
        if "type" in changed:
            self._retype_contents(ctx, current_type, changes["type"])
        ctx.touch_work(work.id)
        body = self.current_view(ctx)
        assert body is not None
        return CommandResult(body=body, resource_type="work", resource_id=work.id)
