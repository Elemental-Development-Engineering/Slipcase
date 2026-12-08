"""Catalog detail read models (api-contract §8.12-§8.14, M2 shapes).

``WorkDetail`` (with ``holdings[]``, ``series``, ``identifiers``, ``season_summary``),
``ReleaseSummary``/``ReleaseDetail``, ``Holding``/``HoldingBrief`` and the identifier views. The
list builders for ``WorkSummary`` live in :mod:`slipcase.services.catalog.views`.

Every function takes an open session (a read session for GETs, the write session inside a
command) and returns plain JSON-ready dicts, so a command's response can be stored for
idempotent replay exactly as it was sent. Sorts are deterministic and end in ``id`` (§4).
Location paths are computed on read from the whole (household-sized) tree, so moving a shelf
changes paths without touching any Holding (M2-06).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any, Literal

from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from slipcase.domain.catalog import release_label
from slipcase.domain.coverage import (
    CoverageRow,
    content_coverage_label,
    release_coverage_label,
    season_summary,
)
from slipcase.domain.identifier_rules import (
    SETTLING_SYMBOLOGIES,
    StoredIdentifier,
    isbn10_for_display,
)
from slipcase.domain.inventory import location_ancestors, location_path
from slipcase.images.views import images_summary, work_covers
from slipcase.services.catalog import provenance
from slipcase.services.catalog.views import UiLinks

__all__ = [
    "RELEASE_SORTS",
    "LocationTree",
    "ReleaseSort",
    "holding_brief",
    "holding_view",
    "identifier_by_id",
    "identifier_view",
    "identifier_views",
    "load_location_tree",
    "release_detail",
    "release_holdings_page",
    "release_label_for",
    "release_labels",
    "release_work_ids",
    "stored_identifiers",
    "work_detail",
    "work_releases_page",
]

ReleaseSort = Literal["release_year", "-release_year", "-created_at"]
RELEASE_SORTS: tuple[ReleaseSort, ...] = ("release_year", "-release_year", "-created_at")
_RELEASE_ORDER: dict[str, str] = {
    "release_year": "r.release_year IS NULL, r.release_year, r.created_at, r.id",
    "-release_year": "r.release_year IS NULL, r.release_year DESC, r.created_at, r.id",
    "-created_at": "r.created_at DESC, r.id",
}


def _expanding(sql: str, *names: str) -> Any:
    return text(sql).bindparams(*(bindparam(n, expanding=True) for n in names))


# --------------------------------------------------------------------------- locations


class LocationTree:
    """The whole location tree (``{id: parent}``, ``{id: name}``), loaded once per view."""

    def __init__(self, parents: dict[str, str | None], names: dict[str, str]) -> None:
        self.parents = parents
        self.names = names

    def path(self, location_id: str) -> list[str]:
        return location_path(self.parents, self.names, location_id)

    def ref(self, location_id: str | None) -> dict[str, Any] | None:
        if location_id is None or location_id not in self.names:
            return None
        return {"id": location_id, "name": self.names[location_id], "path": self.path(location_id)}

    def ancestors(self, location_id: str) -> list[str]:
        """Ancestor ids, root first."""
        return list(reversed(location_ancestors(self.parents, location_id)))


def load_location_tree(session: Session) -> LocationTree:
    parents: dict[str, str | None] = {}
    names: dict[str, str] = {}
    for row in session.execute(text("SELECT id, name, parent_id FROM locations")):
        parents[row.id] = row.parent_id
        names[row.id] = row.name
    return LocationTree(parents, names)


# --------------------------------------------------------------------------- identifiers

_IDENTIFIER_COLUMNS = (
    "id, work_id, release_id, scheme, input_scheme, raw_value, normalized_value, match_key, "
    "symbology, source, source_detail, custom_label, validation_state, evidence, created_at, "
    "created_by_actor"
)


def identifier_view(row: Any) -> dict[str, Any]:
    """``IdentifierView`` (``match_key`` is internal and never returned)."""
    evidence = json.loads(row.evidence) if row.evidence is not None else None
    return {
        "id": row.id,
        "scheme": row.scheme,
        "input_scheme": row.input_scheme,
        "raw_value": row.raw_value,
        "normalized_value": row.normalized_value,
        "isbn_10": isbn10_for_display(row.scheme, row.normalized_value),
        "symbology": row.symbology,
        "source": row.source,
        "source_detail": row.source_detail,
        "custom_label": row.custom_label,
        "validation_state": row.validation_state,
        "evidence": evidence,
        "created_at": row.created_at,
        "created_by": row.created_by_actor,
    }


def _summary_of(view: Mapping[str, Any]) -> dict[str, Any]:
    return {k: view[k] for k in ("id", "scheme", "normalized_value", "isbn_10")}


def _identifier_rows(session: Session, column: str, owner_ids: Sequence[str]) -> list[Any]:
    if not owner_ids:
        return []
    return list(
        session.execute(
            _expanding(
                f"SELECT {_IDENTIFIER_COLUMNS} FROM identifiers WHERE {column} IN :ids "  # noqa: S608
                "ORDER BY scheme, normalized_value, id",
                "ids",
            ),
            {"ids": list(owner_ids)},
        )
    )


def identifier_views(
    session: Session, *, work_id: str | None = None, release_id: str | None = None
) -> list[dict[str, Any]]:
    """The identifiers of one owner, by ``scheme``, ``normalized_value``, ``id``."""
    if work_id is not None:
        return [identifier_view(r) for r in _identifier_rows(session, "work_id", [work_id])]
    assert release_id is not None
    return [identifier_view(r) for r in _identifier_rows(session, "release_id", [release_id])]


def identifier_by_id(session: Session, identifier_id: str) -> Any | None:
    return session.execute(
        text(f"SELECT {_IDENTIFIER_COLUMNS} FROM identifiers WHERE id = :id"),  # noqa: S608
        {"id": identifier_id},
    ).one_or_none()


def match_key_predicate(
    prefix: str, keys: Sequence[str], loose_keys: Sequence[str], bind: Callable[[str], str]
) -> str:
    """SQL for "the same identifier" by key (``identifier_rules.reading_keys``): any of ``keys``,
    or one of ``loose_keys`` on an EAN-8 row whose symbology does not settle the 8-digit tie.
    ``prefix`` is the table alias with its dot (``"i."``) or ``""``; values go through ``bind``."""
    clause = f"{prefix}match_key IN ({', '.join(bind(k) for k in keys)})"
    if not loose_keys:
        return clause
    settling = ", ".join(f"'{s}'" for s in SETTLING_SYMBOLOGIES)
    return (
        f"({clause} OR ({prefix}match_key IN ({', '.join(bind(k) for k in loose_keys)}) "
        f"AND {prefix}scheme = 'EAN_8' AND ({prefix}symbology IS NULL "
        f"OR {prefix}symbology NOT IN ({settling}))))"
    )


def stored_identifiers(
    session: Session,
    *,
    work_id: str | None = None,
    release_id: str | None = None,
    match_key: str | None = None,
    scheme: str | None = None,
    normalized_value: str | None = None,
    match_keys: Sequence[str] = (),
    loose_keys: Sequence[str] = (),
) -> list[StoredIdentifier]:
    """Stored rows for matching (one owner, or every row with a key / scheme+value)."""
    clauses: list[str] = []
    params: dict[str, Any] = {}
    if work_id is not None:
        clauses.append("work_id = :work_id")
        params["work_id"] = work_id
    if release_id is not None:
        clauses.append("release_id = :release_id")
        params["release_id"] = release_id
    if match_key is not None:
        clauses.append("match_key = :match_key")
        params["match_key"] = match_key
    if match_keys:

        def bind(value: str) -> str:
            name = f"mk{len(params)}"
            params[name] = value
            return f":{name}"

        clauses.append(match_key_predicate("", match_keys, loose_keys, bind))
    if scheme is not None:
        clauses.append("scheme = :scheme AND normalized_value = :nv")
        params["scheme"] = scheme
        params["nv"] = normalized_value
    where = " AND ".join(clauses) or "1=1"
    rows = session.execute(
        text(
            "SELECT id, work_id, release_id, scheme, normalized_value, match_key, symbology "  # noqa: S608
            f"FROM identifiers WHERE {where} ORDER BY id"
        ),
        params,
    )
    return [
        StoredIdentifier(
            id=r.id,
            owner_kind="WORK" if r.work_id is not None else "RELEASE",
            owner_id=r.work_id if r.work_id is not None else r.release_id,
            scheme=r.scheme,
            normalized_value=r.normalized_value,
            match_key=r.match_key,
            symbology=r.symbology,
        )
        for r in rows
    ]


# --------------------------------------------------------------------------- releases


def release_work_ids(session: Session, release_id: str) -> list[str]:
    """Work ids of a Release's contents, by ``sequence``."""
    return [
        str(v)
        for v in session.execute(
            text(
                "SELECT work_id FROM release_contents WHERE release_id = :id ORDER BY sequence, id"
            ),
            {"id": release_id},
        ).scalars()
    ]


