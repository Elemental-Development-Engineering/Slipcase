"""M8-01 complete export (api-contract §15.2): JSON and CSV, secrets excluded, admin only, and an
export round-trip that reproduces the fixture data without collisions.

The round-trip importer is test-only (``tests/portability_support.import_export``): bulk import
is P1 (spec §3), and plan M8-01 asks only that the export carries enough to rebuild the data.
"""

from __future__ import annotations

import csv
import io
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from slipcase.admin.cli import main as admin_main
from slipcase.config import Settings
from slipcase.db.migrations import head_revision
from slipcase.db.session import Database
from slipcase.security.actor import Role
from slipcase.services.portability.export import EXPORT_TABLES
from tests.conftest import SeededUser, SetActor
from tests.factory import (
    agent_actor,
    create_test_database,
    insert_user,
    make_settings,
    user_actor,
)
from tests.portability_support import build_rich_catalog, import_export, table_rows

EXPORT = "/api/v1/export"
USER_COLUMNS = {
    "id",
    "username",
    "display_name",
    "role",
    "can_review",
    "person_id",
    "is_active",
    "created_at",
    "updated_at",
}


@pytest.fixture
def rich(
    app: FastAPI,
    client: TestClient,
    db: Database,
    settings: Settings,
    set_actor: SetActor,
    admin: SeededUser,
) -> Any:
    set_actor(admin.actor)
    return build_rich_catalog(app, client, db, settings, admin)


def _json_export(client: TestClient) -> dict[str, Any]:
    r = client.get(EXPORT)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/json")
    assert r.headers["content-disposition"].startswith('attachment; filename="slipcase-export-')
    assert r.headers["cache-control"] == "no-store"
    return dict(json.loads(r.content))


def test_json_export_is_versioned_complete_and_secret_free(
    client: TestClient, rich: Any, settings: Settings, db: Database
) -> None:
    doc = _json_export(client)
    assert doc["format"] == "slipcase-export" and doc["format_version"] == 1
    assert doc["schema_revision"] == head_revision()
    assert doc["app_version"] and doc["exported_at"].endswith("Z")
    assert doc["exported_by"] == "user:ada"
    assert set(doc["tables"]) == {spec.name for spec in EXPORT_TABLES}
    for name, rows in doc["tables"].items():
        assert doc["counts"][name] == len(rows), name
    # relationships, formats, identifiers, activity, provenance, images, audit
    rels = {(r["table"], r["column"]): r["references_table"] for r in doc["relationships"]}
    assert rels[("holdings", "release_id")] == "releases"
    assert rels[("release_formats", "format_code")] == "media_formats"
    assert rels[("activity_sessions", "person_id")] == "people"
    assert doc["counts"]["identifiers"] > 0 and doc["counts"]["activity_sessions"] > 0
    assert doc["counts"]["images"] == 2 and doc["counts"]["audit_events"] >= 2
    assert any(w["field_provenance"] for w in doc["tables"]["works"])
    assert isinstance(doc["tables"]["agent_tokens"][0]["scopes"], list)  # JSON decoded
    variants = [i["variants"] for i in doc["tables"]["images"]]
    assert sorted(len(v) for v in variants) == [0, 2]
    # secrets and operational tables are absent
    assert {c for u in doc["tables"]["users"] for c in u} == USER_COLUMNS
    for token in doc["tables"]["agent_tokens"]:
        assert "secret_sha256" not in token and "public_id" not in token
    for table in (
        "user_sessions",
        "idempotency_records",
        "jobs",
        "provider_cache",
        "metadata_candidates",
    ):
        assert table not in doc["tables"]
    raw = json.dumps(doc)
    assert "$argon2" not in raw and rich.session_hash not in raw
    assert "e715c5fb60d4c92053b4921f6c6111935a53bd393e2e1bb435620489d9aa7a90" not in raw
    assert "do-not-back-me-up" not in raw
    assert set(doc["excluded"]) >= {"users.password_hash", "agent_tokens.secret_sha256"}


