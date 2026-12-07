"""The complete catalog export (M8-01; spec §8.3, §11 "Data portability"; api-contract §15.2).

Two formats, one table list (:data:`EXPORT_TABLES`) and one set of exclusions:

* **JSON** — one ``catalog.json`` document (``format: "slipcase-export"``,
  ``format_version: 1``) with the app version, the Alembic schema revision, the export time, the
  foreign-key relationships, per-table counts and every exported row. JSON text columns
  (``field_provenance``, ``scopes``, audit ``before``/``after`` …) are decoded into native JSON.
* **CSV** — a zip with one ``<table>.csv`` per table (header row = column names; JSON columns
  stay JSON text; an empty cell is ``NULL``), plus ``manifest.json`` (the JSON document's header:
  versions, counts, columns, JSON columns, relationships) and ``README.txt``.

Both read one consistent snapshot: every table is read inside a single SQLite read transaction
(WAL readers see the database as of their ``BEGIN``). Columns are taken from the live schema
(``PRAGMA table_info``), so an export of an older database (an upgrade rehearsal, a pre-migration
snapshot) lists what that schema has; tables it does not have yet are simply absent.

**Never exported** (security.md §6): password hashes and password-change/login times, agent
token public ids and secret hashes, sessions, idempotency records, ``$DATA_DIR/secrets/``, the AI
key (environment only), the provider cache (third-party payloads), jobs (operational), metadata
candidates (transient staging that expires; accepted values keep their provenance in
``field_provenance``) and the derived search index. Users appear by id, username, display name,
role, review flag, linked person and active flag only.

Image **bytes** are not in these downloads; the ``images`` table gives each image's metadata and
``storage_key``, and the backup archive (:mod:`.archive`) carries the files at
``images/<storage_key>`` next to its own copy of this export.
"""

from __future__ import annotations

import csv
import io
import json
import sqlite3
import zipfile
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any, Final

from slipcase import __version__
from slipcase.domain.clock import utc_now_iso
from slipcase.services.audit import CREDENTIAL_KEYS

__all__ = [
    "CSV_FORMAT",
    "EXPORT_TABLES",
    "FORMAT",
    "FORMAT_VERSION",
    "ExportMeta",
    "TableSpec",
    "count_rows",
    "export_header",
    "iter_csv_zip",
    "iter_json",
    "open_export_connection",
    "write_csv_dir",
    "write_json",
]

FORMAT: Final = "slipcase-export"
CSV_FORMAT: Final = "slipcase-export-csv"
FORMAT_VERSION: Final = 1


@dataclass(frozen=True, slots=True)
class TableSpec:
    name: str
    order_by: str
    #: Columns never exported (secrets, operational values).
    exclude: frozenset[str] = frozenset()
    #: TEXT columns holding JSON, decoded in ``catalog.json``.
    json_columns: frozenset[str] = frozenset()


def _spec(
    name: str, order_by: str = "id", *, exclude: Sequence[str] = (), json: Sequence[str] = ()
) -> TableSpec:
    return TableSpec(name, order_by, frozenset(exclude), frozenset(json))


#: Exported tables, parents before children (an importer inserting in this order only needs
#: deferred foreign keys for the self-reference ``locations.parent_id``).
EXPORT_TABLES: Final[tuple[TableSpec, ...]] = (
    _spec("work_types", "code"),
    _spec("media_formats", "code"),
    _spec("people"),
    _spec("users", exclude=("password_hash", "password_changed_at", "last_login_at")),
    _spec("user_person_access", "user_id, person_id"),
    _spec("agent_tokens", exclude=("public_id", "secret_sha256", "last_used_at"), json=("scopes",)),
    _spec("agent_token_person_access", "token_id, person_id"),
    _spec("app_settings", "key", json=("value",)),
    _spec("locations"),
    _spec("digital_providers"),
    _spec("works", json=("field_provenance",)),
    _spec("work_creators"),
    _spec("series_groups"),
    _spec("series_members"),
    _spec("releases", json=("field_provenance",)),
    _spec("release_contents"),
    _spec("release_formats"),
    _spec("release_season_coverage"),
    _spec("identifiers", json=("evidence",)),
    _spec("holdings"),
    _spec("activity_sessions"),
    _spec("images", json=("variants",)),
    _spec("proposals", json=("evidence", "review_reasons", "applied_result")),
    _spec("proposal_operations", json=("payload", "diff", "base_revisions", "result")),
    _spec("audit_events", "seq", exclude=("idempotency_key_sha256",), json=("before", "after")),
)

