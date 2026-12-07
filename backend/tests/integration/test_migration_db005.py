"""DB-005 (migration 0004): upgrade from a populated M4 database, and the DB-005 constraints.

* Sample-data preservation (domain-model §7): every DB-004 row survives the upgrade unchanged and
  the only difference is the new, empty ``activity_sessions`` table. No audit row is written and
  the search index is untouched (activity is never indexed, INV-34).
* The pre-migration snapshot (D12) covers the 0003 → 0004 step.
* Every DB-005 CHECK / UNIQUE / FK rejects bad rows and admits good ones; the fixture's sessions
  load as they are.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from sqlalchemy import Engine

from accession.db.engine import WRITE_OPTIONS, create_db_engine
from accession.db.migrations import alembic_config, current_revision, upgrade_to_head
from accession.db.session import Database
from accession.services import search_index
from tests.factory import (
    PRE_ACTIVITY_TABLES,
    load_catalog_fixture,
    load_catalog_json,
    load_db004_catalog,
)
from tests.integration.test_migration_db004 import DB002_TABLES_WITH_ORDER

DB004_TABLES_WITH_ORDER: dict[str, str] = {
    **DB002_TABLES_WITH_ORDER,
    "jobs": "id",
    "provider_cache": "provider, cache_key",
    "metadata_candidates": "id",
    "images": "id",
}


def _migrate_to(engine: Engine, revision: str) -> None:
    cfg = alembic_config()
    with engine.execution_options(**WRITE_OPTIONS).connect() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, revision)
        conn.commit()


def _rows(conn: sqlite3.Connection, table: str) -> list[dict[str, Any]]:
    conn.row_factory = sqlite3.Row
    try:
        order = DB004_TABLES_WITH_ORDER[table]
        return [dict(r) for r in conn.execute(f"SELECT * FROM {table} ORDER BY {order}")]
    finally:
        conn.row_factory = None


def _snapshot_all(path: Path) -> tuple[dict[str, list[dict[str, Any]]], list[tuple[Any, ...]]]:
    conn = sqlite3.connect(path)
    try:
        fts = conn.execute(
            "SELECT rowid, title, creators, series, releases, identifiers FROM search_index "
            "ORDER BY rowid"
        ).fetchall()
        return {t: _rows(conn, t) for t in DB004_TABLES_WITH_ORDER}, fts
    finally:
        conn.close()


@pytest.fixture
def m4_database(tmp_path: Path) -> Iterator[tuple[Path, Engine]]:
    """A database at ``db004_metadata_images`` populated with the whole pre-activity fixture."""
    path = tmp_path / "data" / "db" / "catalog.sqlite3"
    engine = create_db_engine(path)
    _migrate_to(engine, "db004_metadata_images")
    load_db004_catalog(Database(engine))
    yield path, engine
    engine.dispose()


def _without_rotated_at(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """DB-006 adds ``agent_tokens.rotated_at`` (NULL on existing rows)."""
    assert {r.get("rotated_at") for r in rows} <= {None}
    return [{k: v for k, v in r.items() if k != "rotated_at"} for r in rows]


def test_upgrade_from_m4_preserves_every_row(
    m4_database: tuple[Path, Engine], tmp_path: Path
) -> None:
    path, engine = m4_database
    assert current_revision(engine) == "db004_metadata_images"
    before, before_fts = _snapshot_all(path)
    populated = [t for t in PRE_ACTIVITY_TABLES if load_catalog_json().get(t)]
    assert populated and all(before[t] for t in populated)

    result = upgrade_to_head(engine, db_path=path, snapshot_dir=tmp_path / "backups")
    assert (result.from_revision, result.to_revision) == (
        "db004_metadata_images",
        "db006_proposals",
    )
    assert result.snapshot is not None
    assert result.snapshot.path.name.startswith("pre-migration-db004_metadata_images-")
    after, after_fts = _snapshot_all(path)
    after["agent_tokens"] = _without_rotated_at(after["agent_tokens"])
    assert after == before  # byte-for-byte identical (but DB-006's new NULL column)
    assert after_fts == before_fts
    conn = sqlite3.connect(path)
    try:
        assert conn.execute("SELECT count(*) FROM activity_sessions").fetchone() == (0,)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    finally:
        conn.close()
    with Database(engine).read() as session:
        assert search_index.find_drift(session) == []


def test_fixture_sessions_load_at_head(db: Database) -> None:
    loaded = load_catalog_fixture(db)
    assert loaded.counts["activity_sessions"] == len(load_catalog_json()["activity_sessions"])


# --------------------------------------------------------------------------- constraints


@pytest.fixture
def conn(db: Database) -> Iterator[sqlite3.Connection]:
    c = sqlite3.connect(db.engine.url.database or "", isolation_level=None)
    c.execute("PRAGMA foreign_keys=ON")
    _insert(c, "people", id="p1", display_name="Ada")
    _insert(c, "people", id="p2", display_name="Ben")
    _insert(c, "works", id="w1", type="BOOK", title="W", created_by_actor="a",
            modified_by_actor="a")  # fmt: skip
    _insert(c, "works", id="w2", type="FILM", title="F", created_by_actor="a",
            modified_by_actor="a")  # fmt: skip
    _insert(c, "releases", id="r1", created_by_actor="a", modified_by_actor="a")
    _insert(c, "release_contents", id="c1", release_id="r1", work_id="w1", sequence=1)
    _insert(c, "holdings", id="h1", release_id="r1", ownership_kind="PHYSICAL",
            created_by_actor="a", modified_by_actor="a")  # fmt: skip
    yield c
    c.close()


def _insert(conn: sqlite3.Connection, table: str, **cols: object) -> None:
    names = ", ".join(cols)
    marks = ", ".join("?" for _ in cols)
    conn.execute(f"INSERT INTO {table} ({names}) VALUES ({marks})", tuple(cols.values()))


def _session(**cols: object) -> dict[str, object]:
    return {
        "id": "s1",
        "person_id": "p1",
        "work_id": "w1",
        "activity_type": "READ",
        "state": "COMPLETED",
        "created_by_actor": "user:ada",
        "modified_by_actor": "user:ada",
        **cols,
    }


def _fails(conn: sqlite3.Connection, **cols: object) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        _insert(conn, "activity_sessions", **_session(id="bad", **cols))


def test_activity_session_defaults_and_checks(conn: sqlite3.Connection) -> None:
    _insert(conn, "activity_sessions", **_session())
    row = conn.execute("SELECT revision, created_at FROM activity_sessions").fetchone()
    assert row[0] == 1 and row[1].endswith("Z")
    _insert(conn, "activity_sessions", **_session(id="s2", started_on="2026-01-01",
                                                  completed_on="2026-01-01"))  # fmt: skip
    _insert(conn, "activity_sessions", **_session(id="s3", release_id="r1", holding_id="h1"))
    _insert(conn, "activity_sessions", **_session(id="s4", work_id="w2", activity_type="WATCH",
                                                  state="STOPPED"))  # fmt: skip
    _insert(
        conn, "activity_sessions", **_session(id="s5", external_reference_url="https://x.example/a")
    )
    for bad in (
        {"activity_type": "LISTEN"},
        {"state": "WATCHING"},  # a WATCH state on a READ session
        {"activity_type": "WATCH", "state": "PAUSED"},  # PAUSED is READ-only
        {"state": "READING", "completed_on": "2026-01-02"},  # end date on an open state
        {"started_on": "2026-02-01", "completed_on": "2026-01-01"},  # ends before it starts
        {"state": "WANT_TO_READ", "started_on": "2026-01-01"},  # planned, but started
        {"started_on": "2026/01/01"},
        {"completed_on": "yesterday"},
        {"holding_id": "h1"},  # a holding implies its release
        {"external_reference_url": "ftp://x.example"},
        {"external_reference_url": "https://" + "x" * 500},
        {"person_id": "missing"},
        {"work_id": "missing"},
        {"release_id": "missing"},
        {"revision": 0},
    ):
        _fails(conn, **bad)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM people WHERE id = 'p1'")  # RESTRICT


def test_at_most_one_open_session_per_person_and_work(conn: sqlite3.Connection) -> None:
    _insert(conn, "activity_sessions", **_session(id="a", state="READING"))
    _fails(conn, state="PAUSED")  # a second open session (INV-31)
    _fails(conn, state="WANT_TO_READ")
    _insert(conn, "activity_sessions", **_session(id="b", state="COMPLETED"))  # history is fine
    _insert(conn, "activity_sessions", **_session(id="c", person_id="p2", state="READING"))
    conn.execute("UPDATE activity_sessions SET state = 'COMPLETED' WHERE id = 'a'")
    _insert(conn, "activity_sessions", **_session(id="d", state="READING"))  # the reread
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert {
        "ux_activity_sessions_open",
        "ix_activity_sessions_person_work",
        "ix_activity_sessions_person_state",
        "ix_activity_sessions_person_completed",
        "ix_activity_sessions_work_id",
    } <= names
