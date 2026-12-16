"""``GET /api/v1/reference-data`` (api-contract §8.21; spec §7.1; security.md §3).

Everything a client needs to turn names into IDs without guessing, in one household-sized,
unpaginated document: work types, every media format, the location tree, digital providers,
the active people with the **caller's** grant on each, the caller's default person and the
closed vocabularies of domain-model §3. People appear by display name only (catalog data,
security.md §3); nothing about their activity is included.

The same document is the MCP resource ``slipcase://reference-data`` (M6-03).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, get_args

from sqlalchemy import text
from sqlalchemy.orm import Session

from slipcase.domain.catalog import (
    Condition,
    ContentRole,
    CoverageStatus,
    CreatorRole,
    Cut,
    HoldingStatus,
    IdentifierSource,
    MetadataState,
    OwnershipKind,
    ProviderKind,
    SeriesKind,
    Symbology,
)
from slipcase.domain.clock import utc_now_iso
from slipcase.domain.formats import FormatKind
from slipcase.schemas.identifiers import InputScheme, StoredScheme
from slipcase.security.actor import Actor, ActorKind
from slipcase.services.agent_tokens import ordered_scopes

__all__ = ["ENUMS", "location_tree", "reference_data"]

#: ``enums`` of the document: domain-model §3 order (the order of each ``Literal``).
ENUMS: dict[str, list[str]] = {
    "metadata_states": list(MetadataState),
    "content_roles": list(get_args(ContentRole)),
    "cuts": list(get_args(Cut)),
    "ownership_kinds": list(get_args(OwnershipKind)),
    "holding_statuses": list(HoldingStatus),
    "conditions": list(get_args(Condition)),
    "creator_roles": list(get_args(CreatorRole)),
    "series_kinds": list(get_args(SeriesKind)),
    "coverage_statuses": list(get_args(CoverageStatus)),
    "format_kinds": list(get_args(FormatKind)),
    "provider_kinds": list(get_args(ProviderKind)),
    "identifier_input_schemes": list(get_args(InputScheme)),
    "identifier_schemes": list(get_args(StoredScheme)),
    "symbologies": list(get_args(Symbology)),
    "identifier_sources": list(get_args(IdentifierSource)),
}


def location_tree(session: Session) -> list[dict[str, Any]]:
    """Every location in tree order (§8.18): depth-first; siblings by ``sort_order``, name
    (case-insensitive), then ``id``. Each item carries its root-first ``path`` and ``depth``."""
    rows = session.execute(
        text(
            "SELECT id, name, parent_id FROM locations ORDER BY sort_order, name COLLATE NOCASE, id"
        )
    ).all()
    children: dict[str | None, list[Any]] = {}
    for row in rows:
        children.setdefault(row.parent_id, []).append(row)
    out: list[dict[str, Any]] = []

    def visit(parent: str | None, path: Sequence[str]) -> None:
        for row in children.get(parent, []):
            here = [*path, row.name]
            out.append(
                {
                    "id": row.id,
                    "name": row.name,
                    "parent_id": row.parent_id,
                    "path": here,
                    "depth": len(here),
                }
            )
            visit(row.id, here)

    visit(None, [])
    return out


def _default_person(session: Session, actor: Actor) -> str | None:
    if actor.kind is ActorKind.AGENT:
        return actor.default_person_id
    if actor.kind is ActorKind.USER:
        person_id = session.execute(
            text("SELECT person_id FROM users WHERE id = :id"), {"id": actor.id}
        ).scalar_one_or_none()
        return None if person_id is None else str(person_id)
    return None


def reference_data(session: Session, actor: Actor) -> dict[str, Any]:
    """The ``ReferenceData`` document for ``actor`` (its grants decide ``people[].permission``)."""
    work_types = [
        {"code": r.code, "display_name": r.display_name, "activity_type": r.activity_type}
        for r in session.execute(
            text(
                "SELECT code, display_name, activity_type FROM work_types ORDER BY sort_order, code"
            )
        )
    ]
    media_formats = [
        {
            "code": r.code,
            "display_name": r.display_name,
            "kind": r.kind,
            "built_in": bool(r.built_in),
            "sort_order": r.sort_order,
        }
        for r in session.execute(
            text(
                "SELECT code, display_name, kind, built_in, sort_order FROM media_formats "
                "ORDER BY sort_order, code"
            )
        )
    ]
    providers = [
        {"id": r.id, "label": r.label, "kind": r.kind}
        for r in session.execute(
            text("SELECT id, label, kind FROM digital_providers ORDER BY label COLLATE NOCASE, id")
        )
    ]
    people = []
    for r in session.execute(
        text(
            "SELECT id, display_name FROM people WHERE is_active = 1 "
            "ORDER BY display_name COLLATE NOCASE, id"
        )
    ):
        permission = actor.profile_permission(r.id)
        people.append(
            {
                "id": r.id,
                "display_name": r.display_name,
                "permission": permission,
                "can_act_for": permission == "edit",
            }
        )
    return {
        "generated_at": utc_now_iso(),
        "actor": actor.ref(),
        "effective_scopes": ordered_scopes(actor.scopes),
        "work_types": work_types,
        "media_formats": media_formats,
        "locations": location_tree(session),
        "digital_providers": providers,
        "people": people,
        "defaults": {"person_id": _default_person(session, actor)},
        "enums": {name: list(values) for name, values in ENUMS.items()},
    }
