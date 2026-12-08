"""Catalog search and the Works list (api-contract §8.6, §8.12, §8.23; M2-07, M2-11).

``GET /api/v1/search`` and ``GET /api/v1/works`` both return a page (§4) of ``WorkSummary``.
This module owns that read model and the search semantics; ``slipcase.services.search_index``
keeps the FTS5 documents in sync with the canonical rows.

**Text** (``q``, ``creator``). User text is never passed to FTS5: :func:`text_query` splits it
into tokens, quotes each one and prefix-matches it, and every token must match (``AND``). A
chunk of ``q`` that classifies as a valid barcode/ISBN (``0099999000016``, ``0-00-000001-9``)
becomes one token that also matches its canonical value, its derived ISBN-10 and its GTIN-14
``match_key`` (domain-model §6), so every spelling of the same GTIN finds the same Works.

**Filters** are SQL over the canonical tables, ANDed at the Work level, except the holding
filters (``ownership_kind``, ``location_id``, ``digital_provider_id`` and an owned-scoped
``format``), which must all hold for the **same** ``OWNED`` Holding and its Release.
``owned_formats_only`` is "owned only in": ≥1 ``OWNED`` holding, and every Release of the Work
with an ``OWNED`` holding has a non-empty format set inside the list.

**Order** ends in ``w.id`` (§4): ``relevance`` is bm25, then the sort key
(``COALESCE(sort_title, title) COLLATE NOCASE``), then id. ``total`` is exact.

Everything is built as parametrised SQL text: values are always bound, and the only text
interpolated into a statement is fixed SQL from this module (:class:`_Sql` names the binds).
"""

# S608: statements are assembled from this module's fixed SQL fragments; every value is bound
# through _Sql, never interpolated.
# ruff: noqa: S608

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Literal

from sqlalchemy import text
from sqlalchemy.orm import Session

from slipcase.domain.activity import current_order_sql
from slipcase.domain.identifier_rules import (
    IdentifierRejected,
    identifier_query_terms,
    lookup_key,
)
from slipcase.domain.identifiers import classify, strip_separators
from slipcase.errors import AppError, ErrorCode, FieldError, validation_failed
from slipcase.images.views import work_covers
from slipcase.schemas.catalog import MATCHED_ON
from slipcase.schemas.search import SEARCH_SORTS, SearchQuery
from slipcase.security.actor import Actor
from slipcase.services.activity import check_search_access
from slipcase.services.catalog.detail import match_key_predicate
from slipcase.services.catalog.views import UiLinks

__all__ = [
    "MAX_QUERY_TOKENS",
    "WORK_LIST_SORTS",
    "CompiledSearch",
    "SearchSpec",
    "TextQuery",
    "WorkListSort",
    "compile_search",
    "list_works",
    "owned_formats",
    "resolve_query",
    "run_search",
    "search",
    "text_query",
    "work_summaries",
]

SORT_KEY: Final = "COALESCE(w.sort_title, w.title) COLLATE NOCASE"
MAX_QUERY_TOKENS: Final = 32
_TOKEN = re.compile(r"\w+", re.UNICODE)
_BARCODE_CHARS = re.compile(r"^[0-9]{7,13}[0-9Xx]$")

WorkListSort = Literal["title", "-title", "-created_at", "-updated_at"]
WORK_LIST_SORTS: Final[tuple[WorkListSort, ...]] = ("title", "-title", "-created_at", "-updated_at")

_ORDER: Final[dict[str, str]] = {
    "relevance": f"bm25(search_index), {SORT_KEY}, w.id",
    "title": f"{SORT_KEY}, w.id",
    "-title": f"{SORT_KEY} DESC, w.id",
    "year": f"w.original_year IS NULL, w.original_year, {SORT_KEY}, w.id",
    "-year": f"w.original_year IS NULL, w.original_year DESC, {SORT_KEY}, w.id",
    "-created_at": "w.created_at DESC, w.id",
    "-updated_at": "w.updated_at DESC, w.id",
    "series": f"sm.sort_index IS NULL, sm.sort_index, {SORT_KEY}, w.id",
}
assert set(SEARCH_SORTS) <= set(_ORDER)