def _formats(session: Session, release_ids: Sequence[str]) -> dict[str, list[dict[str, Any]]]:
    """``ReleaseFormatView`` items per Release, in ``position`` order."""
    out: dict[str, list[dict[str, Any]]] = {rid: [] for rid in release_ids}
    if not release_ids:
        return out
    rows = session.execute(
        _expanding(
            "SELECT rf.release_id, rf.format_code, mf.display_name, mf.kind, rf.quantity, "
            "rf.description, rf.technical_notes FROM release_formats rf "
            "JOIN media_formats mf ON mf.code = rf.format_code "
            "WHERE rf.release_id IN :ids ORDER BY rf.release_id, rf.position, rf.id",
            "ids",
        ),
        {"ids": list(release_ids)},
    )
    for r in rows:
        out[r.release_id].append(
            {
                "code": r.format_code,
                "display_name": r.display_name,
                "kind": r.kind,
                "quantity": r.quantity,
                "description": r.description,
                "technical_notes": r.technical_notes,
            }
        )
    return out


def _brief_format(view: Mapping[str, Any]) -> dict[str, Any]:
    return {k: view[k] for k in ("code", "display_name", "kind", "quantity")}


def release_labels(session: Session, release_ids: Iterable[str]) -> dict[str, str]:
    """The computed label of each Release (display name → edition → formats → fallback)."""
    ids = sorted(set(release_ids))
    if not ids:
        return {}
    formats = _formats(session, ids)
    rows = session.execute(
        _expanding("SELECT id, display_name, edition_name FROM releases WHERE id IN :ids", "ids"),
        {"ids": ids},
    )
    return {
        r.id: release_label(
            r.display_name, r.edition_name, [f["display_name"] for f in formats[r.id]]
        )
        for r in rows
    }


