"""Change feed: ``GET /api/v1/changes`` from ``audit_events`` (api-contract §13.6, M6-10).

Each committed audit row becomes a *pointer* (action, entity, actor, summary and the names of
the fields that changed, never their values; §13.1 P14), shown only when its visibility rule
passes (P15):

* catalog entities (and people, whose display names are catalog data): ``catalog:read``;
* activity sessions: ``activity:read`` and a ``view`` grant on the event's person;
* proposals: reviewers (``proposals:approve``) and the proposal's submitter;
* users, tokens, settings and anything unknown: human admins only (fail closed).

The cursor is opaque (base64url of ``c1:<seq>``) and points after the last event *scanned*,
hidden ones included, so a page never rescans them and the next poll starts where this one
stopped (P16). One page scans at most :data:`MAX_SCAN` events.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from collections.abc import Mapping
from typing import Any, Final

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from accession.config import Settings
from accession.db.models import AuditEvent, Proposal, User
from accession.errors import FieldError, validation_failed
from accession.schemas.proposals import CHANGE_ENTITY_TYPES, ChangesQuery
from accession.security.actor import Actor, ActorKind, Scope
from accession.services.audit import CREDENTIAL_KEYS
from accession.services.catalog import views
from accession.services.catalog.views import UiLinks

__all__ = ["CATALOG_ENTITIES", "MAX_SCAN", "change_feed", "decode_cursor", "encode_cursor"]

CATALOG_ENTITIES: Final = frozenset(
    {
        "work",
        "release",
        "holding",
        "identifier",
        "media_format",
        "location",
        "digital_provider",
        "series_group",
        "image",
        "metadata_candidate",
        "person",
    }
)
ACTIVITY_ENTITIES: Final = frozenset({"activity_session"})
PROPOSAL_ENTITIES: Final = frozenset({"proposal"})
MAX_SCAN: Final = 5000
_BATCH: Final = 500
_PREFIX: Final = "c1:"
_CURSOR_DIGITS: Final = re.compile(r"[0-9]{1,19}")


def encode_cursor(seq: int) -> str:
    return base64.urlsafe_b64encode(f"{_PREFIX}{seq}".encode()).decode().rstrip("=")


def _invalid_cursor() -> Exception:
    return validation_failed(
        [
            FieldError(
                ("query", "cursor"),
                "invalid_cursor",
                "The cursor is not one this server issued; omit it to start from the beginning.",
            )
        ]
    )


def decode_cursor(cursor: str | None) -> int:
    if cursor is None:
        return 0
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
    except (binascii.Error, UnicodeDecodeError, ValueError):
        raise _invalid_cursor() from None
    # ASCII digits only: ``str.isdigit`` also accepts ``²`` and other Unicode digits, which ``int``
    # then refuses (R2-02). At most 19 digits, so ``int`` never meets its digit limit either.
    digits = raw[len(_PREFIX) :]
    if not raw.startswith(_PREFIX) or _CURSOR_DIGITS.fullmatch(digits) is None:
        raise _invalid_cursor()
    try:
        value = int(digits)
    except ValueError:
        raise _invalid_cursor() from None
    if value >= 2**63:  # beyond SQLite's INTEGER: would be a 500, so reject it here
        raise _invalid_cursor()
    return value


def _entity_types(value: str | None) -> list[str] | None:
    if value is None:
        return None
    items = [v.strip() for v in value.split(",") if v.strip()]
    unknown = [v for v in items if v not in CHANGE_ENTITY_TYPES]
    if unknown:
        raise validation_failed(
            [
                FieldError(
                    ("query", "entity_type"),
                    "invalid_entity_type",
                    f"Unknown entity type {unknown[0]!r}; use one of "
                    f"{', '.join(CHANGE_ENTITY_TYPES)}.",
                )
            ]
        )
    return items or None


class _Visibility:
    """Per-request visibility rules (P15), with small caches for proposal submitters."""

    def __init__(self, session: Session, actor: Actor) -> None:
        self.session = session
        self.actor = actor
        self.catalog = actor.has_scope(Scope.CATALOG_READ)
        self.activity = actor.has_scope(Scope.ACTIVITY_READ)
        self.reviewer = actor.kind is ActorKind.USER and actor.has_scope(Scope.PROPOSALS_APPROVE)
        self.admin = actor.kind is ActorKind.USER and actor.has_scope(Scope.ADMIN)
        self._submitters: dict[str, tuple[str, str] | None] = {}

    def _submitter(self, proposal_id: str) -> tuple[str, str] | None:
        if proposal_id not in self._submitters:
            row = self.session.execute(
                select(Proposal.submitter_actor_kind, Proposal.submitter_actor_id).where(
                    Proposal.id == proposal_id
                )
            ).one_or_none()
            self._submitters[proposal_id] = (row[0], row[1]) if row is not None else None
        return self._submitters[proposal_id]

    def allows(self, event: AuditEvent) -> bool:
        entity = event.entity_type
        if entity in ACTIVITY_ENTITIES:
            return (
                self.activity
                and event.person_id is not None
                and self.actor.can_view_person(event.person_id)
            )
        if entity in PROPOSAL_ENTITIES:
            if self.reviewer:
                return True
            return self._submitter(event.entity_id) == (self.actor.kind.value, self.actor.id)
        if entity in CATALOG_ENTITIES:
            if event.person_id is not None and entity != "person":
                # A catalog row that names a person is treated like activity (fail closed).
                return self.activity and self.actor.can_view_person(event.person_id)
            return self.catalog
        return self.admin


def _fields(event: AuditEvent) -> list[str]:
    names: set[str] = set()
    for blob in (event.before, event.after):
        if not blob:
            continue
        try:
            value = json.loads(blob)
        except ValueError:
            continue
        if isinstance(value, Mapping):
            names.update(str(k) for k in value if str(k).lower() not in CREDENTIAL_KEYS)
    return sorted(names)


def _ui_url(links: UiLinks, event: AuditEvent) -> str | None:
    entity, entity_id = event.entity_type, event.entity_id
    if entity == "work":
        return links.work(entity_id)
    if entity == "release":
        return links.release(entity_id)
    if entity == "holding":
        return links.holding(entity_id)
    if entity == "proposal":
        return links.review(entity_id)
    return None


def change_feed(
    session: Session, settings: Settings, actor: Actor, query: ChangesQuery
) -> dict[str, Any]:
    """One page of the feed for ``actor`` (route scope: ``catalog:read``)."""
    after = decode_cursor(query.cursor)
    types = _entity_types(query.entity_type)
    rules = _Visibility(session, actor)
    links = views.links_for(session, settings)
    usernames: dict[str, str | None] = {}

    def sponsor_ref(user_id: str | None) -> dict[str, str] | None:
        if user_id is None:
            return None
        if user_id not in usernames:
            usernames[user_id] = session.execute(
                select(User.username).where(User.id == user_id)
            ).scalar_one_or_none()
        name = usernames[user_id]
        return {"kind": "user", "id": user_id, "label": f"user:{name or user_id}"}

    def batch(start: int) -> list[AuditEvent]:
        stmt = select(AuditEvent).where(AuditEvent.seq > start)
        if types:
            stmt = stmt.where(AuditEvent.entity_type.in_(types))
        if query.work_id is not None:
            stmt = stmt.where(AuditEvent.work_id == query.work_id)
        return list(session.scalars(stmt.order_by(AuditEvent.seq).limit(_BATCH)))

    items: list[dict[str, Any]] = []
    position = after
    scanned = 0
    done = False
    while not done and len(items) < query.limit and scanned < MAX_SCAN:
        rows = batch(position)
        if not rows:
            break
        for event in rows:
            scanned += 1
            position = event.seq
            if rules.allows(event):
                items.append(
                    {
                        "id": event.id,
                        "occurred_at": event.occurred_at,
                        "action": event.action,
                        "entity_type": event.entity_type,
                        "entity_id": event.entity_id,
                        "work_id": event.work_id,
                        "person_id": event.person_id,
                        "actor": {
                            "kind": event.actor_kind,
                            "id": event.actor_id,
                            "label": event.actor_label,
                        },
                        "sponsor": sponsor_ref(event.sponsor_user_id),
                        "proposal_id": event.proposal_id,
                        "command_id": event.command_id,
                        "summary": event.summary,
                        "fields": _fields(event),
                        "ui_url": _ui_url(links, event),
                    }
                )
            if len(items) >= query.limit or scanned >= MAX_SCAN:
                done = True
                break
        if len(rows) < _BATCH:
            break
    more_sql = "SELECT 1 FROM audit_events WHERE seq > :seq"
    params: dict[str, Any] = {"seq": position}
    if types:
        more_sql += " AND entity_type IN (" + ", ".join(f":t{i}" for i in range(len(types))) + ")"
        params.update({f"t{i}": t for i, t in enumerate(types)})
    if query.work_id is not None:
        more_sql += " AND work_id = :work_id"
        params["work_id"] = query.work_id
    has_more = session.execute(text(more_sql + " LIMIT 1"), params).first() is not None
    return {"items": items, "next_cursor": encode_cursor(position), "has_more": has_more}
