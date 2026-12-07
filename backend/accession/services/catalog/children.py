"""Child rows edited through their parent (api-contract §8.11 "Arrays are whole sets", INV-23).

Creators and series memberships belong to a Work; formats, contents and season coverage to a
Release; identifiers to either. Each helper here validates a whole requested set with the pure
rules in :mod:`accession.domain` (field errors with stable codes) or stages its rows. Callers
bump the parent's revision exactly once and write the audit row; these helpers never do.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from accession.db.models import (
    Identifier,
    ReleaseContent,
    ReleaseFormat,
    ReleaseSeasonCoverage,
    SeriesGroup,
    SeriesMember,
    WorkCreator,
)
from accession.domain.clock import new_id
from accession.domain.coverage import (
    CoverageRow,
    all_seasons_known_default,
    all_seasons_known_errors,
    coverage_errors,
)
from accession.domain.formats import FormatLine, release_format_errors
from accession.domain.identifier_rules import (
    IdentifierInput as DomainIdentifierInput,
)
from accession.domain.identifier_rules import (
    IdentifierRejected,
    OwnerKind,
    PreparedIdentifier,
    StoredIdentifier,
    collision_warning,
    find_collisions,
    find_same_owner,
    owner_errors,
    prepare_identifier,
)
from accession.domain.works import (
    CreatorLine,
    SeriesLine,
    creator_errors,
    series_errors,
    series_key,
)
from accession.errors import AppError, ErrorCode, FieldError
from accession.schemas.catalog import (
    CreatorInput,
    ReleaseFormatInput,
    SeasonCoverageInput,
    SeriesMembershipInput,
)
from accession.schemas.identifiers import IdentifierInput
from accession.services.audit import AuditEntry
from accession.services.catalog import detail
from accession.services.pipeline import CommandContext

__all__ = [
    "ContentPlan",
    "FormatRegistry",
    "IdentifierPlan",
    "content_plan_errors",
    "coverage_dicts",
    "creators_of",
    "formats_of",
    "invalid_identifier",
    "load_format_registry",
    "plan_identifiers",
    "release_contents_of",
    "same_identifier",
    "series_of",
    "stage_contents",
    "stage_creators",
    "stage_formats",
    "stage_identifier",
    "stage_series",
    "warn_identifier",
]

Loc = tuple[str | int, ...]

# --------------------------------------------------------------------------- creators


def creators_of(session: Session, work_id: str) -> list[dict[str, Any]]:
    return [
        {"name": r.name, "role": r.role, "role_detail": r.role_detail}
        for r in session.execute(
            text(
                "SELECT name, role, role_detail FROM work_creators WHERE work_id = :id "
                "ORDER BY position, id"
            ),
            {"id": work_id},
        )
    ]


def creator_input_errors(creators: Sequence[CreatorInput], loc: Loc) -> list[FieldError]:
    return creator_errors([CreatorLine(c.name, c.role, c.role_detail) for c in creators], loc)


def stage_creators(ctx: CommandContext, work_id: str, creators: Sequence[CreatorInput]) -> None:
    """Replace the Work's creators (``position`` 0..n-1 in array order)."""
    ctx.session.execute(text("DELETE FROM work_creators WHERE work_id = :id"), {"id": work_id})
    for position, c in enumerate(creators):
        ctx.session.add(
            WorkCreator(
                id=new_id(),
                work_id=work_id,
                name=c.name,
                role=c.role,
                role_detail=c.role_detail,
                position=position,
                created_at=ctx.now,
            )
        )
    ctx.session.flush()


# --------------------------------------------------------------------------- series


def series_of(session: Session, work_id: str) -> list[dict[str, Any]]:
    """Stored memberships (group name then id), in the request shape."""
    return [
        {"name": r.name, "kind": r.kind, "label": r.label, "sort_index": r.sort_index}
        for r in session.execute(
            text(
                "SELECT g.name, g.kind, m.label, m.sort_index FROM series_members m "
                "JOIN series_groups g ON g.id = m.series_group_id WHERE m.work_id = :id "
                "ORDER BY g.name COLLATE NOCASE, g.id"
            ),
            {"id": work_id},
        )
    ]