# ``h`` is OWNED. The unary ``+`` keeps SQLite off ``ix_holdings_status`` (three values, the least
# selective index): without ANALYZE statistics it would otherwise prefer it to
# ``ix_holdings_release_id`` / ``ix_holdings_location_id`` and, in a per-row lookup, scan every
# OWNED copy of the household once per Work.
_OWNED: Final = "+h.status = 'OWNED'"
# Work-level conditions are uncorrelated ``w.id [NOT] IN (SELECT work_id …)`` sets: SQLite
# builds each set once, so a filter costs O(holdings) rather than O(works x holdings).
# ``rc`` is a content row and ``h`` a holding.
_OWNED_COPIES: Final = (
    "SELECT rc.work_id FROM holdings h JOIN release_contents rc ON rc.release_id = h.release_id "
    f"WHERE {_OWNED}"
)


# --------------------------------------------------------------------------- text queries


@dataclass(frozen=True, slots=True)
class TextQuery:
    """A safe FTS5 query: one expression per user token, all of which must match."""

    groups: tuple[str, ...]

    @property
    def match(self) -> str:
        return " AND ".join(self.groups)

    def within(self, column: str, *, any_token: bool = False) -> str:
        """The same tokens restricted to one document column (``any_token``: OR, not AND)."""
        joiner = " OR " if any_token else " AND "
        return f"{{{column}}} : ({joiner.join(self.groups)})"


def _code_terms(chunk: str) -> list[str] | None:
    """Exact search terms for a chunk that classifies as a valid barcode/ISBN, else None."""
    stripped = strip_separators(chunk)
    if not _BARCODE_CHARS.match(stripped):
        return None
    # An 8-digit code valid both as EAN-8 and as UPC-E is searched under both readings: a
    # search only reads, so the wider match is the safe one (attach still decides by the digits).
    readings = [None, "EAN_8", "UPC_E"] if len(stripped) == 8 else [None]
    terms: list[str] = []
    for symbology in readings:
        classified = classify(stripped, symbology, None)
        canonical = classified.canonical()
        if canonical is not None:
            terms += [canonical[1], *identifier_query_terms(stripped), *classified.match_keys[:1]]
    return [stripped, *terms] if terms else None


def _identifier_group(chunk: str) -> str | None:
    """One FTS5 group for a chunk that classifies as a valid code: its words as text **or**
    any of its canonical forms. ``None`` when the chunk is not a valid code."""
    terms = _code_terms(chunk)
    words = _TOKEN.findall(chunk)
    if terms is None or not words:
        return None
    prefix = [f'"{word}"*' for word in words]
    as_text = prefix[0] if len(prefix) == 1 else "(" + " AND ".join(prefix) + ")"
    alternatives = [as_text, *(f'"{t}"' for t in terms if f'"{t}"*' != as_text)]
    return "(" + " OR ".join(dict.fromkeys(alternatives)) + ")"


def text_query(q: str | None) -> TextQuery | None:
    """Turn user text into a :class:`TextQuery`; ``None`` when it has no searchable token.

    Whitespace separates chunks. The whole of ``q``, a chunk or a word inside one that
    classifies as a valid barcode/ISBN also matches its canonical forms; every other word is a
    quoted prefix token.
    FTS5 syntax in ``q`` (``OR``, ``NEAR``, ``-``, ``"``, ``*``, ``:``) is never passed through.
    """
    if q is None:
        return None
    whole_query = _identifier_group(q)  # a code typed with spaces: "0 77000 00010 1"
    if whole_query is not None:
        return TextQuery((whole_query,))
    groups: list[str] = []
    for chunk in q.split():
        whole = _identifier_group(chunk)
        if whole is not None:
            groups.append(whole)
            continue
        for token in _TOKEN.findall(chunk):
            groups.append(_identifier_group(token) or f'"{token}"*')
    groups = list(dict.fromkeys(groups))[:MAX_QUERY_TOKENS]
    return TextQuery(tuple(groups)) if groups else None


