"""M8-04 migration/upgrade rehearsal (plan §13.3 "Upgrades", §5.4, ADR-0004, api-contract §15.5).

The rehearsal runs the path a real upgrade takes: a database at the **earliest** schema
(``db001_baseline``, the M1 release) holding the fixture catalog and the rows a real M1 instance
has, a full archive taken first (the documented pre-upgrade backup), then the app's own start-up
with ``AUTO_MIGRATE=true`` (pre-migration snapshot, then Alembic to head).

* **Failure:** a migration that changes data and then raises is injected after head. The app
  comes up **not ready** (``/readyz`` and every write ``503 SCHEMA_NOT_READY``), the database is
  untouched (one transaction, SQLite transactional DDL), and the pre-migration snapshot is intact
  and equal to the data.
* **Rollback:** restoring the pre-upgrade archive (``--force --no-migrate``, the previous image's
  schema) gives back exactly the data, and doing it again gives the same result (reproducible).
* **Upgrade:** without the injected failure the same start-up migrates to head and the data
  survives (every DB-001 row unchanged apart from the documented later columns), searchable.
"""

from __future__ import annotations

import shutil
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from accession.config import Settings
from accession.db import migrations
from accession.db.engine import create_db_engine
from accession.db.migrations import current_revision, head_revision
from accession.db.session import Database
from accession.db.snapshot import verify_database_file
from accession.main import create_app
from accession.security.actor import Role, StaticActorResolver, set_actor_resolver
from accession.services.portability.archive import create_backup, verify_archive
from accession.services.portability.gate import MaintenanceGate
from accession.services.portability.restore import RestoreError, restore_archive
from tests.catalog_support import new_entry
from tests.factory import DB001_TABLES, load_db001_subset, make_settings, user_actor
from tests.integration.test_migration_db002 import _m1_extras, _m1_search_documents, _migrate_to

OLDEST = "db001_baseline"
#: What the DB-002 migration changes on purpose in a DB-001 row (INV-08: a VERIFIED release
#: without formats is downgraded; checked field by field in test_migration_db002).
MIGRATION_CHANGES = {"releases": {"metadata_state", "revision", "modified_by_actor", "updated_at"}}
FAILING = '''"""Injected by the M8-04 rehearsal: changes data, then fails."""
from alembic import op

revision = "rehearsal_failure"
down_revision = "{down}"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE TABLE rehearsal_half_done (id INTEGER PRIMARY KEY)")
    op.execute("UPDATE works SET title = 'CORRUPTED BY A HALF-DONE MIGRATION'")
    raise RuntimeError("simulated migration failure")


def downgrade() -> None:
    raise NotImplementedError
'''


@pytest.fixture(autouse=True)
def _fresh_head() -> Iterator[None]:
    migrations.head_revision.cache_clear()
    yield
    migrations.head_revision.cache_clear()