def series_set(items: Sequence[Mapping[str, Any]]) -> frozenset[Any]:
    """Comparable form of a membership set (groups match case-insensitively)."""
    return frozenset(
        (series_key(i["name"], i["kind"]), i.get("label"), i.get("sort_index")) for i in items
    )


def series_input_errors(series: Sequence[SeriesMembershipInput], loc: Loc) -> list[FieldError]:
    return series_errors([SeriesLine(s.name, s.kind, s.label, s.sort_index) for s in series], loc)


def _find_or_create_group(ctx: CommandContext, name: str, kind: str, work_id: str) -> str:
    key = series_key(name, kind)
    for row in ctx.session.execute(
        text("SELECT id, name FROM series_groups WHERE kind = :k ORDER BY id"), {"k": kind}
    ):
        if series_key(row.name, kind) == key:
            return str(row.id)
    group = SeriesGroup(id=new_id(), name=name, kind=kind, created_at=ctx.now, updated_at=ctx.now)
    ctx.session.add(group)
    ctx.session.flush()
    ctx.warn(
        "SERIES_CREATED",
        f"Series {name!r} did not exist, so it was created.",
        {"series_group_id": group.id, "name": name, "kind": kind},
    )
    ctx.audit(
        AuditEntry(
            action="series_group.created",
            entity_type="series_group",
            entity_id=group.id,
            summary=f"Series created: {name}",
            after={"name": name, "kind": kind},
            work_id=work_id,
        )
    )
    return group.id


def stage_series(
    ctx: CommandContext, work_id: str, series: Sequence[SeriesMembershipInput]
) -> None:
    """Replace the Work's memberships; groups are found by ``{name, kind}`` or created."""
    ctx.session.execute(text("DELETE FROM series_members WHERE work_id = :id"), {"id": work_id})
    for s in series:
        group_id = _find_or_create_group(ctx, s.name, s.kind, work_id)
        ctx.session.add(
            SeriesMember(
                id=new_id(),
                series_group_id=group_id,
                work_id=work_id,
                label=s.label,
                sort_index=s.sort_index,
                created_at=ctx.now,
            )
        )
    ctx.session.flush()


# --------------------------------------------------------------------------- formats


@dataclass(frozen=True, slots=True)
class FormatRegistry:
    """``{code: (display_name, kind)}`` of every registered format."""

    formats: Mapping[str, tuple[str, str]]

    def kinds(self, codes: Sequence[str]) -> list[str]:
        return [self.formats[c][1] for c in codes if c in self.formats]


def load_format_registry(session: Session) -> FormatRegistry:
    rows = session.execute(text("SELECT code, display_name, kind FROM media_formats"))
    return FormatRegistry({r.code: (r.display_name, r.kind) for r in rows})


def format_input_errors(
    formats: Sequence[ReleaseFormatInput], registry: FormatRegistry, loc: Loc
) -> list[FieldError]:
    lines = [FormatLine(f.code, f.quantity) for f in formats]
    return release_format_errors(lines, registry.formats.keys(), loc)


def formats_of(session: Session, release_id: str) -> list[dict[str, Any]]:
    """Stored formats in the request shape (``position`` order)."""
    return [
        {
            "code": r.format_code,
            "quantity": r.quantity,
            "description": r.description,
            "technical_notes": r.technical_notes,
        }
        for r in session.execute(
            text(
                "SELECT format_code, quantity, description, technical_notes FROM release_formats "
                "WHERE release_id = :id ORDER BY position, id"
            ),
            {"id": release_id},
        )
    ]


def stage_formats(
    ctx: CommandContext, release_id: str, formats: Sequence[ReleaseFormatInput]
) -> None:
    """Replace the Release's formats (``position`` 1..n in array order)."""
    ctx.session.execute(
        text("DELETE FROM release_formats WHERE release_id = :id"), {"id": release_id}
    )
    for position, f in enumerate(formats, start=1):
        ctx.session.add(
            ReleaseFormat(
                id=new_id(),
                release_id=release_id,
                format_code=f.code,
                quantity=f.quantity,
                description=f.description,
                technical_notes=f.technical_notes,
                position=position,
                created_at=ctx.now,
            )
        )
    ctx.session.flush()


