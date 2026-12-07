"""Shared catalog command validation, staging conventions and pipeline hooks."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, ClassVar

from pydantic import BaseModel
from sqlalchemy.orm import Session

from slipcase.config import Settings
from slipcase.db.models import (
    Release,
    Work,
)
from slipcase.domain.catalog import (
    HOLDING_STATUS_MACHINE,
    METADATA_STATE_MACHINE,
    HoldingStatus,
    MetadataState,
)
from slipcase.domain.catalog_review import CatalogChange
from slipcase.errors import AppError, ErrorCode, FieldError, validation_failed
from slipcase.schemas.catalog import (
    HoldingPatch,
    ReleasePatch,
    WorkPatch,
)
from slipcase.security.actor import Scope
from slipcase.services.catalog import provenance, views
from slipcase.services.catalog.views import UiLinks
from slipcase.services.pipeline import Command, CommandContext, CommandResult

Loc = tuple[str | int, ...]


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


def _raise_if(errors: list[FieldError], **details: Any) -> None:
    if errors:
        reason = errors[0].code if len({e.code for e in errors}) == 1 else None
        error = validation_failed(errors, reason=reason)
        error.details.update(details)
        raise error


def _nothing_to_do(loc: Loc = ("body",)) -> AppError:
    return _invalid(loc, "nothing_to_do", "The request changes nothing.")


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


def _values(row: Any, fields: Sequence[str]) -> dict[str, Any]:
    return {f: getattr(row, f) for f in fields}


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
        if "metadata_state" in keys:
            METADATA_STATE_MACHINE.assert_transition(
                MetadataState(row.metadata_state), MetadataState(pre.changes["metadata_state"])
            )
        if "status" in keys:
            HOLDING_STATUS_MACHINE.assert_transition(
                HoldingStatus(row.status), HoldingStatus(pre.changes["status"])
            )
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


def _bump(ctx: CommandContext, row: Any) -> None:
    row.revision = row.revision + 1
    if hasattr(row, "modified_by_actor"):
        row.modified_by_actor = ctx.actor.label
    row.updated_at = ctx.now
    ctx.session.flush()