def release_label_for(session: Session, release_id: str) -> str:
    return release_labels(session, [release_id])[release_id]


def _contents(session: Session, release_ids: Sequence[str]) -> dict[str, list[dict[str, Any]]]:
    """``ReleaseContentView`` items per Release (by ``sequence``), plus internal keys
    ``_rows`` (``CoverageRow``s) and ``_stored_all_seasons_known``."""
    out: dict[str, list[dict[str, Any]]] = {rid: [] for rid in release_ids}
    if not release_ids:
        return out
    rows = list(
        session.execute(
            _expanding(
                "SELECT rc.id, rc.release_id, rc.work_id, w.type, w.title, rc.sequence, "
                "rc.content_role, rc.notes, rc.all_seasons_known FROM release_contents rc "
                "JOIN works w ON w.id = rc.work_id WHERE rc.release_id IN :ids "
                "ORDER BY rc.release_id, rc.sequence, rc.id",
                "ids",
            ),
            {"ids": list(release_ids)},
        )
    )
    coverage: dict[str, list[Any]] = {r.id: [] for r in rows}
    if rows:
        for c in session.execute(
            _expanding(
                "SELECT release_content_id, season_number, coverage_status, verified, "
                "episode_subset, notes FROM release_season_coverage "
                "WHERE release_content_id IN :ids ORDER BY release_content_id, season_number",
                "ids",
            ),
            {"ids": [r.id for r in rows]},
        ):
            coverage[c.release_content_id].append(c)
    for r in rows:
        tv = r.type == "TV_SERIES"
        known = bool(r.all_seasons_known) if tv and r.all_seasons_known is not None else None
        if tv and known is None:
            known = False
        cov_rows = [
            CoverageRow(
                c.season_number, c.coverage_status, bool(c.verified), c.episode_subset, c.notes
            )
            for c in coverage[r.id]
        ]
        out[r.release_id].append(
            {
                "work": {"id": r.work_id, "type": r.type, "title": r.title},
                "sequence": r.sequence,
                "content_role": r.content_role,
                "notes": r.notes,
                "all_seasons_known": known,
                "season_coverage": [
                    {
                        "season_number": c.season_number,
                        "coverage_status": c.coverage_status,
                        "verified": c.verified,
                        "episode_subset": c.episode_subset,
                        "notes": c.notes,
                    }
                    for c in cov_rows
                ],
                "coverage_label": content_coverage_label(cov_rows, known) if tv else None,
                "_rows": cov_rows,
            }
        )
    return out


