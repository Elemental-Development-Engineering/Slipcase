"""DB-002 (M2): complete ownership model and searchable catalog (docs/domain-model.md §7).

Adds, exactly as docs/domain-model.md §4 specifies:

* ``work_creators``, ``series_groups``, ``series_members`` (§4.2);
* ``media_formats`` with the 14 built-in rows seeded under stable codes (§3, §4.2), and SQL
  triggers that keep built-in rows, every ``code`` and ``built_in`` flag, and every ``kind``
  immutable (INV-09);
* ``release_formats`` and ``release_season_coverage`` (§4.2);
* ``release_contents.all_seasons_known`` (§4.2). Existing ``TV_SERIES`` content rows get ``0``
  ("seasons unknown or incomplete": DB-001 has no coverage rows, so nothing is known), every other
  row stays NULL (INV-11);
* ``identifiers`` with the owner, owner-by-scheme, ``match_key`` and validation CHECKs, the
  non-unique ``(scheme, normalized_value)`` and ``match_key`` indexes, the three partial UNIQUE
  indexes (D9) and an immutability trigger (§4.4: corrections delete and re-add);
* ``locations`` (hierarchical) and ``digital_providers`` (§4.3);
* a table rebuild of ``holdings`` that adds ``location_id`` / ``digital_provider_id`` with their
  FKs, indexes and the kind/place CHECK (INV-04). SQLite cannot add a CHECK or an FK to an
  existing table, so the rebuild follows the documented pattern: create ``holdings_new`` with the
  full DDL, copy every row column by column, drop ``holdings``, rename, recreate every index.
  ``holdings`` has no triggers and no table references it in DB-001 (activity sessions and images
  arrive in DB-004/DB-005), so the drop cannot cascade or orphan anything; ``PRAGMA
  foreign_key_check`` runs before commit;
* the INV-08 data downgrade: every ``VERIFIED`` Release without formats (all of them, because
  formats did not exist before) becomes ``NEEDS_VERIFICATION``. Each changed Release gets
  ``revision + 1``, ``modified_by_actor = 'system:migration'`` and an audit row
  ``release.updated`` (actor ``system`` / ``migration:db002``), all sharing one ``command_id``
  (INV-23, INV-27);
* the FTS document extension: ``search_index`` already has the ``creators``, ``series`` and
  ``identifiers`` columns (DB-001); this revision rebuilds every document from canonical rows with
  the DB-002 document builder frozen below (it must stay identical to
  ``accession.services.search_index.build_document`` as of DB-002; a test checks there is no
  drift right after the upgrade).

Forward-only (D12). Everything runs in the single upgrade transaction (SQLite transactional DDL),
so a failure leaves the database exactly at ``db001_baseline``.

Recovery notes:

* **Before the upgrade** the app takes a pre-migration snapshot automatically when
  ``AUTO_MIGRATE=true`` and the database is not empty
  (``$BACKUP_DIR/pre-migration-db001_baseline-<UTC stamp>.sqlite3``, or ``$DATA_DIR/backups``).
  ``accession-admin migrate`` does the same.
* **The upgrade failed**: nothing was committed; the database is still at ``db001_baseline``.
  Fix the cause (the log names the failing statement; a ``foreign_key_check`` failure means a
  pre-existing orphan row) and restart, or keep running the previous image.
* **The upgrade succeeded but the release must be rolled back**: stop the container, restore the
  pre-migration snapshot with ``accession-admin restore-snapshot --force <file>`` and start the
  previous image. Changes made after the upgrade are lost; there is no down-migration.
* **Search looks wrong after the upgrade**: ``accession-admin reindex`` rebuilds the index from
  canonical rows; it never changes catalog data.

Revision ID: db002_catalog
Revises: db001_baseline
Create Date: 2026-11-07
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

from alembic import op
from sqlalchemy.engine import Connection

revision = "db002_catalog"
down_revision = "db001_baseline"
branch_labels = None
depends_on = None

NOW = "(strftime('%Y-%m-%dT%H:%M:%fZ','now'))"
DATE_GLOB = "'[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'"

MIGRATION_ACTOR = "system:migration"
MIGRATION_ACTOR_ID = "migration:db002"

BARCODE_SCHEMES = "('ISBN_13','UPC_A','EAN_13','EAN_8','GTIN_14')"
STORED_SCHEMES = (
    "('ISBN_13','UPC_A','EAN_13','EAN_8','GTIN_14','OPEN_LIBRARY_WORK','OPEN_LIBRARY_EDITION',"
    "'GOOGLE_BOOKS_VOLUME','TMDB_MOVIE','TMDB_TV','CUSTOM')"
)
INPUT_SCHEMES = (
    "('ISBN_10','ISBN_13','UPC_A','UPC_E','EAN_13','EAN_8','GTIN_14','OPEN_LIBRARY_WORK',"
    "'OPEN_LIBRARY_EDITION','GOOGLE_BOOKS_VOLUME','TMDB_MOVIE','TMDB_TV','CUSTOM')"
)

#: Built-in media formats (domain-model §3): code, display name, kind, sort order.
BUILT_IN_FORMATS: tuple[tuple[str, str, str, int], ...] = (
    ("HARDCOVER", "Hardcover", "PHYSICAL", 10),
    ("PAPERBACK", "Paperback", "PHYSICAL", 20),
    ("MASS_MARKET_PAPERBACK", "Mass-market paperback", "PHYSICAL", 30),
    ("OTHER_PRINT", "Other print", "PHYSICAL", 40),
    ("DVD", "DVD", "PHYSICAL", 50),
    ("BLU_RAY", "Blu-ray", "PHYSICAL", 60),
    ("UHD_4K_BLURAY", "4K UHD Blu-ray", "PHYSICAL", 70),
    ("CD", "CD", "PHYSICAL", 80),
    ("OTHER_PHYSICAL", "Other physical", "PHYSICAL", 90),
    ("EBOOK", "E-book", "DIGITAL", 100),
    ("AUDIOBOOK", "Audiobook", "DIGITAL", 110),
    ("DIGITAL_VIDEO_FILE", "Digital video file", "DIGITAL", 120),
    ("DIGITAL_VIDEO_LICENSE", "Digital video license", "DIGITAL", 130),
    ("OTHER_DIGITAL", "Other digital", "DIGITAL", 140),
)


def _bool(col: str, default: int) -> str:
    return f"{col} INTEGER NOT NULL DEFAULT {default} CHECK ({col} IN (0,1))"


def _max(col: str, n: int) -> str:
    return f"CHECK ({col} IS NULL OR length({col}) <= {n})"


def _timestamps(mutable: bool = True) -> str:
    cols = [f"created_at TEXT NOT NULL DEFAULT {NOW}"]
    if mutable:
        cols.append(f"updated_at TEXT NOT NULL DEFAULT {NOW}")
    return ",\n    ".join(cols)


REVISION = "revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1)"
ACTORS = "created_by_actor TEXT NOT NULL,\n    modified_by_actor TEXT NOT NULL"


def _seed_formats() -> str:
    rows = ",\n    ".join(
        f"('{code}', '{name}', '{kind}', 1, {order})"
        for code, name, kind, order in BUILT_IN_FORMATS
    )
    return (
        "INSERT INTO media_formats (code, display_name, kind, built_in, sort_order) VALUES\n    "
        + rows
    )


SCHEMA: list[str] = [
    # ------------------------------------------------------------------ 4.2 creators and series
    f"""