# --------------------------------------------------------------------------- resolved filters


@dataclass(frozen=True, slots=True)
class SearchSpec:
    """A validated search with every reference resolved (what :func:`compile_search` needs)."""

    text: TextQuery | None = None
    #: ``q`` was given but has no searchable token: nothing can match.
    empty_text: bool = False
    creator: TextQuery | None = None
    empty_creator: bool = False
    types: tuple[str, ...] = ()
    states: tuple[str, ...] = ()
    formats: tuple[str, ...] = ()
    owned_formats_only: tuple[str, ...] = ()
    ownership_kinds: tuple[str, ...] = ()
    #: ``location_id`` and all its descendants.
    location_ids: tuple[str, ...] = ()
    digital_provider_id: str | None = None
    owned: bool | None = None
    missing: tuple[str, ...] = ()
    year_from: int | None = None
    year_to: int | None = None
    series_id: str | None = None
    #: ``identifier=`` keys: the main and alternate readings, plus loose keys (``reading_keys``).
    identifier_keys: tuple[str, ...] = ()
    identifier_loose_keys: tuple[str, ...] = ()
    #: M5: Works with activity by this person; :func:`resolve_query` has checked the caller's
    #: scope and grant (INV-34: in the service, not only the route).
    activity_person_id: str | None = None
    #: M5: the person's current session (INV-18) is in one of these states.
    activity_states: tuple[str, ...] = ()
    sort: str = "title"
    limit: int = 50
    offset: int = 0

    @property
    def holding_scoped(self) -> bool:
        return bool(self.ownership_kinds or self.location_ids or self.digital_provider_id)


@dataclass(slots=True)
class _Sql:
    params: dict[str, Any] = field(default_factory=dict)

    def bind(self, value: Any) -> str:
        name = f"p{len(self.params)}"
        self.params[name] = value
        return f":{name}"

    def bind_list(self, values: Iterable[Any]) -> str:
        return "(" + ", ".join(self.bind(v) for v in values) + ")"


@dataclass(frozen=True, slots=True)
class CompiledSearch:
    page_sql: str
    count_sql: str
    params: dict[str, Any]
    text: TextQuery | None