def _public(content: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in content.items() if not k.startswith("_")}


def _release_coverage_label(contents: Sequence[Mapping[str, Any]]) -> str | None:
    return release_coverage_label(
        [
            {
                "title": c["work"]["title"],
                "work_type": c["work"]["type"],
                "all_seasons_known": c["all_seasons_known"],
                "rows": c["_rows"],
            }
            for c in contents
        ]
    )


_RELEASE_SUMMARY_COLUMNS = (
    "r.id, r.display_name, r.edition_name, r.release_year, r.metadata_state, r.revision, "
    "(SELECT count(*) FROM holdings h WHERE h.release_id = r.id AND h.status = 'OWNED') AS owned"
)


def _release_summaries(
    session: Session, links: UiLinks, rows: Sequence[Any]
) -> list[dict[str, Any]]:
    ids = [r.id for r in rows]
    formats = _formats(session, ids)
    contents = _contents(session, ids)
    identifiers: dict[str, list[dict[str, Any]]] = {rid: [] for rid in ids}
    for row in _identifier_rows(session, "release_id", ids):
        identifiers[row.release_id].append(_summary_of(identifier_view(row)))
    return [
        {
            "id": r.id,
            "label": release_label(
                r.display_name, r.edition_name, [f["display_name"] for f in formats[r.id]]
            ),
            "display_name": r.display_name,
            "edition_name": r.edition_name,
            "release_year": r.release_year,
            "metadata_state": r.metadata_state,
            "owned_holding_count": int(r.owned),
            "revision": r.revision,
            "formats": [_brief_format(f) for f in formats[r.id]],
            "identifiers": identifiers[r.id],
            "coverage_label": _release_coverage_label(contents[r.id]),
            "ui_url": links.release(r.id),
        }
        for r in rows
    ]


def _work_release_rows(
    session: Session,
    work_id: str,
    sort: ReleaseSort = "release_year",
    limit: int | None = None,
    offset: int = 0,
) -> list[Any]:
    page = " LIMIT :limit OFFSET :offset" if limit is not None else ""
    return list(
        session.execute(
            text(
                f"SELECT {_RELEASE_SUMMARY_COLUMNS} FROM release_contents rc "  # noqa: S608
                "JOIN releases r ON r.id = rc.release_id WHERE rc.work_id = :id "
                f"ORDER BY {_RELEASE_ORDER[sort]}{page}"
            ),
            {"id": work_id, "limit": limit, "offset": offset},
        )
    )


def work_releases_page(
    session: Session,
    links: UiLinks,
    work_id: str,
    *,
    sort: ReleaseSort = "release_year",
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any] | None:
    """``GET /works/{id}/releases``: a page of ``ReleaseSummary`` (``None`` = unknown Work)."""
    if session.execute(text("SELECT 1 FROM works WHERE id = :id"), {"id": work_id}).first() is None:
        return None
    total = session.execute(
        text("SELECT count(*) FROM release_contents WHERE work_id = :id"), {"id": work_id}
    ).scalar_one()
    rows = _work_release_rows(session, work_id, sort, limit, offset)
    return {
        "items": _release_summaries(session, links, rows),
        "total": int(total),
        "limit": limit,
        "offset": offset,
    }


