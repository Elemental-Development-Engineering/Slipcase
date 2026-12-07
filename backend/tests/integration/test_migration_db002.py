"""DB-002 (migration 0002): upgrade from a populated M1 database, and the DB-002 constraints.

* Sample-data preservation (domain-model §7): every DB-001 row survives the upgrade unchanged,
  except the documented changes (INV-08 downgrade, ``all_seasons_known`` backfill, the two new
  ``holdings`` columns, the migration's own audit rows, the rebuilt search documents).
* The pre-migration snapshot (D12) covers the 0001 → 0002 step.
* Every DB-002 CHECK / UNIQUE / FK / trigger rejects bad rows and admits the worked examples.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from sqlalchemy import Engine, text

from accession.db.engine import WRITE_OPTIONS, create_db_engine
from accession.db.migrations import (
    alembic_config,
    current_revision,
    head_revision,
    upgrade_to_head,
)
from accession.db.session import Database
from accession.services import search_index
from tests.factory import DB001_TABLES, load_catalog_json, load_db001_subset

M1_TABLES_WITH_PK: dict[str, str] = {
    "work_types": "code",
    "people": "id",
    "users": "id",
    "user_person_access": "user_id, person_id",
    "user_sessions": "session_hash",
    "agent_tokens": "id",
    "agent_token_person_access": "token_id, person_id",
    "app_settings": "key",
    "works": "id",
    "releases": "id",
    "release_contents": "id",
    "holdings": "id",
    "audit_events": "seq",
    "idempotency_records": "id",
    "search_docs": "doc_rowid",
}
NOW = "2026-11-01T10:00:00.000Z"
#: Columns added after DB-002 (upgrading to head adds them as NULL; test_migration_db004 checks).
AFTER_DB002_COLUMNS = frozenset({"field_provenance"})


def _migrate_to(engine: Engine, revision: str) -> None:
    cfg = alembic_config()
    with engine.execution_options(**WRITE_OPTIONS).connect() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, revision)
        conn.commit()


def _rows(conn: sqlite3.Connection, table: str) -> list[dict[str, Any]]:
    conn.row_factory = sqlite3.Row
    try:
        order = M1_TABLES_WITH_PK[table]
        return [
            {k: v for k, v in dict(r).items() if k not in AFTER_DB002_COLUMNS}
            for r in conn.execute(f"SELECT * FROM {table} ORDER BY {order}")
        ]
    finally:
        conn.row_factory = None


def _m1_search_documents(db: Database) -> None:
    """Write the documents the M1 builder produced (title + sort title; release names)."""
    with db.write() as session:
        for work_id, title, sort_title in session.execute(
            text("SELECT id, title, sort_title FROM works ORDER BY id")
        ).all():
            names = session.execute(
                text(
                    "SELECT r.display_name, r.edition_name FROM release_contents rc "
                    "JOIN releases r ON r.id = rc.release_id WHERE rc.work_id = :w ORDER BY r.id"
                ),
                {"w": work_id},
            ).all()
            parts = [n for pair in names for n in pair if n]
            rowid = session.execute(
                text("INSERT INTO search_docs (work_id) VALUES (:w) RETURNING doc_rowid"),
                {"w": work_id},
            ).scalar_one()
            session.execute(
                text(
                    "INSERT INTO search_index (rowid, title, creators, series, releases, "
                    "identifiers) VALUES (:r, :t, '', '', :rel, '')"
                ),
                {
                    "r": rowid,
                    "t": "\n".join(dict.fromkeys(p for p in (title, sort_title) if p)),
                    "rel": "\n".join(dict.fromkeys(parts)),
                },
            )


def _m1_extras(db: Database) -> None:
    """Rows the fixture lacks but a real M1 database has: sessions, settings, audit, idempotency."""
    with db.write() as session:
        user_id = session.execute(text("SELECT id FROM users ORDER BY id LIMIT 1")).scalar_one()
        session.execute(
            text(
                "INSERT INTO user_sessions (session_hash, user_id, csrf_token, idle_expires_at, "
                "absolute_expires_at) VALUES ('s' || hex(randomblob(8)), :u, 'csrf', :n, :n)"
            ),
            {"u": user_id, "n": NOW},
        )
        session.execute(
            text(
                "INSERT INTO app_settings (key, value, updated_by_actor) "
                "VALUES ('base_url', '\"https://catalog.example.lan\"', 'user:ada')"
            )
        )
        session.execute(
            text(
                "INSERT INTO audit_events (id, command_id, actor_kind, actor_id, actor_label, "
                "action, entity_type, entity_id, summary) VALUES ('a-m1', 'c-m1', 'user', :u, "
                "'user:ada', 'holding.created', 'holding', 'h', 'M1 audit row')"
            ),
            {"u": user_id},
        )
        session.execute(
            text(
                "INSERT INTO idempotency_records (id, actor_kind, actor_id, operation, "
                "key_sha256, request_fingerprint, response_status, response_body, expires_at) "
                "VALUES ('i-m1', 'user', :u, 'POST /api/v1/holdings', 'k', 'f', 201, '{}', :n)"
            ),
            {"u": user_id, "n": NOW},
        )


@pytest.fixture
def m1_database(tmp_path: Path) -> Iterator[tuple[Path, Engine]]:
    """A database at ``db001_baseline`` populated like a real M1 install."""
    path = tmp_path / "data" / "db" / "catalog.sqlite3"
    engine = create_db_engine(path)
    _migrate_to(engine, "db001_baseline")
    db = Database(engine)
    load_db001_subset(db)
    _m1_extras(db)
    _m1_search_documents(db)
    yield path, engine
    engine.dispose()


def _snapshot_all(path: Path) -> dict[str, list[dict[str, Any]]]:
    conn = sqlite3.connect(path)
    try:
        return {t: _rows(conn, t) for t in M1_TABLES_WITH_PK}
    finally:
        conn.close()


def _without_rotated_at(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """DB-006 adds ``agent_tokens.rotated_at`` (NULL on existing rows)."""
    assert {r.get("rotated_at") for r in rows} <= {None}
    return [{k: v for k, v in r.items() if k != "rotated_at"} for r in rows]


def test_upgrade_from_m1_preserves_every_row(
    m1_database: tuple[Path, Engine], tmp_path: Path
) -> None:
    path, engine = m1_database
    data = load_catalog_json()
    assert current_revision(engine) == "db001_baseline"
    before = _snapshot_all(path)
    assert all(before[t] for t in DB001_TABLES)  # really populated

    result = upgrade_to_head(engine, db_path=path, snapshot_dir=tmp_path / "backups")
    assert (result.from_revision, result.to_revision) == ("db001_baseline", head_revision())
    after = _snapshot_all(path)
    after["agent_tokens"] = _without_rotated_at(after["agent_tokens"])

    # Untouched tables are byte-for-byte identical.
    for table in (
        "work_types",
        "people",
        "users",
        "user_person_access",
        "user_sessions",
        "agent_tokens",
        "agent_token_person_access",
        "app_settings",
        "works",
        "idempotency_records",
        "search_docs",
    ):
        assert after[table] == before[table], table

    # holdings: rebuilt; every value kept, the two new columns NULL.
    assert [{k: v for k, v in r.items() if k not in ("location_id", "digital_provider_id")}
            for r in after["holdings"]] == before["holdings"]  # fmt: skip
    assert {(r["location_id"], r["digital_provider_id"]) for r in after["holdings"]} == {
        (None, None)
    }

    # release_contents: all_seasons_known = 0 for TV content (nothing known), else NULL.
    tv_works = {w["id"] for w in data["works"] if w["type"] == "TV_SERIES"}
    for old, new in zip(before["release_contents"], after["release_contents"], strict=True):
        assert {k: v for k, v in new.items() if k != "all_seasons_known"} == old
        assert new["all_seasons_known"] == (0 if old["work_id"] in tv_works else None)

    # releases: INV-08 downgrade of every VERIFIED release (none has formats yet).
    downgraded = set()
    for old, new in zip(before["releases"], after["releases"], strict=True):
        if old["metadata_state"] == "VERIFIED":
            downgraded.add(old["id"])
            assert new["metadata_state"] == "NEEDS_VERIFICATION"
            assert new["revision"] == old["revision"] + 1
            assert new["modified_by_actor"] == "system:migration"
            assert new["updated_at"] >= old["updated_at"]
            changed = {"metadata_state", "revision", "modified_by_actor", "updated_at"}
            assert {k: v for k, v in new.items() if k not in changed} == {
                k: v for k, v in old.items() if k not in changed
            }
        else:
            assert new == old
    assert downgraded

    # audit_events: the old rows are untouched; one release.updated row per downgrade.
    assert after["audit_events"][: len(before["audit_events"])] == before["audit_events"]
    added = after["audit_events"][len(before["audit_events"]) :]
    assert {r["entity_id"] for r in added} == downgraded
    assert {(r["action"], r["actor_kind"], r["actor_label"]) for r in added} == {
        ("release.updated", "system", "system:migration")
    }
    assert len({r["command_id"] for r in added}) == 1
    for row in added:
        assert json.loads(row["before"]) == {"metadata_state": "VERIFIED"}
        assert json.loads(row["after"]) == {"metadata_state": "NEEDS_VERIFICATION"}

    # The reindex leaves exactly one current document per Work (INV-30, D10).
    db = Database(engine)
    with db.read() as session:
        assert search_index.find_drift(session) == []
        assert session.execute(text("PRAGMA foreign_key_check")).all() == []
        assert session.execute(text("PRAGMA integrity_check")).scalar_one() == "ok"


def test_pre_migration_snapshot_covers_0001_to_0002(
    m1_database: tuple[Path, Engine], tmp_path: Path
) -> None:
    path, engine = m1_database
    before = _snapshot_all(path)
    result = upgrade_to_head(engine, db_path=path, snapshot_dir=tmp_path / "backups")
    assert result.snapshot is not None
    assert result.snapshot.path.parent == tmp_path / "backups"
    assert result.snapshot.path.name.startswith("pre-migration-db001_baseline-")
    snap = sqlite3.connect(result.snapshot.path)
    try:
        assert snap.execute("SELECT version_num FROM alembic_version").fetchall() == [
            ("db001_baseline",)
        ]
        tables = {r[0] for r in snap.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "identifiers" not in tables
        scrubbed = {"user_sessions", "idempotency_records"}  # never in snapshots (ADR-0007 §4)
        for table in M1_TABLES_WITH_PK:
            assert _rows(snap, table) == ([] if table in scrubbed else before[table]), table
    finally:
        snap.close()


def test_failed_upgrade_leaves_db001_intact(
    m1_database: tuple[Path, Engine], tmp_path: Path
) -> None:
    """One transaction: an orphan row that breaks the FK check aborts the whole upgrade.

    (With a snapshot directory the snapshot's own ``foreign_key_check`` refuses first, so this
    runs without one to reach the migration.)"""
    path, engine = m1_database
    raw = sqlite3.connect(path)
    raw.execute("PRAGMA foreign_keys=OFF")
    raw.execute(
        "INSERT INTO holdings (id, release_id, ownership_kind, created_by_actor, "
        "modified_by_actor) VALUES ('orphan', 'no-such-release', 'PHYSICAL', 'a', 'a')"
    )
    raw.commit()
    raw.close()
    with pytest.raises(Exception, match=r"(?i)foreign key"):
        upgrade_to_head(engine, db_path=path, snapshot_dir=None)
    assert current_revision(engine) == "db001_baseline"
    conn = sqlite3.connect(path)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "identifiers" not in tables and "holdings_new" not in tables
        cols = {r[1] for r in conn.execute("PRAGMA table_info(holdings)")}
        assert "location_id" not in cols
        verified = conn.execute(
            "SELECT count(*) FROM releases WHERE metadata_state = 'VERIFIED'"
        ).fetchone()[0]
        assert verified > 0  # the INV-08 downgrade was rolled back too
    finally:
        conn.close()


# --------------------------------------------------------------------------- DB-002 constraints


@pytest.fixture
def conn(db: Database) -> Iterator[sqlite3.Connection]:
    c = sqlite3.connect(db.engine.url.database or "", isolation_level=None)
    c.execute("PRAGMA foreign_keys=ON")
    yield c
    c.close()


def _insert(conn: sqlite3.Connection, table: str, **cols: object) -> None:
    names = ", ".join(cols)
    marks = ", ".join("?" for _ in cols)
    conn.execute(f"INSERT INTO {table} ({names}) VALUES ({marks})", tuple(cols.values()))


def _fails(conn: sqlite3.Connection, table: str, **cols: object) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        _insert(conn, table, **cols)


def _base(conn: sqlite3.Connection) -> None:
    for wid, wtype in (("w-book", "BOOK"), ("w-film", "FILM"), ("w-tv", "TV_SERIES")):
        _insert(conn, "works", id=wid, type=wtype, title=wid, created_by_actor="a",
                modified_by_actor="a")  # fmt: skip
    for rid in ("r1", "r2"):
        _insert(conn, "releases", id=rid, created_by_actor="a", modified_by_actor="a")
    _insert(conn, "release_contents", id="c-book", release_id="r1", work_id="w-book", sequence=1)
    _insert(conn, "release_contents", id="c-tv", release_id="r2", work_id="w-tv", sequence=1,
            all_seasons_known=1)  # fmt: skip


def test_media_formats_seed_and_immutability(conn: sqlite3.Connection) -> None:
    rows = conn.execute(
        "SELECT code, kind, built_in FROM media_formats ORDER BY sort_order"
    ).fetchall()
    assert [r[0] for r in rows] == [
        "HARDCOVER", "PAPERBACK", "MASS_MARKET_PAPERBACK", "OTHER_PRINT", "DVD", "BLU_RAY",
        "UHD_4K_BLURAY", "CD", "OTHER_PHYSICAL", "EBOOK", "AUDIOBOOK", "DIGITAL_VIDEO_FILE",
        "DIGITAL_VIDEO_LICENSE", "OTHER_DIGITAL",
    ]  # fmt: skip
    assert {r[1] for r in rows[:9]} == {"PHYSICAL"} and {r[1] for r in rows[9:]} == {"DIGITAL"}
    assert {r[2] for r in rows} == {1}

    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        conn.execute("UPDATE media_formats SET display_name = 'DVD-Video' WHERE code = 'DVD'")
    with pytest.raises(sqlite3.IntegrityError, match="cannot be deleted"):
        conn.execute("DELETE FROM media_formats WHERE code = 'DVD'")

    _insert(conn, "media_formats", code="CUSTOM_LASERDISC", display_name="LaserDisc",
            kind="PHYSICAL")  # fmt: skip
    row = conn.execute(
        "SELECT built_in, sort_order FROM media_formats WHERE code = 'CUSTOM_LASERDISC'"
    ).fetchone()
    assert row == (0, 1000)
    conn.execute(
        "UPDATE media_formats SET display_name = 'Laserdisc' WHERE code = 'CUSTOM_LASERDISC'"
    )
    for change in ("code = 'CUSTOM_LD'", "kind = 'DIGITAL'", "built_in = 1"):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(f"UPDATE media_formats SET {change} WHERE code = 'CUSTOM_LASERDISC'")
    for bad in ("LASERDISC", "CUSTOM_", "CUSTOM_laser", "CUSTOM_" + "X" * 33, "CUSTOM_A-B"):
        _fails(conn, "media_formats", code=bad, display_name="x", kind="PHYSICAL")
    _fails(conn, "media_formats", code="CUSTOM_X", display_name="", kind="PHYSICAL")
    _fails(conn, "media_formats", code="CUSTOM_X", display_name="x", kind="VIRTUAL")
    _fails(conn, "media_formats", code="CUSTOM_X", display_name="x", kind="PHYSICAL", built_in=1)
    # A new built-in can only come from a migration (the API never sets built_in), so SQL does
    # not forbid inserting one; it does forbid a built-in that looks custom (above).
    _insert(conn, "media_formats", code="CUSTOM_" + "X" * 32, display_name="x", kind="DIGITAL")


def test_release_formats_rules(conn: sqlite3.Connection) -> None:
    _base(conn)
    _insert(conn, "release_formats", id="f1", release_id="r1", format_code="BLU_RAY", position=1,
            quantity=1)  # fmt: skip
    _insert(conn, "release_formats", id="f2", release_id="r1", format_code="DVD", position=2)
    _fails(conn, "release_formats", id="f3", release_id="r1", format_code="DVD", position=3)
    _fails(conn, "release_formats", id="f4", release_id="r2", format_code="DVD", position=1,
           quantity=0)  # fmt: skip
    _fails(conn, "release_formats", id="f5", release_id="r2", format_code="VHS", position=1)
    _fails(conn, "release_formats", id="f6", release_id="r2", format_code="DVD", position=1,
           description="x" * 201)  # fmt: skip
    _fails(conn, "release_formats", id="f7", release_id="r2", format_code="DVD", position=1,
           technical_notes="x" * 501)  # fmt: skip
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM media_formats WHERE code = 'DVD'")


def test_season_coverage_rules(conn: sqlite3.Connection) -> None:
    _base(conn)
    cov = {"release_content_id": "c-tv"}
    _insert(conn, "release_season_coverage", id="s0", season_number=0,
            coverage_status="PARTIAL", **cov)  # fmt: skip
    _insert(conn, "release_season_coverage", id="s6", season_number=6,
            coverage_status="COMPLETE", verified=1, **cov)  # fmt: skip
    _insert(conn, "release_season_coverage", id="s9", season_number=9,
            coverage_status="PARTIAL", verified=1, episode_subset="E1-E12", **cov)  # fmt: skip
    _fails(conn, "release_season_coverage", id="sx", season_number=6,
           coverage_status="PARTIAL", **cov)  # fmt: skip  # one row per (content, season)
    _fails(conn, "release_season_coverage", id="sx", season_number=-1,
           coverage_status="UNKNOWN", **cov)  # fmt: skip
    _fails(conn, "release_season_coverage", id="sx", season_number=1,
           coverage_status="UNKNOWN", verified=1, **cov)  # fmt: skip
    _fails(conn, "release_season_coverage", id="sx", season_number=1,
           coverage_status="MOSTLY", **cov)  # fmt: skip
    _fails(conn, "release_season_coverage", id="sx", season_number=1,
           coverage_status="UNKNOWN", verified=2, **cov)  # fmt: skip
    _fails(conn, "release_season_coverage", id="sx", season_number=1,
           coverage_status="UNKNOWN", release_content_id="missing")  # fmt: skip
    _fails(conn, "release_contents", id="c-bad", release_id="r1", work_id="w-tv", sequence=2,
           all_seasons_known=2)  # fmt: skip
    _insert(conn, "release_contents", id="c-ok", release_id="r1", work_id="w-tv", sequence=2,
            all_seasons_known=0)  # fmt: skip


def test_creators_and_series_rules(conn: sqlite3.Connection) -> None:
    _base(conn)
    wc = {"work_id": "w-book", "role": "AUTHOR"}
    _insert(conn, "work_creators", id="k0", name="A. Writer", position=0, **wc)
    _fails(conn, "work_creators", id="k1", name="B", position=0, **wc)  # (work, position)
    _fails(conn, "work_creators", id="k1", name="", position=1, **wc)
    _fails(conn, "work_creators", id="k1", name="x" * 301, position=1, **wc)
    _fails(conn, "work_creators", id="k1", name="B", position=-1, **wc)
    _fails(conn, "work_creators", id="k1", name="B", position=1, work_id="w-book", role="ACTOR")
    _fails(conn, "work_creators", id="k1", name="B", position=1, role="OTHER",
           work_id="w-book", role_detail="x" * 101)  # fmt: skip
    _insert(conn, "work_creators", id="k1", name="B", position=1, work_id="w-book",
            role="OTHER", role_detail="Foreword")  # fmt: skip

    _insert(conn, "series_groups", id="g1", name="Lantern Cycle", kind="BOOK_SERIES")
    _fails(conn, "series_groups", id="g2", name="LANTERN cycle", kind="BOOK_SERIES")
    _insert(conn, "series_groups", id="g3", name="Lantern Cycle", kind="FILM_FRANCHISE")
    _fails(conn, "series_groups", id="g4", name="X", kind="TV_SEASON")
    _insert(conn, "series_members", id="m1", series_group_id="g1", work_id="w-book",
            label="Book 2", sort_index=2.0)  # fmt: skip
    _fails(conn, "series_members", id="m2", series_group_id="g1", work_id="w-book")
    _fails(conn, "series_members", id="m2", series_group_id="g3", work_id="w-film",
           label="x" * 51)  # fmt: skip


def test_locations_and_providers_rules(conn: sqlite3.Connection) -> None:
    _insert(conn, "locations", id="L1", name="Office")
    _insert(conn, "locations", id="L2", name="Bookcase 1", parent_id="L1")
    _insert(conn, "locations", id="L3", name="Bookcase 1")  # same name, other parent (root)
    _fails(conn, "locations", id="L4", name="bookcase 1", parent_id="L1")  # NOCASE siblings
    _fails(conn, "locations", id="L5", name="OFFICE")  # NOCASE roots
    _fails(conn, "locations", id="L6", name="Self", parent_id="L6")
    _fails(conn, "locations", id="L7", name="x" * 101)
    _fails(conn, "locations", id="L8", name="Orphan", parent_id="missing")
    row = conn.execute("SELECT sort_order, revision FROM locations WHERE id='L1'").fetchone()
    assert row == (0, 1)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM locations WHERE id = 'L1'")  # RESTRICT: has a child

    _insert(conn, "digital_providers", id="D1", label="Example Store", kind="STOREFRONT",
            website_url="https://store.example.invalid")  # fmt: skip
    _fails(conn, "digital_providers", id="D2", label="example STORE", kind="OTHER")
    _fails(conn, "digital_providers", id="D2", label="NAS", kind="CLOUD")
    for url in ("ftp://x", "javascript:alert(1)", "https://", "https://" + "x" * 500):
        _fails(conn, "digital_providers", id="D2", label="NAS", kind="OTHER", website_url=url)
    _insert(conn, "digital_providers", id="D2", label="Home NAS", kind="LOCAL_STORAGE")


def test_holdings_kind_place_check(conn: sqlite3.Connection) -> None:
    _base(conn)
    _insert(conn, "locations", id="L1", name="Shelf")
    _insert(conn, "digital_providers", id="D1", label="Store", kind="STOREFRONT")
    h = {"release_id": "r1", "created_by_actor": "a", "modified_by_actor": "a"}
    _insert(conn, "holdings", id="h1", ownership_kind="PHYSICAL", location_id="L1", **h)
    _insert(conn, "holdings", id="h2", ownership_kind="PHYSICAL", **h)
    _insert(conn, "holdings", id="h3", ownership_kind="OWNED_FILE", digital_provider_id="D1", **h)
    _insert(conn, "holdings", id="h4", ownership_kind="STOREFRONT_ENTITLEMENT", **h)
    _fails(conn, "holdings", id="h5", ownership_kind="PHYSICAL", digital_provider_id="D1", **h)
    _fails(conn, "holdings", id="h6", ownership_kind="OWNED_FILE", location_id="L1", **h)
    _fails(conn, "holdings", id="h7", ownership_kind="STOREFRONT_ENTITLEMENT",
           location_id="L1", **h)  # fmt: skip
    _fails(conn, "holdings", id="h8", ownership_kind="PHYSICAL", location_id="missing", **h)
    _fails(conn, "holdings", id="h9", ownership_kind="OWNED_FILE",
           digital_provider_id="missing", **h)  # fmt: skip
    _fails(conn, "holdings", id="h10", ownership_kind="OWNED_FILE", condition="GOOD", **h)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM locations WHERE id = 'L1'")  # RESTRICT: holds h1


def _identifier(**cols: object) -> dict[str, object]:
    return {"source": "OPTICAL_SCAN", "created_by_actor": "user:ada", **cols}


def test_identifier_rows_from_the_worked_examples(conn: sqlite3.Connection) -> None:
    _base(conn)
    ok = [
        # §8.1: typed ISBN-10, stored as ISBN-13
        _identifier(id="i1", release_id="r1", scheme="ISBN_13", input_scheme="ISBN_10",
                    raw_value="0-00-000001-9", normalized_value="9780000000019",
                    match_key="09780000000019", validation_state="VALID",
                    source="MANUAL_ENTRY"),
        # §8.8: UPC-A
        _identifier(id="i2", release_id="r2", scheme="UPC_A", input_scheme="EAN_13",
                    raw_value="0099999000016", normalized_value="099999000016",
                    match_key="00099999000016", symbology="EAN_13", validation_state="VALID"),
        # §8.7: invalid checksum kept only as CUSTOM
        _identifier(id="i3", release_id="r2", scheme="CUSTOM", input_scheme="UPC_A",
                    raw_value="099999000105", normalized_value="099999000105",
                    validation_state="INVALID_CHECKSUM"),
        # §8.10: add-on as evidence only
        _identifier(id="i4", release_id="r1", scheme="ISBN_13", raw_value="9780000000033",
                    normalized_value="9780000000033", match_key="09780000000033",
                    validation_state="VALID",
                    evidence='{"addon":{"symbology":"EAN_5","value":"52495"}}'),
        # provider ids: work- and release-owned
        _identifier(id="i5", work_id="w-film", scheme="TMDB_MOVIE", raw_value="900001",
                    normalized_value="900001", validation_state="UNCHECKED", source="PROVIDER"),
        _identifier(id="i6", release_id="r1", scheme="OPEN_LIBRARY_EDITION",
                    raw_value="OL90001M", normalized_value="OL90001M",
                    validation_state="UNCHECKED", source="PROVIDER"),
        _identifier(id="i7", work_id="w-book", scheme="CUSTOM", raw_value="PUB-77",
                    normalized_value="PUB-77", validation_state="UNCHECKED",
                    custom_label="Publisher catalogue no.", source="MANUAL_ENTRY"),
        # the same GTIN on another Release is allowed (no global uniqueness)
        _identifier(id="i8", release_id="r1", scheme="UPC_A", raw_value="099999000016",
                    normalized_value="099999000016", match_key="00099999000016",
                    validation_state="VALID"),
    ]  # fmt: skip
    for row in ok:
        _insert(conn, "identifiers", **row)

    base = {"release_id": "r2", "raw_value": "x", "validation_state": "VALID"}
    bad = [
        # both / neither owner
        {**_identifier(id="b1", work_id="w-film", scheme="CUSTOM", normalized_value="Z",
                       **{**base, "validation_state": "UNCHECKED"})},
        _identifier(id="b2", scheme="CUSTOM", raw_value="x", normalized_value="Z",
                    validation_state="UNCHECKED"),
        # owner by scheme
        _identifier(id="b3", work_id="w-book", scheme="ISBN_13", raw_value="x",
                    normalized_value="9780000000026", match_key="09780000000026",
                    validation_state="VALID"),
        _identifier(id="b4", release_id="r1", scheme="TMDB_TV", raw_value="x",
                    normalized_value="1", validation_state="UNCHECKED"),
        # match_key rules
        _identifier(id="b5", scheme="UPC_A", normalized_value="099999000023", **base),
        _identifier(id="b6", scheme="UPC_A", normalized_value="099999000023",
                    match_key="00099999000016", **base),
        _identifier(id="b7", scheme="CUSTOM", normalized_value="Z", match_key="00000000000000",
                    **{**base, "validation_state": "UNCHECKED"}),
        _identifier(id="b8", scheme="UPC_A", normalized_value="99999000023",
                    match_key="00099999000023", **base),
        # validation state rules
        _identifier(id="b9", scheme="UPC_A", normalized_value="099999000108",
                    match_key="00099999000108", **{**base, "validation_state": "INVALID_CHECKSUM"}),
        _identifier(id="b10", scheme="OPEN_LIBRARY_EDITION", normalized_value="OL1M", **base),
        _identifier(id="b11", scheme="CUSTOM", normalized_value="Z", **base),
        # labels, enums, json, lengths
        _identifier(id="b12", scheme="UPC_A", normalized_value="099999000023",
                    match_key="00099999000023", custom_label="no", **base),
        _identifier(id="b13", scheme="ISBN_10", normalized_value="0000000019", **base),
        _identifier(id="b14", scheme="UPC_A", normalized_value="099999000023",
                    match_key="00099999000023", symbology="QR", **base),
        _identifier(id="b15", scheme="UPC_A", normalized_value="099999000023",
                    match_key="00099999000023", evidence="{not json", **base),
        _identifier(id="b16", scheme="UPC_A", normalized_value="099999000023",
                    match_key="00099999000023", **{**base, "source": "GUESS"}),
        _identifier(id="b17", scheme="CUSTOM", normalized_value="x" * 65,
                    **{**base, "validation_state": "UNCHECKED"}),
        # one GTIN per Release whatever the scheme (UPC-A 000096385074 = EAN-8 96385074)
        _identifier(id="b18", scheme="UPC_A", normalized_value="099999000016",
                    match_key="00099999000016", **base),
        # duplicate (owner, scheme, normalized_value)
        _identifier(id="b19", work_id="w-film", scheme="TMDB_MOVIE", raw_value="0900001",
                    normalized_value="900001", validation_state="UNCHECKED"),
    ]  # fmt: skip
    for row in bad:
        _fails(conn, "identifiers", **row)

    gtin = {"release_id": "r2", "match_key": "00000096385074", "validation_state": "VALID"}
    _insert(conn, "identifiers", **_identifier(id="e1", scheme="UPC_A", raw_value="000096385074",
            normalized_value="000096385074", **gtin))  # fmt: skip
    _fails(conn, "identifiers", **_identifier(id="e2", scheme="EAN_8", raw_value="96385074",
           normalized_value="96385074", **gtin))  # fmt: skip

    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        conn.execute("UPDATE identifiers SET raw_value = 'changed' WHERE id = 'i2'")
    conn.execute("DELETE FROM identifiers WHERE id = 'i2'")  # corrections delete and re-add
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM releases WHERE id = 'r1'")  # RESTRICT


def test_identifier_indexes(conn: sqlite3.Connection) -> None:
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert {
        "ix_identifiers_scheme_value",
        "ix_identifiers_match_key",
        "ux_identifiers_release_match_key",
        "ux_identifiers_release_scheme_value",
        "ux_identifiers_work_scheme_value",
        "ix_work_creators_work_id",
        "ux_series_groups_name_kind",
        "ix_series_members_work_id",
        "ix_release_formats_format_code",
        "ux_locations_parent_name",
        "ix_locations_parent_id",
        "ux_digital_providers_label",
    } <= names
    plan = " ".join(
        str(r[3])
        for r in conn.execute(
            "EXPLAIN QUERY PLAN SELECT id FROM identifiers WHERE match_key = '00099999000016'"
        )
    )
    assert "ix_identifiers_match_key" in plan