def compile_search(spec: SearchSpec) -> CompiledSearch:
    """Build the page and count statements for ``spec`` (exposed for ``EXPLAIN`` tests)."""
    sql = _Sql()
    joins: list[str] = []
    where: list[str] = []
    if spec.text is not None:
        joins.append(
            "JOIN search_docs d ON d.work_id = w.id "
            "JOIN search_index ON search_index.rowid = d.doc_rowid"
        )
        where.append(f"search_index MATCH {sql.bind(spec.text.match)}")
    if spec.series_id is not None:
        joins.append(
            f"JOIN series_members sm ON sm.work_id = w.id "
            f"AND sm.series_group_id = {sql.bind(spec.series_id)}"
        )
    if spec.types:
        where.append(f"w.type IN {sql.bind_list(spec.types)}")
    if spec.states:
        where.append(f"w.metadata_state IN {sql.bind_list(spec.states)}")
    if spec.year_from is not None:
        where.append(f"w.original_year >= {sql.bind(spec.year_from)}")
    if spec.year_to is not None:
        where.append(f"w.original_year <= {sql.bind(spec.year_to)}")
    if spec.creator is not None:
        where.append(
            "w.id IN (SELECT cd.work_id FROM search_docs cd WHERE cd.doc_rowid IN "
            "(SELECT rowid FROM search_index WHERE search_index MATCH "
            f"{sql.bind(spec.creator.within('creators'))}))"
        )
    if spec.identifier_keys:
        same = match_key_predicate("i.", spec.identifier_keys, spec.identifier_loose_keys, sql.bind)
        where.append(
            f"w.id IN (SELECT i.work_id FROM identifiers i WHERE {same} "
            "AND i.work_id IS NOT NULL "
            "UNION SELECT rc.work_id FROM identifiers i "
            f"JOIN release_contents rc ON rc.release_id = i.release_id WHERE {same})"
        )
    where.extend(_holding_conditions(spec, sql))
    if spec.activity_person_id is not None:
        person = sql.bind(spec.activity_person_id)
        if spec.activity_states:
            where.append(
                "w.id IN (SELECT r.work_id FROM (SELECT a.work_id, a.state, ROW_NUMBER() OVER "
                f"(PARTITION BY a.work_id ORDER BY {current_order_sql('a')}) AS rn "
                f"FROM activity_sessions a WHERE a.person_id = {person}) r "
                f"WHERE r.rn = 1 AND r.state IN {sql.bind_list(spec.activity_states)})"
            )
        else:
            where.append(
                f"w.id IN (SELECT work_id FROM activity_sessions WHERE person_id = {person})"
            )
    for missing in spec.missing:
        if missing == "identifiers":
            where.append(
                "w.id NOT IN (SELECT i.work_id FROM identifiers i WHERE i.work_id IS NOT NULL "
                "UNION SELECT rc.work_id FROM identifiers i "
                "JOIN release_contents rc ON rc.release_id = i.release_id)"
            )
        elif missing == "formats":
            where.append(
                "w.id IN (SELECT rc.work_id FROM release_contents rc WHERE NOT EXISTS "
                "(SELECT 1 FROM release_formats rf WHERE rf.release_id = rc.release_id))"
            )
    if spec.empty_text or spec.empty_creator:
        where.append("0")
    if spec.text is not None:
        # The FTS match must drive the plan. With a set condition on ``w.id`` SQLite may instead
        # loop over the set (an ownership filter is ~O(holdings) ids) and probe the FTS table once
        # per id, which costs ~0.5 s at 10,000 Works for a common word (M8-06). The unary ``+``
        # turns each set into a plain filter on the few rows the match returns.
        where = ["+" + c if c.startswith(("w.id IN (", "w.id NOT IN (")) else c for c in where]
    source = " ".join(["FROM works w", *joins])
    condition = f"WHERE {' AND '.join(where)}" if where else ""
    # ``relevance`` needs the FTS join; a ``q`` without a searchable token has none (no rows).
    order = _ORDER["title" if spec.sort == "relevance" and spec.text is None else spec.sort]
    # Module-constant SQL only; every value is a bound parameter (see _Sql).
    page_sql = (
        f"SELECT w.id {source} {condition} ORDER BY {order} "
        f"LIMIT {sql.bind(spec.limit)} OFFSET {sql.bind(spec.offset)}"
    )
    count_sql = f"SELECT count(*) {source} {condition}"
    return CompiledSearch(page_sql, count_sql, sql.params, spec.text)


def _holding_conditions(spec: SearchSpec, sql: _Sql) -> list[str]:
    """Ownership filters. Holding-scoped ones share one ``OWNED`` copy (§8.23 correlation)."""
    out: list[str] = []
    same_copy: list[str] = []
    if spec.ownership_kinds:
        same_copy.append(f"h.ownership_kind IN {sql.bind_list(spec.ownership_kinds)}")
    if spec.location_ids:
        same_copy.append("h.ownership_kind = 'PHYSICAL'")
        same_copy.append(f"h.location_id IN {sql.bind_list(spec.location_ids)}")
    if spec.digital_provider_id is not None:
        same_copy.append(f"h.digital_provider_id = {sql.bind(spec.digital_provider_id)}")
    owned_scope = spec.owned is True or spec.holding_scoped
    if spec.formats:
        codes = sql.bind_list(spec.formats)
        if owned_scope:  # the copy's own Release lists the format
            same_copy.append(
                "EXISTS (SELECT 1 FROM release_formats rf WHERE rf.release_id = h.release_id "
                f"AND rf.format_code IN {codes})"
            )
        else:  # format presence: any Release of the Work lists it
            out.append(
                "w.id IN (SELECT rc.work_id FROM release_formats rf JOIN release_contents rc "
                f"ON rc.release_id = rf.release_id WHERE rf.format_code IN {codes})"
            )
    if owned_scope or same_copy:
        out.append(f"w.id IN ({' AND '.join([_OWNED_COPIES, *same_copy])})")
    if spec.owned is False:
        out.append(f"w.id NOT IN ({_OWNED_COPIES})")
    if spec.owned_formats_only:
        codes = sql.bind_list(spec.owned_formats_only)
        out.append(f"w.id IN ({_OWNED_COPIES})")
        # … and no OWNED copy whose Release has no formats or a format outside the list
        out.append(
            f"w.id NOT IN ({_OWNED_COPIES} AND ("
            "NOT EXISTS (SELECT 1 FROM release_formats rf WHERE rf.release_id = h.release_id) "
            "OR EXISTS (SELECT 1 FROM release_formats rf WHERE rf.release_id = h.release_id "
            f"AND rf.format_code NOT IN {codes})))"
        )
    return out


