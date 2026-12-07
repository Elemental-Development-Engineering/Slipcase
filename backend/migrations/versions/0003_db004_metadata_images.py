"""DB-004 (M4): metadata candidates, provider cache, jobs, images, field provenance.

Adds, exactly as docs/domain-model.md §4.4 and §4.6 specify:

* ``jobs`` (plan §3.4/§10.3): the durable job queue. ``state`` defaults to ``PENDING``; a
  ``RUNNING`` job always has a lease (``CHECK (state <> 'RUNNING' OR lease_expires_at IS NOT
  NULL)``); ``attempts <= max_attempts``; the partial UNIQUE ``(type, dedupe_key) WHERE
  dedupe_key IS NOT NULL AND state IN ('PENDING','RUNNING')`` makes enqueue-with-dedupe safe;
  index ``(state, run_after)`` serves the claim query. The initiating actor is stored as
  ``actor_kind``/``actor_id``/``actor_label`` (jobs never escalate). ``last_error`` is at most
  2000 characters and is always scrubbed before it is written;
* ``provider_cache``: PK ``(provider, cache_key)``, outcome ``FOUND``/``NOT_FOUND``/``ERROR``
  (negative caching), the sanitised ``payload`` (≤256 KiB JSON), its SHA-256, the attribution,
  ``fetched_at`` and ``expires_at`` (indexed for the purge);
* ``metadata_candidates``: provider/AI observations staged for review (never canonical data),
  with FKs to the matched Work/Release and the producing job; indexes ``(lookup_scheme,
  lookup_value)`` and ``(status, expires_at)``. Two consistency CHECKs keep the decision columns
  honest: ``decided_at`` and ``decided_by_actor`` are set together, exactly for ``ACCEPTED`` and
  ``DECLINED`` rows, and an ``AI`` candidate's provider is ``ai:<adapter>``;
* ``images``: exactly one owner (Work, Release or Holding), a server-generated relative
  ``storage_key`` (UNIQUE; never absolute, never ``..``), the sanitised master's MIME type,
  dimensions, size and SHA-256, the ``variants`` JSON array, provider attribution (a provider
  image must carry ``attribution`` and ``provider``), at most one primary per owner (three partial
  UNIQUE indexes) and an index on each owner FK (INV-22);
* ``works.field_provenance`` and ``releases.field_provenance``: nullable JSON objects
  ``{field: {source, evidence, confidence, user_confirmed, accepted_by, at, …}}`` (ADR-0005 §3).
  Existing rows keep NULL ("no provenance recorded"), which the service reads as "every stored
  field was entered by a person" (M1-M3 rows were all typed or scanned by people).

No existing row changes: the two new columns start NULL and the new tables start empty, so there
is no data rewrite, no audit row and no search-index rebuild (the FTS document does not read any
DB-004 table).

Forward-only (D12). Everything runs in the single upgrade transaction (SQLite transactional DDL),
so a failure leaves the database exactly at ``db002_catalog``.

Recovery notes:

* **Before the upgrade** the app takes a pre-migration snapshot automatically when
  ``AUTO_MIGRATE=true`` and the database is not empty
  (``$BACKUP_DIR/pre-migration-db002_catalog-<UTC stamp>.sqlite3``, or ``$DATA_DIR/backups``).
  ``accession-admin migrate`` does the same.
* **The upgrade failed**: nothing was committed; the database is still at ``db002_catalog``. Fix
  the cause (the log names the failing statement) and restart, or keep running the previous
  image.
* **The upgrade succeeded but the release must be rolled back**: stop the container, restore the
  pre-migration snapshot with ``accession-admin restore-snapshot --force <file>`` and start the
  previous image. Candidates, jobs and images recorded after the upgrade are lost (image files
  written under ``$DATA_DIR/images`` after the upgrade become orphans; delete them or keep them
  for a later re-upload); there is no down-migration.

Revision ID: db004_metadata_images
Revises: db002_catalog
Create Date: 2026-11-07
"""

