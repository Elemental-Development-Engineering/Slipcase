"""Shared helpers for the M8 export / backup / restore / upgrade tests.

* :func:`build_rich_catalog` — the whole fixture catalog, plus uploaded images (one with its
  variants made, one still waiting for them), a proposal-free audit trail from real writes, a
  session row, an idempotency record, a file under ``$DATA_DIR/secrets/`` and one under
  ``ai-staging/``: everything a backup must keep, and everything it must leave out.
* :func:`table_rows` — a table's rows as the export sees them (exported columns, JSON decoded).
* :func:`import_export` — a **test-only** importer for ``catalog.json`` (bulk import is P1, spec
  §3; plan M8-01 only asks that an export round-trips): it loads a document into a clean,
  migrated database, inserting every row as exported and checking that the reference rows the
  migration seeds (work types, built-in formats) are identical rather than colliding.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import string
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from accession.config import Settings
from accession.db.session import Database
from accession.services import search_index
from accession.services.portability.archive import REDACTED_SECRET
from accession.services.portability.export import EXPORT_TABLES, TableSpec
from tests import image_fixtures as fx
from tests.conftest import SeededUser
from tests.factory import fixture_password_hash, load_catalog_fixture

#: Tables the migration seeds with reference rows (an import must find them identical).
SEEDED: dict[str, str] = {"work_types": "code", "media_formats": "code"}
SPECS: dict[str, TableSpec] = {spec.name: spec for spec in EXPORT_TABLES}


@dataclass(frozen=True)
class RichCatalog:
    image_ids: tuple[str, ...]
    secret_file: Path
    staging_file: Path
    session_hash: str


def build_rich_catalog(
    app: FastAPI, client: TestClient, db: Database, settings: Settings, admin: SeededUser
) -> RichCatalog:
    load_catalog_fixture(db)
    with db.read() as s:
        release_id = s.execute(text("SELECT id FROM releases ORDER BY id LIMIT 1")).scalar_one()
        work_id = s.execute(text("SELECT id FROM works ORDER BY id LIMIT 1")).scalar_one()
    images: list[str] = []
    uploads = (
        (fx.jpeg_with_gps(), "photo.jpg", "image/jpeg", {"release_id": release_id}),
        (fx.png(), "photo.png", "image/png", {"work_id": work_id}),
    )
    for data, name, mime, owner in uploads:
        r = client.post(
            "/api/v1/images",
            files={"file": (name, data, mime)},
            data={**owner, "role": "COVER"},
            headers={"Idempotency-Key": f"img-{len(images)}"},
        )
        assert r.status_code == 201, r.text
        images.append(r.json()["image"]["id"] if "image" in r.json() else r.json()["id"])
        if len(images) == 1:
            app.state.jobs.drain()  # the first image gets its 320/1200 variants
    provenance = {
        "title": {"source": "PROVIDER", "provider": "openlibrary", "confidence": "PROBABLE_WORK"}
    }
    with db.write() as s:
        s.execute(
            text("UPDATE works SET field_provenance = :p WHERE id = :w"),
            {"p": json.dumps(provenance), "w": work_id},
        )
        session_hash = secrets.token_hex(32)
        s.execute(
            text(
                "INSERT INTO user_sessions (session_hash, user_id, csrf_token, idle_expires_at, "
                "absolute_expires_at) VALUES (:h, :u, 'csrf', '2099-01-01T00:00:00.000Z', "
                "'2099-01-01T00:00:00.000Z')"
            ),
            {"h": session_hash, "u": admin.id},
        )
    secret_file = settings.data_dir / "secrets" / "session.key"
    secret_file.parent.mkdir(mode=0o700, exist_ok=True)
    secret_file.write_text("do-not-back-me-up", encoding="utf-8")
    staging_file = settings.data_dir / "ai-staging" / "pending-upload.jpg"
    staging_file.parent.mkdir(mode=0o700, exist_ok=True)
    staging_file.write_bytes(b"staged photo bytes")
    return RichCatalog(tuple(images), secret_file, staging_file, session_hash)


def _decode(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def table_rows(
    db_path: Path, table: str, *, columns: list[str] | None = None
) -> list[dict[str, Any]]:
    """Rows of ``table`` in export order, exported columns only, JSON columns decoded."""
    spec = SPECS[table]
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        names = columns or [
            str(r[1])
            for r in conn.execute(f'PRAGMA table_info("{table}")')
            if r[1] not in spec.exclude
        ]
        quoted = ", ".join(f'"{c}"' for c in names)
        rows = conn.execute(f'SELECT {quoted} FROM "{table}" ORDER BY {spec.order_by}').fetchall()
        return [
            {k: (_decode(row[k]) if k in spec.json_columns else row[k]) for k in names}
            for row in rows
        ]
    finally:
        conn.close()


def _public_id() -> str:
    return "".join(secrets.choice(string.ascii_lowercase + string.digits) for _ in range(12))


def import_export(db: Database, document: dict[str, Any]) -> dict[str, int]:
    """Load ``catalog.json`` into a clean, migrated ``db``; rows inserted per table."""
    assert document["format"] == "accession-export" and document["format_version"] == 1
    inserted: dict[str, int] = {}
    with db.write() as session:
        session.execute(text("PRAGMA defer_foreign_keys=ON"))
        for spec in EXPORT_TABLES:
            rows = document["tables"].get(spec.name, [])
            count = 0
            for row in rows:
                values = {
                    k: (json.dumps(v) if k in spec.json_columns and v is not None else v)
                    for k, v in row.items()
                }
                if spec.name in SEEDED:
                    key = SEEDED[spec.name]
                    existing = (
                        session.execute(
                            text(f"SELECT * FROM {spec.name} WHERE {key} = :k"), {"k": values[key]}
                        )
                        .mappings()
                        .one_or_none()
                    )
                    if existing is not None:
                        assert {k: existing[k] for k in values} == values, (spec.name, values[key])
                        continue
                if spec.name == "users":
                    values["password_hash"] = fixture_password_hash()
                    values["password_changed_at"] = values["created_at"]
                if spec.name == "agent_tokens":
                    values["public_id"] = _public_id()
                    values["secret_sha256"] = REDACTED_SECRET
                columns = ", ".join(f'"{c}"' for c in values)
                params = ", ".join(f":{c}" for c in values)
                session.execute(
                    text(f'INSERT INTO "{spec.name}" ({columns}) VALUES ({params})'), values
                )
                count += 1
            inserted[spec.name] = count
        search_index.rebuild(session)
    return inserted