# --------------------------------------------------------------------------- resolution


def _not_found(resource_type: str, resource_id: str) -> AppError:
    return AppError(
        404,
        ErrorCode.NOT_FOUND,
        f"{resource_type.replace('_', ' ').capitalize()} not found.",
        details={"resource_type": resource_type, "id": resource_id},
        hint=f"Check the {resource_type} id; GET /api/v1/reference-data lists the ids.",
    )


def _exists(session: Session, table: str, resource_id: str) -> bool:
    # ``table`` is one of the module's fixed names below, never user input.
    stmt = text(f"SELECT 1 FROM {table} WHERE id = :id")
    return session.execute(stmt, {"id": resource_id}).first() is not None


def _location_subtree(session: Session, location_id: str) -> tuple[str, ...]:
    rows = session.execute(
        text(
            "WITH RECURSIVE sub(id) AS (SELECT :id UNION "
            "SELECT l.id FROM locations l JOIN sub ON l.parent_id = sub.id) "
            "SELECT id FROM sub ORDER BY id"
        ),
        {"id": location_id},
    ).scalars()
    return tuple(str(r) for r in rows)


def _unknown_formats(session: Session, name: str, codes: Sequence[str]) -> list[FieldError]:
    if not codes:
        return []
    sql = _Sql()
    known = set(
        session.execute(
            text(f"SELECT code FROM media_formats WHERE code IN {sql.bind_list(codes)}"),
            sql.params,
        ).scalars()
    )
    return [
        FieldError(
            ("query", name),
            "unknown_format_code",
            f"Unknown format code {code!r}; GET /api/v1/reference-data lists the codes.",
        )
        for code in codes
        if code not in known
    ]


def _invalid_identifier(exc: IdentifierRejected) -> AppError:
    details = {**exc.details, "loc": ["query", "identifier"]}
    return AppError(
        400,
        ErrorCode.INVALID_IDENTIFIER,
        exc.message,
        details=details,
        hint="Send a valid barcode or ISBN; to search other text use q.",
    )


