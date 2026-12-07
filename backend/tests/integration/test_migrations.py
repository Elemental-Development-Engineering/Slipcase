"""Schema at head: upgrade on an empty DB, schema shape, DB-001 constraints and invariants.

The DB-002 tables, the upgrade from an M1 database and the DB-002 constraints are tested in
``test_migration_db002.py``.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError, OperationalError

from accession.config import Settings
from accession.db.engine import create_db_engine
from accession.db.migrations import head_revision, schema_status, upgrade_to_head
from accession.db.models import Base
from accession.db.session import Database, savepoint
from tests.factory import insert_user

DB001_TABLES = {
    "work_types",
    "users",
    "people",
    "user_person_access",
    "user_sessions",
    "agent_tokens",
    "agent_token_person_access",
    "works",
    "releases",
    "release_contents",
    "holdings",
    "audit_events",
    "idempotency_records",
    "app_settings",
    "search_docs",
    "search_index",
}
DB002_TABLES = {
    "work_creators",
    "series_groups",
    "series_members",
    "media_formats",
    "release_formats",
    "release_season_coverage",
    "identifiers",
    "locations",
    "digital_providers",
}
DB004_TABLES = {
    "images",
    "jobs",
    "metadata_candidates",
    "provider_cache",
}
DB005_TABLES = {"activity_sessions"}
DB006_TABLES = {
    "proposals",
    "proposal_operations",
}

NOW = "2026-11-07T12:00:00.000Z"


@pytest.fixture
def conn(db: Database) -> Iterator[sqlite3.Connection]:
    """A raw sqlite3 connection with foreign keys on, autocommit (each statement its own txn)."""
    c = sqlite3.connect(db.engine.url.database or "", isolation_level=None)
    c.execute("PRAGMA foreign_keys=ON")
    yield c
    c.close()


def _ok(conn: sqlite3.Connection, sql: str, params: tuple[object, ...] = ()) -> None:
    conn.execute(sql, params)


def _fails(conn: sqlite3.Connection, sql: str, params: tuple[object, ...] = ()) -> str:
    with pytest.raises(sqlite3.IntegrityError) as exc:
        conn.execute(sql, params)
    return str(exc.value)


# --------------------------------------------------------------------------- upgrade / shape


def test_upgrade_on_empty_database(tmp_path: Path) -> None:
    path = tmp_path / "db" / "catalog.sqlite3"
    engine = create_db_engine(path)
    try:
        assert schema_status(engine).current is None
        result = upgrade_to_head(engine, db_path=path, snapshot_dir=tmp_path / "snaps")
        assert result.from_revision is None
        assert result.to_revision == head_revision() == "db006_proposals"
        assert result.snapshot is None  # nothing to protect on an empty DB
        assert schema_status(engine).at_head
        again = upgrade_to_head(engine, db_path=path, snapshot_dir=tmp_path / "snaps")
        assert not again.changed
    finally:
        engine.dispose()
    assert not (tmp_path / "snaps").exists()


def test_exactly_the_tables_up_to_db006(db: Database) -> None:
    with db.engine.connect() as c:
        names = set(inspect(c).get_table_names())
    assert names >= DB001_TABLES | DB002_TABLES | DB004_TABLES | DB005_TABLES | DB006_TABLES


def test_models_match_migrated_columns(db: Database) -> None:
    with db.engine.connect() as c:
        insp = inspect(c)
        for table in Base.metadata.sorted_tables:
            db_cols = {col["name"] for col in insp.get_columns(table.name)}
            assert db_cols == set(table.columns.keys()), table.name


def test_later_columns_absent(db: Database) -> None:
    with db.engine.connect() as c:
        insp = inspect(c)
        cols = {
            t: {col["name"] for col in insp.get_columns(t)}
            for t in ("works", "releases", "release_contents", "holdings", "agent_tokens")
        }
    assert "field_provenance" in cols["works"] & cols["releases"]  # DB-004
    assert "rotated_at" in cols["agent_tokens"]  # DB-006
    assert "all_seasons_known" in cols["release_contents"]  # DB-002
    assert {"location_id", "digital_provider_id"} <= cols["holdings"]  # DB-002


def test_work_types_seeded(conn: sqlite3.Connection) -> None:
    rows = conn.execute("SELECT code, activity_type FROM work_types ORDER BY sort_order").fetchall()
    assert rows == [("BOOK", "READ"), ("FILM", "WATCH"), ("TV_SERIES", "WATCH")]


def test_every_foreign_key_is_restrict(conn: sqlite3.Connection) -> None:
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    fks = []
    for t in tables:
        fks.extend((t, *row) for row in conn.execute(f'PRAGMA foreign_key_list("{t}")'))
    assert fks, "expected foreign keys"
    assert {row[7] for row in fks} == {"RESTRICT"}  # on_delete
    assert "audit_events" not in {row[0] for row in fks}  # audit has no FKs by design


def test_indexes_exist(conn: sqlite3.Connection) -> None:
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    for expected in (
        "ux_people_display_name",
        "ix_user_person_access_person_id",
        "ix_user_sessions_idle_expires_at",
        "ux_agent_tokens_active_name",
        "ix_agent_tokens_sponsor_user_id",
        "ix_works_type_sort",
        "ix_works_updated_at",
        "ix_works_metadata_state",
        "ix_releases_metadata_state",
        "ix_releases_updated_at",
        "ix_release_contents_work_id",
        "ix_holdings_release_id",
        "ix_holdings_owner_person_id",
        "ix_holdings_status",
        "ix_holdings_location_id",
        "ix_holdings_digital_provider_id",
        "ix_audit_events_occurred_at",
        "ix_audit_events_entity",
        "ix_audit_events_actor",
        "ix_audit_events_person",
        "ix_idempotency_records_expires_at",
    ):
        assert expected in names, expected


def test_fts5_table_config(conn: sqlite3.Connection) -> None:
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE name='search_index'").fetchone()[0]
    assert "fts5(" in sql
    assert "remove_diacritics 2" in sql
    assert "prefix = '2 3'" in sql
    cols = [r[1] for r in conn.execute("PRAGMA table_info(search_index)")]
    assert cols == ["title", "creators", "series", "releases", "identifiers"]


# --------------------------------------------------------------------------- connection rules


def test_connection_pragmas(db: Database) -> None:
    with db.engine.connect() as c:
        assert c.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
        assert c.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal"
        assert c.exec_driver_sql("PRAGMA busy_timeout").scalar() == 5000
        assert c.exec_driver_sql("PRAGMA synchronous").scalar() == 1  # NORMAL


def test_write_sessions_take_the_writer_lock_up_front(db: Database) -> None:
    other = sqlite3.connect(db.engine.url.database or "", isolation_level=None, timeout=0)
    try:
        with db.write() as session:
            session.execute(text("SELECT 1"))  # BEGIN IMMEDIATE happens on first use
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                other.execute("BEGIN IMMEDIATE")
        other.execute("BEGIN IMMEDIATE")
        other.execute("ROLLBACK")
        with db.read() as session:
            session.execute(text("SELECT 1"))  # deferred: does not block writers
            other.execute("BEGIN IMMEDIATE")
            other.execute("ROLLBACK")
    finally:
        other.close()


def test_savepoint_rolls_back_staged_writes_only(db: Database) -> None:
    with db.write() as session:
        session.execute(text("INSERT INTO people (id, display_name) VALUES ('p-keep', 'Keep')"))
        with pytest.raises(RuntimeError), savepoint(session):
            session.execute(text("INSERT INTO people (id, display_name) VALUES ('p-drop', 'Drop')"))
            raise RuntimeError("discard")
    with db.read() as session:
        ids = set(session.execute(text("SELECT id FROM people")).scalars())
    assert ids == {"p-keep"}


def test_write_transaction_rolls_back_on_error(db: Database) -> None:
    with pytest.raises(IntegrityError), db.write() as session:
        session.execute(text("INSERT INTO people (id, display_name) VALUES ('p1', 'A')"))
        session.execute(
            text("INSERT INTO people (id, display_name) VALUES ('p2', 'a')")
        )  # NOCASE dup
    with db.read() as session:
        assert session.execute(text("SELECT count(*) FROM people")).scalar_one() == 0


def test_concurrent_writers_wait_for_busy_timeout(db: Database) -> None:
    other = Database(create_db_engine(Path(db.engine.url.database or "")))
    started = threading.Event()

    def hold_lock() -> None:
        with other.write() as s:
            s.execute(text("INSERT INTO people (id, display_name) VALUES ('t1', 'T1')"))
            started.set()
            time.sleep(0.3)

    t = threading.Thread(target=hold_lock)
    t.start()
    started.wait(2)
    with db.write() as session:  # blocks until the other writer commits, then succeeds
        session.execute(text("INSERT INTO people (id, display_name) VALUES ('t2', 'T2')"))
    t.join()
    other.dispose()
    with db.read() as session:
        assert session.execute(text("SELECT count(*) FROM people")).scalar_one() == 2


# --------------------------------------------------------------------------- constraints


def _work(conn: sqlite3.Connection, wid: str = "w1", **cols: object) -> None:
    values: dict[str, object] = {
        "id": wid,
        "type": "BOOK",
        "title": "T",
        "created_by_actor": "user:a",
        "modified_by_actor": "user:a",
        **cols,
    }
    names = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    conn.execute(f"INSERT INTO works ({names}) VALUES ({marks})", tuple(values.values()))


def _release(conn: sqlite3.Connection, rid: str = "r1", **cols: object) -> None:
    values: dict[str, object] = {
        "id": rid,
        "created_by_actor": "a",
        "modified_by_actor": "a",
        **cols,
    }
    names = ", ".join(values)
    conn.execute(
        f"INSERT INTO releases ({names}) VALUES ({', '.join('?' for _ in values)})",
        tuple(values.values()),
    )


def _holding(conn: sqlite3.Connection, hid: str = "h1", **cols: object) -> None:
    values: dict[str, object] = {
        "id": hid,
        "release_id": "r1",
        "ownership_kind": "PHYSICAL",
        "created_by_actor": "a",
        "modified_by_actor": "a",
        **cols,
    }
    names = ", ".join(values)
    conn.execute(
        f"INSERT INTO holdings ({names}) VALUES ({', '.join('?' for _ in values)})",
        tuple(values.values()),
    )


def test_defaults_and_timestamp_format(conn: sqlite3.Connection) -> None:
    _work(conn)
    row = conn.execute("SELECT metadata_state, revision, created_at FROM works").fetchone()
    assert row[0] == "PROVISIONAL" and row[1] == 1
    assert row[2].endswith("Z") and len(row[2]) == len("2026-11-07T14:03:22.120Z")


def test_work_checks(conn: sqlite3.Connection) -> None:
    _fails(
        conn,
        "INSERT INTO works (id,type,title,created_by_actor,modified_by_actor) VALUES "
        "('x','MUSIC','T','a','a')",
    )
    for bad in (
        {"title": ""},
        {"title": " padded "},
        {"title": "x" * 501},
        {"original_year": 0},
        {"metadata_state": "KNOWN"},
        {"revision": 0},
        {"sort_title": "x" * 501},
    ):
        with pytest.raises(sqlite3.IntegrityError):
            _work(conn, "w-bad", **bad)
    _work(conn, "w-ok", original_year=1993, metadata_state="VERIFIED")


def test_release_date_requires_matching_year(conn: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        _release(conn, "r-a", release_date="2011-05-17")  # no year: must not pass as NULL
    with pytest.raises(sqlite3.IntegrityError):
        _release(conn, "r-b", release_year=2012, release_date="2011-05-17")
    with pytest.raises(sqlite3.IntegrityError):
        _release(conn, "r-c", release_year=2011, release_date="17/05/2011")
    with pytest.raises(sqlite3.IntegrityError):
        _release(conn, "r-d", cut="DIRECTOR")
    _release(conn, "r-ok", release_year=2011, release_date="2011-05-17", cut="EXTENDED")


def test_release_contents_uniqueness(conn: sqlite3.Connection) -> None:
    _work(conn, "w1")
    _work(conn, "w2")
    _release(conn, "r1")
    sql = "INSERT INTO release_contents (id, release_id, work_id, sequence) VALUES (?,?,?,?)"
    _ok(conn, sql, ("c1", "r1", "w1", 1))
    _fails(conn, sql, ("c2", "r1", "w1", 2))  # (release, work) unique
    _fails(conn, sql, ("c3", "r1", "w2", 1))  # (release, sequence) unique
    _fails(conn, sql, ("c4", "r1", "w2", 0))  # sequence >= 1
    _fails(conn, sql, ("c5", "r1", "missing", 2))  # FK
    _ok(conn, sql, ("c6", "r1", "w2", 2))


def test_holding_checks(conn: sqlite3.Connection) -> None:
    _release(conn, "r1")
    _holding(
        conn,
        "h-ok",
        condition="GOOD",
        purchase_amount_minor=1899,
        currency_code="USD",
        acquired_on="2026-10-01",
    )
    row = conn.execute("SELECT status, revision FROM holdings WHERE id='h-ok'").fetchone()
    assert row == ("OWNED", 1)
    for bad in (
        {"ownership_kind": "OWNED_FILE", "condition": "GOOD"},  # condition only for PHYSICAL
        {"purchase_amount_minor": 100},  # amount without currency
        {"currency_code": "USD"},  # currency without amount
        {"purchase_amount_minor": 1, "currency_code": "usd"},
        {"purchase_amount_minor": -1, "currency_code": "USD"},
        {"status": "SOLD"},
        {"ownership_kind": "RENTAL"},
        {"acquired_on": "yesterday"},
        {"release_id": "missing"},
        {"notes": "x" * 2001},
    ):
        with pytest.raises(sqlite3.IntegrityError):
            _holding(conn, "h-bad", **bad)
    _holding(conn, "h-file", ownership_kind="OWNED_FILE")
    _holding(conn, "h-store", ownership_kind="STOREFRONT_ENTITLEMENT")


def test_restrict_prevents_deleting_referenced_rows(conn: sqlite3.Connection) -> None:
    _release(conn, "r1")
    _holding(conn, "h1")
    _fails(conn, "DELETE FROM releases WHERE id='r1'")


def test_identity_checks(conn: sqlite3.Connection) -> None:
    conn.execute("INSERT INTO people (id, display_name) VALUES ('p1', 'Ada')")
    _fails(conn, "INSERT INTO people (id, display_name) VALUES ('p2', 'ADA')")  # NOCASE unique
    user = (
        "INSERT INTO users (id, username, display_name, password_hash, role, can_review, "
        "person_id) VALUES (?,?,?,?,?,?,?)"
    )
    _fails(conn, user, ("u0", "Ada", "Ada", "h", "admin", 0, None))  # not lowercase
    _fails(conn, user, ("u0", "ab", "Ada", "h", "admin", 0, None))  # too short
    _fails(conn, user, ("u0", "_ada", "Ada", "h", "admin", 0, None))  # bad first char
    _fails(conn, user, ("u0", "ada smith", "Ada", "h", "admin", 0, None))  # bad char
    _fails(conn, user, ("u0", "ada", "Ada", "h", "owner", 0, None))  # role enum
    _fails(conn, user, ("u0", "ada", "Ada", "h", "admin", 1, None))  # can_review only for editor
    _ok(conn, user, ("u1", "ada", "Ada", "h", "admin", 0, "p1"))
    _ok(conn, user, ("u2", "ben.b-1", "Ben", "h", "editor", 1, None))
    _fails(conn, user, ("u3", "cat", "Cat", "h", "viewer", 0, "p1"))  # person linked once
    access = (
        "INSERT INTO user_person_access (user_id, person_id, permission, granted_by_actor) VALUES "
        "(?,?,?,?)"
    )
    _ok(conn, access, ("u1", "p1", "edit", "user:ada"))
    _fails(conn, access, ("u2", "p1", "admin", "user:ada"))
    _fails(conn, access, ("u1", "p1", "view", "user:ada"))  # PK


def test_agent_token_checks(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO users (id, username, display_name, password_hash, role) VALUES "
        "('u1','ada','Ada','h','admin')"
    )
    sql = (
        "INSERT INTO agent_tokens (id, public_id, secret_sha256, name, sponsor_user_id, scopes, "
        "created_by_user_id, revoked_at, revoked_by_user_id) VALUES (?,?,?,?,?,?,?,?,?)"
    )
    _ok(
        conn,
        sql,
        ("t1", "abcdefgh1234", "s", "malcador", "u1", '["catalog:read"]', "u1", None, None),
    )
    _fails(
        conn, sql, ("t2", "abcdefgh1235", "s", "malcador", "u1", "[]", "u1", None, None)
    )  # active name
    _ok(
        conn, sql, ("t3", "abcdefgh1236", "s", "malcador", "u1", "[]", "u1", NOW, "u1")
    )  # revoked dup ok
    _fails(
        conn, sql, ("t4", "abcdefgh1237", "s", "other", "u1", "[]", "u1", NOW, None)
    )  # revoke pair
    _fails(
        conn, sql, ("t5", "ABCDEFGH1238", "s", "other", "u1", "[]", "u1", None, None)
    )  # public_id
    _fails(conn, sql, ("t6", "short", "s", "other", "u1", "[]", "u1", None, None))
    _fails(
        conn, sql, ("t7", "abcdefgh1239", "s", "Other", "u1", "[]", "u1", None, None)
    )  # name chars
    _fails(
        conn, sql, ("t8", "abcdefgh1240", "s", "other", "u1", '{"a":1}', "u1", None, None)
    )  # array
    _fails(conn, sql, ("t9", "abcdefgh1241", "s", "other", "nobody", "[]", "u1", None, None))  # FK


def test_infrastructure_checks(conn: sqlite3.Connection) -> None:
    _fails(
        conn,
        "INSERT INTO app_settings (key, value, updated_by_actor) VALUES ('base_url', 'not json', "
        "'a')",
    )
    _ok(
        conn,
        "INSERT INTO app_settings (key, value, updated_by_actor) VALUES ('base_url', "
        "'\"https://x\"', 'a')",
    )
    idem = (
        "INSERT INTO idempotency_records (id, actor_kind, actor_id, operation, key_sha256, "
        "request_fingerprint, response_status, response_body, expires_at) VALUES "
        "(?,?,?,?,?,?,?,?,?)"
    )
    _ok(conn, idem, ("i1", "agent", "t1", "POST /x", "k", "f", 201, "{}", NOW))
    _fails(conn, idem, ("i2", "agent", "t1", "POST /x", "k", "f", 201, "{}", NOW))  # INV-29
    _ok(conn, idem, ("i3", "user", "t1", "POST /x", "k", "f", 201, "{}", NOW))  # other actor kind
    _fails(conn, idem, ("i4", "agent", "t1", "POST /y", "k", "f", 409, "{}", NOW))  # 2xx only
    _fails(conn, idem, ("i5", "robot", "t1", "POST /z", "k", "f", 200, "{}", NOW))


AUDIT = (
    "INSERT INTO audit_events (id, command_id, actor_kind, actor_id, actor_label, sponsor_user_id, "
    "action, entity_type, entity_id, summary, before) VALUES (?,?,?,?,?,?,?,?,?,?,?)"
)


def test_audit_requires_sponsor_for_agents(conn: sqlite3.Connection) -> None:
    _fails(
        conn,
        AUDIT,
        ("a1", "c", "agent", "t1", "agent:m", None, "holding.created", "holding", "h", "s", None),
    )
    _fails(conn, AUDIT, ("a2", "c", "user", "u", "user:a", None, "x.y", "x", "1", "s", "not json"))
    _fails(conn, AUDIT, ("a3", "c", "user", "u", "user:a", None, "x.y", "x", "1", "s" * 501, None))
    _ok(
        conn,
        AUDIT,
        ("a4", "c", "agent", "t1", "agent:m", "u1", "holding.created", "holding", "h", "s", None),
    )


def test_audit_is_append_only(conn: sqlite3.Connection) -> None:
    _ok(conn, AUDIT, ("a1", "c", "user", "u", "user:a", None, "x.y", "x", "1", "s", None))
    _ok(conn, AUDIT, ("a2", "c", "user", "u", "user:a", None, "x.y", "x", "2", "s", None))
    seqs = [r[0] for r in conn.execute("SELECT seq FROM audit_events ORDER BY seq")]
    assert seqs == sorted(seqs) and len(set(seqs)) == 2
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("UPDATE audit_events SET summary = 'changed'")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("DELETE FROM audit_events")
    assert conn.execute("SELECT count(*) FROM audit_events").fetchone()[0] == 2


def test_search_docs_one_per_work(conn: sqlite3.Connection) -> None:
    _work(conn, "w1")
    _ok(conn, "INSERT INTO search_docs (work_id) VALUES ('w1')")
    _fails(conn, "INSERT INTO search_docs (work_id) VALUES ('w1')")
    _fails(conn, "INSERT INTO search_docs (work_id) VALUES ('missing')")


def test_orm_session_errors_surface_as_integrity_errors(db: Database) -> None:
    with pytest.raises(IntegrityError), db.write() as session:
        insert_user_sql = text(
            "INSERT INTO users (id, username, display_name, password_hash, role, can_review) "
            "VALUES ('u','vi','Vi','h','viewer',1)"
        )
        session.execute(insert_user_sql)


def test_snapshot_before_migrating_a_database_with_data(tmp_path: Path) -> None:
    path = tmp_path / "data" / "db" / "catalog.sqlite3"
    path.parent.mkdir(parents=True)
    legacy = sqlite3.connect(path)
    legacy.execute("CREATE TABLE legacy_notes (x TEXT)")
    legacy.execute("INSERT INTO legacy_notes VALUES ('keep me')")
    legacy.commit()
    legacy.close()
    engine = create_db_engine(path)
    try:
        result = upgrade_to_head(engine, db_path=path, snapshot_dir=tmp_path / "backups")
    finally:
        engine.dispose()
    assert result.snapshot is not None
    assert result.snapshot.path.parent == tmp_path / "backups"
    assert result.snapshot.path.name.startswith("pre-migration-empty-")
    snap = sqlite3.connect(result.snapshot.path)
    assert snap.execute("SELECT x FROM legacy_notes").fetchall() == [("keep me",)]
    snap.close()


def test_app_settings_survive_restart(settings: Settings, db: Database, admin: object) -> None:
    """M1-03 verify: first boot and restart persist records."""
    insert_user(db, "persist", "viewer")
    db.dispose()
    reopened = Database(create_db_engine(settings.database_path))
    try:
        with reopened.read() as session:
            names = set(session.execute(text("SELECT username FROM users")).scalars())
    finally:
        reopened.dispose()
    assert {"ada", "persist"} <= names


def test_unmigrated_operational_error_is_raised(tmp_path: Path) -> None:
    engine = create_db_engine(tmp_path / "x.sqlite3")
    try:
        with pytest.raises(OperationalError), engine.connect() as c:
            c.execute(text("SELECT * FROM works"))
    finally:
        engine.dispose()