# --------------------------------------------------------------------------- contents


def coverage_dicts(rows: Sequence[SeasonCoverageInput]) -> list[dict[str, Any]]:
    return [
        {
            "season_number": r.season_number,
            "coverage_status": r.coverage_status,
            "verified": r.verified,
            "episode_subset": r.episode_subset,
            "notes": r.notes,
        }
        for r in sorted(rows, key=lambda r: r.season_number)
    ]


@dataclass(slots=True)
class ContentPlan:
    """One resulting ``release_contents`` row (request order is the sequence)."""

    work_id: str
    work_type: str
    content_role: str
    notes: str | None
    #: The ``all_seasons_known`` value as requested or kept (``None`` = not given).
    all_seasons_known: bool | None
    coverage: list[dict[str, Any]] = field(default_factory=list)
    #: Where ``all_seasons_known`` / ``season_coverage`` of this item were sent.
    loc: Loc = ("body",)
    #: Where a ``duplicate_release_content`` error for this item points.
    work_loc: Loc = ("body",)

    @property
    def stored_all_seasons_known(self) -> bool | None:
        return all_seasons_known_default(self.work_type, self.all_seasons_known)

    def snapshot(self) -> dict[str, Any]:
        """The audited / compared form of the row."""
        return {
            "work_id": self.work_id,
            "content_role": self.content_role,
            "notes": self.notes,
            "all_seasons_known": self.stored_all_seasons_known,
            "season_coverage": self.coverage,
        }


def content_plan_errors(plans: Sequence[ContentPlan]) -> list[FieldError]:
    """INV-10 (each Work once) and INV-11 (coverage only under TV, ``all_seasons_known``)."""
    errors: list[FieldError] = []
    seen: set[str] = set()
    for plan in plans:
        if plan.work_id in seen:
            errors.append(
                FieldError(
                    plan.work_loc,
                    "duplicate_release_content",
                    "A Work appears twice in the release.",
                )
            )
        seen.add(plan.work_id)
        rows = [
            CoverageRow(r["season_number"], r["coverage_status"], r["verified"])
            for r in plan.coverage
        ]
        errors += coverage_errors(plan.work_type, rows, (*plan.loc, "season_coverage"))
        errors += all_seasons_known_errors(
            plan.work_type, plan.all_seasons_known, len(rows), plan.loc
        )
    return errors


def release_contents_of(session: Session, release_id: str) -> list[dict[str, Any]]:
    """Stored contents (by sequence) in the snapshot form of :class:`ContentPlan`."""
    rows = list(
        session.execute(
            text(
                "SELECT rc.id, rc.work_id, w.type, rc.content_role, rc.notes, "
                "rc.all_seasons_known FROM release_contents rc JOIN works w ON w.id = rc.work_id "
                "WHERE rc.release_id = :id ORDER BY rc.sequence, rc.id"
            ),
            {"id": release_id},
        )
    )
    out = []
    for r in rows:
        coverage = [
            {
                "season_number": c.season_number,
                "coverage_status": c.coverage_status,
                "verified": bool(c.verified),
                "episode_subset": c.episode_subset,
                "notes": c.notes,
            }
            for c in session.execute(
                text(
                    "SELECT season_number, coverage_status, verified, episode_subset, notes "
                    "FROM release_season_coverage WHERE release_content_id = :id "
                    "ORDER BY season_number"
                ),
                {"id": r.id},
            )
        ]
        known = None if r.all_seasons_known is None else bool(r.all_seasons_known)
        out.append(
            {
                "work_id": r.work_id,
                "work_type": r.type,
                "content_role": r.content_role,
                "notes": r.notes,
                "all_seasons_known": known,
                "season_coverage": coverage,
            }
        )
    return out


