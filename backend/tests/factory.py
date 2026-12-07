"""Isolated test databases and fixture loading (M1-03 / M2; carried over from M0-08).

* :func:`make_settings` — ``Settings`` rooted in a temporary directory (never the real env).
* :func:`build_template_db` / :func:`create_test_database` — a database migrated to head; the
  conftest migrates one template per session and copies it per test.
* :func:`load_catalog_fixture` — inserts **every** table of
  ``tests/fixtures/catalog/catalog.json`` that exists at head, as-is (rows follow the storage
  contract), then builds the search index. Since DB-005 that is the whole catalog: only
  the classifier input cases (``scan_inputs``) are skipped.
  The fixture has no DB-004 rows (candidates, jobs, provider cache, images); its
  ``field_provenance`` values (all ``null``) load as-is.
* :func:`load_db001_subset` — the M1-shaped subset (DB-001 tables and columns only), used by the
  DB-002 upgrade tests to build a realistic M1 database.
* :func:`load_db002_catalog` — the whole fixture without the DB-004+ columns, used by the DB-004
  upgrade tests to build a realistic M2/M3 database.
* :func:`insert_user` / :func:`insert_work` / :func:`user_actor` — small helpers for tests.

Fixture tables and columns that arrive in later migrations are skipped (see
:data:`SKIPPED_TABLES` and :data:`LATER_COLUMNS`); extend those maps as DB-004+ land so the
factory keeps loading the whole fixture without any mapping code.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from sqlalchemy import text

from accession.config import Settings
from accession.db.engine import create_db_engine
from accession.db.migrations import upgrade_to_head
from accession.db.session import Database
from accession.domain.clock import new_id, utc_now_iso
from accession.security.actor import Actor, Permission, Role
from accession.services import search_index

REPO = Path(__file__).resolve().parents[2]
CATALOG_PATH = REPO / "tests" / "fixtures" / "catalog" / "catalog.json"

#: Plain-text password of every fixture user (the fixture stores ``password_hash: null``).
FIXTURE_PASSWORD = "fixture-password-1234"

#: DB-001 tables of the fixture, in foreign-key order.
DB001_TABLES: tuple[str, ...] = (
    "people",
    "users",
    "user_person_access",
    "agent_tokens",
    "agent_token_person_access",
    "works",
    "releases",
    "release_contents",
    "holdings",
)

#: Every fixture table that exists at DB-002/DB-004, in foreign-key order. ``media_formats``
#: holds only custom rows in a fixture (built-ins are seeded by the migration).
PRE_ACTIVITY_TABLES: tuple[str, ...] = (
    "people",
    "users",
    "user_person_access",
    "agent_tokens",
    "agent_token_person_access",
    "locations",
    "digital_providers",
    "media_formats",
    "works",
    "work_creators",
    "series_groups",
    "series_members",
    "releases",
    "release_contents",
    "release_formats",
    "release_season_coverage",
    "identifiers",
    "holdings",
)

#: Every fixture table that exists at head (DB-005), in foreign-key order.
CATALOG_TABLES: tuple[str, ...] = (*PRE_ACTIVITY_TABLES, "activity_sessions")

#: Fixture tables that are not in the schema at head (domain-model §7), with the reason.
SKIPPED_TABLES: Mapping[str, str] = {
    "scan_inputs": "never stored (classifier input cases)",
}

#: Fixture columns whose DB column arrives later; dropped (with their values) when loading.
LATER_COLUMNS: Mapping[str, frozenset[str]] = {}

#: Columns that did not exist before DB-006 (for loaders of older schemas).
PRE_DB006_LATER_COLUMNS: Mapping[str, frozenset[str]] = {
    **LATER_COLUMNS,
    "agent_tokens": frozenset({"rotated_at"}),  # DB-006
}

#: Columns that did not exist in DB-002 (for :func:`load_db002_catalog`).
DB002_LATER_COLUMNS: Mapping[str, frozenset[str]] = {
    **PRE_DB006_LATER_COLUMNS,
    "works": frozenset({"field_provenance"}),  # DB-004
    "releases": frozenset({"field_provenance"}),  # DB-004
}

#: Columns that did not exist in DB-001 (for :func:`load_db001_subset`).
DB001_LATER_COLUMNS: Mapping[str, frozenset[str]] = {
    **DB002_LATER_COLUMNS,
    "release_contents": frozenset({"all_seasons_known"}),  # DB-002
    "holdings": frozenset({"location_id", "digital_provider_id"}),  # DB-002
}

#: JSON columns stored as TEXT (fixture rows hold native JSON).
JSON_COLUMNS: Mapping[str, frozenset[str]] = {
    "agent_tokens": frozenset({"scopes"}),
    "identifiers": frozenset({"evidence"}),
    "works": frozenset({"field_provenance"}),
    "releases": frozenset({"field_provenance"}),
}

#: Self-referencing tables: rows are inserted parents first.
SELF_PARENT: Mapping[str, str] = {"locations": "parent_id"}


def make_settings(root: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "data_dir": root / "data",
        "backup_dir": root / "backups",
        "jobs_enabled": False,  # tests drive the job worker explicitly (accession.jobs)
    }
    values.update(overrides)
    return Settings(**values)


def build_template_db(path: Path) -> Path:
    """Migrate a fresh database at ``path`` and leave it as a single file (no WAL)."""
    engine = create_db_engine(path)
    try:
        upgrade_to_head(engine, db_path=path, snapshot_dir=None)
    finally:
        engine.dispose()
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA journal_mode=DELETE")
    finally:
        conn.close()
    return path


def create_test_database(settings: Settings, template: Path | None = None) -> Database:
    """A migrated database at ``settings.database_path`` (copied from ``template`` if given)."""
    target = settings.database_path
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if template is not None:
        shutil.copyfile(template, target)
    else:
        build_template_db(target)
    return Database(create_db_engine(target))


@lru_cache(maxsize=1)
def fixture_password_hash() -> str:
    from argon2 import PasswordHasher

    return PasswordHasher().hash(FIXTURE_PASSWORD)


@lru_cache(maxsize=1)
def load_catalog_json() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    return data


@dataclass(frozen=True)
class LoadedCatalog:
    counts: dict[str, int]
    skipped_tables: tuple[str, ...]
    dropped_columns: dict[str, tuple[str, ...]]


def _prepare_row(
    table: str, row: Mapping[str, Any], later: Mapping[str, frozenset[str]]
) -> dict[str, Any]:
    out = {k: v for k, v in row.items() if k not in later.get(table, frozenset())}
    for column in JSON_COLUMNS.get(table, frozenset()):
        if column in out and out[column] is not None:
            out[column] = json.dumps(out[column])
    if table == "users":
        if out.get("password_hash") is None:
            out["password_hash"] = fixture_password_hash()
        if out.get("password_changed_at") is None:
            out["password_changed_at"] = out["created_at"]
    return out


def _parents_first(rows: Sequence[Mapping[str, Any]], parent_key: str) -> list[Mapping[str, Any]]:
    by_id = {r["id"]: r for r in rows}
    ordered: list[Mapping[str, Any]] = []
    placed: set[str] = set()

    def place(row: Mapping[str, Any], trail: frozenset[str]) -> None:
        if row["id"] in placed:
            return
        parent = row.get(parent_key)
        if parent in by_id and parent not in trail:
            place(by_id[parent], trail | {row["id"]})
        ordered.append(row)
        placed.add(row["id"])

    for row in rows:
        place(row, frozenset())
    return ordered


def _insert_tables(
    db: Database,
    data: Mapping[str, Any],
    tables: Sequence[str],
    later: Mapping[str, frozenset[str]],
    *,
    rebuild_index: bool,
) -> tuple[dict[str, int], dict[str, tuple[str, ...]]]:
    counts: dict[str, int] = {}
    dropped: dict[str, set[str]] = {}
    with db.write() as session:
        for table in tables:
            rows: Sequence[Mapping[str, Any]] = data.get(table, [])
            if table in SELF_PARENT:
                rows = _parents_first(rows, SELF_PARENT[table])
            for row in rows:
                prepared = _prepare_row(table, row, later)
                removed = set(row) - set(prepared)
                if removed:
                    dropped.setdefault(table, set()).update(removed)
                columns = ", ".join(prepared)
                params = ", ".join(f":{c}" for c in prepared)
                session.execute(
                    text(f"INSERT INTO {table} ({columns}) VALUES ({params})"), prepared
                )
            counts[table] = len(rows)
        if rebuild_index:
            search_index.rebuild(session)
    return counts, {k: tuple(sorted(v)) for k, v in dropped.items()}


def load_catalog_fixture(db: Database, catalog: Mapping[str, Any] | None = None) -> LoadedCatalog:
    """Insert the whole fixture (every table that exists at head) and rebuild the index."""
    data = catalog if catalog is not None else load_catalog_json()
    unknown = [
        t
        for t in data
        if not t.startswith("_") and t not in SKIPPED_TABLES and t not in CATALOG_TABLES
    ]
    if unknown:
        raise AssertionError(f"fixture tables not mapped in tests/factory.py: {unknown}")
    counts, dropped = _insert_tables(db, data, CATALOG_TABLES, LATER_COLUMNS, rebuild_index=True)
    skipped = tuple(t for t in data if not t.startswith("_") and t in SKIPPED_TABLES)
    return LoadedCatalog(counts, skipped, dropped)


def load_db002_catalog(db: Database, catalog: Mapping[str, Any] | None = None) -> LoadedCatalog:
    """Insert the whole fixture without the DB-004+ columns, then build the search index.

    For a database at ``db002_catalog`` (the DB-004 upgrade tests). The live index builder reads
    only DB-002 tables, so it is safe at that revision.
    """
    data = catalog if catalog is not None else load_catalog_json()
    counts, dropped = _insert_tables(
        db, data, PRE_ACTIVITY_TABLES, DB002_LATER_COLUMNS, rebuild_index=True
    )
    skipped = tuple(t for t in data if not t.startswith("_") and t not in PRE_ACTIVITY_TABLES)
    return LoadedCatalog(counts, skipped, dropped)


def load_db004_catalog(db: Database, catalog: Mapping[str, Any] | None = None) -> LoadedCatalog:
    """Insert the whole fixture except ``activity_sessions`` (DB-005), then build the index.

    For a database at ``db004_metadata_images`` (the DB-005 upgrade tests).
    """
    data = catalog if catalog is not None else load_catalog_json()
    counts, dropped = _insert_tables(
        db, data, PRE_ACTIVITY_TABLES, PRE_DB006_LATER_COLUMNS, rebuild_index=True
    )
    skipped = tuple(t for t in data if not t.startswith("_") and t not in PRE_ACTIVITY_TABLES)
    return LoadedCatalog(counts, skipped, dropped)


def load_db001_subset(db: Database, catalog: Mapping[str, Any] | None = None) -> LoadedCatalog:
    """Insert the DB-001 tables and columns only, **without** touching the search index.

    For a database at ``db001_baseline`` (the DB-002 upgrade tests): the live index builder
    reads DB-002 tables, so callers write their own M1-shaped documents.
    """
    data = catalog if catalog is not None else load_catalog_json()
    counts, dropped = _insert_tables(
        db, data, DB001_TABLES, DB001_LATER_COLUMNS, rebuild_index=False
    )
    skipped = tuple(t for t in data if not t.startswith("_") and t not in DB001_TABLES)
    return LoadedCatalog(counts, skipped, dropped)


# --------------------------------------------------------------------------- small helpers


def insert_person(db: Database, display_name: str) -> str:
    person_id = new_id()
    with db.write() as session:
        session.execute(
            text("INSERT INTO people (id, display_name) VALUES (:id, :name)"),
            {"id": person_id, "name": display_name},
        )
    return person_id


def insert_user(
    db: Database,
    username: str,
    role: Role | str = Role.ADMIN,
    *,
    can_review: bool = False,
    person_id: str | None = None,
    is_active: bool = True,
) -> str:
    user_id = new_id()
    with db.write() as session:
        session.execute(
            text(
                "INSERT INTO users (id, username, display_name, password_hash, role, can_review, "
                "person_id, is_active) VALUES (:id, :u, :d, :h, :r, :c, :p, :a)"
            ),
            {
                "id": user_id,
                "u": username,
                "d": username.title(),
                "h": fixture_password_hash(),
                "r": str(Role(role)),
                "c": int(can_review),
                "p": person_id,
                "a": int(is_active),
            },
        )
    return user_id


def user_actor(
    user_id: str,
    username: str,
    role: Role | str = Role.ADMIN,
    *,
    can_review: bool = False,
    person_access: Mapping[str, Permission] | None = None,
) -> Actor:
    return Actor.for_user(
        user_id=user_id,
        username=username,
        role=role,
        can_review=can_review,
        person_access=person_access,
    )


def agent_actor(
    sponsor_id: str,
    sponsor_username: str,
    *,
    name: str = "malcador",
    token_id: str | None = None,
    scopes: Iterable[str] = ("catalog:read", "catalog:write"),
    sponsor_role: Role | str = Role.EDITOR,
) -> Actor:
    return Actor.for_agent(
        token_id=token_id or new_id(),
        name=name,
        token_scopes=scopes,
        sponsor_user_id=sponsor_id,
        sponsor_username=sponsor_username,
        sponsor_role=sponsor_role,
    )


def insert_work(
    db: Database, title: str, work_type: str = "BOOK", *, actor: str = "user:test"
) -> str:
    work_id = new_id()
    with db.write() as session:
        session.execute(
            text(
                "INSERT INTO works (id, type, title, created_by_actor, modified_by_actor, "
                "created_at, updated_at) VALUES (:id, :t, :title, :a, :a, :now, :now)"
            ),
            {"id": work_id, "t": work_type, "title": title, "a": actor, "now": utc_now_iso()},
        )
        search_index.refresh_works(session, [work_id])
    return work_id


def count(db: Database, table: str, where: str = "1=1", **params: Any) -> int:
    with db.read() as session:
        return int(
            session.execute(
                text(f"SELECT count(*) FROM {table} WHERE {where}"), params
            ).scalar_one()
        )
