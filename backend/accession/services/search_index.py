"""Search index maintenance (D10, ADR-0004 §6, domain-model ``search_docs`` / ``search_index``).

One FTS5 document per Work, written by the service layer **inside the same write transaction** as
the canonical change (INV-30); there are no SQL triggers. Since DB-002 a document holds:

* ``title`` — the Work's title and sort title;
* ``creators`` — its creator names, by position;
* ``series`` — the names of its series groups;
* ``releases`` — display and edition names of the Releases that contain it;
* ``identifiers`` — the ``normalized_value`` of every identifier on the Work and on those
  Releases, plus the derived ISBN-10 of each 978 ISBN-13 (domain-model §4.6) and the GTIN-14
  ``match_key`` of each barcode. Raw input forms are not indexed: the search service classifies
  a barcode-shaped query token and also searches its canonical value and ``match_key``
  (``accession.services.search``), so every spelling of the same GTIN finds the Work (§6).

Formats, locations and providers are not in the document: they are structured filters
(``accession.services.search``), so renaming a format or moving a shelf never makes the index
stale.

Activity data is never indexed. Migration ``0002`` keeps a frozen copy of :func:`build_document`
for its reindex; change both together (``test_migration_db002`` checks for drift).

Which commands must refresh which Works: a Work edit (title, creators, series, its identifiers)
→ that Work; a Release edit (names, identifiers, contents) → every Work in the Release, before
*and* after a contents change (:func:`work_ids_for_release`).

* :func:`refresh_works` — rewrite (or drop) the documents of the given Works. The mutation
  pipeline calls it with every Work id a command touched (``CommandContext.touch_work``).
* :func:`work_ids_for_release` — Works whose document mentions a Release (call after editing it).
* :func:`rebuild` — rebuild the whole index from canonical rows (``accession-admin reindex``).
* :func:`find_drift` — Works whose stored document differs from a fresh build.
* :func:`build_match_query` — turn user text into a safe FTS5 query (operators become literals).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.orm import Session

from accession.domain.identifiers import isbn13_to_isbn10

__all__ = [
    "SearchDocument",
    "build_document",
    "build_match_query",
    "find_drift",
    "rebuild",
    "refresh_works",
    "work_ids_for_release",
]

COLUMNS = ("title", "creators", "series", "releases", "identifiers")


@dataclass(frozen=True, slots=True)
class SearchDocument:
    work_id: str
    title: str
    creators: str = ""
    series: str = ""
    releases: str = ""
    identifiers: str = ""

    def values(self) -> tuple[str, str, str, str, str]:
        return (self.title, self.creators, self.series, self.releases, self.identifiers)


def _join(parts: Iterable[str | None]) -> str:
    seen: dict[str, None] = {}
    for part in parts:
        if part and part.strip():
            seen.setdefault(part.strip(), None)
    return "\n".join(seen)


def build_document(session: Session, work_id: str) -> SearchDocument | None:
    """Build the current document for a Work from canonical rows, or ``None`` if it is gone."""
    row = session.execute(
        text("SELECT title, sort_title FROM works WHERE id = :id"), {"id": work_id}
    ).one_or_none()
    if row is None:
        return None
    creators = session.execute(
        text("SELECT name FROM work_creators WHERE work_id = :id ORDER BY position, id"),
        {"id": work_id},
    ).scalars()
    series = session.execute(
        text(
            "SELECT g.name FROM series_members m JOIN series_groups g ON g.id = m.series_group_id "
            "WHERE m.work_id = :id ORDER BY g.name COLLATE NOCASE, g.id"
        ),
        {"id": work_id},
    ).scalars()
    releases = session.execute(
        text(
            "SELECT r.display_name, r.edition_name FROM release_contents rc "
            "JOIN releases r ON r.id = rc.release_id WHERE rc.work_id = :id "
            "ORDER BY r.id"
        ),
        {"id": work_id},
    ).all()
    names: list[str | None] = []
    for display_name, edition_name in releases:
        names.extend((display_name, edition_name))
    values: list[str | None] = []
    for scheme, normalized, match_key in session.execute(
        text(
            "SELECT scheme, normalized_value, match_key FROM identifiers WHERE work_id = :id "
            "UNION ALL SELECT i.scheme, i.normalized_value, i.match_key FROM identifiers i "
            "JOIN release_contents rc ON rc.release_id = i.release_id WHERE rc.work_id = :id "
            "ORDER BY 2, 1"
        ),
        {"id": work_id},
    ):
        values.append(normalized)
        if scheme == "ISBN_13":
            values.append(isbn13_to_isbn10(normalized))
        values.append(match_key)
    return SearchDocument(
        work_id=work_id,
        title=_join((row.title, row.sort_title)),
        creators=_join(creators),
        series=_join(series),
        releases=_join(names),
        identifiers=_join(values),
    )


def _doc_rowid(session: Session, work_id: str, *, create: bool) -> int | None:
    rowid = session.execute(
        text("SELECT doc_rowid FROM search_docs WHERE work_id = :id"), {"id": work_id}
    ).scalar_one_or_none()
    if rowid is None and create:
        rowid = session.execute(
            text("INSERT INTO search_docs (work_id) VALUES (:id) RETURNING doc_rowid"),
            {"id": work_id},
        ).scalar_one()
    return None if rowid is None else int(rowid)


def _write(session: Session, rowid: int, doc: SearchDocument) -> None:
    session.execute(text("DELETE FROM search_index WHERE rowid = :r"), {"r": rowid})
    session.execute(
        text(
            "INSERT INTO search_index (rowid, title, creators, series, releases, identifiers) "
            "VALUES (:r, :title, :creators, :series, :releases, :identifiers)"
        ),
        {"r": rowid, **dict(zip(COLUMNS, doc.values(), strict=True))},
    )


def refresh_works(session: Session, work_ids: Iterable[str]) -> None:
    """Rewrite the documents of ``work_ids`` (dropping those whose Work no longer exists)."""
    for work_id in sorted(set(work_ids)):
        doc = build_document(session, work_id)
        if doc is None:
            rowid = _doc_rowid(session, work_id, create=False)
            if rowid is not None:
                session.execute(text("DELETE FROM search_index WHERE rowid = :r"), {"r": rowid})
                session.execute(text("DELETE FROM search_docs WHERE doc_rowid = :r"), {"r": rowid})
            continue
        rowid = _doc_rowid(session, work_id, create=True)
        assert rowid is not None
        _write(session, rowid, doc)


def work_ids_for_release(session: Session, release_id: str) -> list[str]:
    return list(
        session.execute(
            text("SELECT work_id FROM release_contents WHERE release_id = :id ORDER BY work_id"),
            {"id": release_id},
        ).scalars()
    )


def rebuild(session: Session) -> int:
    """Rebuild every document from canonical rows; returns the number of documents."""
    session.execute(text("DELETE FROM search_index"))
    session.execute(text("DELETE FROM search_docs WHERE work_id NOT IN (SELECT id FROM works)"))
    work_ids = list(session.execute(text("SELECT id FROM works ORDER BY id")).scalars())
    refresh_works(session, work_ids)
    return len(work_ids)


def find_drift(session: Session) -> list[str]:
    """Work ids whose indexed document is missing, stale or orphaned (empty list = consistent)."""
    drift: set[str] = set()
    stored = {
        str(r.work_id): tuple(str(v or "") for v in r[1:])
        for r in session.execute(
            text(
                "SELECT d.work_id, i.title, i.creators, i.series, i.releases, i.identifiers "
                "FROM search_docs d LEFT JOIN search_index i ON i.rowid = d.doc_rowid"
            )
        )
    }
    work_ids = list(session.execute(text("SELECT id FROM works")).scalars())
    for work_id in work_ids:
        doc = build_document(session, work_id)
        if doc is None or stored.get(work_id) != doc.values():
            drift.add(work_id)
    drift.update(set(stored) - set(work_ids))
    orphans = session.execute(
        text(
            "SELECT count(*) FROM search_index "
            "WHERE rowid NOT IN (SELECT doc_rowid FROM search_docs)"
        )
    ).scalar_one()
    if orphans:
        drift.add("<orphan-fts-rows>")
    return sorted(drift)


_TOKEN = re.compile(r"\w+", re.UNICODE)
MAX_QUERY_TOKENS = 32


def build_match_query(q: str) -> str | None:
    """Tokenise user text on whitespace/punctuation and build ``"tok1"* "tok2"*``.

    Every token is quoted and prefix-matched, and all must match (implicit AND). FTS5 syntax in
    ``q`` (``OR``, ``NEAR``, ``-``, ``"``, ``*``, ``:``) is never passed through. Returns ``None``
    when ``q`` has no searchable token.
    """
    tokens: Sequence[str] = _TOKEN.findall(q)[:MAX_QUERY_TOKENS]
    if not tokens:
        return None
    return " ".join(f'"{t}"*' for t in tokens)
