"""Metadata enrichment (M4-04): provider candidates in intake, search, enrich, accept/decline.

* :func:`resolve_candidates` — after the local ``POST /intake/resolve``: when no local Release
  matches and a provider is enabled, ask the providers (outside any transaction) and stage their
  answers. A provider failure is a ``PROVIDER_UNAVAILABLE`` warning, never an error.
* :func:`search` — ``POST /metadata/search``: synchronous, bounded by a time budget
  (:data:`SEARCH_TIMEOUT`); staged candidates are returned. ``503 PROVIDER_UNAVAILABLE`` when no
  provider is enabled or every one failed; a partial failure is ``200`` with warnings.
* :class:`EnrichWork` — ``POST /works/{id}/enrich``: queues one ``METADATA_FETCH`` job per Work
  (``dedupe_key = work:<id>``; a second request returns the active job). No audit row: nothing
  canonical changes; the job's candidates are reviewed later.
* :class:`MetadataFetchHandler` — the job: looks the Work's (and its Releases') identifiers up
  and searches its title, as the initiating actor, and stages candidates linked to the Work.
* :class:`AcceptCandidate` / :class:`DeclineCandidate` — pipeline commands. Accept applies only
  the chosen fields through ``UpdateWork`` / ``UpdateRelease`` (revision bump, audit, search
  index), writes ``PROVIDER`` ``field_provenance``, refuses to overwrite a user-confirmed value
  unless ``overwrite_confirmed`` is set, and marks the candidate ``ACCEPTED``. Other candidates
  for the same target stay as they are.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, ClassVar, Final

from pydantic import ValidationError
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from accession.config import Settings
from accession.db.models import Identifier, MetadataCandidate, Release, Work
from accession.db.session import Database
from accession.domain.catalog_review import CatalogChange
from accession.domain.clock import parse_timestamp, utc_now
from accession.errors import AppError, ErrorCode, FieldError, validation_failed
from accession.jobs import queue
from accession.jobs.handlers import JobContext, PermanentJobError, RetryableJobError
from accession.jobs.model import JobType
from accession.providers.base import ProviderCandidate, WorkQuery
from accession.providers.service import ProviderFailure, ProviderOutcome, ProviderService
from accession.schemas.catalog import ReleasePatch, WorkPatch
from accession.schemas.metadata import CandidateAcceptRequest, EnrichRequest, MetadataSearchRequest
from accession.security.actor import Actor, Scope
from accession.services.audit import AuditEntry
from accession.services.catalog import candidates, children, detail, provenance
from accession.services.catalog.candidates import (
    COMMIT_ONLY_FIELDS,
    candidate_view,
    get_candidate,
    split_field,
    stage_candidates,
)
from accession.services.catalog.commands import (
    CatalogCommand,
    UpdateRelease,
    UpdateWork,
    not_found,
)
from accession.services.pipeline import CommandContext, CommandResult

__all__ = [
    "SEARCH_TIMEOUT",
    "AcceptCandidate",
    "DeclineCandidate",
    "EnrichWork",
    "MetadataFetchHandler",
    "candidate_detail",
    "preview",
    "provider_unavailable",
    "resolve_candidates",
    "search",
]

log = logging.getLogger(__name__)

#: Budget of one ``POST /metadata/search`` / intake lookup across providers (seconds).
SEARCH_TIMEOUT: Final = 8.0
#: Per-provider-call budget inside the ``METADATA_FETCH`` job.
JOB_TIMEOUT: Final = 30.0
#: Identifier lookups one enrichment job makes at most.
MAX_JOB_LOOKUPS: Final = 10
MAX_JOB_SEARCH_RESULTS: Final = 3

Loc = tuple[str | int, ...]


#: ``details.reason`` (and the ``last_error`` prefix of a ``METADATA_FETCH`` job) when the
#: provider answered 401/403: it refused the configured API key. Retrying cannot help.
KEY_REJECTED: Final = "invalid_credentials"


def key_rejected(failures: Sequence[ProviderFailure]) -> bool:
    """Every failure is a refused API key (and there is at least one)."""
    return bool(failures) and all(f.reason == KEY_REJECTED for f in failures)


def _display_name(service: ProviderService, name: str) -> str:
    adapter = service.registry.get(name)
    return adapter.policy.display_name if adapter is not None else name


def provider_unavailable(
    message: str, outcome: ProviderOutcome | None = None, *, reason: str = "none_enabled"
) -> AppError:
    failures = [f.warning()["details"] for f in (outcome.failures if outcome else ())]
    retry = [f.retry_after for f in (outcome.failures if outcome else ()) if f.retry_after]
    headers = {"Retry-After": str(max(1, round(min(retry))))} if retry else None
    return AppError(
        503,
        ErrorCode.PROVIDER_UNAVAILABLE,
        message,
        details={"reason": reason, "failures": failures},
        hint=(
            "Check the key in Settings, Metadata sources, or enter the details by hand."
            if reason == KEY_REJECTED
            else "Enter the details by hand, or enable a metadata provider in Settings."
        ),
        headers=headers,
    )


def _unknown_providers(service: ProviderService, names: Sequence[str] | None, loc: Loc) -> None:
    if not names:
        return
    enabled = {a.policy.name for a in service.enabled()}
    errors = [
        FieldError(
            (*loc, i), "provider_not_enabled", f"Provider {name!r} is not enabled on this server."
        )
        for i, name in enumerate(names)
        if name not in enabled
    ]
    if errors:
        raise validation_failed(errors, reason="provider_not_enabled")


# --------------------------------------------------------------------------- current values


def _current(session: Session, row: MetadataCandidate) -> tuple[dict[str, Any], dict[str, Any]]:
    """Current values (dotted keys) of the matched Work/Release and their provenance."""
    values: dict[str, Any] = {}
    prov: dict[str, Any] = {}
    if row.matched_work_id is not None:
        work = session.get(Work, row.matched_work_id)
        if work is not None:
            for name in provenance.WORK_TRACKED:
                if name == "creators":
                    values["work.creators"] = [
                        {"name": c["name"], "role": c["role"]}
                        for c in children.creators_of(session, work.id)
                    ]
                else:
                    values[f"work.{name}"] = getattr(work, name)
            prov.update(
                {f"work.{k}": v for k, v in provenance.decode(work.field_provenance).items()}
            )
    if row.matched_release_id is not None:
        release = session.get(Release, row.matched_release_id)
        if release is not None:
            for name in provenance.RELEASE_TRACKED:
                values[f"release.{name}"] = getattr(release, name)
            values["release.identifiers"] = [
                {"scheme": s, "value": v}
                for s, v in session.execute(
                    select(Identifier.scheme, Identifier.normalized_value)
                    .where(Identifier.release_id == release.id)
                    .order_by(Identifier.scheme, Identifier.normalized_value)
                ).all()
            ]
            prov.update(
                {f"release.{k}": v for k, v in provenance.decode(release.field_provenance).items()}
            )
    return values, prov


def _comparable(dotted: str, value: Any) -> Any:
    if dotted == "work.creators" and isinstance(value, list):
        return [{"name": c.get("name"), "role": c.get("role")} for c in value]
    return value


def preview(session: Session, row: MetadataCandidate) -> list[dict[str, Any]]:
    """Per suggested field: current vs suggested, whether it changes, whether it is protected."""
    values, prov = _current(session, row)
    out: list[dict[str, Any]] = []
    for dotted, suggestion in sorted(json.loads(row.suggested).items()):
        entity, name = split_field(dotted)
        target = row.matched_work_id if entity == "work" else row.matched_release_id
        current = values.get(dotted)
        suggested = suggestion["value"]
        protected = target is not None and provenance.is_protected(
            {name: prov[dotted]} if dotted in prov else {}, name, current
        )
        out.append(
            {
                "field": dotted,
                "current": current,
                "suggested": suggested,
                "changes": _comparable(dotted, current) != _comparable(dotted, suggested),
                "protected": protected,
                "acceptable": target is not None and dotted not in COMMIT_ONLY_FIELDS,
            }
        )
    return out


def candidate_detail(session: Session, candidate_id: str) -> dict[str, Any]:
    row = get_candidate(session, candidate_id)
    return {**candidate_view(row), "preview": preview(session, row)}


# --------------------------------------------------------------------------- resolve and search


def providers_off_warning(reason: str) -> dict[str, Any]:
    """The ``PROVIDERS_OFF`` warning (api-contract §3.1): no provider could answer the lookup.
    ``reason`` is ``none_enabled`` (nothing is switched on) or ``offline`` (``PROVIDERS_OFFLINE``
    and the cache had no answer)."""
    message = (
        "Online lookups are paused (offline mode); only your own library was checked."
        if reason == "offline"
        else "No online metadata provider is enabled; only your own library was checked."
    )
    return {"code": "PROVIDERS_OFF", "message": message, "details": {"reason": reason}}


def resolve_candidates(
    db: Database,
    service: ProviderService | None,
    result: dict[str, Any],
    *,
    actor: Actor,
    work_type: str | None,
) -> dict[str, Any]:
    """Add provider candidates to a resolve result (no local Release match only)."""
    if service is None or any(m["kind"] == "RELEASE" for m in result["matches"]):
        return result
    classification = result["classification"]
    scheme, value = classification["scheme"], classification["normalized_value"]
    if not service.enabled():
        result["warnings"] = [*result["warnings"], providers_off_warning("none_enabled")]
        return result
    outcome = service.lookup_identifier(scheme, value, work_type=work_type, timeout=SEARCH_TIMEOUT)
    result["warnings"] = [*result["warnings"], *(f.warning() for f in outcome.failures)]
    if service.offline and outcome.all_failed and not outcome.candidates:
        result["warnings"] = [*result["warnings"], providers_off_warning("offline")]
    if outcome.candidates:
        with db.write() as session:
            rows = stage_candidates(session, outcome.candidates, actor_label=actor.label)
            result["candidates"] = [candidate_view(r) for r in rows]
        if result["match_status"] == "NONE":
            result["match_status"] = "CANDIDATES"
        result["needs_review"] = True
    return result


def search(
    db: Database, service: ProviderService, request: MetadataSearchRequest, *, actor: Actor
) -> dict[str, Any]:
    _unknown_providers(service, request.providers, ("body", "providers"))
    query = WorkQuery(
        query=request.query,
        work_type=request.type,
        creator=request.creator,
        year=request.year,
        limit=request.limit,
    )
    outcome = service.search_work(query, providers=request.providers, timeout=SEARCH_TIMEOUT)
    if not outcome.providers:
        raise provider_unavailable("No metadata provider is enabled for this search.")
    if key_rejected(outcome.failures) and outcome.all_failed:
        names = " and ".join(sorted({_display_name(service, f.provider) for f in outcome.failures}))
        raise provider_unavailable(
            f"{names} refused the API key. Check it in Settings, Metadata sources.",
            outcome,
            reason=KEY_REJECTED,
        )
    if outcome.all_failed:
        raise provider_unavailable(
            "Every metadata provider failed; try again later.", outcome, reason="all_failed"
        )
    with db.write() as session:
        rows = stage_candidates(
            session, outcome.candidates[: request.limit], actor_label=actor.label
        )
        views = [candidate_view(r) for r in rows]
    return {
        "candidates": views,
        "providers": list(outcome.providers),
        "warnings": [f.warning() for f in outcome.failures],
    }


# --------------------------------------------------------------------------- accept / decline


@dataclass(slots=True)
class _Part:
    command: UpdateWork | UpdateRelease
    pre_state: Any
    fields: dict[str, str]  # dotted -> name
    #: The target was VERIFIED and takes an AI value as-is: it becomes NEEDS_VERIFICATION (I22).
    downgraded: bool = False


@dataclass(slots=True)
class AcceptPreState:
    candidate_id: str
    work_id: str | None
    release_id: str | None
    parts: list[_Part]
    catalog_change: CatalogChange
    fields: list[str] = field(default_factory=list)
    #: Fields accepted with the person's own value (``edited_values``).
    edited: list[str] = field(default_factory=list)


def _field_error(index: int, code: str, message: str) -> FieldError:
    return FieldError(("body", "fields", index), code, message)


class AcceptCandidate(CatalogCommand):
    """``POST /api/v1/metadata/candidates/{id}/accept`` (api-contract §11.3)."""

    name: ClassVar[str] = "AcceptCandidate"

    def __init__(self, settings: Settings, candidate_id: str, body: CandidateAcceptRequest) -> None:
        super().__init__(settings)
        self.candidate_id = candidate_id
        self.body = body

    def _target(
        self, matched: str | None, sent: str | None, entity: str, needed: bool
    ) -> str | None:
        loc: Loc = ("body", f"{entity}_id")
        if matched is not None and sent is not None and matched != sent:
            raise validation_failed(
                [
                    FieldError(
                        loc,
                        "candidate_target_mismatch",
                        f"The candidate is already matched to {entity} {matched}.",
                    )
                ],
                reason="candidate_target_mismatch",
            )
        target = matched or sent
        if needed and target is None:
            raise validation_failed(
                [
                    FieldError(
                        loc,
                        "target_required",
                        f"The candidate has no matched {entity}; send {entity}_id.",
                    )
                ],
                reason="target_required",
            )
        return target

    def load_pre_state(self, ctx: CommandContext) -> AcceptPreState:
        session = ctx.session
        row = get_candidate(session, self.candidate_id)
        candidates.require_open(session, row, parse_timestamp(ctx.now))
        suggested: dict[str, Any] = json.loads(row.suggested)
        errors: list[FieldError] = []
        seen: set[str] = set()
        chosen: dict[str, dict[str, str]] = {"work": {}, "release": {}}
        index_of: dict[str, int] = {}
        for i, dotted in enumerate(self.body.fields):
            if dotted in seen:
                errors.append(_field_error(i, "duplicate_field", f"{dotted} is listed twice."))
                continue
            seen.add(dotted)
            if dotted not in suggested:
                errors.append(
                    _field_error(
                        i, "field_not_suggested", f"The candidate does not suggest {dotted}."
                    )
                )
            elif dotted in COMMIT_ONLY_FIELDS:
                errors.append(
                    _field_error(
                        i,
                        "field_not_acceptable",
                        "Identifiers from a candidate are applied when committing a new entry; "
                        "attach them to an existing Release with POST /releases/{id}/identifiers.",
                    )
                )
            else:
                entity, name = split_field(dotted)
                chosen[entity][dotted] = name
                index_of[dotted] = i
        edited_in = self.body.edited_values or {}
        for dotted in edited_in:
            if dotted not in seen:
                errors.append(
                    FieldError(
                        ("body", "edited_values", dotted),
                        "edited_field_not_accepted",
                        f"{dotted} is edited but not listed in fields; list it to accept it.",
                    )
                )
        if errors:
            raise validation_failed(errors, reason=errors[0].code)
        # An edited value equal to the suggestion is the suggestion (AI_INFERRED / PROVIDER).
        edited = {
            dotted: value
            for dotted, value in edited_in.items()
            if dotted in suggested and value != suggested[dotted]["value"]
        }
        work_id = self._target(row.matched_work_id, self.body.work_id, "work", bool(chosen["work"]))
        release_id = self._target(
            row.matched_release_id, self.body.release_id, "release", bool(chosen["release"])
        )
        if release_id is not None and work_id is not None:
            if session.get(Release, release_id) is None:
                raise not_found("release", release_id)
            if work_id not in detail.release_work_ids(session, release_id):
                raise validation_failed(
                    [
                        FieldError(
                            ("body", "release_id"),
                            "release_does_not_contain_work",
                            "The Release does not contain the matched Work.",
                        )
                    ],
                    reason="release_does_not_contain_work",
                )
        parts: list[_Part] = []
        changed: set[str] = set()
        updates: str | None = None
        for entity, target in (("work", work_id), ("release", release_id)):
            fields = chosen[entity]
            if not fields or target is None:
                continue
            values = {
                name: edited[dotted] if dotted in edited else suggested[dotted]["value"]
                for dotted, name in fields.items()
            }
            expected = (
                self.body.expected_work_revision
                if entity == "work"
                else self.body.expected_release_revision
            )
            try:
                patch: WorkPatch | ReleasePatch
                command: UpdateWork | UpdateRelease
                if entity == "work":
                    patch = WorkPatch.model_validate({**values, "expected_revision": expected})
                    command = UpdateWork(self.settings, target, patch)
                else:
                    patch = ReleasePatch.model_validate({**values, "expected_revision": expected})
                    command = UpdateRelease(self.settings, target, patch)
            except ValidationError as exc:
                first = exc.errors()[0]
                name = str(first["loc"][0]) if first["loc"] else ""
                dotted = f"{entity}.{name}"
                if dotted in edited:
                    # The person's own value: reported as a PATCH would report it.
                    raise validation_failed(
                        [
                            FieldError(
                                ("body", "edited_values", f"{entity}.{e['loc'][0]}", *e["loc"][1:]),
                                str(e["type"]),
                                f"{entity}.{e['loc'][0]}: {e['msg']}.",
                            )
                            for e in exc.errors()
                            if e["loc"] and f"{entity}.{e['loc'][0]}" in edited
                        ],
                        reason="edited_value_invalid",
                    ) from exc
                raise validation_failed(
                    [
                        _field_error(
                            index_of.get(dotted, 0),
                            "suggested_value_invalid",
                            f"The suggested {dotted} is not a valid value: {first['msg']}.",
                        )
                    ],
                    reason="suggested_value_invalid",
                ) from exc
            sub_pre = command.load_pre_state(ctx)
            row_obj: Work | Release | None = (
                session.get(Work, target) if entity == "work" else session.get(Release, target)
            )
            assert row_obj is not None
            # An AI value taken as-is makes a VERIFIED target NEEDS_VERIFICATION in the same
            # transaction (I22); a value the person edited (MANUAL_ENTRY) does not, and nor does
            # a non-AI provider candidate.
            downgraded = (
                row.source_kind == "AI"
                and row_obj.metadata_state == "VERIFIED"
                and any(
                    dotted not in edited and name in sub_pre.catalog_change.changed_fields
                    for dotted, name in fields.items()
                )
            )
            if downgraded:
                downgrade = {**values, "metadata_state": "NEEDS_VERIFICATION"}
                if entity == "work":
                    command = UpdateWork(
                        self.settings,
                        target,
                        WorkPatch.model_validate({**downgrade, "expected_revision": expected}),
                    )
                else:
                    command = UpdateRelease(
                        self.settings,
                        target,
                        ReleasePatch.model_validate({**downgrade, "expected_revision": expected}),
                    )
                sub_pre = command.load_pre_state(ctx)
            entries = provenance.decode(row_obj.field_provenance)
            protected = [
                dotted
                for dotted, name in fields.items()
                if name in sub_pre.catalog_change.changed_fields
                and provenance.is_protected(entries, name, sub_pre.values.get(name))
            ]
            if protected and not self.body.overwrite_confirmed:
                raise validation_failed(
                    [
                        _field_error(
                            index_of[d],
                            "user_confirmed_field",
                            f"{d} holds a value a person entered or confirmed; send "
                            "overwrite_confirmed: true to replace it.",
                        )
                        for d in protected
                    ],
                    reason="user_confirmed_field",
                )
            command.provenance_overrides = {
                name: provenance.edited_entry(actor=ctx.actor, now=ctx.now, candidate_id=row.id)
                if dotted in edited
                else provenance.provider_entry(
                    actor=ctx.actor,
                    now=ctx.now,
                    candidate_id=row.id,
                    provider=row.provider,
                    source_kind=row.source_kind,
                    evidence=suggested[dotted].get("evidence"),
                    confidence=suggested[dotted].get("confidence"),
                    ai=candidates.ai_facts(row),
                )
                for dotted, name in fields.items()
            }
            parts.append(_Part(command, sub_pre, fields, downgraded))
            changed |= set(sub_pre.catalog_change.changed_fields)
            updates = updates or entity
        change = CatalogChange(updates=updates, changed_fields=frozenset(changed))
        return AcceptPreState(
            row.id,
            work_id,
            release_id,
            parts,
            change,
            fields=list(self.body.fields),
            edited=sorted(edited),
        )

    def check_precondition(self, ctx: CommandContext, pre_state: AcceptPreState) -> None:
        for part in pre_state.parts:
            part.command.check_precondition(ctx, part.pre_state)

    def proposal_operation(self, pre_state: Any) -> dict[str, Any]:
        return {
            "command": self.name,
            "target_entity_type": "metadata_candidate",
            "target_id": self.candidate_id,
            "expected_revision": None,
            "payload": self.body.model_dump(mode="json", exclude_unset=True),
        }

    def execute(self, ctx: CommandContext, pre_state: AcceptPreState) -> CommandResult:
        session = ctx.session
        applied: list[str] = []
        unchanged: list[str] = []
        downgraded: list[str] = []
        for part in pre_state.parts:
            changed = part.pre_state.catalog_change.changed_fields
            if changed:
                part.command.execute(ctx, part.pre_state)
            if part.downgraded:
                entity = "work" if isinstance(part.command, UpdateWork) else "release"
                downgraded.append(entity)
                ctx.warn(
                    "AI_VALUE_DOWNGRADED_VERIFIED",
                    f"The {entity} was Verified; it is now Needs verification because an AI "
                    "value was accepted into it.",
                    {"entity": entity},
                )
            for dotted, name in part.fields.items():
                (applied if name in changed else unchanged).append(dotted)
        row = get_candidate(session, pre_state.candidate_id)
        row.status = "ACCEPTED"
        row.decided_at = ctx.now
        row.decided_by_actor = ctx.actor.label
        row.matched_work_id = row.matched_work_id or pre_state.work_id
        row.matched_release_id = row.matched_release_id or pre_state.release_id
        row.updated_at = ctx.now
        session.flush()
        ctx.audit(
            AuditEntry(
                action="metadata_candidate.accepted",
                entity_type="metadata_candidate",
                entity_id=row.id,
                summary=f"Candidate from {row.provider} accepted: {', '.join(pre_state.fields)}",
                before={"status": "OPEN"},
                after={
                    "status": "ACCEPTED",
                    "fields": pre_state.fields,
                    "applied": applied,
                    "edited": pre_state.edited,
                    **({"downgraded_to_needs_verification": downgraded} if downgraded else {}),
                },
                work_id=row.matched_work_id,
            )
        )
        links = self.links(ctx)
        body = {
            "candidate": candidate_view(row),
            "applied": sorted(applied),
            "unchanged": sorted(unchanged),
            "work": detail.work_detail(session, links, pre_state.work_id)
            if pre_state.work_id
            else None,
            "release": detail.release_detail(session, links, pre_state.release_id)
            if pre_state.release_id
            else None,
        }
        return CommandResult(body=body, resource_type="metadata_candidate", resource_id=row.id)


class DeclineCandidate(CatalogCommand):
    """``POST /api/v1/metadata/candidates/{id}/decline``: the candidate is set aside (audited);
    nothing else changes."""

    name: ClassVar[str] = "DeclineCandidate"

    def __init__(self, settings: Settings, candidate_id: str) -> None:
        super().__init__(settings)
        self.candidate_id = candidate_id

    def load_pre_state(self, ctx: CommandContext) -> str:
        row = get_candidate(ctx.session, self.candidate_id)
        candidates.require_open(ctx.session, row, parse_timestamp(ctx.now))
        return row.id

    def execute(self, ctx: CommandContext, pre_state: str) -> CommandResult:
        row = get_candidate(ctx.session, pre_state)
        row.status = "DECLINED"
        row.decided_at = ctx.now
        row.decided_by_actor = ctx.actor.label
        row.updated_at = ctx.now
        ctx.session.flush()
        ctx.audit(
            AuditEntry(
                action="metadata_candidate.declined",
                entity_type="metadata_candidate",
                entity_id=row.id,
                summary=f"Candidate from {row.provider} declined",
                before={"status": "OPEN"},
                after={"status": "DECLINED"},
                work_id=row.matched_work_id,
            )
        )
        return CommandResult(
            body={"candidate": candidate_view(row)},
            resource_type="metadata_candidate",
            resource_id=row.id,
        )


# --------------------------------------------------------------------------- enrich + job


class EnrichWork(CatalogCommand):
    """``POST /api/v1/works/{id}/enrich`` (api-contract §11.4): queue ``METADATA_FETCH``."""

    name: ClassVar[str] = "EnrichWork"
    required_scopes: ClassVar[tuple[Scope | str, ...]] = (Scope.CATALOG_WRITE,)

    def __init__(
        self,
        settings: Settings,
        work_id: str,
        body: EnrichRequest | None,
        service: ProviderService,
        notify: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(settings)
        self.work_id = work_id
        self.body = body or EnrichRequest()
        self.service = service
        self.notify = notify

    def load_pre_state(self, ctx: CommandContext) -> str:
        work = ctx.session.get(Work, self.work_id)
        if work is None:
            raise not_found("work", self.work_id)
        _unknown_providers(self.service, self.body.providers, ("body", "providers"))
        usable = [
            a
            for a in self.service.enabled(self.body.providers)
            if work.type in a.policy.media_types
        ]
        if not usable:
            raise provider_unavailable(f"No enabled metadata provider describes {work.type} Works.")
        return work.id

    def execute(self, ctx: CommandContext, pre_state: str) -> CommandResult:
        payload: dict[str, Any] = {"work_id": pre_state}
        if self.body.providers:
            payload["providers"] = list(self.body.providers)
        result = queue.enqueue(
            ctx.session,
            job_type=JobType.METADATA_FETCH,
            payload=payload,
            actor=ctx.actor,
            dedupe_key=f"work:{pre_state}",
        )
        if self.notify is not None:
            ctx.after_commit(self.notify)
        job = result.job
        return CommandResult(
            body={"job": job.view(), "created": result.created},
            status=202,
            resource_type="job",
            resource_id=job.id,
            headers={"Location": f"/api/v1/jobs/{job.id}"},
            mutated=False,  # a queued fetch changes no canonical row (no audit, no reindex)
        )


def _lookup_keys(session: Session, work_id: str) -> list[tuple[str, str, str | None]]:
    """``(scheme, value, release_id)`` of the Work's own and its Releases' identifiers."""
    rows = session.execute(
        text(
            "SELECT scheme, normalized_value, release_id FROM identifiers "
            "WHERE work_id = :w OR release_id IN (SELECT release_id FROM release_contents "
            "WHERE work_id = :w) ORDER BY release_id IS NULL, created_at, id"
        ),
        {"w": work_id},
    ).all()
    keys: list[tuple[str, str, str | None]] = []
    seen: set[tuple[str, str]] = set()
    for scheme, value, release_id in rows:
        if (scheme, value) in seen:
            continue
        seen.add((scheme, value))
        keys.append((scheme, value, release_id))
    return keys[:MAX_JOB_LOOKUPS]


class MetadataFetchHandler:
    """``METADATA_FETCH``: stage candidates for one Work; never writes canonical data."""

    job_type: ClassVar[str] = JobType.METADATA_FETCH.value
    lease_seconds: ClassVar[int] = 300
    reclaim_on_expiry: ClassVar[bool] = True  # only stages candidates; safe to repeat
    required_scopes: ClassVar[tuple[str, ...]] = (Scope.CATALOG_WRITE.value,)

    def run(self, ctx: JobContext) -> Mapping[str, Any]:
        service = ctx.services.providers
        if service is None:
            raise PermanentJobError("no provider service is configured")
        work_id = str(ctx.payload.get("work_id", ""))
        names = ctx.payload.get("providers")
        db = ctx.services.db
        with db.read() as session:
            work = session.get(Work, work_id)
            if work is None:
                raise PermanentJobError(f"work {work_id} no longer exists")
            work_type, title, year = work.type, work.title, work.original_year
            creators = children.creators_of(session, work_id)
            keys = _lookup_keys(session, work_id)
        if not service.enabled(names):
            raise PermanentJobError("no metadata provider is enabled any more")
        staged: list[tuple[ProviderCandidate, str | None]] = []
        outcomes: list[ProviderOutcome] = []
        for scheme, value, release_id in keys:
            outcome = service.lookup_identifier(
                scheme, value, work_type=work_type, providers=names, timeout=JOB_TIMEOUT
            )
            outcomes.append(outcome)
            staged.extend((c, release_id) for c in outcome.candidates)
            ctx.heartbeat(self.lease_seconds)
        query = WorkQuery(
            query=title,
            work_type=work_type,
            creator=creators[0]["name"] if creators else None,
            year=year,
            limit=MAX_JOB_SEARCH_RESULTS,
        )
        outcome = service.search_work(query, providers=names, timeout=JOB_TIMEOUT)
        outcomes.append(outcome)
        staged.extend((c, None) for c in outcome.candidates)
        asked = [o for o in outcomes if o.providers]
        if asked and all(o.all_failed for o in asked):
            failed = [f for o in asked for f in o.failures]
            if key_rejected(failed):
                names = " and ".join(sorted({f.provider for f in failed}))
                raise PermanentJobError(f"{KEY_REJECTED}: {names} refused the API key")
            retry = [f.retry_after for o in asked for f in o.failures if f.retry_after]
            raise RetryableJobError(
                "every provider call failed: "
                + "; ".join(f"{f.provider}: {f.reason}" for o in asked for f in o.failures),
                retry_after=max(retry) if retry else None,
            )
        ids: list[str] = []
        with db.write() as session:
            if session.get(Work, work_id) is None:
                raise PermanentJobError(f"work {work_id} no longer exists")
            for candidate, release_id in staged:
                rows = stage_candidates(
                    session,
                    [candidate],
                    actor_label=ctx.job.actor_label,
                    now=utc_now(),
                    matched_work_id=work_id,
                    matched_release_id=release_id,
                    job_id=ctx.job.id,
                )
                ids.extend(r.id for r in rows if r.id not in ids)
        failures = [f.warning()["details"] for o in outcomes for f in o.failures]
        return {
            "work_id": work_id,
            "candidate_ids": ids,
            "providers": sorted({p for o in outcomes for p in o.providers}),
            "failures": failures,
        }