def resolve_query(session: Session, query: SearchQuery, actor: Actor) -> SearchSpec:
    """Validate ``query`` against the stored catalog and resolve it to a :class:`SearchSpec`.

    Raises ``422`` (filter conflicts, unknown format codes), ``400 INVALID_IDENTIFIER``
    (``identifier``) or ``404`` (``location_id``, ``digital_provider_id``, ``series_id``).
    ``activity_person_id`` needs ``actor`` to hold ``activity:read`` (``403``) and a ``view``
    grant on the person (``404`` unknown, ``403 PROFILE_FORBIDDEN``), checked here whatever the
    caller (api-contract §12.1 A17, INV-34).
    """
    check_search_access(session, actor, query.activity_person_id)
    errors = query.filter_errors()
    errors += _unknown_formats(session, "format", query.format or ())
    errors += _unknown_formats(session, "owned_formats_only", query.owned_formats_only or ())
    if errors:
        raise validation_failed(errors, reason=errors[0].code)
    keys: tuple[str, ...] = ()
    loose: tuple[str, ...] = ()
    if query.identifier is not None:
        try:
            key = lookup_key(query.identifier)
        except IdentifierRejected as exc:
            raise _invalid_identifier(exc) from exc
        if key.match_key is not None:
            keys, loose = (key.match_key, *key.alt_match_keys), key.loose_match_keys
    for name, table, value in (
        ("location", "locations", query.location_id),
        ("digital_provider", "digital_providers", query.digital_provider_id),
        ("series_group", "series_groups", query.series_id),
    ):
        if value is not None and not _exists(session, table, value):
            raise _not_found(name, value)
    has_q = bool(query.q and query.q.strip())
    text_q = text_query(query.q) if has_q else None
    creator = text_query(query.creator) if query.creator and query.creator.strip() else None
    sort: str = query.effective_sort
    if query.sort is None and query.series_id is not None and not has_q:
        sort = "series"
    return SearchSpec(
        text=text_q,
        empty_text=has_q and text_q is None,
        creator=creator,
        empty_creator=bool(query.creator and query.creator.strip()) and creator is None,
        types=tuple(query.type or ()),
        states=tuple(query.metadata_state or ()),
        formats=tuple(query.format or ()),
        owned_formats_only=tuple(query.owned_formats_only or ()),
        ownership_kinds=tuple(query.ownership_kind or ()),
        location_ids=(_location_subtree(session, query.location_id) if query.location_id else ()),
        digital_provider_id=query.digital_provider_id,
        owned=query.owned,
        missing=tuple(m for m in ("identifiers", "formats") if m in (query.missing or ())),
        year_from=query.year_from,
        year_to=query.year_to,
        series_id=query.series_id,
        identifier_keys=keys,
        identifier_loose_keys=loose,
        activity_person_id=query.activity_person_id,
        activity_states=tuple(query.activity_state or ()),
        sort=sort,
        limit=query.limit,
        offset=query.offset,
    )


# --------------------------------------------------------------------------- execution


def _page(items: list[dict[str, Any]], total: int, limit: int, offset: int) -> dict[str, Any]:
    return {"items": items, "total": total, "limit": limit, "offset": offset}


def run_search(session: Session, links: UiLinks, spec: SearchSpec) -> dict[str, Any]:
    """Execute a resolved search: a page of ``WorkSummary`` with an exact ``total``."""
    compiled = compile_search(spec)
    total = int(session.execute(text(compiled.count_sql), compiled.params).scalar_one())
    ids = [str(r) for r in session.execute(text(compiled.page_sql), compiled.params).scalars()]
    matched = _matched_on(session, compiled.text, ids) if compiled.text is not None else {}
    items = work_summaries(session, links, ids, matched_on=matched)
    return _page(items, total, spec.limit, spec.offset)


def search(session: Session, links: UiLinks, query: SearchQuery, actor: Actor) -> dict[str, Any]:
    """``GET /api/v1/search`` (api-contract §8.23), as ``actor`` (activity filters, A17)."""
    return run_search(session, links, resolve_query(session, query, actor))