def stage_contents(
    ctx: CommandContext, release_id: str, plans: Sequence[ContentPlan], *, replace: bool
) -> list[dict[str, Any]]:
    """Write ``release_contents`` (sequence 1..n) and their coverage rows; returns snapshots.

    With ``replace`` the Release's existing content and coverage rows are deleted first (content
    row ids are internal; coverage rows are the only references to them).
    """
    session = ctx.session
    if replace:
        session.execute(
            text(
                "DELETE FROM release_season_coverage WHERE release_content_id IN "
                "(SELECT id FROM release_contents WHERE release_id = :id)"
            ),
            {"id": release_id},
        )
        session.execute(
            text("DELETE FROM release_contents WHERE release_id = :id"), {"id": release_id}
        )
    snapshots = []
    for sequence, plan in enumerate(plans, start=1):
        known = plan.stored_all_seasons_known
        content = ReleaseContent(
            id=new_id(),
            release_id=release_id,
            work_id=plan.work_id,
            sequence=sequence,
            content_role=plan.content_role,
            notes=plan.notes,
            all_seasons_known=None if known is None else int(known),
            created_at=ctx.now,
        )
        session.add(content)
        session.flush()
        for row in plan.coverage:
            session.add(
                ReleaseSeasonCoverage(
                    id=new_id(),
                    release_content_id=content.id,
                    season_number=row["season_number"],
                    coverage_status=row["coverage_status"],
                    verified=int(row["verified"]),
                    episode_subset=row["episode_subset"],
                    notes=row["notes"],
                    created_at=ctx.now,
                )
            )
        snapshots.append({**plan.snapshot(), "sequence": sequence})
    session.flush()
    return snapshots


def coverage_warnings(ctx: CommandContext, release_id: str, plans: Sequence[ContentPlan]) -> None:
    """``COVERAGE_UNVERIFIED`` for TV content with unverified/``UNKNOWN`` rows or seasons not all
    listed."""
    for plan in plans:
        if plan.work_type != "TV_SERIES":
            continue
        unverified = any(
            r["coverage_status"] == "UNKNOWN" or not r["verified"] for r in plan.coverage
        )
        if unverified or not plan.stored_all_seasons_known:
            ctx.warn(
                "COVERAGE_UNVERIFIED",
                "Season coverage for this TV content is not fully verified.",
                {"release_id": release_id, "work_id": plan.work_id},
            )


def format_warning(ctx: CommandContext, release_id: str, format_count: int) -> None:
    if format_count == 0:
        ctx.warn(
            "FORMAT_NOT_VERIFIED",
            "This release has no formats yet.",
            {"release_id": release_id},
        )


# --------------------------------------------------------------------------- identifiers

#: Messages for classifier warnings (api-contract §3.1); codes are the stable part.
CLASSIFIER_MESSAGES: Mapping[str, str] = {
    "AMBIGUOUS_ADDON": "A separate 2- or 5-digit token was treated as an add-on (evidence only).",
    "AMBIGUOUS_8_DIGIT": "An 8-digit code valid as both EAN-8 and UPC-E was read as EAN-8.",
    "UPC_A_AS_EAN13": "A 13-digit EAN starting with 0 was read as its UPC-A.",
    "UPCE_EXPANDED_INPUT": "The decoder reported UPC-E but delivered the expanded digits.",
    "SYMBOLOGY_MISMATCH": "The reported symbology failed its check digit; the digits decided.",
    "BOOK_HINT_NON_ISBN": "The code is not an ISBN although a book was expected.",
    "ISBN_WITH_VIDEO_HINT": "The code is an ISBN although a film or TV series was expected.",
}
WARNING_MESSAGES: Mapping[str, str] = {
    **CLASSIFIER_MESSAGES,
    "IDENTIFIER_SCHEME_RECLASSIFIED": "The digits decided a different scheme than declared.",
    "IDENTIFIER_STORED_AS_CUSTOM": (
        "The check digit is wrong, so the code was stored as a flagged CUSTOM identifier."
    ),
    "IDENTIFIER_ALREADY_ATTACHED": "This identifier is already attached; nothing changed.",
    "IDENTIFIER_COLLISION": (
        "The same identifier (or another reading of it) is on another Work or Release; it is "
        "reported, never merged."
    ),
}