from __future__ import annotations

from alembic import op

revision = "db004_metadata_images"
down_revision = "db002_catalog"
branch_labels = None
depends_on = None

NOW = "(strftime('%Y-%m-%dT%H:%M:%fZ','now'))"

JOB_TYPES = "('METADATA_FETCH','IMAGE_VARIANTS','AI_CANDIDATE','EXPORT_CREATE','BACKUP_CREATE')"
JOB_STATES = "('PENDING','RUNNING','SUCCEEDED','FAILED','CANCELLED')"
CONFIDENCE = "('EXACT_IDENTIFIER','PROBABLE_WORK','TITLE_ONLY','UNVERIFIED_RELEASE')"
INPUT_SCHEMES = (
    "('ISBN_10','ISBN_13','UPC_A','UPC_E','EAN_13','EAN_8','GTIN_14','OPEN_LIBRARY_WORK',"
    "'OPEN_LIBRARY_EDITION','GOOGLE_BOOKS_VOLUME','TMDB_MOVIE','TMDB_TV','CUSTOM')"
)
IMAGE_ROLES = "('COVER','BACK','SPINE','PACKAGING','CONDITION','OTHER')"
#: Masters are re-encoded on ingestion (ADR-0007 §3, security.md T10), so only these remain.
IMAGE_MIME_TYPES = "('image/jpeg','image/png','image/webp')"
#: ``provider_cache.payload`` limit (domain-model §4.6: sanitised, ≤256 KiB).
CACHE_PAYLOAD_MAX = 256 * 1024


def _bool(col: str, default: int) -> str:
    return f"{col} INTEGER NOT NULL DEFAULT {default} CHECK ({col} IN (0,1))"


def _max(col: str, n: int) -> str:
    return f"CHECK ({col} IS NULL OR length({col}) <= {n})"


def _json(col: str, *, nullable: bool, kind: str | None = None) -> str:
    typed = f" AND json_type({col}) = '{kind}'" if kind else ""
    if nullable:
        return f"{col} TEXT CHECK ({col} IS NULL OR (json_valid({col}){typed}))"
    return f"{col} TEXT NOT NULL CHECK (json_valid({col}){typed})"


def _timestamps(mutable: bool = True) -> str:
    cols = [f"created_at TEXT NOT NULL DEFAULT {NOW}"]
    if mutable:
        cols.append(f"updated_at TEXT NOT NULL DEFAULT {NOW}")
    return ",\n    ".join(cols)


SHA256 = "GLOB '" + "[0-9a-f]" * 64 + "'"

