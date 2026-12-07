"""Identifier sub-routes (api-contract §8.16; domain-model §4.4, §6; INV-19..INV-21, D9).

* :class:`AttachIdentifier` — ``POST /releases/{id}/identifiers`` and
  ``POST /works/{id}/identifiers``. ``If-Match`` is optional (an attach never overwrites). The
  same identifier already on the owner is a true no-op (``200``, ``created: false``, warning
  ``IDENTIFIER_ALREADY_ATTACHED``, no revision bump, no audit row); on other owners it is
  reported (``IDENTIFIER_COLLISION``) and never merged.
* :class:`DeleteIdentifier` — ``DELETE /identifiers/{id}``. Identifiers are immutable, so a
  correction is a delete plus an add.
* :func:`lookup` — ``GET /identifiers/lookup``: every local match (Releases before Works).

Both writes bump the owner's revision once (INV-23), audit (INV-27) and reindex the owner's Works
(INV-30).
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import Any, ClassVar, Literal

from sqlalchemy import text
from sqlalchemy.orm import Session

from accession.config import Settings
from accession.db.models import Identifier, Release, Work
from accession.domain.catalog_review import CatalogChange
from accession.domain.identifier_rules import (
    IdentifierRejected,
    LookupKey,
    OwnerKind,
    isbn10_for_display,
    lookup_key,
    owner_errors,
    prepare_identifier,
)
from accession.errors import validation_failed
from accession.schemas.identifiers import IdentifierAttachRequest
from accession.services.audit import AuditEntry
from accession.services.catalog import children, detail
from accession.services.catalog.commands import (
    CatalogCommand,
    check_revision,
    created,
    expected_revision,
    not_found,
)
from accession.services.catalog.views import UiLinks
from accession.services.pipeline import CommandContext, CommandResult

__all__ = ["AttachIdentifier", "DeleteIdentifier", "classification_view", "local_matches", "lookup"]


@dataclass(frozen=True, slots=True)
class OwnerState:
    kind: OwnerKind
    id: str
    revision: int
    work_type: str | None
    work_ids: tuple[str, ...]
    catalog_change: CatalogChange


def _load_owner(session: Session, kind: OwnerKind, owner_id: str) -> Work | Release:
    if kind == "WORK":
        work = session.get(Work, owner_id)
        if work is None:
            raise not_found("work", owner_id)
        return work
    release = session.get(Release, owner_id)
    if release is None:
        raise not_found("release", owner_id)
    return release


def _owner_state(session: Session, kind: OwnerKind, owner_id: str) -> OwnerState:
    row = _load_owner(session, kind, owner_id)
    if isinstance(row, Work):
        work_type: str | None = row.type
        work_ids: tuple[str, ...] = (row.id,)
    else:
        work_type = None
        work_ids = tuple(detail.release_work_ids(session, row.id))
    change = CatalogChange(updates=kind.lower(), changed_fields=frozenset({"identifiers"}))
    return OwnerState(kind, row.id, row.revision, work_type, work_ids, change)


def _owner_ref(session: Session, links: UiLinks, kind: OwnerKind, owner_id: str) -> dict[str, Any]:
    row = _load_owner(session, kind, owner_id)
    url = links.work(owner_id) if kind == "WORK" else links.release(owner_id)
    return {"kind": kind, "id": owner_id, "revision": row.revision, "ui_url": url}


def _owner_view(session: Session, links: UiLinks, kind: OwnerKind, owner_id: str) -> Any:
    if kind == "WORK":
        return detail.work_detail(session, links, owner_id)
    return detail.release_detail(session, links, owner_id)


def _bump_owner(ctx: CommandContext, kind: OwnerKind, owner_id: str) -> None:
    row = _load_owner(ctx.session, kind, owner_id)
    row.revision = row.revision + 1
    row.modified_by_actor = ctx.actor.label
    row.updated_at = ctx.now
    ctx.session.flush()


class AttachIdentifier(CatalogCommand):
    """Attach one identifier to a Work or a Release (api-contract §8.16)."""

    name: ClassVar[str] = "AttachIdentifier"

    def __init__(
        self,
        settings: Settings,
        owner_kind: OwnerKind,
        owner_id: str,
        request: IdentifierAttachRequest,
        *,
        if_match: str | None = None,
    ) -> None:
        super().__init__(settings)
        self.owner_kind: OwnerKind = owner_kind
        self.owner_id = owner_id
        self.request = request
        self.if_match = if_match
        self.expected: int | None = None

    def load_pre_state(self, ctx: CommandContext) -> OwnerState:
        return _owner_state(ctx.session, self.owner_kind, self.owner_id)

    def check_precondition(self, ctx: CommandContext, pre_state: OwnerState) -> None:
        self.expected = expected_revision(self.if_match, self.request.expected_revision)
        check_revision(
            self.owner_kind.lower(),
            self.expected,
            pre_state.revision,
            lambda: _owner_view(ctx.session, self.links(ctx), self.owner_kind, self.owner_id),
            required=False,
        )

    def proposal_operation(self, pre_state: Any) -> dict[str, Any]:
        # api-contract §13.1 P6: without If-Match, the revision the change was judged against.
        expected = self.expected if self.expected is not None else pre_state.revision
        return {
            "command": self.name,
            "target_entity_type": self.owner_kind.lower(),
            "target_id": self.owner_id,
            "expected_revision": expected,
            "payload": self.request.model_dump(
                mode="json", exclude_unset=True, exclude={"expected_revision"}
            ),
        }

    def execute(self, ctx: CommandContext, pre_state: OwnerState) -> CommandResult:
        session = ctx.session
        errors = owner_errors(self.request.scheme, self.owner_kind, pre_state.work_type)
        if errors:
            raise validation_failed(errors, reason=errors[0].code)
        try:
            prepared = prepare_identifier(children.to_domain(self.request), self.owner_kind)
        except IdentifierRejected as exc:
            raise children.invalid_identifier(exc) from exc
        links = self.links(ctx)
        existing = children.same_owner_row(session, prepared, self.owner_kind, self.owner_id)
        if existing is not None:
            row = detail.identifier_by_id(session, existing.id)
            ctx.warn(
                "IDENTIFIER_ALREADY_ATTACHED",
                children.WARNING_MESSAGES["IDENTIFIER_ALREADY_ATTACHED"],
                {"identifier_id": existing.id},
            )
            body = {
                "identifier": detail.identifier_view(row),
                "owner": _owner_ref(session, links, self.owner_kind, self.owner_id),
                "created": False,
            }
            return CommandResult(
                body=body, resource_type="identifier", resource_id=existing.id, mutated=False
            )
        identifier = children.stage_identifier(
            ctx,
            prepared,
            owner=self.owner_kind,
            owner_id=self.owner_id,
            audit_work_id=pre_state.work_ids[0] if pre_state.work_ids else None,
        )
        _bump_owner(ctx, self.owner_kind, self.owner_id)
        ctx.touch_work(*pre_state.work_ids)
        body = {
            "identifier": detail.identifier_view(detail.identifier_by_id(session, identifier.id)),
            "owner": _owner_ref(session, links, self.owner_kind, self.owner_id),
            "created": True,
        }
        return created("identifier", body, identifier.id)


@dataclass(frozen=True, slots=True)
class DeletePreState:
    identifier: Any
    owner: OwnerState

    @property
    def catalog_change(self) -> CatalogChange:
        return dataclasses.replace(self.owner.catalog_change, removes_identifier=True)


class DeleteIdentifier(CatalogCommand):
    """``DELETE /api/v1/identifiers/{id}``: remove one identifier; ``If-Match`` (optional) is
    checked against the **owner's** revision."""

    name: ClassVar[str] = "DeleteIdentifier"

    def __init__(
        self, settings: Settings, identifier_id: str, *, if_match: str | None = None
    ) -> None:
        super().__init__(settings)
        self.identifier_id = identifier_id
        self.if_match = if_match
        self.expected: int | None = None

    def load_pre_state(self, ctx: CommandContext) -> DeletePreState:
        row = detail.identifier_by_id(ctx.session, self.identifier_id)
        if row is None:
            raise not_found("identifier", self.identifier_id)
        kind: OwnerKind = "WORK" if row.work_id is not None else "RELEASE"
        owner = _owner_state(ctx.session, kind, row.work_id or row.release_id)
        return DeletePreState(row, owner)

    def check_precondition(self, ctx: CommandContext, pre_state: DeletePreState) -> None:
        owner = pre_state.owner
        self.expected = expected_revision(self.if_match, None)
        check_revision(
            owner.kind.lower(),
            self.expected,
            owner.revision,
            lambda: _owner_view(ctx.session, self.links(ctx), owner.kind, owner.id),
            required=False,
        )

    def proposal_operation(self, pre_state: Any) -> dict[str, Any]:
        expected = self.expected if self.expected is not None else pre_state.owner.revision
        return {
            "command": self.name,
            "target_entity_type": "identifier",
            "target_id": self.identifier_id,
            "expected_revision": expected,
            "payload": {},
        }

    def execute(self, ctx: CommandContext, pre_state: DeletePreState) -> CommandResult:
        session = ctx.session
        owner = pre_state.owner
        view = detail.identifier_view(pre_state.identifier)
        row = session.get(Identifier, self.identifier_id)
        assert row is not None
        session.delete(row)
        session.flush()
        _bump_owner(ctx, owner.kind, owner.id)
        ctx.audit(
            AuditEntry(
                action="identifier.removed",
                entity_type="identifier",
                entity_id=self.identifier_id,
                summary=f"Identifier removed: {view['scheme']} {view['normalized_value']}",
                before={
                    "owner_kind": owner.kind,
                    "owner_id": owner.id,
                    **{k: v for k, v in view.items() if k not in ("id", "created_at")},
                },
                work_id=owner.work_ids[0] if owner.work_ids else None,
            )
        )
        ctx.touch_work(*owner.work_ids)
        body = {
            "identifier": view,
            "owner": _owner_ref(session, self.links(ctx), owner.kind, owner.id),
        }
        return CommandResult(body=body, resource_type="identifier", resource_id=self.identifier_id)