def _columns(db_path: Path, table: str) -> list[str]:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        return [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')]
    finally:
        conn.close()


def _rows(db_path: Path, table: str, cols: list[str]) -> list[tuple[Any, ...]]:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        quoted = ", ".join(f'"{c}"' for c in cols)
        return conn.execute(f'SELECT {quoted} FROM "{table}" ORDER BY 1').fetchall()
    finally:
        conn.close()


def _fingerprint(
    db_path: Path,
    *,
    restored: bool = False,
    columns_of: Path | None = None,
    upgraded: bool = False,
) -> dict[str, list[tuple[Any, ...]]]:
    """The data, table by table, in the columns ``columns_of`` (default: ``db_path``) has, so a
    database at head compares with a DB-001 one on the DB-001 columns (later migrations only add
    columns). ``restored``: without agent token secret hashes, which a backup archive redacts by
    design (api-contract §15 B9). ``upgraded``: without the columns the upgrade changes on
    purpose (``MIGRATION_CHANGES``)."""
    tables = (*DB001_TABLES, "app_settings", "audit_events")
    out = {}
    for t in tables:
        skip = MIGRATION_CHANGES.get(t, set()) if upgraded else set()
        if restored:
            skip = skip | {"secret_sha256"}
        cols = [c for c in _columns(columns_of or db_path, t) if c not in skip]
        out[t] = _rows(db_path, t, cols)
    return out


def _old_instance(tmp_path: Path) -> Settings:
    settings = make_settings(tmp_path, auto_migrate=True)
    engine: Engine = create_db_engine(settings.database_path)
    try:
        _migrate_to(engine, OLDEST)
        db = Database(engine)
        load_db001_subset(db)
        _m1_extras(db)
        _m1_search_documents(db)
    finally:
        engine.dispose()
    settings.backup_dir.mkdir()
    return settings


def _inject_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = migrations.migrations_dir()
    copy = tmp_path / "migrations-with-failure"
    shutil.copytree(real, copy, ignore=shutil.ignore_patterns("__pycache__"))
    (copy / "versions" / "9999_rehearsal_failure.py").write_text(
        FAILING.format(down=head_revision()), encoding="utf-8"
    )
    monkeypatch.setattr(migrations, "migrations_dir", lambda: copy)
    migrations.head_revision.cache_clear()
    assert head_revision() == "rehearsal_failure"


def _start(settings: Settings) -> TestClient:
    app = create_app(settings, web_dir=settings.data_dir / "no-web")
    return TestClient(app, base_url="http://localhost:8080")


def test_failed_upgrade_is_safe_and_recovery_by_restore_is_reproducible(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _old_instance(tmp_path)
    original = _fingerprint(settings.database_path)
    assert original["works"] and original["holdings"] and original["audit_events"]

    # The documented pre-upgrade backup, taken with the old schema in place.
    pre = create_backup(
        settings,
        gate=MaintenanceGate(settings.data_dir),
        retention=7,
        trigger="cli",
        created_by="system:admin-cli",
    )
    assert verify_archive(pre.path)["schema_revision"] == OLDEST

    _inject_failure(tmp_path, monkeypatch)
    with _start(settings) as client:
        ready = client.get("/readyz")
        assert ready.status_code == 503, ready.text
        assert ready.json()["error"]["code"] == "SCHEMA_NOT_READY"
        set_actor_resolver(client.app, StaticActorResolver(user_actor("u", "u", Role.ADMIN)))  # type: ignore[arg-type]
        write = client.post("/api/v1/catalog-entries", json=new_entry())
        assert write.status_code == 503 and write.json()["error"]["code"] == "SCHEMA_NOT_READY"
    # Safe failure: the database is exactly as it was (the whole upgrade rolled back).
    engine = create_db_engine(settings.database_path)
    try:
        assert current_revision(engine) == OLDEST
    finally:
        engine.dispose()
    assert _fingerprint(settings.database_path) == original
    conn = sqlite3.connect(settings.database_path)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    finally:
        conn.close()
    assert "rehearsal_half_done" not in tables
    # ... and the pre-migration snapshot the start-up took is intact and equal to the data.
    (snapshot,) = sorted(settings.backup_dir.glob(f"pre-migration-{OLDEST}-*.sqlite3"))
    snapshot = snapshot.rename(tmp_path / snapshot.name)  # kept aside for the comparisons
    revision, _ = verify_database_file(snapshot)
    assert revision == OLDEST
    assert _fingerprint(snapshot) == original

    # Rollback by full restore (the previous image's schema), twice: same result each time.
    expected = _fingerprint(snapshot, restored=True)
    first = restore_archive(pre.path, settings.data_dir, force=True, migrate=False)
    assert first.schema_revision == OLDEST and not first.migrated
    after_first = _fingerprint(settings.database_path, restored=True)
    assert after_first == expected
    second = restore_archive(pre.path, settings.data_dir, force=True, migrate=False)
    assert second.counts == first.counts
    assert _fingerprint(settings.database_path, restored=True) == after_first
    assert first.agent_tokens_to_rotate == second.agent_tokens_to_rotate > 0

    # The fix ships (no failing migration): the same start-up now upgrades and keeps the data.
    monkeypatch.undo()
    migrations.head_revision.cache_clear()
    with _start(settings) as client:
        assert client.get("/readyz").status_code == 200
        set_actor_resolver(client.app, StaticActorResolver(user_actor("u", "u", Role.ADMIN)))  # type: ignore[arg-type]
        title = original["works"][0][2]
        found = client.get("/api/v1/search", params={"q": str(title).split()[0]})
        assert found.status_code == 200 and found.json()["total"] >= 1
    engine = create_db_engine(settings.database_path)
    try:
        assert current_revision(engine) == head_revision()
    finally:
        engine.dispose()
    upgraded = _fingerprint(
        settings.database_path, restored=True, columns_of=snapshot, upgraded=True
    )
    unchanged = _fingerprint(snapshot, restored=True, upgraded=True)
    for table in DB001_TABLES:
        assert upgraded[table] == unchanged[table], table
    # The upgrade adds its own audit rows (documented in the DB-002 migration); none are lost.
    assert set(original["audit_events"]) <= set(upgraded["audit_events"])


def test_restoring_an_old_archive_into_a_clean_instance_upgrades_it(tmp_path: Path) -> None:
    old = _old_instance(tmp_path / "old")
    kept = tmp_path / "old.sqlite3"
    src, dst = sqlite3.connect(old.database_path), sqlite3.connect(kept)
    try:
        src.backup(dst)
        dst.execute("PRAGMA journal_mode=DELETE")
    finally:
        src.close()
        dst.close()
    pre = create_backup(
        old,
        gate=MaintenanceGate(old.data_dir),
        retention=7,
        trigger="cli",
        created_by="system:admin-cli",
    )
    clean = make_settings(tmp_path / "new")
    report = restore_archive(pre.path, clean.data_dir)
    assert report.migrated and report.schema_revision == head_revision()
    assert report.archive_schema_revision == OLDEST
    assert report.search_index_rebuilt is not None and report.search_index_rebuilt > 0
    upgraded = _fingerprint(clean.database_path, restored=True, columns_of=kept, upgraded=True)
    unchanged = _fingerprint(kept, restored=True, upgraded=True)
    for table in DB001_TABLES:
        assert upgraded[table] == unchanged[table], table


def test_a_migration_failure_during_restore_rolls_back_to_the_previous_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M8 R2-11: an older archive whose upgrade fails (a bad migration) leaves the catalog that
    was there before the restore exactly as it was, with nothing left behind."""
    old = _old_instance(tmp_path / "old")
    pre = create_backup(
        old,
        gate=MaintenanceGate(old.data_dir),
        retention=7,
        trigger="cli",
        created_by="system:admin-cli",
    )
    current = make_settings(tmp_path / "current")
    restore_archive(pre.path, current.data_dir)  # a catalog already at the real head
    marker = current.data_dir / "images" / "originals" / "previous-only.bin"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_bytes(b"only in the previous catalog")
    before = _fingerprint(current.database_path, restored=True)
    assert before["works"]
    listing = sorted(
        (p.relative_to(current.data_dir).as_posix(), p.stat().st_size)
        for p in current.data_dir.rglob("*")
        if p.is_file() and "locks" not in p.parts
    )

    _inject_failure(tmp_path, monkeypatch)  # from here the head is a migration that raises
    with pytest.raises(RestoreError, match=r"upgrading the archive's schema .* failed") as err:
        restore_archive(pre.path, current.data_dir, force=True)
    # Migrated on the staged copy, before the swap: a refusal, nothing changed.
    assert "Nothing was changed" in str(err.value) and err.value.code == "migration_failed"

    assert _fingerprint(current.database_path, restored=True) == before
    assert marker.read_bytes() == b"only in the previous catalog"
    assert listing == sorted(
        (p.relative_to(current.data_dir).as_posix(), p.stat().st_size)
        for p in current.data_dir.rglob("*")
        if p.is_file() and "locks" not in p.parts
    )
    assert not [p for p in current.data_dir.iterdir() if p.name.startswith(".restore")]


def test_a_restart_in_the_same_second_gets_its_own_snapshot_name(tmp_path: Path) -> None:
    first = migrations._snapshot_path(tmp_path, OLDEST)
    first.write_bytes(b"")
    second = migrations._snapshot_path(tmp_path, OLDEST)
    assert second != first and second.name.startswith(f"pre-migration-{OLDEST}-")
    assert second.suffix == ".sqlite3"