def list_works(
    session: Session,
    links: UiLinks,
    *,
    types: Sequence[str] | None = None,
    states: Sequence[str] | None = None,
    sort: WorkListSort = "title",
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """``GET /api/v1/works`` (api-contract §8.6, §8.12): a page of ``WorkSummary``."""
    spec = SearchSpec(
        types=tuple(types or ()),
        states=tuple(states or ()),
        sort=sort,
        limit=limit,
        offset=offset,
    )
    return run_search(session, links, spec)


def _matched_on(
    session: Session, query: TextQuery, work_ids: Sequence[str]
) -> dict[str, list[str]]:
    """Document columns that some token of ``query`` matched, per Work (fixed column order)."""
    out: dict[str, list[str]] = {work_id: [] for work_id in work_ids}
    if not work_ids:
        return out
    for column in MATCHED_ON:
        sql = _Sql()
        stmt = (
            "SELECT d.work_id FROM search_index JOIN search_docs d "
            f"ON d.doc_rowid = search_index.rowid WHERE search_index MATCH "
            f"{sql.bind(query.within(column, any_token=True))} "
            f"AND d.work_id IN {sql.bind_list(work_ids)}"
        )
        for work_id in session.execute(text(stmt), sql.params).scalars():
            out[str(work_id)].append(column)
    return out


# --------------------------------------------------------------------------- WorkSummary


def owned_formats(session: Session, work_ids: Iterable[str]) -> dict[str, list[str]]:
    """Distinct format codes of each Work's Releases that have ≥1 ``OWNED`` holding, in
    registry order (``sort_order``, then code). Releases without formats contribute nothing."""
    ids = sorted(set(work_ids))
    out: dict[str, list[str]] = {work_id: [] for work_id in ids}
    if not ids:
        return out
    sql = _Sql()
    rows = session.execute(
        text(
            "SELECT DISTINCT rc.work_id, rf.format_code, mf.sort_order "
            "FROM release_contents rc JOIN release_formats rf ON rf.release_id = rc.release_id "
            "JOIN media_formats mf ON mf.code = rf.format_code "
            f"WHERE rc.work_id IN {sql.bind_list(ids)} AND EXISTS (SELECT 1 FROM holdings h "
            f"WHERE h.release_id = rc.release_id AND {_OWNED}) "
            "ORDER BY rc.work_id, mf.sort_order, rf.format_code"
        ),
        sql.params,
    )
    for work_id, code, _order in rows:
        out[str(work_id)].append(str(code))
    return out


def _creators(session: Session, ids: Sequence[str]) -> dict[str, list[dict[str, str]]]:
    out: dict[str, list[dict[str, str]]] = {work_id: [] for work_id in ids}
    sql = _Sql()
    rows = session.execute(
        text(
            "SELECT work_id, name, role FROM work_creators "
            f"WHERE work_id IN {sql.bind_list(ids)} ORDER BY work_id, position, id"
        ),
        sql.params,
    )
    for work_id, name, role in rows:
        out[str(work_id)].append({"name": name, "role": role})
    return out


def work_summaries(
    session: Session,
    links: UiLinks,
    work_ids: Sequence[str],
    *,
    matched_on: dict[str, list[str]] | None = None,
) -> list[dict[str, Any]]:
    """``WorkSummary`` items (api-contract §8.1, §8.12) in the order of ``work_ids``.

    ``owned_holding_count`` counts distinct ``OWNED`` holdings (a box set counts once per Work);
    ``creators`` come in credit order; ``matched_on`` is ``[]`` unless given.
    """
    ids = list(dict.fromkeys(work_ids))
    if not ids:
        return []
    sql = _Sql()
    rows = {
        str(r.id): r
        for r in session.execute(
            text(
                "SELECT w.id, w.type, w.title, w.sort_title, w.original_year, "
                "w.metadata_state, w.revision, "
                "(SELECT count(*) FROM release_contents rc WHERE rc.work_id = w.id) "
                "AS release_count, "
                "(SELECT count(DISTINCT h.id) FROM release_contents rc JOIN holdings h "
                "ON h.release_id = rc.release_id "
                f"WHERE rc.work_id = w.id AND {_OWNED}) "
                f"AS owned_holding_count FROM works w WHERE w.id IN {sql.bind_list(ids)}"
            ),
            sql.params,
        )
    }
    creators = _creators(session, ids)
    formats = owned_formats(session, ids)
    covers = work_covers(session, ids)
    matched = matched_on or {}
    return [
        {
            "id": row.id,
            "type": row.type,
            "title": row.title,
            "cover": covers[work_id],
            "sort_title": row.sort_title,
            "original_year": row.original_year,
            "metadata_state": row.metadata_state,
            "revision": row.revision,
            "release_count": int(row.release_count),
            "owned_holding_count": int(row.owned_holding_count),
            "creators": creators[work_id],
            "owned_formats": formats[work_id],
            "matched_on": list(matched.get(work_id, [])),
            "ui_url": links.work(row.id),
        }
        for work_id in ids
        if (row := rows.get(work_id)) is not None
    ]
