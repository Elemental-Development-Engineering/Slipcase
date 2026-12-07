"""Audit writer (domain-model §4.6 ``audit_events``, D25, INV-27, security.md §7).

Commands describe what they changed as :class:`AuditEntry` values on the command context; the
mutation pipeline writes them, with the actor and sponsor attribution, inside the same
transaction. ``before``/``after`` keep meaningful fields only: credential material is removed by
:func:`redact` whatever the caller passes.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from accession.db.models import AuditEvent
from accession.domain.clock import new_id, utc_now_iso
from accession.security.actor import Actor, ActorKind

__all__ = ["CREDENTIAL_KEYS", "AuditEntry", "redact", "write_audit_events"]

#: Keys never written to audit ``before``/``after`` (matched case-insensitively, at any depth).
CREDENTIAL_KEYS = frozenset(
    {
        "password",
        "password_hash",
        "new_password",
        "current_password",
        "secret",
        "secret_sha256",
        "token",
        "session_hash",
        "session_id",
        "csrf_token",
        "setup_code",
        "api_key",
        "tmdb_api_key",
        "key_sha256",
        "idempotency_key",
        "authorization",
        "cookie",
    }
)

SUMMARY_MAX = 500


def redact(value: Any) -> Any:
    """Return a copy of ``value`` with credential keys removed at any depth."""
    if isinstance(value, Mapping):
        return {
            str(k): redact(v) for k, v in value.items() if str(k).lower() not in CREDENTIAL_KEYS
        }
    if isinstance(value, list | tuple):
        return [redact(v) for v in value]
    return value


@dataclass(frozen=True, slots=True)
class AuditEntry:
    action: str  # "<entity>.<verb>", e.g. "settings.updated"
    entity_type: str
    entity_id: str
    summary: str
    before: Mapping[str, Any] | None = None
    after: Mapping[str, Any] | None = None
    work_id: str | None = None
    person_id: str | None = None


def _json(value: Mapping[str, Any] | None) -> str | None:
    if value is None:
        return None
    return json.dumps(redact(value), sort_keys=True, ensure_ascii=False, default=str)


def write_audit_events(
    session: Session,
    entries: Iterable[AuditEntry],
    *,
    actor: Actor,
    command_id: str,
    request_id: str | None,
    idempotency_key_sha256: str | None = None,
    proposal_id: str | None = None,
    occurred_at: str | None = None,
) -> Sequence[str]:
    """Insert one ``audit_events`` row per entry; returns the new audit ids."""
    when = occurred_at or utc_now_iso()
    sponsor = actor.sponsor_user_id if actor.kind is ActorKind.AGENT else None
    ids: list[str] = []
    for entry in entries:
        event = AuditEvent(
            id=new_id(),
            occurred_at=when,
            command_id=command_id,
            actor_kind=actor.kind.value,
            actor_id=actor.id,
            actor_label=actor.label,
            sponsor_user_id=sponsor,
            request_id=request_id,
            idempotency_key_sha256=idempotency_key_sha256,
            proposal_id=proposal_id,
            action=entry.action,
            entity_type=entry.entity_type,
            entity_id=entry.entity_id,
            work_id=entry.work_id,
            person_id=entry.person_id,
            before=_json(entry.before),
            after=_json(entry.after),
            summary=entry.summary[:SUMMARY_MAX],
        )
        session.add(event)
        ids.append(event.id)
    session.flush()
    return ids