CREATE TABLE work_creators (
    id TEXT PRIMARY KEY,
    work_id TEXT NOT NULL REFERENCES works (id) ON DELETE RESTRICT,
    name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 300),
    role TEXT NOT NULL CHECK (role IN ('AUTHOR','EDITOR','TRANSLATOR','ILLUSTRATOR','NARRATOR',
        'DIRECTOR','WRITER','CREATOR','PRODUCER','OTHER')),
    role_detail TEXT {_max("role_detail", 100)},
    position INTEGER NOT NULL CHECK (position >= 0),
    {_timestamps(mutable=False)},
    UNIQUE (work_id, position)
)""",
    "CREATE INDEX ix_work_creators_work_id ON work_creators (work_id)",
    f"""
CREATE TABLE series_groups (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 300),
    kind TEXT NOT NULL CHECK (kind IN ('BOOK_SERIES','FILM_FRANCHISE','OTHER')),
    description TEXT {_max("description", 2000)},
    {_timestamps()}
)""",
    "CREATE UNIQUE INDEX ux_series_groups_name_kind ON series_groups (name COLLATE NOCASE, kind)",
    f"""
CREATE TABLE series_members (
    id TEXT PRIMARY KEY,
    series_group_id TEXT NOT NULL REFERENCES series_groups (id) ON DELETE RESTRICT,
    work_id TEXT NOT NULL REFERENCES works (id) ON DELETE RESTRICT,
    label TEXT {_max("label", 50)},
    sort_index REAL,
    {_timestamps(mutable=False)},
    UNIQUE (series_group_id, work_id)
)""",
    "CREATE INDEX ix_series_members_work_id ON series_members (work_id)",
    # ------------------------------------------------------------------ 4.2 formats (INV-09)
    f"""