#: What the export leaves out, stated in every export (and the CSV README).
EXCLUDED: Final[dict[str, str]] = {
    "users.password_hash": "secret (Argon2id hash); with password_changed_at and last_login_at",
    "agent_tokens.secret_sha256": "secret verifier; with public_id and last_used_at",
    "audit_events.idempotency_key_sha256": "operational",
    "user_sessions": "sessions are never exported",
    "idempotency_records": "operational, expires after 7 days",
    "jobs": "operational queue state",
    "provider_cache": "cached third-party payloads",
    "metadata_candidates": "transient staging; accepted values keep field_provenance",
    "search_index / search_docs": "derived; rebuilt from canonical rows",
    "$DATA_DIR/secrets, AI key, provider keys": "never in the database or an export",
    "image files": "bytes are in the backup archive under images/<storage_key>",
}


@dataclass(frozen=True, slots=True)
class ExportMeta:
    exported_by: str | None = None
    exported_at: str = field(default_factory=utc_now_iso)
    app_version: str = __version__


def open_export_connection(path: Path) -> sqlite3.Connection:
    """A query-only connection to the database file at ``path`` with a read transaction open,
    so everything read from it is one consistent snapshot. Close it when done."""
    conn = sqlite3.connect(path, timeout=5.0, isolation_level=None, check_same_thread=False)
    conn.execute("PRAGMA trusted_schema = OFF")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA query_only=ON")
    conn.execute("BEGIN")
    return conn


def _tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {str(r[0]) for r in rows}


def _present(conn: sqlite3.Connection) -> list[TableSpec]:
    tables = _tables(conn)
    return [t for t in EXPORT_TABLES if t.name in tables]


def _columns(conn: sqlite3.Connection, spec: TableSpec) -> list[str]:
    rows = conn.execute(f'PRAGMA table_info("{spec.name}")').fetchall()
    return [str(r[1]) for r in rows if str(r[1]) not in spec.exclude]


def _revision(conn: sqlite3.Connection) -> str | None:
    if "alembic_version" not in _tables(conn):
        return None
    row = conn.execute("SELECT version_num FROM alembic_version").fetchone()
    return str(row[0]) if row else None