def test_export_roundtrip_reproduces_the_data_without_collisions(
    client: TestClient, rich: Any, settings: Settings, migrated_template: Path, tmp_path: Path
) -> None:
    doc = _json_export(client)
    clean = make_settings(tmp_path / "clean")
    target = create_test_database(clean, migrated_template)
    try:
        inserted = import_export(target, doc)
        with target.read() as s:
            fk = s.connection().exec_driver_sql("PRAGMA foreign_key_check").all()
        assert fk == []
    finally:
        target.dispose()
    for spec in EXPORT_TABLES:
        source = table_rows(settings.database_path, spec.name)
        restored = table_rows(clean.database_path, spec.name)
        assert restored == source, spec.name
    # every non-seeded row was inserted exactly once (no collision was absorbed silently)
    assert inserted["works"] == doc["counts"]["works"]
    assert inserted["audit_events"] == doc["counts"]["audit_events"]
    assert inserted["media_formats"] == 0  # the fixture has only built-ins, seeded identically


def test_csv_export_is_a_zip_of_tables_with_a_manifest(
    client: TestClient, rich: Any, settings: Settings
) -> None:
    r = client.get(EXPORT, params={"format": "csv"})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/zip"
    assert r.headers["content-disposition"].endswith('.csv.zip"')
    archive = zipfile.ZipFile(io.BytesIO(r.content))
    assert archive.testzip() is None
    manifest = json.loads(archive.read("manifest.json"))
    assert manifest["format"] == "slipcase-export-csv" and manifest["format_version"] == 1
    assert manifest["schema_revision"] == head_revision()
    assert "README.txt" in archive.namelist()
    for spec in EXPORT_TABLES:
        with archive.open(f"{spec.name}.csv") as handle:
            rows = list(csv.reader(io.TextIOWrapper(handle, encoding="utf-8", newline="")))
        assert rows[0] == manifest["columns"][spec.name], spec.name
        assert len(rows) - 1 == manifest["counts"][spec.name], spec.name
    users = archive.read("users.csv").decode()
    assert "password_hash" not in users and "$argon2" not in users
    holdings = list(csv.DictReader(io.StringIO(archive.read("holdings.csv").decode())))
    db_holdings = table_rows(settings.database_path, "holdings")
    assert [h["id"] for h in holdings] == [h["id"] for h in db_holdings]


def test_export_requires_admin(
    client: TestClient, set_actor: SetActor, db: Database, admin: SeededUser
) -> None:
    set_actor(None)
    assert client.get(EXPORT).status_code == 401
    editor = insert_user(db, "eve", Role.EDITOR)
    set_actor(user_actor(editor, "eve", Role.EDITOR))
    r = client.get(EXPORT)
    assert r.status_code == 403 and r.json()["error"]["code"] == "INSUFFICIENT_SCOPE"
    set_actor(agent_actor(admin.id, admin.username, sponsor_role="admin"))
    assert client.get(EXPORT).status_code == 403
    set_actor(admin.actor)
    assert client.get(EXPORT, params={"format": "xml"}).status_code == 422


def test_cli_export_writes_private_files(
    rich: Any, settings: Settings, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: Any
) -> None:
    monkeypatch.setenv("DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("BACKUP_DIR", str(settings.backup_dir))
    out = tmp_path / "out" / "catalog.json"
    assert admin_main(["export", "--out", str(out)]) == 0
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["exported_by"] == "system:admin-cli" and doc["counts"]["works"] > 0
    assert out.stat().st_mode & 0o777 == 0o600
    assert admin_main(["export", "--out", str(out)]) == 1  # exists
    zipped = tmp_path / "out" / "catalog.csv.zip"
    assert admin_main(["export", "--format", "csv", "--out", str(zipped)]) == 0
    assert "works.csv" in zipfile.ZipFile(zipped).namelist()
    assert "export written" in capsys.readouterr().out


def test_csv_formula_prefixes_only_escape_text() -> None:
    import sqlite3
    from contextlib import closing

    from slipcase.services.portability.export import TableSpec, _write_table_csv

    values = ["=text", "+text", "-text", "@text", "\ttext", "\rtext", "ordinary", -12]
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE cells (value)")
        conn.executemany("INSERT INTO cells VALUES (?)", [(v,) for v in values])
        out = io.BytesIO()
        list(_write_table_csv(out, conn, TableSpec("cells", "rowid"), ["value"]))
    rows = list(csv.reader(io.StringIO(out.getvalue().decode(), newline="")))
    assert rows == [["value"], *[["'" + str(v)] for v in values[:6]], ["ordinary"], ["-12"]]
