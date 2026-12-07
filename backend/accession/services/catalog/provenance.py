"""Per-field provenance of Works and Releases (``field_provenance``, DB-004; ADR-0005 §3).

``works.field_provenance`` / ``releases.field_provenance`` map a field name to::

    {"source": "MANUAL_ENTRY" | "PROVIDER" | "AI_INFERRED",
     "evidence": str | None, "confidence": D8 category | None,
     "at": timestamp, "accepted_by": actor label, "user_confirmed": bool,
     "candidate_id": str | None, "provider": str | None,
     "ai": {model, endpoint_host, prompt_version, schema_version, analysis_id} | None}

* A value a **person** sends (create or PATCH) is ``MANUAL_ENTRY`` with ``user_confirmed: true``;
  a value an **agent** sends is ``MANUAL_ENTRY`` with ``user_confirmed: false`` (an agent's claim is
  not a person's confirmation).
* A value taken from a candidate is ``PROVIDER`` with the candidate's evidence and confidence;
  ``user_confirmed`` is true when a person accepted it.
* A value a person edited before accepting (``edited_values``) is ``MANUAL_ENTRY`` with the
  candidate's id as its starting point and no evidence, confidence or ``ai`` facts.
* A NULL column or a missing key means "entered by a person before provenance existed", which is
  treated as user-confirmed.

Identifiers are not tracked here: each identifier row records its own ``source`` (``PROVIDER``
for one taken from a candidate).

A field is **protected** when it holds a value and is user-confirmed: candidate refreshes and
accepts never overwrite it unless the request says ``overwrite_confirmed: true``
(api-contract §11.3).
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import Any, Final

from accession.security.actor import Actor, ActorKind

__all__ = [
    "RELEASE_TRACKED",
    "WORK_TRACKED",
    "decode",
    "edited_entry",
    "encode",
    "is_protected",
    "manual_entries",
    "provider_entry",
    "view",
]

#: Fields that carry provenance (the metadata a provider could also suggest).
WORK_TRACKED: Final = (
    "title",
    "sort_title",
    "description",
    "original_year",
    "primary_language",
    "creators",
)
RELEASE_TRACKED: Final = (
    "display_name",
    "edition_name",
    "publisher_or_studio",
    "release_year",
    "release_date",
    "region_code",
    "language",
)

_KEYS: Final = (
    "source",
    "evidence",
    "confidence",
    "at",
    "accepted_by",
    "user_confirmed",
    "candidate_id",
    "provider",
    "ai",
)


def decode(raw: str | None) -> dict[str, dict[str, Any]]:
    if not raw:
        return {}
    value = json.loads(raw)
    return value if isinstance(value, dict) else {}


def encode(entries: Mapping[str, Mapping[str, Any]]) -> str | None:
    if not entries:
        return None
    return json.dumps({k: dict(v) for k, v in sorted(entries.items())}, sort_keys=True)


def _entry(**values: Any) -> dict[str, Any]:
    return {key: values.get(key) for key in _KEYS}


def manual_entries(actor: Actor, now: str, fields: Iterable[str]) -> dict[str, dict[str, Any]]:
    confirmed = actor.kind is ActorKind.USER
    return {
        f: _entry(source="MANUAL_ENTRY", at=now, accepted_by=actor.label, user_confirmed=confirmed)
        for f in fields
    }


def provider_entry(
    *,
    actor: Actor,
    now: str,
    candidate_id: str,
    provider: str,
    source_kind: str,
    evidence: str | None,
    confidence: str | None,
    ai: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """A candidate-sourced entry; ``ai`` (an AI candidate's model and contract facts, M7) is
    kept only for ``AI_INFERRED`` values."""
    return _entry(
        ai=dict(ai) if ai is not None and source_kind == "AI" else None,
        source="AI_INFERRED" if source_kind == "AI" else "PROVIDER",
        evidence=evidence,
        confidence=confidence,
        at=now,
        accepted_by=actor.label,
        user_confirmed=actor.kind is ActorKind.USER,
        candidate_id=candidate_id,
        provider=provider,
    )


def edited_entry(*, actor: Actor, now: str, candidate_id: str) -> dict[str, Any]:
    """A value a person typed over a candidate's suggestion (``edited_values``, §11.3): the
    person's own (``MANUAL_ENTRY``), with the candidate kept as its starting point. Never
    ``AI_INFERRED`` and never carries the candidate's evidence, confidence or ``ai`` facts."""
    return _entry(
        source="MANUAL_ENTRY",
        at=now,
        accepted_by=actor.label,
        user_confirmed=actor.kind is ActorKind.USER,
        candidate_id=candidate_id,
    )


def _empty(value: Any) -> bool:
    return value is None or value == "" or value == []


def is_protected(entries: Mapping[str, Mapping[str, Any]], field: str, current: Any) -> bool:
    """True when ``field`` has a value a person entered or confirmed."""
    if _empty(current):
        return False
    entry = entries.get(field)
    return entry is None or bool(entry.get("user_confirmed"))


def view(raw: str | None) -> dict[str, dict[str, Any]]:
    """The ``field_provenance`` object of WorkDetail/ReleaseDetail (every key present)."""
    return {field: _entry(**entry) for field, entry in decode(raw).items()}