def _relationships(conn: sqlite3.Connection, specs: Sequence[TableSpec]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for spec in specs:
        for row in conn.execute(f'PRAGMA foreign_key_list("{spec.name}")').fetchall():
            out.append(
                {
                    "table": spec.name,
                    "column": str(row[3]),
                    "references_table": str(row[2]),
                    "references_column": str(row[4]),
                }
            )
    return sorted(out, key=lambda r: (r["table"], r["column"]))


def count_rows(conn: sqlite3.Connection) -> dict[str, int]:
    """Rows per exported table that exists in this schema."""
    return {
        spec.name: int(conn.execute(f'SELECT count(*) FROM "{spec.name}"').fetchone()[0])  # noqa: S608
        for spec in _present(conn)
    }


def _credential_setting(key: str) -> bool:
    lowered = key.lower()
    return any(part in CREDENTIAL_KEYS or "secret" in part for part in lowered.split("."))


def _rows(
    conn: sqlite3.Connection, spec: TableSpec, columns: Sequence[str]
) -> Iterator[tuple[Any, ...]]:
    quoted = ", ".join(f'"{c}"' for c in columns)
    cursor = conn.execute(f'SELECT {quoted} FROM "{spec.name}" ORDER BY {spec.order_by}')  # noqa: S608
    key_index = columns.index("key") if spec.name == "app_settings" and "key" in columns else None
    while True:
        batch = cursor.fetchmany(500)
        if not batch:
            return
        for row in batch:
            if key_index is not None and _credential_setting(str(row[key_index])):
                continue  # defence in depth: no stored setting is ever a credential
            yield tuple(row)


def _decode(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except ValueError:
        return value


def export_header(
    conn: sqlite3.Connection, meta: ExportMeta, *, fmt: str = FORMAT
) -> dict[str, Any]:
    """Everything but the rows: versions, time, exclusions, relationships, counts, columns."""
    specs = _present(conn)
    return {
        "format": fmt,
        "format_version": FORMAT_VERSION,
        "app_version": meta.app_version,
        "schema_revision": _revision(conn),
        "exported_at": meta.exported_at,
        "exported_by": meta.exported_by,
        "excluded": EXCLUDED,
        "relationships": _relationships(conn, specs),
        "counts": count_rows(conn),
        "columns": {spec.name: _columns(conn, spec) for spec in specs},
        "json_columns": {
            spec.name: sorted(spec.json_columns) for spec in specs if spec.json_columns
        },
    }


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def iter_json(conn: sqlite3.Connection, meta: ExportMeta) -> Iterator[str]:
    """``catalog.json`` in chunks (one row per line), from one read snapshot of ``conn``."""
    header = export_header(conn, meta)
    head = {k: v for k, v in header.items() if k != "columns"}
    yield "{\n"
    for key, value in head.items():
        yield f"{_dumps(key)}: {_dumps(value)},\n"
    yield '"tables": {'
    for t_index, spec in enumerate(_present(conn)):
        columns = header["columns"][spec.name]
        json_cols = {i for i, c in enumerate(columns) if c in spec.json_columns}
        yield ("," if t_index else "") + f"\n{_dumps(spec.name)}: ["
        parts: list[str] = []
        for r_index, row in enumerate(_rows(conn, spec, columns)):
            record = {
                c: (_decode(v) if i in json_cols else v)
                for i, (c, v) in enumerate(zip(columns, row, strict=True))
            }
            parts.append(("," if r_index else "") + "\n" + _dumps(record))
            if len(parts) >= 200:
                yield "".join(parts)
                parts.clear()
        if parts:
            yield "".join(parts)
        yield "\n]"
    yield "\n}\n}\n"


def write_json(conn: sqlite3.Connection, out: IO[str], meta: ExportMeta) -> None:
    for chunk in iter_json(conn, meta):
        out.write(chunk)


def _cell(value: Any) -> Any:
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + value
    return "" if value is None else value


README: Final = """Slipcase catalog export (CSV)
==============================

One CSV file per table, UTF-8, comma-separated, header row = column names.

* An empty cell is NULL. Flags are 0/1 integers. Timestamps are UTC ISO 8601 (Z); calendar dates
  are YYYY-MM-DD. Money is an integer amount in minor units plus an ISO 4217 currency code.
* Text starting with a spreadsheet formula prefix is escaped with a leading apostrophe.
* Columns listed under "json_columns" in manifest.json hold JSON text.
* "relationships" in manifest.json lists every foreign key (table.column -> table.column).
  IDs are UUIDs; media formats and work types are keyed by their code.
* manifest.json also gives the app version, the database schema revision, the export time and
  the row count of each file. "excluded" lists what is deliberately not exported (password
  hashes, token secrets, sessions, caches, operational queues, derived indexes).
* Image files are not in this download; the images table describes them. A backup archive
  (Settings > Backups, or `slipcase-admin backup`) contains the image files too.
"""


class _Sink:
    """A write-only, non-seekable buffer for streaming a zip (``zipfile`` then uses data
    descriptors)."""

    def __init__(self) -> None:
        self._chunks: list[bytes] = []

    def write(self, data: bytes) -> int:
        self._chunks.append(bytes(data))
        return len(data)

    def flush(self) -> None:
        return None

    def close(self) -> None:
        return None

    def take(self) -> bytes:
        data = b"".join(self._chunks)
        self._chunks.clear()
        return data


def _write_table_csv(
    handle: IO[bytes], conn: sqlite3.Connection, spec: TableSpec, columns: Sequence[str]
) -> Iterator[None]:
    """Write one table's CSV to ``handle``; yields every few hundred rows (streaming)."""
    text = io.TextIOWrapper(handle, encoding="utf-8", newline="", write_through=True)
    try:
        writer = csv.writer(text)
        writer.writerow(columns)
        for index, row in enumerate(_rows(conn, spec, columns), start=1):
            writer.writerow([_cell(v) for v in row])
            if index % 500 == 0:
                yield
        text.flush()
    finally:
        text.detach()


def iter_csv_zip(conn: sqlite3.Connection, meta: ExportMeta) -> Iterator[bytes]:
    """The CSV zip in chunks, from one read snapshot of ``conn``."""
    header = export_header(conn, meta, fmt=CSV_FORMAT)
    header["files"] = {spec.name: f"{spec.name}.csv" for spec in _present(conn)}
    sink = _Sink()
    with zipfile.ZipFile(sink, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("README.txt", README)
        archive.writestr("manifest.json", json.dumps(header, indent=2, ensure_ascii=False))
        yield sink.take()
        for spec in _present(conn):
            with archive.open(f"{spec.name}.csv", "w", force_zip64=True) as handle:
                for _ in _write_table_csv(handle, conn, spec, header["columns"][spec.name]):
                    chunk = sink.take()
                    if chunk:
                        yield chunk
            yield sink.take()
    yield sink.take()


def write_csv_dir(conn: sqlite3.Connection, directory: Path, meta: ExportMeta) -> list[Path]:
    """The CSV export as loose files in ``directory`` (the backup archive's ``export/csv/``)."""
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    header = export_header(conn, meta, fmt=CSV_FORMAT)
    header["files"] = {spec.name: f"{spec.name}.csv" for spec in _present(conn)}
    written = [directory / "README.txt", directory / "manifest.json"]
    written[0].write_text(README, encoding="utf-8")
    written[1].write_text(json.dumps(header, indent=2, ensure_ascii=False), encoding="utf-8")
    for spec in _present(conn):
        path = directory / f"{spec.name}.csv"
        with path.open("wb") as handle:
            for _ in _write_table_csv(handle, conn, spec, header["columns"][spec.name]):
                pass
        written.append(path)
    return written