# --------------------------------------------------------------------------- holdings

_HOLDING_COLUMNS = (
    "h.id, h.release_id, h.ownership_kind, h.status, h.owner_person_id, h.location_id, "
    "h.digital_provider_id, h.condition, h.acquired_on, h.purchase_amount_minor, "
    "h.currency_code, h.notes, h.revision, h.created_at, h.updated_at, h.created_by_actor, "
    "h.modified_by_actor, p.display_name AS owner_name, dp.label AS provider_label, "
    "dp.kind AS provider_kind"
)
_HOLDING_FROM = (
    "FROM holdings h LEFT JOIN people p ON p.id = h.owner_person_id "
    "LEFT JOIN digital_providers dp ON dp.id = h.digital_provider_id"
)


def _owner(row: Any) -> dict[str, Any] | None:
    if row.owner_person_id is None:
        return None
    return {"id": row.owner_person_id, "display_name": row.owner_name}


def _provider(row: Any) -> dict[str, Any] | None:
    if row.digital_provider_id is None:
        return None
    return {"id": row.digital_provider_id, "label": row.provider_label, "kind": row.provider_kind}


def holding_brief(row: Any, links: UiLinks, tree: LocationTree) -> dict[str, Any]:
    """``HoldingBrief`` (``ReleaseDetail.holdings[]``)."""
    return {
        "id": row.id,
        "ownership_kind": row.ownership_kind,
        "status": row.status,
        "condition": row.condition,
        "owner_person": _owner(row),
        "location": tree.ref(row.location_id),
        "digital_provider": _provider(row),
        "revision": row.revision,
        "ui_url": links.holding(row.id),
    }


def _holding_full(
    row: Any,
    links: UiLinks,
    tree: LocationTree,
    labels: Mapping[str, str],
    works: Mapping[str, list[dict[str, Any]]],
    images: Mapping[str, dict[str, Any]],
) -> dict[str, Any]:
    return {
        "id": row.id,
        "release": {"id": row.release_id, "label": labels[row.release_id]},
        "works": works[row.release_id],
        "ownership_kind": row.ownership_kind,
        "status": row.status,
        "owner_person": _owner(row),
        "location": tree.ref(row.location_id),
        "digital_provider": _provider(row),
        "condition": row.condition,
        "acquired_on": row.acquired_on,
        "purchase_amount_minor": row.purchase_amount_minor,
        "currency_code": row.currency_code,
        "notes": row.notes,
        "revision": row.revision,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "created_by": row.created_by_actor,
        "modified_by": row.modified_by_actor,
        "images": images[row.id],
        "ui_url": links.holding(row.id),
    }