# --------------------------------------------------------------------------- lookup


def classification_view(key: LookupKey, scheme: str | None) -> dict[str, Any]:
    """The ``classification`` object of a lookup or resolve result (api-contract §8.16, §9)."""
    classified = key.classification
    assert key.scheme is not None and key.normalized_value is not None
    if classified is None:  # provider / CUSTOM
        return {
            "input_scheme": scheme,
            "scheme": key.scheme,
            "normalized_value": key.normalized_value,
            "validation_state": "UNCHECKED",
            "isbn_10": None,
        }
    assert classified.scheme is not None
    return {
        "input_scheme": classified.scheme.value,
        "scheme": key.scheme,
        "normalized_value": key.normalized_value,
        "validation_state": "VALID",
        "isbn_10": isbn10_for_display(key.scheme, key.normalized_value),
    }


def _work_owned_count(session: Session, work_id: str) -> int:
    return int(
        session.execute(
            text(
                "SELECT count(DISTINCT h.id) FROM holdings h JOIN release_contents rc "
                "ON rc.release_id = h.release_id WHERE rc.work_id = :id AND h.status = 'OWNED'"
            ),
            {"id": work_id},
        ).scalar_one()
    )


def local_matches(session: Session, links: UiLinks, key: LookupKey) -> list[dict[str, Any]]:
    """Every stored identifier matching ``key`` as an ``IdentifierMatch`` (plan §5.3 rule 4).

    Barcodes match on ``match_key``, provider/``CUSTOM`` values on ``(scheme, normalized_value)``
    (domain-model §6). Releases come before Works, then by label and id. Shared by
    ``GET /identifiers/lookup`` and ``POST /intake/resolve`` (api-contract §8.16, §9).
    """
    if key.match_key is not None:
        rows = detail.stored_identifiers(
            session,
            match_keys=(key.match_key, *key.alt_match_keys),
            loose_keys=key.loose_match_keys,
        )
    else:
        rows = detail.stored_identifiers(
            session, scheme=key.scheme, normalized_value=key.normalized_value
        )
    release_ids = [r.owner_id for r in rows if r.owner_kind == "RELEASE"]
    labels = detail.release_labels(session, release_ids)
    matches: list[dict[str, Any]] = []
    for row in rows:
        kind: Literal["RELEASE", "WORK"] = row.owner_kind
        if kind == "RELEASE":
            release = session.get(Release, row.owner_id)
            assert release is not None
            owned = session.execute(
                text("SELECT count(*) FROM holdings WHERE release_id = :id AND status = 'OWNED'"),
                {"id": row.owner_id},
            ).scalar_one()
            match = {
                "kind": kind,
                "release_id": row.owner_id,
                "work_ids": detail.release_work_ids(session, row.owner_id),
                "label": labels[row.owner_id],
                "metadata_state": release.metadata_state,
                "owned_holding_count": int(owned),
                "ui_url": links.release(row.owner_id),
            }
        else:
            work = session.get(Work, row.owner_id)
            assert work is not None
            match = {
                "kind": kind,
                "release_id": None,
                "work_ids": [work.id],
                "label": work.title,
                "metadata_state": work.metadata_state,
                "owned_holding_count": _work_owned_count(session, work.id),
                "ui_url": links.work(work.id),
            }
        matches.append(
            {
                **match,
                "confidence": "EXACT_IDENTIFIER",
                "source": "local",
                "identifier_id": row.id,
                "scheme": row.scheme,
                "normalized_value": row.normalized_value,
            }
        )
    matches.sort(
        key=lambda m: (
            m["kind"] != "RELEASE",
            m["label"].casefold(),
            m["release_id"] or m["work_ids"][0],
            m["identifier_id"],
        )
    )
    return matches


def lookup(
    session: Session,
    links: UiLinks,
    *,
    value: str,
    scheme: str | None = None,
    symbology: str | None = None,
) -> dict[str, Any]:
    """``GET /identifiers/lookup`` (domain-model §6 lookup rule; plan §5.3 rule 4).

    Raises ``400 INVALID_IDENTIFIER`` (``loc: ["query","value"]``) for an unusable value.
    """
    try:
        key = lookup_key(value, scheme, symbology)
    except IdentifierRejected as exc:
        raise children.invalid_identifier(exc) from exc
    matches = local_matches(session, links, key)
    warnings = []
    if key.classification is not None:
        warnings = [
            {
                "code": str(code),
                "message": children.WARNING_MESSAGES.get(str(code), str(code)),
                "details": {},
            }
            for code in key.classification.warnings
        ]
    return {
        "input": {"scheme": scheme, "value": value, "symbology": symbology},
        "classification": classification_view(key, scheme),
        "matches": matches,
        "warnings": warnings,
    }