CREATE TABLE media_formats (
    code TEXT PRIMARY KEY,
    display_name TEXT NOT NULL CHECK (length(display_name) BETWEEN 1 AND 60),
    kind TEXT NOT NULL CHECK (kind IN ('PHYSICAL','DIGITAL')),
    {_bool("built_in", 0)},
    sort_order INTEGER NOT NULL DEFAULT 1000,
    {_timestamps()},
    CHECK (built_in = 1 OR code GLOB 'CUSTOM_*'),
    CHECK (built_in = 0 OR code NOT GLOB 'CUSTOM_*'),
    CHECK (built_in = 1 OR (length(code) BETWEEN 8 AND 39
        AND substr(code, 8) NOT GLOB '*[^A-Z0-9_]*')),
    CHECK (code NOT GLOB '*[^A-Z0-9_]*')
)""",
    _seed_formats(),
    """
CREATE TRIGGER media_formats_built_in_immutable BEFORE UPDATE ON media_formats
WHEN OLD.built_in = 1
BEGIN
    SELECT RAISE(ABORT, 'built-in media formats are immutable');
END""",
    """
CREATE TRIGGER media_formats_built_in_no_delete BEFORE DELETE ON media_formats
WHEN OLD.built_in = 1
BEGIN
    SELECT RAISE(ABORT, 'built-in media formats cannot be deleted');
END""",
    """
CREATE TRIGGER media_formats_stable_code BEFORE UPDATE OF code, built_in, kind ON media_formats
WHEN NEW.code IS NOT OLD.code OR NEW.built_in IS NOT OLD.built_in OR NEW.kind IS NOT OLD.kind
BEGIN
    SELECT RAISE(ABORT, 'media format code, built_in and kind are immutable');
END""",
    f"""
CREATE TABLE release_formats (
    id TEXT PRIMARY KEY,
    release_id TEXT NOT NULL REFERENCES releases (id) ON DELETE RESTRICT,
    format_code TEXT NOT NULL REFERENCES media_formats (code) ON DELETE RESTRICT,
    quantity INTEGER CHECK (quantity IS NULL OR quantity >= 1),
    description TEXT {_max("description", 200)},
    technical_notes TEXT {_max("technical_notes", 500)},
    position INTEGER NOT NULL CHECK (position >= 0),
    {_timestamps(mutable=False)},
    UNIQUE (release_id, format_code)
)""",
    "CREATE INDEX ix_release_formats_format_code ON release_formats (format_code)",
    # ------------------------------------------------------------------ 4.2 TV coverage (INV-11)
    "ALTER TABLE release_contents ADD COLUMN all_seasons_known INTEGER "
    "CHECK (all_seasons_known IS NULL OR all_seasons_known IN (0,1))",
    f"""
