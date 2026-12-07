"""Spec §4.7 structural examples over the loaded fixture (domain-model §8; M2-01..M2-06).

The fixture (``tests/fixtures/catalog/catalog.json``) names each scenario in ``_scenarios``.
These tests query the stored rows directly and apply the pure DB-002 rules to them, so they hold
for any read path wave 2 builds on top (views, search, MCP).
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text

from accession.db.session import Database
from accession.domain.coverage import CoverageRow, content_coverage_label, season_summary
from accession.domain.formats import ownership_kind_format_error
from accession.domain.identifier_rules import (
    StoredIdentifier,
    find_collisions,
    isbn10_for_display,
    lookup_key,
)
from accession.domain.inventory import location_descendants, location_path, placement_errors
from tests.catalog_support import scenario

D = chr(0x2013)


def rows(db: Database, sql: str, **params: Any) -> list[dict[str, Any]]:
    with db.read() as session:
        return [dict(r._mapping) for r in session.execute(text(sql), params)]


def stored_identifiers(db: Database) -> list[StoredIdentifier]:
    return [
        StoredIdentifier(
            r["id"],
            "RELEASE" if r["release_id"] else "WORK",
            r["release_id"] or r["work_id"],
            r["scheme"],
            r["normalized_value"],
            r["match_key"],
        )
        for r in rows(db, "SELECT * FROM identifiers")
    ]


def lookup(db: Database, value: str, scheme: str | None = None) -> set[str]:
    key = lookup_key(value, scheme)
    return {s.owner_id for s in find_collisions(key, stored_identifiers(db))}


def test_book_two_isbn_releases_and_two_copies_of_one_edition(catalog_db: Database) -> None:
    s = scenario("two_isbn_releases_one_book_and_two_copies")
    (work,) = s["work_ids"]
    releases = rows(
        catalog_db,
        "SELECT release_id FROM release_contents WHERE work_id = :w ORDER BY release_id",
        w=work,
    )
    assert {r["release_id"] for r in releases} == set(s["release_ids"])
    per_release = rows(
        catalog_db,
        "SELECT release_id, count(*) AS n FROM holdings WHERE status = 'OWNED' "
        "AND release_id IN (:a, :b) GROUP BY release_id",
        a=s["release_ids"][0],
        b=s["release_ids"][1],
    )
    assert sorted(r["n"] for r in per_release) == [1, 2]  # two copies share one Release
    isbns = rows(
        catalog_db,
        "SELECT release_id, normalized_value FROM identifiers WHERE scheme = 'ISBN_13' "
        "AND release_id IN (:a, :b)",
        a=s["release_ids"][0],
        b=s["release_ids"][1],
    )
    assert len({r["release_id"] for r in isbns}) == 2
    # The typed ISBN-10 finds the hardcover through the stored ISBN-13 (match_key).
    assert lookup(catalog_db, "1-00-000010-9") == {"c42f58f4-2497-4b2c-9a44-9f547018da2b"}
    assert isbn10_for_display("ISBN_13", "9781000000108") == "1000000109"


def test_film_in_every_ownership_kind_without_merging(catalog_db: Database) -> None:
    s = scenario("film_dvd_bluray_uhd_and_digital_license_and_file")
    (work,) = s["work_ids"]
    holdings = rows(
        catalog_db,
        "SELECT h.id, h.release_id, h.ownership_kind, h.location_id, h.digital_provider_id, "
        "h.condition FROM holdings h JOIN release_contents c ON c.release_id = h.release_id "
        "WHERE c.work_id = :w",
        w=work,
    )
    assert {h["id"] for h in holdings} == set(s["holding_ids"])
    assert {h["ownership_kind"] for h in holdings} == {
        "PHYSICAL",
        "OWNED_FILE",
        "STOREFRONT_ENTITLEMENT",
    }
    assert len({h["release_id"] for h in holdings}) == 5  # one Release per edition
    for h in holdings:
        assert (
            placement_errors(
                h["ownership_kind"], h["location_id"], h["digital_provider_id"], h["condition"]
            )
            == []
        )
        kinds = [
            r["kind"]
            for r in rows(
                catalog_db,
                "SELECT m.kind FROM release_formats f JOIN media_formats m "
                "ON m.code = f.format_code WHERE f.release_id = :r",
                r=h["release_id"],
            )
        ]
        assert ownership_kind_format_error(h["ownership_kind"], kinds) is None  # INV-05


def test_combo_is_one_release_with_two_formats_and_one_holding(catalog_db: Database) -> None:
    s = scenario("dvd_bluray_combo_one_release_one_holding")
    (release,) = s["release_ids"]
    formats = rows(
        catalog_db,
        "SELECT format_code FROM release_formats WHERE release_id = :r ORDER BY position",
        r=release,
    )
    assert {f["format_code"] for f in formats} == {"DVD", "BLU_RAY"}
    holdings = rows(catalog_db, "SELECT id FROM holdings WHERE release_id = :r", r=release)
    assert [h["id"] for h in holdings] == s["holding_ids"]


def test_trilogy_one_release_three_works_one_holding(catalog_db: Database) -> None:
    s = scenario("trilogy_one_release_three_film_works")
    (release,) = s["release_ids"]
    contents = rows(
        catalog_db,
        "SELECT work_id, sequence FROM release_contents WHERE release_id = :r ORDER BY sequence",
        r=release,
    )
    assert [c["work_id"] for c in contents] == s["work_ids"]
    assert [c["sequence"] for c in contents] == [1, 2, 3]
    distinct = rows(
        catalog_db,
        "SELECT count(DISTINCT h.id) AS n FROM holdings h "
        "JOIN release_contents c ON c.release_id = h.release_id "
        "WHERE c.work_id IN (:a, :b, :c) AND h.status = 'OWNED'",
        a=s["work_ids"][0],
        b=s["work_ids"][1],
        c=s["work_ids"][2],
    )
    assert distinct[0]["n"] == 1  # one box, not three copies
    per_work = rows(
        catalog_db,
        "SELECT c.work_id, count(h.id) AS n FROM release_contents c "
        "JOIN holdings h ON h.release_id = c.release_id WHERE c.release_id = :r "
        "GROUP BY c.work_id",
        r=release,
    )
    assert {r["n"] for r in per_work} == {1}  # each Work shows the same single Holding


def _coverage(db: Database, release_id: str) -> tuple[list[CoverageRow], bool | None]:
    content = rows(
        db,
        "SELECT id, all_seasons_known FROM release_contents WHERE release_id = :r",
        r=release_id,
    )[0]
    cov = rows(
        db,
        "SELECT season_number, coverage_status, verified, episode_subset, notes "
        "FROM release_season_coverage WHERE release_content_id = :c",
        c=content["id"],
    )
    return (
        [
            CoverageRow(
                r["season_number"],
                r["coverage_status"],
                bool(r["verified"]),
                r["episode_subset"],
                r["notes"],
            )
            for r in cov
        ],
        None if content["all_seasons_known"] is None else bool(content["all_seasons_known"]),
    )


def test_tv_packages_specials_and_unknown_coverage(catalog_db: Database) -> None:
    s = scenario("tv_seasons_packages_specials_and_unknown_coverage")
    one_to_five, six_to_nine, specials, gift = s["release_ids"]
    labels = {r: content_coverage_label(*_coverage(catalog_db, r)) for r in s["release_ids"]}
    assert labels[one_to_five] == f"Seasons 1{D}5 complete (verified)"
    assert labels[six_to_nine] == f"Seasons 6{D}9 complete (verified)"
    assert labels[specials] == "Specials partial (unverified); other seasons unknown"
    assert labels[gift] == ("Season 1 listed; episode coverage unverified; other seasons unknown")
    owned = [
        r["release_id"]
        for r in rows(
            catalog_db,
            "SELECT DISTINCT release_id FROM holdings WHERE status = 'OWNED' AND release_id IN "
            "(:a, :b, :c, :d)",
            a=one_to_five,
            b=six_to_nine,
            c=specials,
            d=gift,
        )
    ]
    summary = season_summary(
        [
            {"release_id": r, "all_seasons_known": _coverage(catalog_db, r)[1], "rows": c}
            for r in owned
            for c in [_coverage(catalog_db, r)[0]]
        ]
    )
    assert [x["season_number"] for x in summary["seasons"]] == list(range(1, 10))
    assert summary["label"] == f"Seasons 1{D}9 represented in owned releases"
    # Every TV content row carries all_seasons_known (INV-11); non-TV content never does.
    bad = rows(
        catalog_db,
        "SELECT c.id FROM release_contents c JOIN works w ON w.id = c.work_id "
        "WHERE (w.type = 'TV_SERIES') <> (c.all_seasons_known IS NOT NULL)",
    )
    assert bad == []


def test_identifier_equivalences_and_collisions(catalog_db: Database) -> None:
    # UPC-E, EAN-13 carrying a UPC-A, and a GTIN-14 carton code all resolve by match_key.
    assert lookup(catalog_db, "085000000113") == {"3f1e8858-3972-49ff-b446-3a534762a9f6"}
    assert lookup(catalog_db, "08501103", "UPC_E") == {"3f1e8858-3972-49ff-b446-3a534762a9f6"}
    assert lookup(catalog_db, "085000000229") == {"e793af02-7be3-4ba0-8b1b-e902149f3e0e"}
    assert lookup(catalog_db, "15010000000551") == {"052886f1-b9f1-4a34-bda5-3ca954bff17b"}
    # Two Releases of different Works share a UPC: both are returned, nothing is merged.
    assert lookup(catalog_db, "0087000000193") == {
        "dd849054-a14c-4553-9af9-bb898f61f010",
        "957a9ff3-7d2c-4c7a-8da1-27fb2ff2c81a",
    }
    # A flagged invalid code never matches a barcode lookup, only an explicit CUSTOM lookup.
    assert lookup(catalog_db, "012345678903", "CUSTOM") == {"6fb26810-afb8-445c-88fd-5d32a8ff6563"}
    # A mass-market paperback carries a cover UPC and an inside ISBN.
    assert lookup(catalog_db, "077000000101") == lookup(catalog_db, "9780000000309")
    # Provider IDs match on (scheme, normalized_value).
    assert lookup(catalog_db, "ol90001w", "OPEN_LIBRARY_WORK") == {
        "5219cb79-63bf-4387-b55b-91ef576a8e14"
    }


def test_location_tree_paths_and_descendants(catalog_db: Database) -> None:
    locs = rows(catalog_db, "SELECT id, name, parent_id FROM locations")
    parents = {r["id"]: r["parent_id"] for r in locs}
    names = {r["id"]: r["name"] for r in locs}
    shelf2 = "b70ddfc3-150e-4243-a034-6a27027b0b7b"
    assert location_path(parents, names, shelf2) == [
        "Fictional House",
        "Living Room",
        "Bookcase A",
        "Shelf 2",
    ]
    bookcase = "338b1819-0a27-4552-912a-d7e7714292ca"
    under = location_descendants(parents, bookcase)
    held = rows(catalog_db, "SELECT location_id FROM holdings WHERE location_id IS NOT NULL")
    in_bookcase = [h for h in held if h["location_id"] in under]
    assert len(in_bookcase) == 6  # holdings on either shelf of Bookcase A


def test_owned_only_on_dvd_reference_semantics(catalog_db: Database) -> None:
    """Reference for ``owned_formats_only`` (api-contract §8.23): every Release of the Work with
    an OWNED holding has a non-empty format set contained in the list."""
    owned = rows(
        catalog_db,
        "SELECT DISTINCT c.work_id, h.release_id FROM holdings h "
        "JOIN release_contents c ON c.release_id = h.release_id WHERE h.status = 'OWNED'",
    )
    formats: dict[str, set[str]] = {}
    for r in rows(catalog_db, "SELECT release_id, format_code FROM release_formats"):
        formats.setdefault(r["release_id"], set()).add(r["format_code"])

    def only(allowed: set[str]) -> set[str]:
        by_work: dict[str, list[set[str]]] = {}
        for r in owned:
            by_work.setdefault(r["work_id"], []).append(formats.get(r["release_id"], set()))
        return {w for w, sets in by_work.items() if all(s and s <= allowed for s in sets)}

    assert only({"DVD"}) == {"d073923a-eb77-48fa-85da-341472119479"}  # Station Nine
    assert only({"DVD", "BLU_RAY"}) == {
        "d073923a-eb77-48fa-85da-341472119479",
        "44fa3e01-8c5b-4ad9-8222-3d351fc2945f",  # The Copper Orchard combo
    }
