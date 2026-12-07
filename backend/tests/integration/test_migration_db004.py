"""DB-004 (migration 0003): upgrade from a populated M2/M3 database, and the DB-004 constraints.

* Sample-data preservation (domain-model §7): every DB-002 row survives the upgrade unchanged;
  the only differences are the two new ``field_provenance`` columns (NULL) and the four new,
  empty tables. No audit row is written and the search index is untouched.
* The pre-migration snapshot (D12) covers the 0002 → 0004 step.
* Every DB-004 CHECK / UNIQUE / FK rejects bad rows and admits good ones.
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
from accession.db.migrations import alembic_config, current_revision, upgrade_to_head
from accession.db.session import Database
from accession.services import search_index
from tests.factory import PRE_ACTIVITY_TABLES, load_catalog_json, load_db002_catalog

#: Every table present at db002_catalog, with a deterministic order.
DB002_TABLES_WITH_ORDER: dict[str, str] = {
    "work_types": "code",
    "people": "id",
    "users": "id",
    "user_person_access": "user_id, person_id",
    "user_sessions": "session_hash",
    "agent_tokens": "id",
    "agent_token_person_access": "token_id, person_id",
    "app_settings": "key",
    "works": "id",
    "work_creators": "id",
    "series_groups": "id",
    "series_members": "id",
    "media_formats": "code",
    "releases": "id",
    "release_contents": "id",
    "release_formats": "id",
    "release_season_coverage": "id",
    "identifiers": "id",
    "locations": "id",
    "digital_providers": "id",
    "holdings": "id",
    "audit_events": "seq",
    "idempotency_records": "id",
    "search_docs": "doc_rowid",
}
DB004_TABLES = ("jobs", "provider_cache", "metadata_candidates", "images")
NOW = "2026-11-07T10:00:00.000Z"
SHA = "a" * 64


def _migrate_to(engine: Engine, revision: str) -> None:
    cfg = alembic_config()
    with engine.execution_options(**WRITE_OPTIONS).connect() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, revision)
        conn.commit()


def _rows(conn: sqlite3.Connection, table: str) -> list[dict[str, Any]]:
    conn.row_factory = sqlite3.Row
    try:
        order = DB002_TABLES_WITH_ORDER[table]
        return [dict(r) for r in conn.execute(f"SELECT * FROM {table} ORDER BY {order}")]
    finally:
        conn.row_factory = None


def _search_rows(conn: sqlite3.Connection) -> list[tuple[Any, ...]]:
    return conn.execute(
        "SELECT rowid, title, creators, series, releases, identifiers FROM search_index "
        "ORDER BY rowid"
    ).fetchall()


def _m3_extras(db: Database) -> None:
    """Rows the fixture lacks but a real M3 database has: sessions, settings, audit, idempotency."""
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
                "VALUES ('providers.openlibrary.enabled', 'true', 'user:ada')"
            )
        )
        session.execute(
            text(
                "INSERT INTO audit_events (id, command_id, actor_kind, actor_id, actor_label, "
                "action, entity_type, entity_id, summary) VALUES ('a-m3', 'c-m3', 'user', :u, "
                "'user:ada', 'holding.created', 'holding', 'h', 'M3 audit row')"
            ),
            {"u": user_id},
        )
        session.execute(
            text(
                "INSERT INTO idempotency_records (id, actor_kind, actor_id, operation, "
                "key_sha256, request_fingerprint, response_status, response_body, expires_at) "
                "VALUES ('i-m3', 'user', :u, 'POST /api/v1/intake/commit', 'k', 'f', 201, '{}', "
                ":n)"
            ),
            {"u": user_id, "n": NOW},
        )


@pytest.fixture
def m3_database(tmp_path: Path) -> Iterator[tuple[Path, Engine]]:
    """A database at ``db002_catalog`` populated like a real M3 install (the whole fixture)."""
    path = tmp_path / "data" / "db" / "catalog.sqlite3"
    engine = create_db_engine(path)
    _migrate_to(engine, "db002_catalog")
    db = Database(engine)
    load_db002_catalog(db)
    _m3_extras(db)
    yield path, engine
    engine.dispose()


def _snapshot_all(path: Path) -> tuple[dict[str, list[dict[str, Any]]], list[tuple[Any, ...]]]:
    conn = sqlite3.connect(path)
    try:
        return {t: _rows(conn, t) for t in DB002_TABLES_WITH_ORDER}, _search_rows(conn)
    finally:
        conn.close()


def _without_rotated_at(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """DB-006 adds ``agent_tokens.rotated_at`` (NULL on existing rows)."""
    assert {r.get("rotated_at") for r in rows} <= {None}
    return [{k: v for k, v in r.items() if k != "rotated_at"} for r in rows]


def test_upgrade_from_m3_preserves_every_row(
    m3_database: tuple[Path, Engine], tmp_path: Path
) -> None:
    path, engine = m3_database
    assert current_revision(engine) == "db002_catalog"
    before, before_fts = _snapshot_all(path)
    populated = [t for t in PRE_ACTIVITY_TABLES if load_catalog_json().get(t)]
    assert populated and all(before[t] for t in populated)  # really populated

    result = upgrade_to_head(engine, db_path=path, snapshot_dir=tmp_path / "backups")
    # Head is now DB-005, which adds only an empty table (test_migration_db005).
    assert (result.from_revision, result.to_revision) == ("db002_catalog", "db006_proposals")
    after, after_fts = _snapshot_all(path)
    after["agent_tokens"] = _without_rotated_at(after["agent_tokens"])

    for table, rows in before.items():
        if table in ("works", "releases"):
            # Every value kept; the new column is NULL ("no provenance recorded").
            stripped = [
                {k: v for k, v in r.items() if k != "field_provenance"} for r in after[table]
            ]
            assert stripped == rows, table
            assert {r["field_provenance"] for r in after[table]} == {None}
        else:
            assert after[table] == rows, table  # byte-for-byte identical
    assert after_fts == before_fts  # no reindex: the FTS document reads no DB-004 table

    conn = sqlite3.connect(path)
    try:
        for table in DB004_TABLES:
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,), table
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    finally:
        conn.close()
    db = Database(engine)
    with db.read() as session:
        assert search_index.find_drift(session) == []


def test_pre_migration_snapshot_covers_0002_to_0004(
    m3_database: tuple[Path, Engine], tmp_path: Path
) -> None:
    path, engine = m3_database
    before, _ = _snapshot_all(path)
    result = upgrade_to_head(engine, db_path=path, snapshot_dir=tmp_path / "backups")
    assert result.snapshot is not None
    assert result.snapshot.path.name.startswith("pre-migration-db002_catalog-")
    snap = sqlite3.connect(result.snapshot.path)
    try:
        assert snap.execute("SELECT version_num FROM alembic_version").fetchall() == [
            ("db002_catalog",)
        ]
        tables = {r[0] for r in snap.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert not (set(DB004_TABLES) & tables)
        scrubbed = {"user_sessions", "idempotency_records"}  # never in snapshots (ADR-0007 §4)
        for table in DB002_TABLES_WITH_ORDER:
            assert _rows(snap, table) == ([] if table in scrubbed else before[table]), table
    finally:
        snap.close()


# --------------------------------------------------------------------------- DB-004 constraints


@pytest.fixture
def conn(db: Database) -> Iterator[sqlite3.Connection]:
    c = sqlite3.connect(db.engine.url.database or "", isolation_level=None)
    c.execute("PRAGMA foreign_keys=ON")
    _base(c)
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
    _insert(conn, "works", id="w1", type="BOOK", title="W", created_by_actor="a",
            modified_by_actor="a")  # fmt: skip
    _insert(conn, "releases", id="r1", created_by_actor="a", modified_by_actor="a")
    _insert(conn, "release_contents", id="c1", release_id="r1", work_id="w1", sequence=1)
    _insert(conn, "holdings", id="h1", release_id="r1", ownership_kind="PHYSICAL",
            created_by_actor="a", modified_by_actor="a")  # fmt: skip


def _job(**cols: object) -> dict[str, object]:
    return {
        "id": "j1",
        "type": "METADATA_FETCH",
        "payload": '{"work_id": "w1"}',
        "actor_kind": "user",
        "actor_id": "u1",
        "actor_label": "user:ada",
        **cols,
    }


def test_jobs_defaults_and_checks(conn: sqlite3.Connection) -> None:
    _insert(conn, "jobs", **_job())
    row = conn.execute("SELECT state, attempts, max_attempts, run_after FROM jobs").fetchone()
    assert row[:3] == ("PENDING", 0, 5) and row[3].endswith("Z")
    for bad in (
        {"type": "SEND_EMAIL"},
        {"state": "DONE"},
        {"payload": "[]"},  # an object, not an array
        {"payload": "not json"},
        {"actor_kind": "robot"},
        {"state": "RUNNING"},  # RUNNING needs a lease
        {"attempts": 6},  # attempts <= max_attempts
        {"attempts": -1},
        {"max_attempts": 0},
        {"last_error": "x" * 2001},
        {"result": "[1]"},
        {"dedupe_key": ""},
    ):
        _fails(conn, "jobs", **_job(id="j-bad", **bad))
    _insert(conn, "jobs", **_job(id="j2", state="RUNNING", lease_expires_at=NOW, attempts=1))
    _insert(conn, "jobs", **_job(id="j3", state="SUCCEEDED", result='{"ok": true}'))


def test_jobs_dedupe_is_unique_only_while_active(conn: sqlite3.Connection) -> None:
    _insert(conn, "jobs", **_job(id="a", dedupe_key="work:w1"))
    _fails(conn, "jobs", **_job(id="b", dedupe_key="work:w1"))  # PENDING twice
    _fails(conn, "jobs", **_job(id="b", dedupe_key="work:w1", state="RUNNING",
                                lease_expires_at=NOW))  # fmt: skip
    _insert(conn, "jobs", **_job(id="c", dedupe_key="work:w1", type="IMAGE_VARIANTS"))  # other type
    conn.execute("UPDATE jobs SET state = 'SUCCEEDED' WHERE id = 'a'")
    _insert(conn, "jobs", **_job(id="d", dedupe_key="work:w1"))  # the old one is finished
    _insert(conn, "jobs", **_job(id="e"))  # NULL keys never collide
    _insert(conn, "jobs", **_job(id="f"))
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert {"ux_jobs_active_dedupe", "ix_jobs_state_run_after"} <= names


def _cache(**cols: object) -> dict[str, object]:
    return {
        "provider": "openlibrary",
        "cache_key": "isbn:9780000000019",
        "outcome": "FOUND",
        "payload": '{"title": "x"}',
        "payload_sha256": SHA,
        "fetched_at": NOW,
        "expires_at": NOW,
        **cols,
    }


def test_provider_cache_checks(conn: sqlite3.Connection) -> None:
    _insert(conn, "provider_cache", **_cache())
    _fails(conn, "provider_cache", **_cache())  # PK (provider, cache_key)
    _insert(conn, "provider_cache", **_cache(provider="tmdb"))
    negative = {"outcome": "NOT_FOUND", "payload": None, "payload_sha256": None}
    _insert(conn, "provider_cache", **_cache(cache_key="isbn:1", http_status=404, **negative))
    for bad in (
        {"outcome": "MAYBE"},
        {"payload": "nope"},
        {"payload_sha256": None},  # payload and hash go together
        {"payload": None},
        {"payload_sha256": "A" * 64},
        {"http_status": 99},
        {"payload": json.dumps({"x": "y" * (256 * 1024)})},  # > 256 KiB
    ):
        _fails(conn, "provider_cache", **_cache(cache_key="k-bad", **bad))


def _candidate(**cols: object) -> dict[str, object]:
    return {
        "id": "m1",
        "source_kind": "PROVIDER",
        "provider": "openlibrary",
        "candidate_kind": "WORK",
        "suggested": '{"work.title": {"value": "W"}}',
        "confidence_category": "PROBABLE_WORK",
        "provenance": '{"retrieved_at": "2026-11-07T10:00:00.000Z"}',
        "expires_at": NOW,
        "created_by_actor": "user:ada",
        **cols,
    }


def test_metadata_candidate_checks(conn: sqlite3.Connection) -> None:
    _insert(conn, "jobs", **_job())
    _insert(conn, "metadata_candidates", **_candidate(matched_work_id="w1", job_id="j1",
                                                      lookup_scheme="ISBN_13",
                                                      lookup_value="9780000000019"))  # fmt: skip
    row = conn.execute("SELECT status FROM metadata_candidates").fetchone()
    assert row == ("OPEN",)
    decided = {"status": "ACCEPTED", "decided_at": NOW, "decided_by_actor": "user:ada"}
    _insert(conn, "metadata_candidates", **_candidate(id="m2", **decided))
    _insert(conn, "metadata_candidates", **_candidate(id="m3", status="EXPIRED"))
    _insert(conn, "metadata_candidates", **_candidate(id="m4", source_kind="AI",
                                                      provider="ai:local"))  # fmt: skip
    for bad in (
        {"source_kind": "SCRAPER"},
        {"candidate_kind": "HOLDING"},
        {"confidence_category": "HIGH"},
        {"status": "MAYBE"},
        {"suggested": "[]"},
        {"provenance": "x"},
        {"lookup_scheme": "ISBN_13"},  # scheme and value together
        {"lookup_value": "123"},
        {"lookup_scheme": "BARCODE", "lookup_value": "1"},
        {"matched_work_id": "missing"},
        {"matched_release_id": "missing"},
        {"job_id": "missing"},
        {"status": "DECLINED"},  # decided needs decided_at/by
        {"decided_at": NOW},  # decided pair only for ACCEPTED/DECLINED
        {"status": "ACCEPTED", "decided_at": NOW},
        {"source_kind": "AI"},  # an AI candidate's provider is ai:<adapter>
        {"provider": "ai:local"},
    ):
        _fails(conn, "metadata_candidates", **_candidate(id="m-bad", **bad))
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert {"ix_metadata_candidates_lookup", "ix_metadata_candidates_status_expires"} <= names
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM works WHERE id = 'w1'")  # RESTRICT


def _image(**cols: object) -> dict[str, object]:
    return {
        "id": "i1",
        "work_id": "w1",
        "role": "COVER",
        "storage_key": "originals/i1/aaaaaaaa.webp",
        "mime_type": "image/webp",
        "width": 1200,
        "height": 1800,
        "byte_size": 12345,
        "sha256": SHA,
        "source": "USER_UPLOAD",
        "created_by_actor": "user:ada",
        **cols,
    }


def test_image_checks(conn: sqlite3.Connection) -> None:
    _insert(conn, "images", **_image(is_primary=1))
    row = conn.execute("SELECT variants, is_primary, position FROM images").fetchone()
    assert row == ("[]", 1, 0)
    _insert(conn, "images", **_image(id="i2", storage_key="originals/i2/b.webp"))  # not primary
    _fails(conn, "images", **_image(id="i3", storage_key="originals/i3/c.webp", is_primary=1))
    _insert(conn, "images", **_image(id="i4", work_id=None, release_id="r1", is_primary=1,
                                     storage_key="originals/i4/d.webp"))  # fmt: skip
    _insert(conn, "images", **_image(id="i5", work_id=None, holding_id="h1", is_primary=1,
                                     storage_key="originals/i5/e.webp"))  # fmt: skip
    _insert(conn, "images", **_image(id="i6", storage_key="originals/i6/f.jpg", source="PROVIDER",
                                     provider="openlibrary", attribution="Open Library",
                                     source_url="https://covers.openlibrary.org/b/id/1-L.jpg",
                                     mime_type="image/jpeg"))  # fmt: skip
    for bad in (
        {"work_id": None},  # no owner
        {"release_id": "r1"},  # two owners
        {"role": "FRONT"},
        {"storage_key": "originals/i1/aaaaaaaa.webp"},  # UNIQUE
        {"storage_key": "/etc/passwd"},
        {"storage_key": "originals/../../x"},
        {"storage_key": "originals\\x"},
        {"mime_type": "image/heic"},  # masters are re-encoded
        {"width": 0},
        {"height": -1},
        {"byte_size": 0},
        {"sha256": "abc"},
        {"variants": "{}"},
        {"source": "SCRAPED"},
        {"source": "PROVIDER"},  # provider images need attribution and provider
        {"source": "PROVIDER", "attribution": "x"},
        {"source_url": "http://insecure.example/x.jpg"},
        {"is_primary": 2},
        {"position": -1},
        {"holding_id": "missing", "work_id": None},
    ):
        _fails(
            conn,
            "images",
            **_image(**{"id": "i-bad", "storage_key": "originals/bad/z.webp", **bad}),
        )
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert {
        "ix_images_work_id",
        "ix_images_release_id",
        "ix_images_holding_id",
        "ux_images_primary_work",
        "ux_images_primary_release",
        "ux_images_primary_holding",
    } <= names


def test_field_provenance_is_a_json_object(conn: sqlite3.Connection) -> None:
    value = json.dumps({"title": {"source": "MANUAL_ENTRY", "user_confirmed": True}})
    conn.execute("UPDATE works SET field_provenance = ? WHERE id = 'w1'", (value,))
    conn.execute("UPDATE releases SET field_provenance = ? WHERE id = 'r1'", (value,))
    for table, key in (("works", "w1"), ("releases", "r1")):
        for bad in ("[]", "not json", '"text"'):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(f"UPDATE {table} SET field_provenance = ? WHERE id = ?", (bad, key))
