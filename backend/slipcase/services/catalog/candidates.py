"""Metadata candidates: staging, views, and building a catalog entry from one (M4-04).

Candidates are **observations**, never canonical data (ADR-0005). They are staged from provider
answers (intake resolve, ``POST /metadata/search``, the ``METADATA_FETCH`` job) without an audit
row, and change catalog rows only when accepted:

* through ``POST /metadata/candidates/{id}/accept`` (:class:`slipcase.services.metadata.
  AcceptCandidate`) for an existing Work/Release, or
* through ``candidate_id`` + ``confirmed_fields`` on ``POST /catalog-entries`` /
  ``POST /intake/commit`` for a new one (:func:`apply_to_entry`, :func:`mark_entry_accepted`).

An identical OPEN candidate (same provider, item, target, lookup and suggestions) is reused
rather than staged twice; candidates that disagree stay separate rows. OPEN candidates expire
after :data:`CANDIDATE_TTL` (reported as ``EXPIRED`` at once; the hourly housekeeping writes
``EXPIRED`` to the row). Decided and expired candidates are deleted after
:data:`CANDIDATE_RETENTION` (:func:`expire_and_purge`).

This module does not import the catalog commands (they import it).
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Final

from pydantic import BaseModel, ValidationError
from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.orm import Session

from slipcase.db.models import MetadataCandidate
from slipcase.domain.candidates import CANDIDATE_STATE_MACHINE, CandidateStatus
from slipcase.domain.clock import format_timestamp, new_id, parse_timestamp, utc_now
from slipcase.domain.identifier_rules import (
    IdentifierRejected,
    PreparedIdentifier,
    prepare_identifier,
)
from slipcase.errors import AppError, ErrorCode, FieldError, validation_failed
from slipcase.providers.base import ProviderCandidate
from slipcase.schemas.identifiers import IdentifierInput
from slipcase.security.actor import Actor
from slipcase.services.audit import AuditEntry
from slipcase.services.catalog import children, provenance

__all__ = [
    "CANDIDATE_RETENTION",
    "CANDIDATE_TTL",
    "COMMIT_ONLY_FIELDS",
    "EntryCandidate",
    "ai_facts",
    "apply_to_entry",
    "candidate_not_open",
    "candidate_view",
    "effective_status",
    "expire_and_purge",
    "get_candidate",
    "list_candidates",
    "mark_entry_accepted",
    "require_open",
    "split_field",
    "stage_candidates",
    "transition_candidate",
]

CANDIDATE_TTL: Final = timedelta(days=30)
#: Accepted, declined and expired candidates are deleted this long after the decision or the
#: expiry (a field's provenance keeps its candidate id, provider, evidence and confidence).
CANDIDATE_RETENTION: Final = timedelta(days=90)
#: Applied only when committing a new entry (an existing Release takes identifiers through its
#: own route, where duplicates and ownership are checked one by one).
COMMIT_ONLY_FIELDS: Final = frozenset({"release.identifiers"})

Loc = tuple[str | int, ...]


def split_field(dotted: str) -> tuple[str, str]:
    entity, _, name = dotted.partition(".")
    return entity, name


# --------------------------------------------------------------------------- views


def transition_candidate(
    session: Session,
    target: CandidateStatus,
    now: str,
    *,
    row: MetadataCandidate | None = None,
    actor: Actor | None = None,
    work_id: str | None = None,
    release_id: str | None = None,
) -> int:
    """Decide one candidate, or expire all overdue open rows in a single indexed UPDATE."""
    source = CandidateStatus(row.status) if row is not None else CandidateStatus.OPEN
    status = CANDIDATE_STATE_MACHINE.assert_transition(source, target)
    stmt = (
        update(MetadataCandidate)
        .where(MetadataCandidate.status == source)
        .values(status=status, updated_at=now)
    )
    if row is None:
        if target is not CandidateStatus.EXPIRED:
            raise ValueError("only expiry can apply to multiple candidates")
        stmt = stmt.where(MetadataCandidate.expires_at <= now)
    else:
        stmt = stmt.where(MetadataCandidate.id == row.id)
    if target in (CandidateStatus.ACCEPTED, CandidateStatus.DECLINED):
        if actor is None or row is None:
            raise ValueError("a decision requires an actor and a candidate")
        stmt = stmt.values(decided_at=now, decided_by_actor=actor.label)
        if target is CandidateStatus.ACCEPTED:
            stmt = stmt.values(
                matched_work_id=row.matched_work_id or work_id,
                matched_release_id=row.matched_release_id or release_id,
            )
    result = session.execute(stmt.execution_options(synchronize_session="evaluate"))
    return int(getattr(result, "rowcount", 0))


def effective_status(row: MetadataCandidate, now: datetime | None = None) -> str:
    if row.status == CandidateStatus.OPEN and parse_timestamp(row.expires_at) <= (now or utc_now()):
        return CandidateStatus.EXPIRED
    return row.status


def candidate_view(row: MetadataCandidate, now: datetime | None = None) -> dict[str, Any]:
    """``MetadataCandidateView`` (api-contract §11.1)."""
    lookup = (
        {"scheme": row.lookup_scheme, "value": row.lookup_value}
        if row.lookup_scheme is not None
        else None
    )
    prov = json.loads(row.provenance)
    return {
        "id": row.id,
        "source_kind": row.source_kind,
        "provider": row.provider,
        "provider_item_id": row.provider_item_id,
        "candidate_kind": row.candidate_kind,
        "lookup": lookup,
        "matched_work_id": row.matched_work_id,
        "matched_release_id": row.matched_release_id,
        "suggested": json.loads(row.suggested),
        "confidence_category": row.confidence_category,
        "provenance": {
            "provider": prov.get("provider", row.provider),
            "retrieved_at": prov.get("retrieved_at"),
            "source_url": prov.get("source_url"),
            "payload_sha256": prov.get("payload_sha256"),
            "attribution": prov.get("attribution", ""),
            "from_cache": bool(prov.get("from_cache", False)),
        },
        "status": effective_status(row, now),
        "job_id": row.job_id,
        "expires_at": row.expires_at,
        "decided_at": row.decided_at,
        "decided_by": row.decided_by_actor,
        "created_by": row.created_by_actor,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def ai_facts(row: MetadataCandidate) -> dict[str, Any] | None:
    """The ``ai`` provenance facts of an AI candidate (``field_provenance.<f>.ai``), or ``None``."""
    if row.source_kind != "AI":
        return None
    try:
        facts = json.loads(row.provenance).get("ai")
    except (ValueError, AttributeError):
        return None
    if not isinstance(facts, dict):
        return None
    return {
        "model": str(facts.get("model", "")),
        "endpoint_host": str(facts.get("endpoint_host", "")),
        "prompt_version": str(facts.get("prompt_version", "")),
        "schema_version": str(facts.get("schema_version", "")),
        "analysis_id": facts.get("analysis_id"),
    }


def get_candidate(session: Session, candidate_id: str) -> MetadataCandidate:
    row = session.get(MetadataCandidate, candidate_id)
    if row is None:
        raise AppError(
            404,
            ErrorCode.NOT_FOUND,
            "Metadata candidate not found.",
            details={"resource_type": "metadata_candidate", "id": candidate_id},
            hint="Candidates come from intake resolve, metadata search or enrichment.",
        )
    return row


def candidate_not_open(row: MetadataCandidate, status: str) -> AppError:
    return AppError(
        409,
        ErrorCode.CANDIDATE_NOT_OPEN,
        f"This candidate is {status.lower()}; only an OPEN candidate can be accepted or declined.",
        details={"candidate_id": row.id, "status": status},
        hint="Search or enrich again for a fresh candidate.",
    )


def require_open(session: Session, row: MetadataCandidate, now: datetime) -> None:
    status = effective_status(row, now)
    if status != CandidateStatus.OPEN:
        raise candidate_not_open(row, status)


def expire_and_purge(
    session: Session, *, now: datetime | None = None, retention: timedelta = CANDIDATE_RETENTION
) -> tuple[int, int]:
    """Housekeeping: mark overdue OPEN candidates ``EXPIRED`` and delete decided or expired ones
    older than ``retention``. Returns ``(expired, deleted)``; no audit (nothing canonical)."""
    moment = now or utc_now()
    stamp = format_timestamp(moment)
    cutoff = format_timestamp(moment - retention)
    expired = transition_candidate(session, CandidateStatus.EXPIRED, stamp)
    deleted = session.execute(
        delete(MetadataCandidate).where(
            or_(
                and_(
                    MetadataCandidate.status.in_(
                        (CandidateStatus.ACCEPTED, CandidateStatus.DECLINED)
                    ),
                    MetadataCandidate.decided_at <= cutoff,
                ),
                and_(
                    MetadataCandidate.status == CandidateStatus.EXPIRED,
                    MetadataCandidate.expires_at <= cutoff,
                ),
            )
        )
    )
    return (
        expired,
        int(getattr(deleted, "rowcount", 0) or 0),
    )


def list_candidates(
    session: Session,
    *,
    work_id: str | None = None,
    release_id: str | None = None,
    status: str | None = None,
    job_id: str | None = None,
    limit: int = 50,
    offset: int = 0,
    now: datetime | None = None,
) -> tuple[list[MetadataCandidate], int]:
    """Newest first. ``status`` uses the effective status (an overdue OPEN row is EXPIRED)."""
    stamp = format_timestamp(now or utc_now())
    conditions: list[Any] = []
    if work_id is not None:
        conditions.append(MetadataCandidate.matched_work_id == work_id)
    if release_id is not None:
        conditions.append(MetadataCandidate.matched_release_id == release_id)
    if job_id is not None:
        conditions.append(MetadataCandidate.job_id == job_id)
    if status == CandidateStatus.OPEN:
        conditions.append(
            and_(
                MetadataCandidate.status == CandidateStatus.OPEN,
                MetadataCandidate.expires_at > stamp,
            )
        )
    elif status == CandidateStatus.EXPIRED:
        conditions.append(
            or_(
                MetadataCandidate.status == CandidateStatus.EXPIRED,
                and_(
                    MetadataCandidate.status == CandidateStatus.OPEN,
                    MetadataCandidate.expires_at <= stamp,
                ),
            )
        )
    elif status is not None:
        conditions.append(MetadataCandidate.status == status)
    query = select(MetadataCandidate).where(*conditions)
    total = int(
        session.execute(
            select(func.count()).select_from(MetadataCandidate).where(*conditions)
        ).scalar_one()
    )
    rows = session.execute(
        query.order_by(MetadataCandidate.created_at.desc(), MetadataCandidate.id.desc())
        .limit(limit)
        .offset(offset)
    ).scalars()
    return list(rows), total


# --------------------------------------------------------------------------- staging


def _suggested_json(candidate: ProviderCandidate) -> str:
    return json.dumps(candidate.suggested_json(), sort_keys=True, ensure_ascii=False)


def stage_candidates(
    session: Session,
    candidates: Iterable[ProviderCandidate],
    *,
    actor_label: str,
    now: datetime | None = None,
    matched_work_id: str | None = None,
    matched_release_id: str | None = None,
    job_id: str | None = None,
) -> list[MetadataCandidate]:
    """Stage provider answers as OPEN candidates (no audit: nothing canonical changes).

    An identical OPEN, unexpired provider candidate is returned instead of a new row; staged by a
    job, it is re-attributed to that job (``job_id``), so the job's ``candidate_ids`` and
    ``GET /metadata/candidates?job_id=`` list the same rows. An AI candidate is never reused: each
    analysis gets its own row (its own ``created_by`` and ``provenance.ai.analysis_id``), so one
    person's decline or accept cannot reach another's.
    """
    moment = now or utc_now()
    stamp = format_timestamp(moment)
    expires = format_timestamp(moment + CANDIDATE_TTL)
    rows: list[MetadataCandidate] = []
    for candidate in candidates:
        suggested = _suggested_json(candidate)
        scheme, value = candidate.lookup if candidate.lookup is not None else (None, None)
        is_ai = candidate.provider.startswith("ai:")
        existing = (
            None
            if is_ai
            else session.execute(
                select(MetadataCandidate).where(
                    MetadataCandidate.status == CandidateStatus.OPEN,
                    MetadataCandidate.expires_at > stamp,
                    MetadataCandidate.provider == candidate.provider,
                    MetadataCandidate.provider_item_id.is_(candidate.provider_item_id)
                    if candidate.provider_item_id is None
                    else MetadataCandidate.provider_item_id == candidate.provider_item_id,
                    MetadataCandidate.matched_work_id.is_(None)
                    if matched_work_id is None
                    else MetadataCandidate.matched_work_id == matched_work_id,
                    MetadataCandidate.matched_release_id.is_(None)
                    if matched_release_id is None
                    else MetadataCandidate.matched_release_id == matched_release_id,
                    MetadataCandidate.lookup_scheme.is_(None)
                    if scheme is None
                    else MetadataCandidate.lookup_scheme == scheme,
                    MetadataCandidate.lookup_value.is_(None)
                    if value is None
                    else MetadataCandidate.lookup_value == value,
                    MetadataCandidate.suggested == suggested,
                )
            ).scalar_one_or_none()
        )
        if existing is not None:
            if job_id is not None and existing.job_id != job_id:
                # The latest job that staged it owns it, so ``?job_id=`` agrees with that job's
                # ``result.candidate_ids``.
                existing.job_id = job_id
                existing.updated_at = stamp
            rows.append(existing)
            continue
        row = MetadataCandidate(
            id=new_id(),
            source_kind="AI" if is_ai else "PROVIDER",
            provider=candidate.provider,
            provider_item_id=candidate.provider_item_id,
            candidate_kind=candidate.candidate_kind,
            lookup_scheme=scheme,
            lookup_value=value,
            matched_work_id=matched_work_id,
            matched_release_id=matched_release_id,
            suggested=suggested,
            confidence_category=candidate.confidence,
            provenance=json.dumps(candidate.provenance.to_json(), sort_keys=True),
            provider_cache_key=candidate.cache_key,
            status=CandidateStatus.OPEN,
            job_id=job_id,
            expires_at=expires,
            created_by_actor=actor_label,
            created_at=stamp,
            updated_at=stamp,
        )
        session.add(row)
        rows.append(row)
    session.flush()
    return rows


# --------------------------------------------------------------------------- entry commit


@dataclass(slots=True)
class EntryCandidate:
    """A candidate applied to a ``catalog-entries`` / ``intake/commit`` request."""

    candidate_id: str
    fields: tuple[str, ...]
    #: ``field_provenance`` overrides for the new Work / Release.
    work_overrides: dict[str, dict[str, Any]] = field(default_factory=dict)
    release_overrides: dict[str, dict[str, Any]] = field(default_factory=dict)


def _same(a: Any, b: Any) -> bool:
    def norm(v: Any) -> Any:
        if isinstance(v, BaseModel):
            return v.model_dump(exclude_none=True, exclude_defaults=True)
        if isinstance(v, list):
            return [norm(i) for i in v]
        if isinstance(v, dict):
            return {k: norm(x) for k, x in v.items() if x is not None}
        return v

    return bool(norm(a) == norm(b))


def _identifier_key(item: Any) -> tuple[str, str]:
    scheme = item["scheme"] if isinstance(item, Mapping) else item.scheme
    value = item["value"] if isinstance(item, Mapping) else item.value
    return str(scheme), "".join(ch for ch in str(value) if ch.isalnum()).upper()


def _prepared(item: Any) -> PreparedIdentifier | None:
    try:
        model = item if isinstance(item, IdentifierInput) else IdentifierInput.model_validate(item)
        return prepare_identifier(children.to_domain(model), "RELEASE")
    except (ValidationError, IdentifierRejected, ValueError):
        return None


class _IdentifierSet:
    """Identifiers already in the entry; equivalence follows the lookup rule (an EAN-13 and
    the ISBN-13 it encodes are the same code)."""

    def __init__(self, items: Iterable[Any]) -> None:
        self.keys: set[tuple[str, str]] = set()
        self.prepared: list[PreparedIdentifier] = []
        for item in items:
            self.add(item)

    def __contains__(self, item: Any) -> bool:
        if _identifier_key(item) in self.keys:
            return True
        prepared = _prepared(item)
        return prepared is not None and any(
            children.same_identifier(prepared, other) for other in self.prepared
        )

    def add(self, item: Any) -> None:
        self.keys.add(_identifier_key(item))
        prepared = _prepared(item)
        if prepared is not None:
            self.prepared.append(prepared)


def _entry_error(index: int, code: str, message: str) -> FieldError:
    return FieldError(("body", "confirmed_fields", index), code, message)


def apply_to_entry(
    session: Session, request: Any, actor: Actor, now: str
) -> tuple[Any, EntryCandidate | None]:
    """Fill a ``CatalogEntryRequest`` from its candidate's confirmed fields.

    Returns the request to run (a validated copy) and the :class:`EntryCandidate`, or the
    request unchanged and ``None`` when no ``candidate_id`` is sent. Raises ``404`` (unknown
    candidate), ``409 CANDIDATE_NOT_OPEN`` or ``422`` (``confirmed_field_mismatch``,
    ``candidate_field_not_applicable``, ``field_not_suggested``, ``suggested_value_invalid``).
    """
    candidate_id = getattr(request, "candidate_id", None)
    confirmed: Sequence[str] = getattr(request, "confirmed_fields", None) or ()
    if candidate_id is None:
        if confirmed:
            raise validation_failed(
                [
                    FieldError(
                        ("body", "confirmed_fields"),
                        "candidate_required",
                        "confirmed_fields needs candidate_id.",
                    )
                ],
                reason="candidate_required",
            )
        return request, None
    row = get_candidate(session, candidate_id)
    require_open(session, row, parse_timestamp(now))
    suggested: dict[str, Any] = json.loads(row.suggested)
    work, release = request.work, request.release
    work_new = work is not None and work.mode == "new"
    release_new = release.mode == "new"
    if row.source_kind == "AI":
        # An AI-read value is never VERIFIED in the same step (api-contract §14.1 I12).
        verified = [
            FieldError(
                ("body", entity, "metadata_state"),
                "ai_candidate_not_verifiable",
                f"A new {entity} built from an AI candidate cannot be VERIFIED at once; save "
                "it as PROVISIONAL or NEEDS_VERIFICATION and verify it after checking.",
            )
            for entity, target, new in (("work", work, work_new), ("release", release, release_new))
            if new and getattr(target, "metadata_state", None) == "VERIFIED"
        ]
        if verified:
            raise validation_failed(verified, reason="ai_candidate_not_verifiable")
    errors: list[FieldError] = []
    work_updates: dict[str, Any] = {}
    release_updates: dict[str, Any] = {}
    extra_identifiers: list[dict[str, Any]] = []
    entry = EntryCandidate(candidate_id=row.id, fields=tuple(dict.fromkeys(confirmed)))
    for index, dotted in enumerate(confirmed):
        entity, name = split_field(dotted)
        if dotted not in suggested:
            errors.append(
                _entry_error(
                    index, "field_not_suggested", f"The candidate does not suggest {dotted}."
                )
            )
            continue
        if (entity == "work" and not work_new) or (entity == "release" and not release_new):
            errors.append(
                _entry_error(
                    index,
                    "candidate_field_not_applicable",
                    f"{dotted} applies only to a new {entity}; accept the candidate on the "
                    f"existing {entity} with POST /metadata/candidates/{{id}}/accept.",
                )
            )
            continue
        value = suggested[dotted]["value"]
        target = work if entity == "work" else release
        sent = getattr(target, name, None)
        if dotted == "release.identifiers":
            have = _IdentifierSet(release.identifiers)
            for item in value or []:
                if item not in have:
                    have.add(item)
                    extra_identifiers.append(
                        {
                            "scheme": item["scheme"],
                            "value": item["value"],
                            "source": "AI_INFERRED" if row.source_kind == "AI" else "PROVIDER",
                            "source_detail": row.provider,
                        }
                    )
        elif sent in (None, "", []) or name not in target.model_fields_set:
            (work_updates if entity == "work" else release_updates)[name] = value
        elif not _same(sent, value):
            errors.append(
                _entry_error(
                    index,
                    "confirmed_field_mismatch",
                    f"{dotted} was sent with a value that differs from the candidate's; "
                    "send the candidate's value or drop the field from confirmed_fields.",
                )
            )
            continue
        entry_prov = provenance.provider_entry(
            actor=actor,
            now=now,
            candidate_id=row.id,
            provider=row.provider,
            source_kind=row.source_kind,
            evidence=suggested[dotted].get("evidence"),
            confidence=suggested[dotted].get("confidence"),
            ai=ai_facts(row),
        )
        if entity == "work":
            entry.work_overrides[name] = entry_prov
        elif name != "identifiers":
            entry.release_overrides[name] = entry_prov
    if errors:
        raise validation_failed(errors, reason=errors[0].code)
    updates: dict[str, Any] = {}
    try:
        if work_updates:
            updates["work"] = type(work).model_validate(
                {**work.model_dump(exclude_unset=True), **work_updates, "mode": "new"}
            )
        if release_updates or extra_identifiers:
            dumped = release.model_dump(exclude_unset=True)
            dumped["identifiers"] = [
                *(i.model_dump(exclude_unset=True) for i in release.identifiers),
                *extra_identifiers,
            ]
            updates["release"] = type(release).model_validate(
                {**dumped, **release_updates, "mode": "new"}
            )
    except ValidationError as exc:
        first = exc.errors()[0]
        raise validation_failed(
            [
                FieldError(
                    ("body", "candidate_id"),
                    "suggested_value_invalid",
                    "A confirmed candidate value is not valid here "
                    f"({'.'.join(str(p) for p in first['loc'])}: {first['msg']}).",
                )
            ],
            reason="suggested_value_invalid",
        ) from exc
    if not updates:
        return request, entry
    merged = request.model_copy(update=updates)
    return merged, entry


def mark_entry_accepted(
    session: Session,
    entry: EntryCandidate,
    *,
    actor: Actor,
    now: str,
    work_id: str | None,
    release_id: str | None,
) -> tuple[MetadataCandidate, AuditEntry]:
    """Mark the candidate ACCEPTED, linked to the new rows; the caller records the audit."""
    row = get_candidate(session, entry.candidate_id)
    transition_candidate(
        session,
        CandidateStatus.ACCEPTED,
        now,
        row=row,
        actor=actor,
        work_id=work_id,
        release_id=release_id,
    )
    audit = AuditEntry(
        action="metadata_candidate.accepted",
        entity_type="metadata_candidate",
        entity_id=row.id,
        summary=f"Candidate from {row.provider} used for a new entry: {', '.join(entry.fields)}",
        before={"status": CandidateStatus.OPEN},
        after={
            "status": CandidateStatus.ACCEPTED,
            "fields": list(entry.fields),
            "work_id": work_id,
            "release_id": release_id,
        },
        work_id=work_id,
    )
    return row, audit