def _content_works(session: Session, release_ids: Sequence[str]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {rid: [] for rid in release_ids}
    if not release_ids:
        return out
    rows = list(
        session.execute(
            _expanding(
                "SELECT rc.release_id, w.id, w.type, w.title FROM release_contents rc "
                "JOIN works w ON w.id = rc.work_id WHERE rc.release_id IN :ids "
                "ORDER BY rc.release_id, rc.sequence, rc.id",
                "ids",
            ),
            {"ids": list(release_ids)},
        )
    )
    covers = work_covers(session, [w.id for w in rows])
    for w in rows:
        out[w.release_id].append(
            {"id": w.id, "type": w.type, "title": w.title, "cover": covers[w.id]}
        )
    return out


def _holdings_full(session: Session, links: UiLinks, rows: Sequence[Any]) -> list[dict[str, Any]]:
    release_ids = sorted({r.release_id for r in rows})
    labels = release_labels(session, release_ids)
    works = _content_works(session, release_ids)
    tree = load_location_tree(session)
    images = images_summary(session, "HOLDING", [r.id for r in rows])
    return [_holding_full(r, links, tree, labels, works, images) for r in rows]


def holding_view(session: Session, links: UiLinks, holding_id: str) -> dict[str, Any] | None:
    """The ``Holding`` shape (api-contract §8.14)."""
    rows = list(
        session.execute(
            text(f"SELECT {_HOLDING_COLUMNS} {_HOLDING_FROM} WHERE h.id = :id"),
            {"id": holding_id},
        )
    )
    if not rows:
        return None
    return _holdings_full(session, links, rows)[0]


def release_holdings_page(
    session: Session,
    links: UiLinks,
    release_id: str,
    *,
    statuses: Sequence[str] | None = None,
    kinds: Sequence[str] | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any] | None:
    """``GET /releases/{id}/holdings``: a page of full ``Holding`` objects (``None`` = unknown)."""
    exists = session.execute(text("SELECT 1 FROM releases WHERE id = :id"), {"id": release_id})
    if exists.first() is None:
        return None
    clauses = ["h.release_id = :id"]
    params: dict[str, Any] = {"id": release_id}
    names: list[str] = []
    if statuses:
        clauses.append("h.status IN :statuses")
        params["statuses"] = list(statuses)
        names.append("statuses")
    if kinds:
        clauses.append("h.ownership_kind IN :kinds")
        params["kinds"] = list(kinds)
        names.append("kinds")
    where = " AND ".join(clauses)
    total = session.execute(
        _expanding(f"SELECT count(*) FROM holdings h WHERE {where}", *names),  # noqa: S608
        params,
    ).scalar_one()
    rows = list(
        session.execute(
            _expanding(
                f"SELECT {_HOLDING_COLUMNS} {_HOLDING_FROM} WHERE {where} "
                "ORDER BY h.created_at, h.id LIMIT :limit OFFSET :offset",
                *names,
            ),
            {**params, "limit": limit, "offset": offset},
        )
    )
    return {
        "items": _holdings_full(session, links, rows),
        "total": int(total),
        "limit": limit,
        "offset": offset,
    }


# --------------------------------------------------------------------------- release detail


def release_detail(session: Session, links: UiLinks, release_id: str) -> dict[str, Any] | None:
    """``GET /api/v1/releases/{id}`` body (api-contract §8.13)."""
    row = session.execute(
        text(
            "SELECT id, display_name, edition_name, publisher_or_studio, release_year, "
            "release_date, region_code, language, packaging, cut, metadata_state, notes, "
            "revision, created_at, updated_at, created_by_actor, modified_by_actor, "
            "field_provenance FROM releases WHERE id = :id"
        ),
        {"id": release_id},
    ).one_or_none()
    if row is None:
        return None
    formats = _formats(session, [release_id])[release_id]
    contents = _contents(session, [release_id])[release_id]
    covers = work_covers(session, [content["work"]["id"] for content in contents])
    for content in contents:
        work = content["work"]
        work["cover"] = covers[work["id"]]
    tree = load_location_tree(session)
    holdings = [
        holding_brief(h, links, tree)
        for h in session.execute(
            text(
                f"SELECT {_HOLDING_COLUMNS} {_HOLDING_FROM} "
                "WHERE h.release_id = :id ORDER BY h.created_at, h.id"
            ),
            {"id": release_id},
        )
    ]
    return {
        "id": row.id,
        "label": release_label(
            row.display_name, row.edition_name, [f["display_name"] for f in formats]
        ),
        "display_name": row.display_name,
        "edition_name": row.edition_name,
        "publisher_or_studio": row.publisher_or_studio,
        "release_year": row.release_year,
        "release_date": row.release_date,
        "region_code": row.region_code,
        "language": row.language,
        "packaging": row.packaging,
        "cut": row.cut,
        "metadata_state": row.metadata_state,
        "notes": row.notes,
        "formats": formats,
        "identifiers": identifier_views(session, release_id=release_id),
        "contents": [_public(c) for c in contents],
        "coverage_label": _release_coverage_label(contents),
        "holdings": holdings,
        "revision": row.revision,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "created_by": row.created_by_actor,
        "modified_by": row.modified_by_actor,
        "field_provenance": provenance.view(row.field_provenance),
        "images": images_summary(session, "RELEASE", [row.id])[row.id],
        "ui_url": links.release(row.id),
    }


# --------------------------------------------------------------------------- work detail


def _season_summary(
    session: Session, work_id: str, owned_release_ids: Sequence[str]
) -> dict[str, Any]:
    contents = _contents(session, owned_release_ids)
    owned = []
    for release_id in owned_release_ids:
        content = next(c for c in contents[release_id] if c["work"]["id"] == work_id)
        owned.append(
            {
                "release_id": release_id,
                "all_seasons_known": content["all_seasons_known"],
                "rows": content["_rows"],
            }
        )
    return season_summary(owned)


def work_detail(session: Session, links: UiLinks, work_id: str) -> dict[str, Any] | None:
    """``GET /api/v1/works/{id}`` body (api-contract §8.12)."""
    row = session.execute(
        text(
            "SELECT id, type, title, sort_title, description, original_year, primary_language, "
            "metadata_state, revision, created_at, updated_at, created_by_actor, "
            "modified_by_actor, field_provenance FROM works WHERE id = :id"
        ),
        {"id": work_id},
    ).one_or_none()
    if row is None:
        return None
    creators = [
        {"name": c.name, "role": c.role, "role_detail": c.role_detail}
        for c in session.execute(
            text(
                "SELECT name, role, role_detail FROM work_creators WHERE work_id = :id "
                "ORDER BY position, id"
            ),
            {"id": work_id},
        )
    ]
    series = [
        {
            "series_group_id": s.series_group_id,
            "name": s.name,
            "kind": s.kind,
            "label": s.label,
            "sort_index": s.sort_index,
        }
        for s in session.execute(
            text(
                "SELECT m.series_group_id, g.name, g.kind, m.label, m.sort_index "
                "FROM series_members m JOIN series_groups g ON g.id = m.series_group_id "
                "WHERE m.work_id = :id ORDER BY g.name COLLATE NOCASE, g.id"
            ),
            {"id": work_id},
        )
    ]
    release_rows = _work_release_rows(session, work_id)
    releases = _release_summaries(session, links, release_rows)
    order = {r["id"]: i for i, r in enumerate(releases)}
    labels = {r["id"]: r["label"] for r in releases}
    holdings: list[dict[str, Any]] = []
    if releases:
        tree = load_location_tree(session)
        rows = session.execute(
            _expanding(
                f"SELECT {_HOLDING_COLUMNS} {_HOLDING_FROM} "
                "WHERE h.release_id IN :ids ORDER BY h.created_at, h.id",
                "ids",
            ),
            {"ids": list(order)},
        )
        ordered = sorted(rows, key=lambda h: order[h.release_id])  # stable: keeps created_at, id
        holdings = [
            {
                **holding_brief(h, links, tree),
                "release": {"id": h.release_id, "label": labels[h.release_id]},
            }
            for h in ordered
        ]
    owned_release_ids = [r["id"] for r in releases if r["owned_holding_count"] > 0]
    owned_formats: list[str] = []
    if owned_release_ids:
        owned_formats = list(
            session.execute(
                _expanding(
                    "SELECT mf.code FROM media_formats mf WHERE mf.code IN "
                    "(SELECT format_code FROM release_formats WHERE release_id IN :ids) "
                    "ORDER BY mf.sort_order, mf.code",
                    "ids",
                ),
                {"ids": owned_release_ids},
            ).scalars()
        )
    return {
        "id": row.id,
        "type": row.type,
        "title": row.title,
        "sort_title": row.sort_title,
        "description": row.description,
        "original_year": row.original_year,
        "primary_language": row.primary_language,
        "metadata_state": row.metadata_state,
        "revision": row.revision,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "created_by": row.created_by_actor,
        "modified_by": row.modified_by_actor,
        "creators": creators,
        "series": series,
        "identifiers": identifier_views(session, work_id=work_id),
        "releases": releases,
        "holdings": holdings,
        "owned_holding_count": sum(1 for h in holdings if h["status"] == "OWNED"),
        "owned_formats": owned_formats,
        "season_summary": (
            _season_summary(session, work_id, owned_release_ids)
            if row.type == "TV_SERIES"
            else None
        ),
        "field_provenance": provenance.view(row.field_provenance),
        "images": images_summary(session, "WORK", [row.id])[row.id],
        # Personal history is added by the read paths only (GET /works/{id}, MCP), filtered by
        # the caller's grants; write responses never carry it (api-contract §12.1 A15).
        "activity": None,
        "ui_url": links.work(row.id),
    }