SCHEMA: list[str] = [
    # ------------------------------------------------------------------ 4.6 jobs
    f"""
CREATE TABLE jobs (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL CHECK (type IN {JOB_TYPES}),
    state TEXT NOT NULL DEFAULT 'PENDING' CHECK (state IN {JOB_STATES}),
    {_json("payload", nullable=False, kind="object")},
    actor_kind TEXT NOT NULL CHECK (actor_kind IN ('user','agent','system')),
    actor_id TEXT NOT NULL CHECK (length(actor_id) BETWEEN 1 AND 100),
    actor_label TEXT NOT NULL CHECK (length(actor_label) BETWEEN 1 AND 100),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    max_attempts INTEGER NOT NULL DEFAULT 5 CHECK (max_attempts BETWEEN 1 AND 100),
    run_after TEXT NOT NULL DEFAULT {NOW},
    lease_expires_at TEXT,
    claimed_at TEXT,
    last_error TEXT {_max("last_error", 2000)},
    {_json("result", nullable=True, kind="object")},
    dedupe_key TEXT CHECK (dedupe_key IS NULL OR length(dedupe_key) BETWEEN 1 AND 200),
    completed_at TEXT,
    {_timestamps()},
    CHECK (state <> 'RUNNING' OR lease_expires_at IS NOT NULL),
    CHECK (attempts <= max_attempts)
)""",
    "CREATE UNIQUE INDEX ux_jobs_active_dedupe ON jobs (type, dedupe_key) "
    "WHERE dedupe_key IS NOT NULL AND state IN ('PENDING','RUNNING')",
    "CREATE INDEX ix_jobs_state_run_after ON jobs (state, run_after)",
    # ------------------------------------------------------------------ 4.6 provider_cache
    f"""
CREATE TABLE provider_cache (
    provider TEXT NOT NULL CHECK (length(provider) BETWEEN 1 AND 64),
    cache_key TEXT NOT NULL CHECK (length(cache_key) BETWEEN 1 AND 500),
    outcome TEXT NOT NULL CHECK (outcome IN ('FOUND','NOT_FOUND','ERROR')),
    http_status INTEGER CHECK (http_status IS NULL OR http_status BETWEEN 100 AND 599),
    payload TEXT CHECK (payload IS NULL OR (json_valid(payload)
        AND length(CAST(payload AS BLOB)) <= {CACHE_PAYLOAD_MAX})),
    payload_sha256 TEXT CHECK (payload_sha256 IS NULL OR payload_sha256 {SHA256}),
    attribution TEXT {_max("attribution", 500)},
    fetched_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    {_timestamps()},
    PRIMARY KEY (provider, cache_key),
    CHECK ((payload IS NULL) = (payload_sha256 IS NULL))
)""",
    "CREATE INDEX ix_provider_cache_expires_at ON provider_cache (expires_at)",
    # ------------------------------------------------------------------ 4.6 metadata_candidates
    f"""
CREATE TABLE metadata_candidates (
    id TEXT PRIMARY KEY,
    source_kind TEXT NOT NULL CHECK (source_kind IN ('PROVIDER','AI')),
    provider TEXT NOT NULL CHECK (length(provider) BETWEEN 1 AND 64),
    provider_item_id TEXT {_max("provider_item_id", 200)},
    candidate_kind TEXT NOT NULL CHECK (candidate_kind IN ('WORK','RELEASE','WORK_AND_RELEASE')),
    lookup_scheme TEXT CHECK (lookup_scheme IS NULL OR lookup_scheme IN {INPUT_SCHEMES}),
    lookup_value TEXT {_max("lookup_value", 64)},
    matched_work_id TEXT REFERENCES works (id) ON DELETE RESTRICT,
    matched_release_id TEXT REFERENCES releases (id) ON DELETE RESTRICT,
    {_json("suggested", nullable=False, kind="object")},
    confidence_category TEXT NOT NULL CHECK (confidence_category IN {CONFIDENCE}),
    {_json("provenance", nullable=False, kind="object")},
    provider_cache_key TEXT {_max("provider_cache_key", 500)},
    status TEXT NOT NULL DEFAULT 'OPEN'
        CHECK (status IN ('OPEN','ACCEPTED','DECLINED','EXPIRED')),
    job_id TEXT REFERENCES jobs (id) ON DELETE RESTRICT,
    expires_at TEXT NOT NULL,
    decided_at TEXT,
    decided_by_actor TEXT {_max("decided_by_actor", 100)},
    created_by_actor TEXT NOT NULL,
    {_timestamps()},
    CHECK ((lookup_scheme IS NULL) = (lookup_value IS NULL)),
    CHECK ((decided_at IS NULL) = (decided_by_actor IS NULL)),
    CHECK ((status IN ('ACCEPTED','DECLINED')) = (decided_at IS NOT NULL)),
    CHECK ((source_kind = 'AI') = (provider GLOB 'ai:?*'))
)""",
    "CREATE INDEX ix_metadata_candidates_lookup ON metadata_candidates "
    "(lookup_scheme, lookup_value)",
    "CREATE INDEX ix_metadata_candidates_status_expires ON metadata_candidates "
    "(status, expires_at)",
    "CREATE INDEX ix_metadata_candidates_matched_work_id ON metadata_candidates (matched_work_id)",
    "CREATE INDEX ix_metadata_candidates_job_id ON metadata_candidates (job_id)",
    # ------------------------------------------------------------------ 4.4 images (INV-22)
    f"""
CREATE TABLE images (
    id TEXT PRIMARY KEY,
    work_id TEXT REFERENCES works (id) ON DELETE RESTRICT,
    release_id TEXT REFERENCES releases (id) ON DELETE RESTRICT,
    holding_id TEXT REFERENCES holdings (id) ON DELETE RESTRICT,
    role TEXT NOT NULL CHECK (role IN {IMAGE_ROLES}),
    storage_key TEXT NOT NULL UNIQUE CHECK (length(storage_key) BETWEEN 1 AND 300
        AND substr(storage_key, 1, 1) <> '/' AND storage_key NOT GLOB '*..*'
        AND storage_key NOT GLOB '*\\*'),
    mime_type TEXT NOT NULL CHECK (mime_type IN {IMAGE_MIME_TYPES}),
    width INTEGER NOT NULL CHECK (width > 0),
    height INTEGER NOT NULL CHECK (height > 0),
    byte_size INTEGER NOT NULL CHECK (byte_size > 0),
    sha256 TEXT NOT NULL CHECK (sha256 {SHA256}),
    variants TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(variants)
        AND json_type(variants) = 'array'),
    source TEXT NOT NULL CHECK (source IN ('USER_UPLOAD','PROVIDER')),
    provider TEXT {_max("provider", 64)},
    attribution TEXT {_max("attribution", 500)},
    source_url TEXT CHECK (source_url IS NULL OR (length(source_url) <= 1000
        AND source_url GLOB 'https://?*')),
    {_bool("is_primary", 0)},
    position INTEGER NOT NULL DEFAULT 0 CHECK (position >= 0),
    created_by_actor TEXT NOT NULL,
    {_timestamps()},
    CHECK ((work_id IS NOT NULL) + (release_id IS NOT NULL) + (holding_id IS NOT NULL) = 1),
    CHECK (source = 'USER_UPLOAD' OR (attribution IS NOT NULL AND provider IS NOT NULL))
)""",
    "CREATE INDEX ix_images_work_id ON images (work_id)",
    "CREATE INDEX ix_images_release_id ON images (release_id)",
    "CREATE INDEX ix_images_holding_id ON images (holding_id)",
    "CREATE UNIQUE INDEX ux_images_primary_work ON images (work_id) "
    "WHERE is_primary = 1 AND work_id IS NOT NULL",
    "CREATE UNIQUE INDEX ux_images_primary_release ON images (release_id) "
    "WHERE is_primary = 1 AND release_id IS NOT NULL",
    "CREATE UNIQUE INDEX ux_images_primary_holding ON images (holding_id) "
    "WHERE is_primary = 1 AND holding_id IS NOT NULL",
    # ------------------------------------------------------------------ field provenance
    "ALTER TABLE works ADD COLUMN field_provenance TEXT CHECK (field_provenance IS NULL OR "
    "(json_valid(field_provenance) AND json_type(field_provenance) = 'object'))",
    "ALTER TABLE releases ADD COLUMN field_provenance TEXT CHECK (field_provenance IS NULL OR "
    "(json_valid(field_provenance) AND json_type(field_provenance) = 'object'))",
]


def upgrade() -> None:
    bind = op.get_bind()
    for statement in SCHEMA:
        # exec_driver_sql: no bind-parameter parsing of the literal SQL (e.g. strftime formats).
        bind.exec_driver_sql(statement.strip())
    problems = bind.exec_driver_sql("PRAGMA foreign_key_check").all()
    if problems:  # pragma: no cover - nothing references the new tables yet
        raise RuntimeError(f"foreign key check failed after DB-004: {problems[:5]}")


def downgrade() -> None:
    raise NotImplementedError(
        "Migrations are forward-only; restore the pre-migration snapshot (D12)."
    )
