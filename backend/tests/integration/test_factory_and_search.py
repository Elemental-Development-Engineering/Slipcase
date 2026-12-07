"""Test-DB factory (M1-03) and search index maintenance (D10, INV-30)."""

from __future__ import annotations

from sqlalchemy import text

from accession.db.session import Database
from accession.services import search_index
from tests.factory import (
    CATALOG_TABLES,
    FIXTURE_PASSWORD,
    SKIPPED_TABLES,
    count,
    insert_work,
    load_catalog_fixture,
    load_catalog_json,
)


def _search(db: Database, q: str) -> list[str]:
    match = search_index.build_match_query(q)
    assert match is not None
    with db.read() as session:
        rows = session.execute(
            text(
                "SELECT d.work_id FROM search_index JOIN search_docs d ON d.doc_rowid = "
                "search_index.rowid "
                "WHERE search_index MATCH :m ORDER BY bm25(search_index), d.work_id"
            ),
            {"m": match},
        )
        return [str(r[0]) for r in rows]


def test_loads_the_whole_catalog_fixture(db: Database) -> None:
    loaded = load_catalog_fixture(db)
    data = load_catalog_json()
    for table in CATALOG_TABLES:
        if table == "media_formats":  # built-ins are seeded; a fixture adds custom rows only
            assert count(db, table, "built_in = 0") == len(data.get(table, []))
            continue
        assert count(db, table) == len(data.get(table, [])) == loaded.counts[table], table
    assert set(loaded.skipped_tables) == {"scan_inputs"}
    assert set(loaded.skipped_tables) <= set(SKIPPED_TABLES)
    assert "holdings" not in loaded.dropped_columns
    assert "release_contents" not in loaded.dropped_columns
    with db.read() as session:
        assert session.execute(text("PRAGMA foreign_key_check")).all() == []
        tokens = session.execute(text("SELECT scopes FROM agent_tokens")).scalars().all()
        assert all(t.startswith("[") for t in tokens)


def test_fixture_users_get_a_verifiable_password_hash(catalog_db: Database) -> None:
    from argon2 import PasswordHasher

    with catalog_db.read() as session:
        hashes = session.execute(text("SELECT password_hash FROM users")).scalars().all()
    assert hashes and all(PasswordHasher().verify(h, FIXTURE_PASSWORD) for h in hashes)


def test_fixture_search_index_is_consistent(catalog_db: Database) -> None:
    with catalog_db.read() as session:
        assert search_index.find_drift(session) == []
        docs = session.execute(text("SELECT count(*) FROM search_docs")).scalar_one()
    assert docs == count(catalog_db, "works")
    hits = _search(catalog_db, "lantern cartographer")
    assert "5219cb79-63bf-4387-b55b-91ef576a8e14" in hits


def test_refresh_indexes_title_sort_title_and_release_names(db: Database) -> None:
    work_id = insert_work(db, "Orchard Field", "FILM")
    assert _search(db, "orch") == [work_id]  # prefix match
    with db.write() as session:
        session.execute(
            text(
                "INSERT INTO releases (id, display_name, edition_name, created_by_actor, "
                "modified_by_actor) "
                "VALUES ('r1', 'Collector Steelbook', 'Anniversary', 'a', 'a')"
            )
        )
        session.execute(
            text(
                "INSERT INTO release_contents (id, release_id, work_id, sequence) VALUES "
                "('c1','r1',:w,1)"
            ),
            {"w": work_id},
        )
        assert search_index.find_drift(session) == [work_id]  # stale until refreshed
        search_index.refresh_works(session, search_index.work_ids_for_release(session, "r1"))
        assert search_index.find_drift(session) == []
    assert _search(db, "steelbook") == [work_id]
    assert _search(db, "anniversary orchard") == [work_id]


def test_diacritics_and_operators_are_literal(db: Database) -> None:
    work_id = insert_work(db, "Café NEAR the OR Bridge")
    assert _search(db, "cafe") == [work_id]
    assert _search(db, 'near "or') == [work_id]
    assert _search(db, "bridge -cafe") == [work_id]  # '-' is not an FTS NOT here
    assert _search(db, "x:y") == []


def test_rebuild_repairs_drift_and_drops_orphans(db: Database) -> None:
    keep = insert_work(db, "Keeper")
    with db.write() as session:
        session.execute(text("DELETE FROM search_index"))
        session.execute(text("INSERT INTO search_index (rowid, title) VALUES (999, 'ghost')"))
        assert keep in search_index.find_drift(session)
        assert search_index.rebuild(session) == 1
        assert search_index.find_drift(session) == []
        assert session.execute(text("SELECT count(*) FROM search_index")).scalar_one() == 1


def test_refresh_of_a_removed_work_is_a_no_op(db: Database) -> None:
    """Merge/retire (M2) removes the search doc with the Work; refresh must not recreate it."""
    work_id = insert_work(db, "Temporary")
    with db.write() as session:
        rowid = session.execute(text("SELECT doc_rowid FROM search_docs")).scalar_one()
        session.execute(text("DELETE FROM search_index WHERE rowid = :r"), {"r": rowid})
        session.execute(text("DELETE FROM search_docs WHERE work_id = :w"), {"w": work_id})
        session.execute(text("DELETE FROM works WHERE id = :w"), {"w": work_id})
        search_index.refresh_works(session, [work_id])
        assert session.execute(text("SELECT count(*) FROM search_docs")).scalar_one() == 0
        assert search_index.find_drift(session) == []
