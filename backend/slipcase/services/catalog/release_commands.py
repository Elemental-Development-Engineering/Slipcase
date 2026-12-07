"""Create and update Releases, contents, formats and season coverage."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from slipcase.config import Settings
from slipcase.db.models import (
    ActivitySession,
    Release,
)
from slipcase.domain.catalog import (
    release_year_matches_date,
)
from slipcase.domain.catalog_review import CatalogChange
from slipcase.domain.clock import new_id
from slipcase.domain.formats import (
    holdings_incompatible_with,
    verified_requires_format_error,
)
from slipcase.errors import FieldError
from slipcase.schemas.catalog import (
    ReleaseCreateRequest,
    ReleaseFields,
    ReleaseFormatInput,
    ReleasePatch,
)
from slipcase.services.audit import AuditEntry
from slipcase.services.catalog import children, detail, provenance
from slipcase.services.catalog.children import ContentPlan, FormatRegistry, IdentifierPlan
from slipcase.services.catalog.command_base import (
    CatalogCommand,
    Loc,
    UpdatePreState,
    _changed,
    _create_operation,
    _Created,
    _get_release,
    _get_work,
    _initial_provenance,
    _nothing_to_do,
    _patch_changes,
    _raise_if,
    _UpdateCommand,
    _values,
    created,
)
from slipcase.services.pipeline import CommandContext, CommandResult

RELEASE_FIELDS: tuple[str, ...] = (
    "display_name",
    "edition_name",
    "publisher_or_studio",
    "release_year",
    "release_date",
    "region_code",
    "language",
    "packaging",
    "cut",
    "metadata_state",
    "notes",
)


def _release_rule_errors(state: Mapping[str, Any], loc: Loc) -> list[FieldError]:
    if release_year_matches_date(state.get("release_year"), state.get("release_date")):
        return []
    return [
        FieldError(
            (*loc, "release_year"),
            "release_year_mismatch",
            "A release date needs release_year equal to the date's year.",
        )
    ]


@dataclass(slots=True)
class NewRelease:
    """Everything needed to stage a new Release (shared by ``POST /releases`` and entries)."""

    fields: ReleaseFields
    contents: list[ContentPlan]
    formats: Sequence[ReleaseFormatInput]
    identifiers: Sequence[Any]
    loc: Loc


def _new_release_errors(spec: NewRelease, registry: FormatRegistry) -> list[FieldError]:
    loc = spec.loc
    return (
        _release_rule_errors(spec.fields.model_dump(), loc)
        + children.format_input_errors(spec.formats, registry, (*loc, "formats"))
        + verified_requires_format_error(
            spec.fields.metadata_state, len(spec.formats), (*loc, "formats")
        )
        + children.content_plan_errors(spec.contents)
        + children.identifier_owner_errors(spec.identifiers, "RELEASE", None, (*loc, "identifiers"))
    )


def _check_duplicates(
    session: Session, id_plans: Sequence[IdentifierPlan], acknowledged: bool
) -> None:
    """M2-09: an identifier already on another Release is ``409`` until acknowledged."""
    if acknowledged:
        return
    matches = children.release_duplicates(session, id_plans)
    if matches:
        raise children.possible_duplicate(matches)


def _stage_release(
    ctx: CommandContext,
    spec: NewRelease,
    id_plans: Sequence[IdentifierPlan],
    provenance_overrides: Mapping[str, Mapping[str, Any]] | None = None,
) -> Release:
    """A new Release with formats, ``release_contents`` (sequence 1..n) and coverage."""
    values = {f: getattr(spec.fields, f) for f in RELEASE_FIELDS}
    release = Release(
        id=new_id(),
        revision=1,
        created_by_actor=ctx.actor.label,
        modified_by_actor=ctx.actor.label,
        created_at=ctx.now,
        updated_at=ctx.now,
        field_provenance=_initial_provenance(
            ctx,
            values,
            provenance.RELEASE_TRACKED,
            provenance_overrides,
        ),
        **values,
    )
    ctx.session.add(release)
    ctx.session.flush()
    children.stage_formats(ctx, release.id, spec.formats)
    snapshots = children.stage_contents(ctx, release.id, spec.contents, replace=False)
    first_work = spec.contents[0].work_id
    label = detail.release_label_for(ctx.session, release.id)
    ctx.audit(
        AuditEntry(
            action="release.created",
            entity_type="release",
            entity_id=release.id,
            summary=f"Release created: {label}",
            after={
                **values,
                "formats": [f.model_dump() for f in spec.formats],
                "contents": snapshots,
            },
            work_id=first_work,
        )
    )
    children.stage_identifiers(
        ctx, id_plans, owner="RELEASE", owner_id=release.id, audit_work_id=first_work
    )
    children.format_warning(ctx, release.id, len(spec.formats))
    children.coverage_warnings(ctx, release.id, spec.contents)
    ctx.touch_work(*(plan.work_id for plan in spec.contents))
    return release


def _sessions_naming_release(
    session: Session, release_id: str, work_ids: Iterable[str]
) -> list[ActivitySession]:
    """INV-17: sessions of ``work_ids`` whose edition context is ``release_id``."""
    ids = sorted(set(work_ids))
    if not ids:
        return []
    return list(
        session.scalars(
            select(ActivitySession)
            .where(ActivitySession.release_id == release_id, ActivitySession.work_id.in_(ids))
            .order_by(ActivitySession.id)
        )
    )


class AddRelease(CatalogCommand):
    """``POST /api/v1/releases``: a Release of existing Works (api-contract §8.13)."""

    name: ClassVar[str] = "AddRelease"

    def __init__(self, settings: Settings, request: ReleaseCreateRequest) -> None:
        super().__init__(settings)
        self.request = request

    def load_pre_state(self, ctx: CommandContext) -> _Created:
        plans = []
        for i, item in enumerate(self.request.contents):
            work = _get_work(ctx.session, item.work_id)
            loc: Loc = ("body", "contents", i)
            plans.append(
                ContentPlan(
                    work_id=work.id,
                    work_type=work.type,
                    content_role=item.content_role,
                    notes=item.notes,
                    all_seasons_known=item.all_seasons_known,
                    coverage=children.coverage_dicts(item.season_coverage or []),
                    loc=loc,
                    work_loc=(*loc, "work_id"),
                )
            )
        return _Created(CatalogChange(creates_release=True), {"plans": plans})

    def proposal_operation(self, pre_state: Any) -> dict[str, Any]:
        payload = self.request.model_dump(mode="json", exclude_unset=True)
        return _create_operation(self.name, payload)

    def execute(self, ctx: CommandContext, pre_state: _Created) -> CommandResult:
        req = self.request
        spec = NewRelease(req, pre_state.extra["plans"], req.formats, req.identifiers, ("body",))
        _raise_if(_new_release_errors(spec, children.load_format_registry(ctx.session)))
        plans = children.plan_identifiers(req.identifiers, "RELEASE", ("body", "identifiers"))
        _check_duplicates(ctx.session, plans, req.acknowledge_duplicates)
        release = _stage_release(ctx, spec, plans)
        body = detail.release_detail(ctx.session, self.links(ctx), release.id)
        assert body is not None
        return created("release", body, release.id)


def _contents_snapshot(items: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    keys = ("work_id", "content_role", "notes", "all_seasons_known", "season_coverage")
    return [{k: item[k] for k in keys} for item in items]


class UpdateRelease(_UpdateCommand):
    """``PATCH /api/v1/releases/{id}`` (api-contract §8.7, §8.13): scalars, ``formats`` and
    ``contents`` (whole sets, with season coverage)."""

    name: ClassVar[str] = "UpdateRelease"
    entity: ClassVar[str] = "release"
    patch: ReleasePatch

    def __init__(
        self,
        settings: Settings,
        release_id: str,
        patch: ReleasePatch,
        *,
        if_match: str | None = None,
    ) -> None:
        super().__init__(settings, release_id, if_match)
        self.patch = patch

    def current_view(self, ctx: CommandContext) -> dict[str, Any] | None:
        return detail.release_detail(ctx.session, self.links(ctx), self.entity_id)

    def _content_plans(
        self, ctx: CommandContext, stored: Sequence[Mapping[str, Any]]
    ) -> list[children.ContentPlan]:
        """The resulting contents; a Work already in the Release keeps its coverage and
        ``all_seasons_known`` when the item omits them (api-contract §8.13)."""
        kept = {c["work_id"]: c for c in stored}
        plans = []
        for i, item in enumerate(self.patch.contents or []):
            work = _get_work(ctx.session, item.work_id)
            old = kept.get(work.id)
            if item.season_coverage is not None:
                coverage = children.coverage_dicts(item.season_coverage)
            else:
                coverage = list(old["season_coverage"]) if old is not None else []
            known = item.all_seasons_known
            if known is None and old is not None and work.type == "TV_SERIES":
                # Clearing the coverage with ``[]`` also clears a kept "all seasons known"
                # (api-contract §8.13; it needs coverage rows to mean anything).
                known = False if coverage == [] else old["all_seasons_known"]
            loc: Loc = ("body", "contents", i)
            plans.append(
                ContentPlan(
                    work_id=work.id,
                    work_type=work.type,
                    content_role=item.content_role,
                    notes=item.notes,
                    all_seasons_known=known,
                    coverage=coverage,
                    loc=loc,
                    work_loc=(*loc, "work_id"),
                )
            )
        return plans

    def load_pre_state(self, ctx: CommandContext) -> UpdatePreState:
        session = ctx.session
        release = _get_release(session, self.entity_id)
        values = _values(release, RELEASE_FIELDS)
        values["formats"] = children.formats_of(session, release.id)
        stored_contents = children.release_contents_of(session, release.id)
        values["contents"] = _contents_snapshot(stored_contents)
        changes = _patch_changes(self.patch)
        extra: dict[str, Any] = {"stored_contents": stored_contents}
        if "contents" in changes:
            plans = self._content_plans(ctx, stored_contents)
            extra["plans"] = plans
            changes["contents"] = [p.snapshot() for p in plans]
        change = CatalogChange(updates="release", changed_fields=_changed(values, changes))
        return UpdatePreState(release.id, release.revision, values, changes, change, extra)

    def execute(self, ctx: CommandContext, pre_state: UpdatePreState) -> CommandResult:
        changes, changed = pre_state.changes, pre_state.catalog_change.changed_fields
        if not changes:
            raise _nothing_to_do()
        session = ctx.session
        result = {**pre_state.values, **changes}
        errors = _release_rule_errors(result, ("body",))
        registry = children.load_format_registry(session)
        formats: Sequence[ReleaseFormatInput] | None = self.patch.formats
        if formats is not None:
            errors += children.format_input_errors(formats, registry, ("body", "formats"))
        format_count = len(result["formats"])
        verified_loc: Loc = ("body", "formats" if "formats" in changes else "metadata_state")
        errors += verified_requires_format_error(
            result["metadata_state"], format_count, verified_loc
        )
        plans: list[ContentPlan] | None = pre_state.extra.get("plans")
        if plans is not None:
            errors += children.content_plan_errors(plans)
            # INV-17: a Work stays in the Release while a session names the Release for it.
            stored_works = {c["work_id"] for c in pre_state.extra["stored_contents"]}
            removed = stored_works - {p.work_id for p in plans}
            if _sessions_naming_release(session, self.entity_id, removed):
                errors.append(
                    FieldError(
                        ("body", "contents"),
                        "release_content_referenced_by_activity",
                        "Reading or viewing history names this Release for a Work you are "
                        "removing; correct those sessions first.",
                    )
                )
        holding_ids: list[str] = []
        if formats is not None and "formats" in changed and not errors:
            kinds = registry.kinds([f.code for f in formats])
            holdings = {
                str(h.id): str(h.ownership_kind)
                for h in session.execute(
                    text("SELECT id, ownership_kind FROM holdings WHERE release_id = :id"),
                    {"id": self.entity_id},
                )
            }
            holding_ids = holdings_incompatible_with(holdings, kinds)
            if holding_ids:
                errors.append(
                    FieldError(
                        ("body", "formats"),
                        "formats_incompatible_with_holdings",
                        "These holdings would no longer fit the release's formats: "
                        f"{', '.join(holding_ids)}. INV-05 applies to every copy, including "
                        "retired ones: move them to a matching release or change their "
                        "ownership kind first.",
                    )
                )
        _raise_if(errors, **({"holding_ids": holding_ids} if holding_ids else {}))
        if (unchanged := self._unchanged(ctx, pre_state)) is not None:
            return unchanged
        release = _get_release(session, self.entity_id)
        works_before = detail.release_work_ids(session, release.id)
        before = self._apply(ctx, release, pre_state, RELEASE_FIELDS)
        if "formats" in changed and formats is not None:
            children.stage_formats(ctx, release.id, formats)
        if "contents" in changed and plans is not None:
            children.stage_contents(ctx, release.id, plans, replace=True)
        works_after = detail.release_work_ids(session, release.id)
        after = {k: getattr(release, k) for k in before if k in RELEASE_FIELDS}
        if "formats" in changed:
            after["formats"] = children.formats_of(session, release.id)
        if "contents" in changed:
            after["contents"] = changes["contents"]
        ctx.audit(
            AuditEntry(
                action="release.updated",
                entity_type="release",
                entity_id=release.id,
                summary=f"Release updated: {', '.join(before)}",
                before=before,
                after=after,
                work_id=works_after[0] if works_after else None,
            )
        )
        if "formats" in changes or "contents" in changes:
            children.format_warning(ctx, release.id, format_count)
            stored = pre_state.extra["stored_contents"]
            children.coverage_warnings(
                ctx,
                release.id,
                plans
                if plans is not None
                else [
                    ContentPlan(
                        c["work_id"],
                        c["work_type"],
                        c["content_role"],
                        c["notes"],
                        c["all_seasons_known"],
                        c["season_coverage"],
                    )
                    for c in stored
                ],
            )
        # INV-30: release names and identifiers are part of each Work's document, before and
        # after a contents change.
        ctx.touch_work(*works_before, *works_after)
        body = self.current_view(ctx)
        assert body is not None
        return CommandResult(body=body, resource_type="release", resource_id=release.id)