def warn_identifier(ctx: CommandContext, code: str, details: Mapping[str, Any]) -> None:
    ctx.warn(code, WARNING_MESSAGES.get(code, code.replace("_", " ").capitalize() + "."), details)


def invalid_identifier(exc: IdentifierRejected) -> AppError:
    """``400 INVALID_IDENTIFIER`` (api-contract §3, §8.16)."""
    if exc.details.get("expected_check_digit") is not None:
        hint = (
            "Rescan the barcode; to keep the printed code anyway, resend with accept_invalid: true."
        )
    else:
        hint = "Check the value and its scheme, or store it as a CUSTOM identifier."
    return AppError(400, ErrorCode.INVALID_IDENTIFIER, exc.message, details=exc.details, hint=hint)


def to_domain(data: IdentifierInput) -> DomainIdentifierInput:
    return DomainIdentifierInput(
        scheme=data.scheme,
        value=data.value,
        symbology=data.symbology,
        source=data.source,
        source_detail=data.source_detail,
        custom_label=data.custom_label,
        evidence=data.evidence,
        addon=data.addon,
        accept_invalid=data.accept_invalid,
    )


@dataclass(slots=True)
class IdentifierPlan:
    """A prepared identifier for an owner that is being created (``identifiers[]`` arrays)."""

    prepared: PreparedIdentifier
    loc: Loc
    #: Index of an earlier item of the same request with the same identifier (no-op).
    duplicate_of: int | None = None


def identifier_owner_errors(
    items: Sequence[IdentifierInput], owner: OwnerKind, work_type: str | None, loc: Loc
) -> list[FieldError]:
    errors: list[FieldError] = []
    for i, item in enumerate(items):
        errors += owner_errors(item.scheme, owner, work_type, (*loc, i, "scheme"))
    return errors


def plan_identifiers(
    items: Sequence[IdentifierInput], owner: OwnerKind, loc: Loc
) -> list[IdentifierPlan]:
    """Classify each item (``400 INVALID_IDENTIFIER`` on the first unusable value).

    Owner rules are checked first by :func:`identifier_owner_errors` (``422``).
    """
    plans: list[IdentifierPlan] = []
    for i, item in enumerate(items):
        try:
            prepared = prepare_identifier(to_domain(item), owner, (*loc, i))
        except IdentifierRejected as exc:
            raise invalid_identifier(exc) from exc
        plan = IdentifierPlan(prepared, (*loc, i))
        for j, earlier in enumerate(plans):
            if earlier.duplicate_of is None and same_identifier(earlier.prepared, prepared):
                plan.duplicate_of = j
                break
        plans.append(plan)
    return plans


def _as_stored(p: PreparedIdentifier) -> StoredIdentifier:
    return StoredIdentifier(
        id="",
        owner_kind="RELEASE",
        owner_id="",
        scheme=p.scheme,
        normalized_value=p.normalized_value,
        match_key=p.match_key,
        symbology=p.symbology,
    )


def same_identifier(a: PreparedIdentifier, b: PreparedIdentifier) -> bool:
    """The same identifier within one request, by the stored-row rule (``identifier_rules._same``,
    incl. the other reading of an ambiguous 8-digit code; M3 review R3-03)."""
    if a.match_key is None and b.match_key is None:
        return (a.scheme, a.normalized_value) == (b.scheme, b.normalized_value)
    return bool(find_collisions(a, [_as_stored(b)]) or find_collisions(b, [_as_stored(a)]))


def matching_rows(session: Session, prepared: PreparedIdentifier) -> list[StoredIdentifier]:
    """Every stored row carrying the same identifier (``match_key`` or scheme + value)."""
    if prepared.match_key is not None:
        keys = (prepared.match_key, *prepared.alt_match_keys)
        return detail.stored_identifiers(
            session, match_keys=keys, loose_keys=prepared.loose_match_keys
        )
    return detail.stored_identifiers(
        session, scheme=prepared.scheme, normalized_value=prepared.normalized_value
    )


