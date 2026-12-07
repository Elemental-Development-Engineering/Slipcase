"""Create a complete catalog entry in one transaction."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar

from slipcase.config import Settings
from slipcase.db.models import (
    Release,
    Work,
)
from slipcase.domain.catalog_review import CatalogChange
from slipcase.errors import FieldError
from slipcase.jobs.model import JobRecord
from slipcase.schemas.catalog import (
    AdditionalExistingWork,
    AdditionalNewWork,
    CatalogEntryRequest,
    NewReleaseInput,
    WorkFields,
)
from slipcase.services.catalog import candidates, children, detail
from slipcase.services.catalog.children import ContentPlan, IdentifierPlan
from slipcase.services.catalog.command_base import (
    CatalogCommand,
    Loc,
    _create_operation,
    _get_release,
    _get_work,
    _invalid,
    _raise_if,
    created,
)
from slipcase.services.catalog.holding_commands import (
    _evidence_matches,
    _format_kinds,
    _holding_create_errors,
    _owned_count,
    _require_person,
    _require_place,
    _stage_holding,
    _warn_already_owned,
)
from slipcase.services.catalog.release_commands import (
    NewRelease,
    _check_duplicates,
    _new_release_errors,
    _stage_release,
)
from slipcase.services.catalog.views import UiLinks
from slipcase.services.catalog.work_commands import (
    _plan_work_identifiers,
    _stage_work,
    _warn_duplicates,
    _work_field_errors,
)
from slipcase.services.pipeline import CommandContext, CommandResult


@dataclass(slots=True)
class EntryPreState:
    work_id: str | None  # an existing Work named by the entry
    work_type: str | None  # its type (or the new Work's)
    release_id: str | None  # an existing Release named by the entry
    release_work_ids: tuple[str, ...]
    owned_count: int
    release_format_kinds: list[str]
    #: ``additional_works[]`` existing items: ``{index: work type}``.
    additional_types: dict[int, str]
    catalog_change: CatalogChange


def _entry_plans(req: CatalogEntryRequest, pre: EntryPreState) -> list[ContentPlan]:
    """The new Release's contents: the entry Work (seq 1), then ``additional_works`` (2..n).

    A Work being created has a placeholder id (``new:<n>``) until it is staged.
    """
    release = req.release
    assert isinstance(release, NewReleaseInput) and pre.work_type is not None
    entry_id = pre.work_id or "new:entry"
    plans = [
        ContentPlan(
            work_id=entry_id,
            work_type=pre.work_type,
            content_role=release.content_role,
            notes=release.content_notes,
            all_seasons_known=release.all_seasons_known,
            coverage=children.coverage_dicts(release.season_coverage),
            loc=("body", "release"),
            work_loc=("body", "work"),
        )
    ]
    for i, item in enumerate(release.additional_works):
        loc: Loc = ("body", "release", "additional_works", i)
        if isinstance(item, AdditionalExistingWork):
            work_id, work_type = item.work_id, pre.additional_types[i]
        else:
            work_id, work_type = f"new:{i}", item.type
        plans.append(
            ContentPlan(
                work_id=work_id,
                work_type=work_type,
                content_role=item.content_role,
                notes=item.content_notes,
                all_seasons_known=item.all_seasons_known,
                coverage=children.coverage_dicts(item.season_coverage),
                loc=loc,
                work_loc=(*loc, "work_id"),
            )
        )
    return plans


def _entry_work(w: Work, links: UiLinks) -> dict[str, Any]:
    return {
        "id": w.id,
        "type": w.type,
        "title": w.title,
        "metadata_state": w.metadata_state,
        "revision": w.revision,
        "ui_url": links.work(w.id),
    }


class CreateCatalogEntry(CatalogCommand):
    """``POST /api/v1/catalog-entries`` (D20; api-contract §8.5 matrix, §8.15)."""

    name: ClassVar[str] = "CreateCatalogEntry"

    def __init__(self, settings: Settings, request: CatalogEntryRequest) -> None:
        super().__init__(settings)
        self.request = request
        #: M4: the candidate this entry is built from (``candidate_id``), once applied.
        self.candidate: candidates.EntryCandidate | None = None
        #: M7: the photo analysis whose staged photo the entry keeps (``attach_analysis_image``).
        self.attach_job: JobRecord | None = None

    def load_pre_state(self, ctx: CommandContext) -> EntryPreState:
        if self.candidate is None:
            self.request, self.candidate = candidates.apply_to_entry(
                ctx.session, self.request, ctx.actor, ctx.now
            )
        work, release, holding = self.request.work, self.request.release, self.request.holding
        if release.mode == "new" and work is None:
            raise _invalid(
                ("body", "work"),
                "release_requires_content",
                "A new Release needs a Work: send work as new or existing.",
            )
        if release.mode == "existing":
            if work is not None and work.mode == "new":
                raise _invalid(
                    ("body", "work"),
                    "work_release_mismatch",
                    "An existing Release cannot take a new Work; use release mode new.",
                )
            if holding is None:
                raise _invalid(
                    ("body", "holding"),
                    "nothing_to_do",
                    "With an existing Release the entry must add a holding.",
                )
        session = ctx.session
        work_id = work_type = None
        if work is not None and work.mode == "existing":
            row = _get_work(session, work.work_id)
            work_id, work_type = row.id, row.type
        elif work is not None:
            work_type = work.type
        additional_types: dict[int, str] = {}
        if isinstance(release, NewReleaseInput):
            for i, item in enumerate(release.additional_works):
                if isinstance(item, AdditionalExistingWork):
                    additional_types[i] = _get_work(session, item.work_id).type
        release_id: str | None = None
        release_work_ids: tuple[str, ...] = ()
        owned = 0
        state: str | None = None
        kinds: list[str] = []
        evidence = False
        if release.mode == "existing":
            row_r = _get_release(session, release.release_id)
            release_id, state = row_r.id, row_r.metadata_state
            release_work_ids = tuple(detail.release_work_ids(session, row_r.id))
            if work_id is not None and work_id not in release_work_ids:
                raise _invalid(
                    ("body", "work", "work_id"),
                    "release_does_not_contain_work",
                    "The Release does not contain this Work.",
                )
            owned = _owned_count(session, row_r.id)
            kinds = _format_kinds(session, row_r.id)
            evidence = _evidence_matches(session, self.request.evidence, row_r.id)
        if holding is not None:
            _require_person(session, holding.owner_person_id)
            _require_place(session, holding.location_id, holding.digital_provider_id)
        if self.request.attach_analysis_image is not None:
            from slipcase.services import ai_staging  # ai_staging → services.ai → catalog

            if release.mode != "new":
                raise _invalid(
                    ("body", "attach_analysis_image"),
                    "attach_needs_new_release",
                    "An analysis photo is kept on the new Release of the entry; upload it to "
                    "an existing Release with POST /images.",
                )
            self.attach_job = ai_staging.check_attachable(
                session, ctx.actor, self.request.attach_analysis_image, ctx.now, self.settings
            )
        change = CatalogChange(
            creates_work=(work is not None and work.mode == "new")
            or any(
                isinstance(i, AdditionalNewWork) for i in getattr(release, "additional_works", ())
            ),
            creates_release=release.mode == "new",
            adds_holding=holding is not None,
            target_release_state=state,
            exact_identifier_evidence=evidence,
        )
        return EntryPreState(
            work_id,
            work_type,
            release_id,
            release_work_ids,
            owned,
            kinds,
            additional_types,
            change,
        )

    def proposal_operation(self, pre_state: Any) -> dict[str, Any]:
        return _create_operation(
            self.name, self.request.model_dump(mode="json", exclude_unset=True)
        )

    def execute(self, ctx: CommandContext, pre_state: EntryPreState) -> CommandResult:
        req = self.request
        session = ctx.session
        registry = children.load_format_registry(session)
        errors: list[FieldError] = []
        spec: NewRelease | None = None
        new_release = req.release if isinstance(req.release, NewReleaseInput) else None
        if req.work is not None and isinstance(req.work, WorkFields):
            errors += _work_field_errors(req.work, ("body", "work"))
        if new_release is not None:
            for i, item in enumerate(new_release.additional_works):
                if isinstance(item, AdditionalNewWork):
                    errors += _work_field_errors(item, ("body", "release", "additional_works", i))
            spec = NewRelease(
                new_release,
                _entry_plans(req, pre_state),
                new_release.formats,
                new_release.identifiers,
                ("body", "release"),
            )
            errors += _new_release_errors(spec, registry)
        if req.holding is not None:
            kinds = (
                registry.kinds([f.code for f in spec.formats])
                if spec is not None
                else pre_state.release_format_kinds
            )
            errors += _holding_create_errors(req.holding, kinds, ("body", "holding"))
        _raise_if(errors)

        # 400 INVALID_IDENTIFIER, then 409 POSSIBLE_DUPLICATE: still nothing staged.
        work_ids_plan: list[IdentifierPlan] = []
        if req.work is not None and isinstance(req.work, WorkFields):
            work_ids_plan = _plan_work_identifiers(req.work, ("body", "work"))
        additional_plans: dict[int, list[IdentifierPlan]] = {}
        release_plans: list[IdentifierPlan] = []
        if new_release is not None:
            for i, item in enumerate(new_release.additional_works):
                if isinstance(item, AdditionalNewWork):
                    loc: Loc = ("body", "release", "additional_works", i)
                    additional_plans[i] = _plan_work_identifiers(item, loc)
            release_plans = children.plan_identifiers(
                new_release.identifiers, "RELEASE", ("body", "release", "identifiers")
            )
            _check_duplicates(session, release_plans, req.acknowledge_duplicates)

        overrides = self.candidate
        work_id = pre_state.work_id
        if req.work is not None and isinstance(req.work, WorkFields):
            _warn_duplicates(ctx, req.work.type, req.work.title)
            work_id = _stage_work(
                ctx, req.work, work_ids_plan, overrides.work_overrides if overrides else None
            ).id
        additional: list[tuple[str, bool]] = []
        if spec is not None and new_release is not None:
            assert work_id is not None
            spec.contents[0].work_id = work_id
            for i, item in enumerate(new_release.additional_works):
                if isinstance(item, AdditionalNewWork):
                    _warn_duplicates(ctx, item.type, item.title)
                    staged = _stage_work(ctx, item, additional_plans[i])
                    additional.append((staged.id, True))
                else:
                    additional.append((item.work_id, False))
                spec.contents[i + 1].work_id = additional[-1][0]
            release_id = _stage_release(
                ctx, spec, release_plans, overrides.release_overrides if overrides else None
            ).id
        else:
            assert pre_state.release_id is not None
            release_id = pre_state.release_id
            work_id = work_id or pre_state.release_work_ids[0]
        holding = None
        if req.holding is not None:
            holding = _stage_holding(ctx, release_id, req.holding, work_id)
            if new_release is None:
                _warn_already_owned(ctx, pre_state.owned_count)
        if overrides is not None:
            _, accepted = candidates.mark_entry_accepted(
                session,
                overrides,
                actor=ctx.actor,
                now=ctx.now,
                work_id=work_id if req.work is not None and req.work.mode == "new" else None,
                release_id=release_id if new_release is not None else None,
            )
            ctx.audit(accepted)
        attached_image_id: str | None = None
        if self.attach_job is not None:
            from slipcase.services import ai_staging

            assert new_release is not None
            attached_image_id = ai_staging.attach_staged(
                ctx, self.settings, self.attach_job, release_id=release_id, work_id=work_id
            )

        links = self.links(ctx)
        w = session.get(Work, work_id)
        r = session.get(Release, release_id)
        assert w is not None and r is not None
        extra_works = []
        for aid, _ in additional:
            aw = session.get(Work, aid)
            assert aw is not None
            extra_works.append(_entry_work(aw, links))
        body: dict[str, Any] = {
            "work": _entry_work(w, links),
            "additional_works": extra_works,
            "release": {
                "id": r.id,
                "label": detail.release_label_for(session, r.id),
                "metadata_state": r.metadata_state,
                "revision": r.revision,
                "ui_url": links.release(r.id),
            },
            "holding": None,
            "created": {
                "work": req.work is not None and req.work.mode == "new",
                "release": new_release is not None,
                "holding": holding is not None,
                "additional_works": [is_new for _, is_new in additional],
            },
            "attached_image_id": attached_image_id,
        }
        if holding is not None:
            body["holding"] = {
                "id": holding.id,
                "ownership_kind": holding.ownership_kind,
                "status": holding.status,
                "revision": holding.revision,
                "ui_url": links.holding(holding.id),
            }
            return created("holding", body, holding.id)
        return created("release", body, r.id)