CREATE TABLE release_season_coverage (
    id TEXT PRIMARY KEY,
    release_content_id TEXT NOT NULL REFERENCES release_contents (id) ON DELETE RESTRICT,
    season_number INTEGER NOT NULL CHECK (season_number >= 0),
    coverage_status TEXT NOT NULL CHECK (coverage_status IN ('COMPLETE','PARTIAL','UNKNOWN')),
    {_bool("verified", 0)},
    episode_subset TEXT {_max("episode_subset", 500)},
    notes TEXT {_max("notes", 1000)},
    {_timestamps(mutable=False)},
    CHECK (NOT (coverage_status = 'UNKNOWN' AND verified = 1)),
    UNIQUE (release_content_id, season_number)
)""",
    # ------------------------------------------------------------------ 4.3 inventory places
    f"""
CREATE TABLE locations (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 100),
    parent_id TEXT REFERENCES locations (id) ON DELETE RESTRICT,
    sort_order INTEGER NOT NULL DEFAULT 0,
    notes TEXT {_max("notes", 1000)},
    {REVISION},
    {_timestamps()},
    CHECK (parent_id IS NULL OR parent_id <> id)
)""",
    "CREATE UNIQUE INDEX ux_locations_parent_name ON locations "
    "(COALESCE(parent_id, ''), name COLLATE NOCASE)",
    "CREATE INDEX ix_locations_parent_id ON locations (parent_id)",
    f"""
CREATE TABLE digital_providers (
    id TEXT PRIMARY KEY,
    label TEXT NOT NULL CHECK (length(label) BETWEEN 1 AND 100),
    kind TEXT NOT NULL CHECK (kind IN ('STOREFRONT','LOCAL_STORAGE','OTHER')),
    website_url TEXT CHECK (website_url IS NULL OR (length(website_url) <= 500
        AND (website_url GLOB 'http://?*' OR website_url GLOB 'https://?*'))),
    notes TEXT {_max("notes", 1000)},
    {REVISION},
    {_timestamps()}
)""",
    "CREATE UNIQUE INDEX ux_digital_providers_label ON digital_providers (label COLLATE NOCASE)",
    # ------------------------------------------------------------------ 4.4 identifiers
    f"""
CREATE TABLE identifiers (
    id TEXT PRIMARY KEY,
    work_id TEXT REFERENCES works (id) ON DELETE RESTRICT,
    release_id TEXT REFERENCES releases (id) ON DELETE RESTRICT,
    scheme TEXT NOT NULL CHECK (scheme IN {STORED_SCHEMES}),
    input_scheme TEXT CHECK (input_scheme IS NULL OR input_scheme IN {INPUT_SCHEMES}),
    raw_value TEXT NOT NULL CHECK (length(raw_value) BETWEEN 1 AND 64),
    normalized_value TEXT NOT NULL CHECK (length(normalized_value) BETWEEN 1 AND 64),
    match_key TEXT,
    symbology TEXT CHECK (symbology IS NULL OR symbology IN
        ('EAN_13','EAN_8','UPC_A','UPC_E','ITF_14','CODE_128','OTHER')),
    source TEXT NOT NULL CHECK (source IN
        ('OPTICAL_SCAN','MANUAL_ENTRY','PROVIDER','AI_INFERRED','IMPORT')),
    source_detail TEXT {_max("source_detail", 100)},
    custom_label TEXT {_max("custom_label", 100)},
    validation_state TEXT NOT NULL
        CHECK (validation_state IN ('VALID','UNCHECKED','INVALID_CHECKSUM')),
    evidence TEXT CHECK (evidence IS NULL OR json_valid(evidence)),
    created_by_actor TEXT NOT NULL,
    {_timestamps(mutable=False)},
    CHECK ((work_id IS NULL) <> (release_id IS NULL)),
    CHECK ((scheme IN ('ISBN_13','UPC_A','EAN_13','EAN_8','GTIN_14','OPEN_LIBRARY_EDITION',
            'GOOGLE_BOOKS_VOLUME') AND release_id IS NOT NULL)
        OR (scheme IN ('OPEN_LIBRARY_WORK','TMDB_MOVIE','TMDB_TV') AND work_id IS NOT NULL)
        OR scheme = 'CUSTOM'),
    CHECK ((match_key IS NULL) = (scheme NOT IN {BARCODE_SCHEMES})),
    CHECK (match_key IS NULL OR (length(match_key) = 14 AND match_key NOT GLOB '*[^0-9]*')),
    CHECK (match_key IS NULL OR match_key = substr('0000000000000' || normalized_value, -14)),
    CHECK (scheme NOT IN {BARCODE_SCHEMES} OR (normalized_value NOT GLOB '*[^0-9]*'
        AND length(normalized_value) = CASE scheme WHEN 'ISBN_13' THEN 13 WHEN 'UPC_A' THEN 12
            WHEN 'EAN_13' THEN 13 WHEN 'EAN_8' THEN 8 ELSE 14 END)),
    CHECK ((validation_state = 'VALID') = (scheme IN {BARCODE_SCHEMES})),
    CHECK (validation_state <> 'INVALID_CHECKSUM' OR scheme = 'CUSTOM'),
    CHECK (custom_label IS NULL OR scheme = 'CUSTOM')
)""",
    "CREATE INDEX ix_identifiers_scheme_value ON identifiers (scheme, normalized_value)",
    "CREATE INDEX ix_identifiers_match_key ON identifiers (match_key)",
    "CREATE UNIQUE INDEX ux_identifiers_release_match_key ON identifiers (release_id, match_key) "
    "WHERE release_id IS NOT NULL AND match_key IS NOT NULL",
    "CREATE UNIQUE INDEX ux_identifiers_release_scheme_value ON identifiers "
    "(release_id, scheme, normalized_value) WHERE release_id IS NOT NULL",
    "CREATE UNIQUE INDEX ux_identifiers_work_scheme_value ON identifiers "
    "(work_id, scheme, normalized_value) WHERE work_id IS NOT NULL",
    """