def stage_identifier(
    ctx: CommandContext,
    prepared: PreparedIdentifier,
    *,
    owner: OwnerKind,
    owner_id: str,
    audit_work_id: str | None,
) -> Identifier:
    """Insert one identifier row, its warnings (classifier, collision) and its audit row."""
    for code, details in prepared.warnings:
        warn_identifier(ctx, code, details)
    collision = collision_warning(
        prepared, find_collisions(prepared, matching_rows(ctx.session, prepared), (owner, owner_id))
    )
    row = Identifier(
        id=new_id(),
        work_id=owner_id if owner == "WORK" else None,
        release_id=owner_id if owner == "RELEASE" else None,
        created_by_actor=ctx.actor.label,
        created_at=ctx.now,
        **{
            **prepared.row(),
            "evidence": json.dumps(prepared.evidence) if prepared.evidence is not None else None,
        },
    )
    ctx.session.add(row)
    ctx.session.flush()
    if collision is not None:
        warn_identifier(ctx, *collision)
    ctx.audit(
        AuditEntry(
            action="identifier.added",
            entity_type="identifier",
            entity_id=row.id,
            summary=f"Identifier added: {prepared.scheme} {prepared.normalized_value}",
            after={
                "owner_kind": owner,
                "owner_id": owner_id,
                **{k: v for k, v in prepared.row().items() if k != "match_key"},
            },
            work_id=audit_work_id,
        )
    )
    return row


def stage_identifiers(
    ctx: CommandContext,
    plans: Sequence[IdentifierPlan],
    *,
    owner: OwnerKind,
    owner_id: str,
    audit_work_id: str | None,
) -> None:
    rows: list[Identifier] = []
    for plan in plans:
        if plan.duplicate_of is not None:
            first = rows[plan.duplicate_of]
            warn_identifier(ctx, "IDENTIFIER_ALREADY_ATTACHED", {"identifier_id": first.id})
            rows.append(rows[plan.duplicate_of])
            continue
        rows.append(
            stage_identifier(
                ctx, plan.prepared, owner=owner, owner_id=owner_id, audit_work_id=audit_work_id
            )
        )


def same_owner_row(
    session: Session, prepared: PreparedIdentifier, owner: OwnerKind, owner_id: str
) -> StoredIdentifier | None:
    rows = detail.stored_identifiers(
        session,
        work_id=owner_id if owner == "WORK" else None,
        release_id=owner_id if owner == "RELEASE" else None,
    )
    return find_same_owner(prepared, rows)


def release_duplicates(session: Session, plans: Sequence[IdentifierPlan]) -> list[dict[str, Any]]:
    """``POSSIBLE_DUPLICATE`` matches: stored Release identifiers equal to a new Release's
    non-``CUSTOM`` identifiers (barcodes by ``match_key``, provider IDs by scheme + value)."""
    matches: dict[tuple[str, str], dict[str, Any]] = {}
    for plan in plans:
        prepared = plan.prepared
        if prepared.scheme == "CUSTOM" or plan.duplicate_of is not None:
            continue
        for row in matching_rows(session, prepared):
            if row.owner_kind != "RELEASE":
                continue
            key = (row.owner_id, row.id)
            if key in matches:
                continue
            owned = session.execute(
                text("SELECT count(*) FROM holdings WHERE release_id = :id AND status = 'OWNED'"),
                {"id": row.owner_id},
            ).scalar_one()
            matches[key] = {
                "release_id": row.owner_id,
                "work_ids": detail.release_work_ids(session, row.owner_id),
                "scheme": row.scheme,
                "normalized_value": row.normalized_value,
                "owned_count": int(owned),
            }
    return [matches[k] for k in sorted(matches)]


def possible_duplicate(matches: Sequence[Mapping[str, Any]]) -> AppError:
    return AppError(
        409,
        ErrorCode.POSSIBLE_DUPLICATE,
        "A release with this identifier already exists.",
        details={"matches": list(matches)},
        hint="Add a holding to the existing release, or resend with acknowledge_duplicates: true.",
    )
