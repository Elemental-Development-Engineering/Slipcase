"""Catalog domain commands (plan §6.5, M1-06, M2-01..M2-06, M2-09; ADR-0002, ADR-0003 §2, D5, D20).

Each command runs through :class:`accession.services.pipeline.Pipeline`, which gives it one
``BEGIN IMMEDIATE`` transaction: a failure anywhere leaves no rows. Entity commands and the
composite share the same staging functions, so the composite is exactly "the entity commands in
one transaction":

* :class:`AddWork` (``POST /works``), :class:`UpdateWork` — Works with creators and series;
* :class:`AddRelease` (``POST /releases``), :class:`UpdateRelease` — Releases with formats,
  ``release_contents`` and TV season coverage;
* :class:`AddHolding`, :class:`UpdateHolding` — Holdings with location / digital provider;
* :class:`CreateCatalogEntry` — Work(s) + Release + optional Holding (D20 matrix, §8.15).

Identifier sub-routes are in :mod:`accession.services.catalog.identifiers`; media formats,
locations and digital providers in :mod:`accession.services.catalog.reference`.

Hook use: ``load_pre_state`` checks the request shape against stored rows (``404`` for unknown
references, matrix ``422``s) and snapshots the pre-change state, including the
:class:`~accession.domain.catalog_review.CatalogChange` the review policy judges;
``check_precondition`` enforces ``If-Match`` / ``expected_revision`` (D5, M2-09); ``execute``
checks the remaining invariants (INV-01, 04-06, 08, 10, 11, 23, 24, release date/year), then
``400 INVALID_IDENTIFIER`` and ``409 POSSIBLE_DUPLICATE`` (a new Release is never merged
silently), and stages the writes, the audit entries (INV-27) and the touched Works for the search
index (INV-30). Child edits bump their parent's revision exactly once (INV-23).

DB-005 (``activity_sessions``, M5): INV-17 is kept here too. Moving a Holding to another
Release moves the edition context of every session naming the copy (each audited), or fails
when the new Release lacks a session's Work; a Release cannot drop a Work while a session names
the Release for it. INV-24 refuses a Work type change while the Work has sessions.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, ClassVar

from pydantic import BaseModel
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from accession.config import Settings
from accession.db.models import (
    ActivitySession,
    DigitalProvider,
    Holding,
    Location,
    Person,
    Release,
    Work,
)
from accession.domain.catalog import normalize_title, release_year_matches_date
from accession.domain.catalog_review import CatalogChange
from accession.domain.clock import new_id
from accession.domain.formats import (
    holdings_incompatible_with,
    ownership_kind_format_errors,
    verified_requires_format_error,
)
from accession.domain.identifier_rules import WORK_SCHEME_TYPES, matches_evidence
from accession.domain.inventory import placement_errors
from accession.domain.works import all_seasons_known_after_type_change, work_type_change_errors
from accession.errors import AppError, ErrorCode, FieldError, validation_failed
from accession.jobs.model import JobRecord
from accession.schemas.catalog import (
    AdditionalExistingWork,
    AdditionalNewWork,
    CatalogEntryRequest,
    ClaimEvidence,
    HoldingCreateRequest,
    HoldingFields,
    HoldingPatch,
    NewReleaseInput,
    ReleaseCreateRequest,
    ReleaseFields,
    ReleaseFormatInput,
    ReleasePatch,
    WorkFields,
    WorkPatch,
)
from accession.security.actor import Scope
from accession.services.audit import AuditEntry
from accession.services.catalog import candidates, children, detail, provenance, views
from accession.services.catalog.children import ContentPlan, FormatRegistry, IdentifierPlan
from accession.services.catalog.views import UiLinks
from accession.services.pipeline import Command, CommandContext, CommandResult

__all__ = [
    "HOLDING_FIELDS",
    "RELEASE_FIELDS",
    "UNWIRED_M2_FIELDS",
    "WORK_FIELDS",
    "AddHolding",
    "AddRelease",
    "AddWork",
    "CatalogCommand",
    "CreateCatalogEntry",
    "UpdateHolding",
    "UpdateRelease",
    "UpdateWork",
    "check_revision",
    "created",
    "expected_revision",
    "not_found",
    "parse_if_match",
    "reject_unwired_m2_fields",
]

WORK_FIELDS: tuple[str, ...] = (
    "type",
    "title",
    "sort_title",
    "description",
    "original_year",
    "primary_language",
    "metadata_state",
)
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

Loc = tuple[str | int, ...]


# --------------------------------------------------------------------------- errors


def not_found(resource_type: str, resource_id: str) -> AppError:
    return AppError(
        404,
        ErrorCode.NOT_FOUND,
        f"{resource_type.replace('_', ' ').capitalize()} not found.",
        details={"resource_type": resource_type, "id": resource_id},
        hint=f"Check the {resource_type.replace('_', ' ')} id; list or search to find it.",
    )


def _invalid(loc: Loc, code: str, message: str, *, reason: str | None = None) -> AppError:
    return validation_failed([FieldError(loc, code, message)], reason=reason or code)


_IF_MATCH = re.compile(r'"([1-9][0-9]{0,17})"')


def parse_if_match(value: str | None) -> int | None:
    """``If-Match: "<revision>"`` (a quoted integer); weak validators are rejected (§1.1)."""
    if value is None:
        return None
    raw = value.strip()
    if raw.startswith("W/"):
        raise _invalid(
            ("header", "If-Match"),
            "weak_validator_not_allowed",
            'If-Match takes a strong validator: the quoted revision, e.g. "3".',
        )
    match = _IF_MATCH.fullmatch(raw)
    if match is None:
        raise _invalid(
            ("header", "If-Match"),
            "invalid_if_match",
            'If-Match must be the quoted revision, e.g. "3".',
        )
    return int(match.group(1))


def expected_revision(if_match: str | None, body_value: int | None) -> int | None:
    """The expected revision from ``If-Match`` or the body; ``422`` if both differ (§1)."""
    header = parse_if_match(if_match)
    if header is not None and body_value is not None and header != body_value:
        raise _invalid(
            ("header", "If-Match"),
            "revision_precondition_mismatch",
            "If-Match and expected_revision name different revisions.",
        )
    return header if header is not None else body_value


def check_revision(
    resource: str,
    expected: int | None,
    current: int,
    current_view: Callable[[], Any],
    *,
    required: bool = True,
) -> None:
    """D5: ``428`` without an expected revision (when ``required``), ``409`` when it is stale."""
    if expected is None:
        if not required:
            return
        raise AppError(
            428,
            ErrorCode.PRECONDITION_REQUIRED,
            f"Updating a {resource} needs its current revision.",
            details={"current_revision": current},
            hint=f'Retry with If-Match: "{current}" (or body expected_revision).',
        )
    if expected != current:
        raise AppError(
            409,
            ErrorCode.REVISION_CONFLICT,
            f"{resource.capitalize()} was modified by another actor.",
            details={"current_revision": current, "current": current_view()},
            hint=f'GET the resource, reapply your change, and retry with If-Match: "{current}".',
        )


# --------------------------------------------------------------------------- invariant checks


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


def _raise_if(errors: list[FieldError], **details: Any) -> None:
    if errors:
        reason = errors[0].code if len({e.code for e in errors}) == 1 else None
        error = validation_failed(errors, reason=reason)
        error.details.update(details)
        raise error


def _nothing_to_do(loc: Loc = ("body",)) -> AppError:
    return _invalid(loc, "nothing_to_do", "The request changes nothing.")


# --------------------------------------------------------------------------- M2 guard

#: Request fields the M2 schemas accept (api-contract §8.11) but no command applies yet. Setting
#: one gives ``422 m2_field_not_yet_supported`` instead of silently dropping it. Wave 2 wired
#: every catalog field, so the map is empty; the guard stays for later milestones' fields.
UNWIRED_M2_FIELDS: dict[type[BaseModel], frozenset[str]] = {}


def _unwired(model: BaseModel, loc: Loc) -> list[FieldError]:
    errors: list[FieldError] = []
    for cls, names in UNWIRED_M2_FIELDS.items():
        if isinstance(model, cls):
            errors.extend(
                FieldError(
                    (*loc, name),
                    "m2_field_not_yet_supported",
                    f"{name} is part of the M2 contract but is not available on this server yet.",
                )
                for name in sorted(names & model.model_fields_set)
            )
    return errors


def reject_unwired_m2_fields(model: BaseModel, loc: Loc = ("body",)) -> None:
    """Fail closed on M2 fields that are not wired yet (see :data:`UNWIRED_M2_FIELDS`)."""
    errors = _unwired(model, loc)
    if isinstance(model, CatalogEntryRequest):
        for part in ("work", "release", "holding"):
            child = getattr(model, part)
            if isinstance(child, BaseModel):
                errors.extend(_unwired(child, (*loc, part)))
    unique: dict[tuple[str | int, ...], FieldError] = {}
    for error in errors:
        unique.setdefault(error.loc, error)
    _raise_if(list(unique.values()))


# --------------------------------------------------------------------------- lookups


def _get_work(session: Session, work_id: str) -> Work:
    work = session.get(Work, work_id)
    if work is None:
        raise not_found("work", work_id)
    return work


def _get_release(session: Session, release_id: str) -> Release:
    release = session.get(Release, release_id)
    if release is None:
        raise not_found("release", release_id)
    return release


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


def _values(row: Any, fields: Sequence[str]) -> dict[str, Any]:
    return {f: getattr(row, f) for f in fields}


def _possible_duplicates(session: Session, work_type: str, title: str) -> list[str]:
    """Same-type Works whose normalised title matches (warning ``POSSIBLE_DUPLICATE_WORK``)."""
    key = normalize_title(title)
    if not key:
        return []
    rows = session.execute(text("SELECT id, title FROM works WHERE type = :t"), {"t": work_type})
    return sorted(str(r.id) for r in rows if normalize_title(r.title) == key)


def _evidence_matches(session: Session, evidence: ClaimEvidence | None, release_id: str) -> bool:
    """``EXACT_IDENTIFIER`` evidence: a submitted code matches an identifier on the Release."""
    if evidence is None or not evidence.identifiers:
        return False
    stored = detail.stored_identifiers(session, release_id=release_id)
    return matches_evidence([e.model_dump() for e in evidence.identifiers], stored)


# --------------------------------------------------------------------------- staging: works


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


def _initial_provenance(
    ctx: CommandContext,
    values: Mapping[str, Any],
    tracked: Sequence[str],
    overrides: Mapping[str, Mapping[str, Any]] | None,
) -> str | None:
    """``field_provenance`` of a new row: the sent values as ``MANUAL_ENTRY``, except the
    fields taken from a candidate (``overrides``)."""
    filled = [f for f in tracked if values.get(f) not in (None, "", [])]
    entries = provenance.manual_entries(ctx.actor, ctx.now, filled)
    for key, entry in (overrides or {}).items():
        if key in filled:
            entries[key] = dict(entry)
    return provenance.encode(entries)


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


# --------------------------------------------------------------------------- staging: releases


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


# --------------------------------------------------------------------------- staging: holdings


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


# --------------------------------------------------------------------------- base


class CatalogCommand(Command):
    required_scopes: ClassVar[tuple[Scope | str, ...]] = (Scope.CATALOG_WRITE,)

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._links: UiLinks | None = None

    def links(self, ctx: CommandContext) -> UiLinks:
        if self._links is None:
            self._links = views.links_for(ctx.session, self.settings)
        return self._links


_RESOURCE_PATHS = {
    "work": "works",
    "release": "releases",
    "holding": "holdings",
    "identifier": "identifiers",
    "media_format": "media-formats",
    "location": "locations",
    "digital_provider": "digital-providers",
}


def created(resource: str, body: dict[str, Any], rid: str) -> CommandResult:
    """A ``201`` result with ``Location`` (the pipeline rebuilds it on replay)."""
    return CommandResult(
        body=body,
        status=201,
        resource_type=resource,
        resource_id=rid,
        headers={"Location": f"/api/v1/{_RESOURCE_PATHS[resource]}/{rid}"},
    )


@dataclass(frozen=True, slots=True)
class _Created:
    catalog_change: CatalogChange
    extra: dict[str, Any] = field(default_factory=dict)


def _create_operation(command: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "command": command,
        "target_entity_type": None,
        "target_id": None,
        "expected_revision": None,
        "payload": payload,
    }


# --------------------------------------------------------------------------- composite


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
        reject_unwired_m2_fields(self.request)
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
            from accession.services import ai_staging  # ai_staging → services.ai → catalog

            if release.mode != "new":
                raise _invalid(
                    ("body", "attach_analysis_image"),
                    "attach_needs_new_release",
                    "An analysis photo is kept on the new Release of the entry; upload it to "
                    "an existing Release with POST /images.",
                )
            self.attach_job = ai_staging.check_attachable(
                session, ctx.actor, self.request.attach_analysis_image, ctx.now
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
            from accession.services import ai_staging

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


# --------------------------------------------------------------------------- works


class AddWork(CatalogCommand):
    """``POST /api/v1/works``: a Work with no Releases (INV-02), with creators, series and
    Work identifiers (api-contract §8.12)."""

    name: ClassVar[str] = "AddWork"

    def __init__(self, settings: Settings, data: WorkFields) -> None:
        super().__init__(settings)
        self.data = data

    def load_pre_state(self, ctx: CommandContext) -> Any:
        reject_unwired_m2_fields(self.data)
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


@dataclass(frozen=True, slots=True)
class UpdatePreState:
    entity_id: str
    revision: int
    values: dict[str, Any]
    changes: dict[str, Any]
    catalog_change: CatalogChange
    extra: dict[str, Any] = field(default_factory=dict)


def _patch_changes(patch: Any) -> dict[str, Any]:
    """The fields a merge-patch sets. Whole-set child lists (``creators``, ``formats``, ...) are
    dumped item by item *with* defaults, so an item that omits an optional key compares equal to
    the stored row (R1-01: a re-sent unchanged set is a no-op, not a revision bump)."""
    changes: dict[str, Any] = patch.model_dump(exclude_unset=True, exclude={"expected_revision"})
    for key, value in changes.items():
        items = getattr(patch, key)
        if isinstance(value, list) and items and all(isinstance(i, BaseModel) for i in items):
            changes[key] = [i.model_dump() for i in items]
    return changes


def _changed(values: Mapping[str, Any], changes: Mapping[str, Any]) -> frozenset[str]:
    return frozenset(k for k, v in changes.items() if values.get(k) != v)


class _UpdateCommand(CatalogCommand):
    entity: ClassVar[str]
    patch: WorkPatch | ReleasePatch | HoldingPatch

    def __init__(self, settings: Settings, entity_id: str, if_match: str | None) -> None:
        super().__init__(settings)
        self.entity_id = entity_id
        self.if_match = if_match
        self.expected: int | None = None
        #: ``field_provenance`` entries for fields taken from a candidate (AcceptCandidate);
        #: every other changed field is recorded as ``MANUAL_ENTRY``.
        self.provenance_overrides: dict[str, Mapping[str, Any]] = {}

    def current_view(self, ctx: CommandContext) -> dict[str, Any] | None:
        raise NotImplementedError

    def check_precondition(self, ctx: CommandContext, pre_state: UpdatePreState) -> None:
        expected = expected_revision(self.if_match, self.patch.expected_revision)
        self.expected = expected
        check_revision(self.entity, expected, pre_state.revision, lambda: self.current_view(ctx))

    def proposal_operation(self, pre_state: Any) -> dict[str, Any]:
        return {
            "command": self.name,
            "target_entity_type": self.entity,
            "target_id": self.entity_id,
            "expected_revision": self.expected,
            "payload": self.patch.model_dump(
                mode="json", exclude_unset=True, exclude={"expected_revision"}
            ),
        }

    def _unchanged(self, ctx: CommandContext, pre: UpdatePreState) -> CommandResult | None:
        """The ``200`` no-op result when every patched field already has its value (R1-21).

        Nothing is committed, so there is no revision bump (INV-23 counts committed updates) and
        no audit row (INV-27 counts committed mutations). An empty body is ``422 nothing_to_do``.
        """
        if not pre.changes:
            raise _nothing_to_do()
        if pre.catalog_change.changed_fields:
            return None
        body = self.current_view(ctx)
        assert body is not None
        return CommandResult(
            body=body, resource_type=self.entity, resource_id=self.entity_id, mutated=False
        )

    def _apply(
        self, ctx: CommandContext, row: Any, pre: UpdatePreState, scalars: Sequence[str]
    ) -> dict[str, Any]:
        """Apply the changed scalar fields and bump the revision by exactly 1 (INV-23); child
        sets are staged by the caller. Returns ``before`` for every changed field."""
        keys = pre.catalog_change.changed_fields
        assert keys, "a no-op update must not reach _apply"
        for key in keys & frozenset(scalars):
            setattr(row, key, pre.changes[key])
        tracked = {"work": provenance.WORK_TRACKED, "release": provenance.RELEASE_TRACKED}.get(
            self.entity, ()
        )
        if tracked and keys & frozenset(tracked):
            entries = provenance.decode(row.field_provenance)
            for key in sorted(keys & frozenset(tracked)):
                override = self.provenance_overrides.get(key)
                entries[key] = (
                    dict(override)
                    if override is not None
                    else provenance.manual_entries(ctx.actor, ctx.now, [key])[key]
                )
            row.field_provenance = provenance.encode(entries)
        row.revision = pre.revision + 1
        row.modified_by_actor = ctx.actor.label
        row.updated_at = ctx.now
        ctx.session.flush()
        return {k: pre.values[k] for k in sorted(keys)}


def _activity_count(session: Session, work_id: str) -> int:
    return int(
        session.execute(
            text("SELECT count(*) FROM activity_sessions WHERE work_id = :id"), {"id": work_id}
        ).scalar_one()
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


def _bump(ctx: CommandContext, row: Any) -> None:
    row.revision = row.revision + 1
    if hasattr(row, "modified_by_actor"):
        row.modified_by_actor = ctx.actor.label
    row.updated_at = ctx.now
    ctx.session.flush()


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
        reject_unwired_m2_fields(self.patch)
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


# --------------------------------------------------------------------------- releases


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
        reject_unwired_m2_fields(self.patch)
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


# --------------------------------------------------------------------------- holdings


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
        reject_unwired_m2_fields(self.request)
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
        reject_unwired_m2_fields(self.patch)
        holding = ctx.session.get(Holding, self.entity_id)
        if holding is None:
            raise not_found("holding", self.entity_id)
        values = _values(holding, HOLDING_FIELDS)
        changes = _patch_changes(self.patch)
        changed = _changed(values, changes)
        change = CatalogChange(
            updates="holding",
            changed_fields=changed,
            retires_holding="status" in changed and changes["status"] != "OWNED",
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