CREATE TRIGGER identifiers_immutable BEFORE UPDATE ON identifiers
BEGIN
    SELECT RAISE(ABORT, 'identifiers are immutable: delete the row and add a new one');
END""",
]

#: ``holdings`` after DB-002 (domain-model §4.3). Column order matches the document.
HOLDINGS_DDL = f"""
CREATE TABLE holdings_new (
    id TEXT PRIMARY KEY,
    release_id TEXT NOT NULL REFERENCES releases (id) ON DELETE RESTRICT,
    ownership_kind TEXT NOT NULL
        CHECK (ownership_kind IN ('PHYSICAL','OWNED_FILE','STOREFRONT_ENTITLEMENT')),
    owner_person_id TEXT REFERENCES people (id) ON DELETE RESTRICT,
    location_id TEXT REFERENCES locations (id) ON DELETE RESTRICT,
    digital_provider_id TEXT REFERENCES digital_providers (id) ON DELETE RESTRICT,
    status TEXT NOT NULL DEFAULT 'OWNED' CHECK (status IN ('OWNED','NO_LONGER_OWNED','LOST')),
    condition TEXT
        CHECK (condition IS NULL OR condition IN ('NEW','LIKE_NEW','GOOD','FAIR','POOR','DAMAGED'))
        CHECK (condition IS NULL OR ownership_kind = 'PHYSICAL'),
    acquired_on TEXT CHECK (acquired_on IS NULL OR acquired_on GLOB {DATE_GLOB}),
    purchase_amount_minor INTEGER CHECK (purchase_amount_minor IS NULL OR purchase_amount_minor >= 0),
    currency_code TEXT CHECK (currency_code IS NULL OR currency_code GLOB '[A-Z][A-Z][A-Z]'),
    notes TEXT {_max("notes", 2000)},
    {REVISION},
    {ACTORS},
    {_timestamps()},
    CHECK ((purchase_amount_minor IS NULL) = (currency_code IS NULL)),
    CHECK ((ownership_kind = 'PHYSICAL' AND digital_provider_id IS NULL)
        OR (ownership_kind IN ('OWNED_FILE','STOREFRONT_ENTITLEMENT') AND location_id IS NULL))
)"""

#: Every DB-001 column, copied as-is (the two new columns start NULL).
HOLDINGS_DB001_COLUMNS = (
    "id, release_id, ownership_kind, owner_person_id, status, condition, acquired_on, "
    "purchase_amount_minor, currency_code, notes, revision, created_by_actor, "
    "modified_by_actor, created_at, updated_at"
)

HOLDINGS_INDEXES = (
    "CREATE INDEX ix_holdings_release_id ON holdings (release_id)",
    "CREATE INDEX ix_holdings_owner_person_id ON holdings (owner_person_id)",
    "CREATE INDEX ix_holdings_status ON holdings (status)",
    "CREATE INDEX ix_holdings_location_id ON holdings (location_id)",
    "CREATE INDEX ix_holdings_digital_provider_id ON holdings (digital_provider_id)",
)


def _rebuild_holdings(bind: Connection) -> None:
    before = bind.exec_driver_sql("SELECT count(*) FROM holdings").scalar_one()
    bind.exec_driver_sql(HOLDINGS_DDL.strip())
    bind.exec_driver_sql(
        f"INSERT INTO holdings_new ({HOLDINGS_DB001_COLUMNS}) "  # noqa: S608 (constants only)
        f"SELECT {HOLDINGS_DB001_COLUMNS} FROM holdings"
    )
    bind.exec_driver_sql("DROP TABLE holdings")
    bind.exec_driver_sql("ALTER TABLE holdings_new RENAME TO holdings")
    for statement in HOLDINGS_INDEXES:
        bind.exec_driver_sql(statement)
    after = bind.exec_driver_sql("SELECT count(*) FROM holdings").scalar_one()
    if after != before:  # pragma: no cover - defensive; the copy is a plain INSERT … SELECT
        raise RuntimeError(f"holdings rebuild copied {after} of {before} rows")


def _timestamp() -> str:
    now = datetime.now(UTC)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


def _downgrade_unformatted_verified_releases(bind: Connection) -> int:
    """INV-08: a VERIFIED Release needs ≥1 format; DB-001 Releases have none (ADR-0005 §1)."""
    rows = bind.exec_driver_sql(
        "SELECT r.id, r.revision, (SELECT rc.work_id FROM release_contents rc "
        "WHERE rc.release_id = r.id ORDER BY rc.sequence, rc.id LIMIT 1) AS work_id "
        "FROM releases r WHERE r.metadata_state = 'VERIFIED' AND NOT EXISTS "
        "(SELECT 1 FROM release_formats f WHERE f.release_id = r.id) ORDER BY r.id"
    ).all()
    if not rows:
        return 0
    now = _timestamp()
    command_id = str(uuid.uuid4())
    before = json.dumps({"metadata_state": "VERIFIED"})
    after = json.dumps({"metadata_state": "NEEDS_VERIFICATION"})
    for release_id, current_revision, work_id in rows:
        bind.exec_driver_sql(
            "UPDATE releases SET metadata_state = 'NEEDS_VERIFICATION', revision = ?, "
            "modified_by_actor = ?, updated_at = ? WHERE id = ?",
            (current_revision + 1, MIGRATION_ACTOR, now, release_id),
        )
        bind.exec_driver_sql(
            "INSERT INTO audit_events (id, occurred_at, command_id, actor_kind, actor_id, "
            "actor_label, action, entity_type, entity_id, work_id, before, after, summary) "
            "VALUES (?, ?, ?, 'system', ?, ?, 'release.updated', 'release', ?, ?, ?, ?, ?)",
            (
                str(uuid.uuid4()),
                now,
                command_id,
                MIGRATION_ACTOR_ID,
                MIGRATION_ACTOR,
                release_id,
                work_id,
                before,
                after,
                "Metadata state VERIFIED → NEEDS_VERIFICATION: no formats recorded (DB-002, INV-08)",
            ),
        )
    return len(rows)


# --------------------------------------------------------------------------- frozen FTS builder
# A copy of accession.services.search_index.build_document as of DB-002. Migrations never import
# service code: a later builder may read tables that do not exist yet at this revision.


def _join(parts: list[str | None]) -> str:
    seen: dict[str, None] = {}
    for part in parts:
        if part and part.strip():
            seen.setdefault(part.strip(), None)
    return "\n".join(seen)


def _isbn10(isbn13: str) -> str | None:
    if len(isbn13) != 13 or not isbn13.startswith("978") or not isbn13.isdigit():
        return None
    body = isbn13[3:12]
    total = sum((10 - i) * int(d) for i, d in enumerate(body))
    check = (11 - total % 11) % 11
    return body + ("X" if check == 10 else str(check))


def _document(bind: Connection, work_id: str) -> tuple[str, str, str, str, str] | None:
    row = bind.exec_driver_sql(
        "SELECT title, sort_title FROM works WHERE id = ?", (work_id,)
    ).one_or_none()
    if row is None:
        return None
    creators = [
        r[0]
        for r in bind.exec_driver_sql(
            "SELECT name FROM work_creators WHERE work_id = ? ORDER BY position, id", (work_id,)
        )
    ]
    series = [
        r[0]
        for r in bind.exec_driver_sql(
            "SELECT g.name FROM series_members m JOIN series_groups g ON g.id = m.series_group_id "
            "WHERE m.work_id = ? ORDER BY g.name COLLATE NOCASE, g.id",
            (work_id,),
        )
    ]
    names: list[str | None] = []
    for display_name, edition_name in bind.exec_driver_sql(
        "SELECT r.display_name, r.edition_name FROM release_contents rc "
        "JOIN releases r ON r.id = rc.release_id WHERE rc.work_id = ? ORDER BY r.id",
        (work_id,),
    ):
        names.extend((display_name, edition_name))
    values: list[str | None] = []
    for scheme, normalized, match_key in bind.exec_driver_sql(
        "SELECT scheme, normalized_value, match_key FROM identifiers WHERE work_id = ? "
        "UNION ALL SELECT i.scheme, i.normalized_value, i.match_key FROM identifiers i "
        "JOIN release_contents rc ON rc.release_id = i.release_id WHERE rc.work_id = ? "
        "ORDER BY 2, 1",
        (work_id, work_id),
    ):
        values.append(normalized)
        if scheme == "ISBN_13":
            values.append(_isbn10(normalized))
        values.append(match_key)
    return (
        _join([row[0], row[1]]),
        _join(list(creators)),
        _join(list(series)),
        _join(names),
        _join(values),
    )


def _reindex(bind: Connection) -> int:
    bind.exec_driver_sql("DELETE FROM search_index")
    bind.exec_driver_sql("DELETE FROM search_docs WHERE work_id NOT IN (SELECT id FROM works)")
    work_ids = [r[0] for r in bind.exec_driver_sql("SELECT id FROM works ORDER BY id")]
    for work_id in work_ids:
        doc = _document(bind, work_id)
        assert doc is not None
        rowid = bind.exec_driver_sql(
            "SELECT doc_rowid FROM search_docs WHERE work_id = ?", (work_id,)
        ).scalar_one_or_none()
        if rowid is None:
            rowid = bind.exec_driver_sql(
                "INSERT INTO search_docs (work_id) VALUES (?) RETURNING doc_rowid", (work_id,)
            ).scalar_one()
        bind.exec_driver_sql(
            "INSERT INTO search_index (rowid, title, creators, series, releases, identifiers) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (rowid, *doc),
        )
    return len(work_ids)


def upgrade() -> None:
    bind = op.get_bind()
    for statement in SCHEMA:
        # exec_driver_sql: no bind-parameter parsing of the literal SQL (e.g. strftime formats).
        bind.exec_driver_sql(statement.strip())
    # INV-11: TV content gets "seasons unknown" (no coverage rows exist yet); others stay NULL.
    bind.exec_driver_sql(
        "UPDATE release_contents SET all_seasons_known = 0 WHERE work_id IN "
        "(SELECT id FROM works WHERE type = 'TV_SERIES')"
    )
    _rebuild_holdings(bind)
    _downgrade_unformatted_verified_releases(bind)
    _reindex(bind)
    problems = bind.exec_driver_sql("PRAGMA foreign_key_check").all()
    if problems:
        raise RuntimeError(f"foreign key check failed after DB-002: {problems[:5]}")


def downgrade() -> None:
    raise NotImplementedError(
        "Migrations are forward-only; restore the pre-migration snapshot (D12)."
    )
