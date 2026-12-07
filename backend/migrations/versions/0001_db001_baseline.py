"""DB-001 baseline (M1): identity, minimal catalog core, audit, idempotency, settings, FTS.

Exactly the DB-001 subset of docs/domain-model.md §7. Columns that later migrations add are
deliberately absent: ``works.field_provenance`` / ``releases.field_provenance`` (DB-004),
``release_contents.all_seasons_known`` (DB-002), ``holdings.location_id`` /
``holdings.digital_provider_id`` and the kind/place CHECK (DB-002), ``agent_tokens.rotated_at``
(DB-006).

The DDL is written as SQL on purpose (plan §3.2): CHECK expressions, partial indexes, the
append-only triggers and the FTS5 table must match the domain model text exactly.

Recovery notes: this is the first revision, so there is no earlier schema to return to. A failed
upgrade leaves the database empty (the migration runs in one transaction); delete
``$DATA_DIR/db/catalog.sqlite3`` and start again.

Revision ID: db001_baseline
Revises:
Create Date: 2026-11-07
"""

from __future__ import annotations

from alembic import op

revision = "db001_baseline"
down_revision = None
branch_labels = None
depends_on = None

NOW = "(strftime('%Y-%m-%dT%H:%M:%fZ','now'))"
DATE_GLOB = "'[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'"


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
METADATA_STATE = (
    "metadata_state TEXT NOT NULL DEFAULT 'PROVISIONAL' "
    "CHECK (metadata_state IN ('VERIFIED','PROVISIONAL','NEEDS_VERIFICATION'))"
)

STATEMENTS: list[str] = [
    # ------------------------------------------------------------------ 4.2 work_types (seeded)
    f"""
CREATE TABLE work_types (
    code TEXT PRIMARY KEY,
    display_name TEXT NOT NULL CHECK (length(display_name) BETWEEN 1 AND 60),
    activity_type TEXT NOT NULL CHECK (activity_type IN ('READ','WATCH')),
    sort_order INTEGER NOT NULL,
    {_timestamps(mutable=False)}
)""",
    """
INSERT INTO work_types (code, display_name, activity_type, sort_order) VALUES
    ('BOOK', 'Book', 'READ', 1),
    ('FILM', 'Film', 'WATCH', 2),
    ('TV_SERIES', 'TV series', 'WATCH', 3)""",
    # ------------------------------------------------------------------ 4.1 identity and access
    f"""
CREATE TABLE people (
    id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL CHECK (length(display_name) BETWEEN 1 AND 100),
    notes TEXT {_max("notes", 1000)},
    {_bool("is_active", 1)},
    {_timestamps()}
)""",
    "CREATE UNIQUE INDEX ux_people_display_name ON people (display_name COLLATE NOCASE)",
    f"""
CREATE TABLE users (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE
        CHECK (username = lower(username))
        CHECK (length(username) BETWEEN 3 AND 32 AND substr(username, 1, 1) GLOB '[a-z0-9]'
            AND username NOT GLOB '*[^a-z0-9._-]*'),
    display_name TEXT NOT NULL CHECK (length(display_name) BETWEEN 1 AND 100),
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('admin','editor','viewer')),
    {_bool("can_review", 0)},
    person_id TEXT UNIQUE REFERENCES people (id) ON DELETE RESTRICT,
    {_bool("is_active", 1)},
    password_changed_at TEXT NOT NULL DEFAULT {NOW},
    last_login_at TEXT,
    {_timestamps()},
    CHECK (can_review = 0 OR role = 'editor')
)""",
    f"""
CREATE TABLE user_person_access (
    user_id TEXT NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
    person_id TEXT NOT NULL REFERENCES people (id) ON DELETE RESTRICT,
    permission TEXT NOT NULL CHECK (permission IN ('view','edit')),
    granted_by_actor TEXT NOT NULL,
    {_timestamps(mutable=False)},
    PRIMARY KEY (user_id, person_id)
)""",
    "CREATE INDEX ix_user_person_access_person_id ON user_person_access (person_id)",
    f"""
CREATE TABLE user_sessions (
    session_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
    csrf_token TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT {NOW},
    last_seen_at TEXT NOT NULL DEFAULT {NOW},
    idle_expires_at TEXT NOT NULL,
    absolute_expires_at TEXT NOT NULL,
    client_ip TEXT,
    user_agent TEXT {_max("user_agent", 200)}
)""",
    "CREATE INDEX ix_user_sessions_user_id ON user_sessions (user_id)",
    "CREATE INDEX ix_user_sessions_idle_expires_at ON user_sessions (idle_expires_at)",
    f"""
CREATE TABLE agent_tokens (
    id TEXT PRIMARY KEY,
    public_id TEXT NOT NULL UNIQUE
        CHECK (length(public_id) = 12 AND public_id NOT GLOB '*[^a-z0-9]*'),
    secret_sha256 TEXT NOT NULL,
    name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 40 AND substr(name, 1, 1) GLOB '[a-z0-9]'
        AND name NOT GLOB '*[^a-z0-9_-]*'),
    description TEXT {_max("description", 500)},
    sponsor_user_id TEXT NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
    scopes TEXT NOT NULL CHECK (json_valid(scopes) AND json_type(scopes) = 'array'),
    default_person_id TEXT REFERENCES people (id) ON DELETE RESTRICT,
    expires_at TEXT,
    last_used_at TEXT,
    created_by_user_id TEXT NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
    revoked_at TEXT,
    revoked_by_user_id TEXT REFERENCES users (id) ON DELETE RESTRICT,
    {_timestamps()},
    CHECK ((revoked_at IS NULL) = (revoked_by_user_id IS NULL))
)""",
    "CREATE UNIQUE INDEX ux_agent_tokens_active_name ON agent_tokens (name) WHERE revoked_at IS NULL",
    "CREATE INDEX ix_agent_tokens_sponsor_user_id ON agent_tokens (sponsor_user_id)",
    f"""
CREATE TABLE agent_token_person_access (
    token_id TEXT NOT NULL REFERENCES agent_tokens (id) ON DELETE RESTRICT,
    person_id TEXT NOT NULL REFERENCES people (id) ON DELETE RESTRICT,
    permission TEXT NOT NULL CHECK (permission IN ('view','edit')),
    {_timestamps(mutable=False)},
    PRIMARY KEY (token_id, person_id)
)""",
    f"""
CREATE TABLE app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL CHECK (json_valid(value)),
    updated_by_actor TEXT NOT NULL,
    {_timestamps()}
)""",
    # ------------------------------------------------------------------ 4.2 catalog core
    f"""
CREATE TABLE works (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL REFERENCES work_types (code) ON DELETE RESTRICT,
    title TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND 500 AND title = trim(title)),
    sort_title TEXT {_max("sort_title", 500)},
    description TEXT {_max("description", 10000)},
    original_year INTEGER CHECK (original_year BETWEEN 1 AND 9999),
    primary_language TEXT {_max("primary_language", 35)},
    {METADATA_STATE},
    {REVISION},
    {ACTORS},
    {_timestamps()}
)""",
    "CREATE INDEX ix_works_type_sort ON works (type, COALESCE(sort_title, title) COLLATE NOCASE, id)",
    "CREATE INDEX ix_works_updated_at ON works (updated_at)",
    "CREATE INDEX ix_works_metadata_state ON works (metadata_state)",
    f"""
CREATE TABLE releases (
    id TEXT PRIMARY KEY,
    display_name TEXT {_max("display_name", 300)},
    edition_name TEXT {_max("edition_name", 200)},
    publisher_or_studio TEXT {_max("publisher_or_studio", 200)},
    release_year INTEGER CHECK (release_year BETWEEN 1 AND 9999),
    release_date TEXT CHECK (release_date IS NULL OR release_date GLOB {DATE_GLOB}),
    region_code TEXT {_max("region_code", 16)},
    language TEXT {_max("language", 35)},
    packaging TEXT {_max("packaging", 100)},
    cut TEXT CHECK (cut IS NULL OR cut IN
        ('THEATRICAL','EXTENDED','DIRECTORS_CUT','UNRATED','OTHER','UNKNOWN')),
    {METADATA_STATE},
    notes TEXT {_max("notes", 4000)},
    {REVISION},
    {ACTORS},
    {_timestamps()},
    CHECK (release_date IS NULL OR (release_year IS NOT NULL
        AND release_year = CAST(substr(release_date, 1, 4) AS INTEGER)))
)""",
    "CREATE INDEX ix_releases_metadata_state ON releases (metadata_state)",
    "CREATE INDEX ix_releases_updated_at ON releases (updated_at)",
    f"""
CREATE TABLE release_contents (
    id TEXT PRIMARY KEY,
    release_id TEXT NOT NULL REFERENCES releases (id) ON DELETE RESTRICT,
    work_id TEXT NOT NULL REFERENCES works (id) ON DELETE RESTRICT,
    sequence INTEGER NOT NULL CHECK (sequence >= 1),
    content_role TEXT NOT NULL DEFAULT 'MAIN' CHECK (content_role IN ('MAIN','BONUS','OTHER')),
    notes TEXT {_max("notes", 1000)},
    {_timestamps(mutable=False)},
    UNIQUE (release_id, sequence),
    UNIQUE (release_id, work_id)
)""",
    "CREATE INDEX ix_release_contents_work_id ON release_contents (work_id)",
    # ------------------------------------------------------------------ 4.3 inventory
    f"""
CREATE TABLE holdings (
    id TEXT PRIMARY KEY,
    release_id TEXT NOT NULL REFERENCES releases (id) ON DELETE RESTRICT,
    ownership_kind TEXT NOT NULL
        CHECK (ownership_kind IN ('PHYSICAL','OWNED_FILE','STOREFRONT_ENTITLEMENT')),
    owner_person_id TEXT REFERENCES people (id) ON DELETE RESTRICT,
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
    CHECK ((purchase_amount_minor IS NULL) = (currency_code IS NULL))
)""",
    "CREATE INDEX ix_holdings_release_id ON holdings (release_id)",
    "CREATE INDEX ix_holdings_owner_person_id ON holdings (owner_person_id)",
    "CREATE INDEX ix_holdings_status ON holdings (status)",
    # ------------------------------------------------------------------ 4.6 audit (append-only)
    f"""
CREATE TABLE audit_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    occurred_at TEXT NOT NULL DEFAULT {NOW},
    command_id TEXT NOT NULL,
    actor_kind TEXT NOT NULL CHECK (actor_kind IN ('user','agent','system')),
    actor_id TEXT NOT NULL,
    actor_label TEXT NOT NULL,
    sponsor_user_id TEXT,
    request_id TEXT,
    idempotency_key_sha256 TEXT,
    proposal_id TEXT,
    action TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    work_id TEXT,
    person_id TEXT,
    before TEXT CHECK (before IS NULL OR json_valid(before)),
    after TEXT CHECK (after IS NULL OR json_valid(after)),
    summary TEXT NOT NULL CHECK (length(summary) <= 500),
    CHECK (actor_kind <> 'agent' OR sponsor_user_id IS NOT NULL)
)""",
    "CREATE INDEX ix_audit_events_occurred_at ON audit_events (occurred_at)",
    "CREATE INDEX ix_audit_events_entity ON audit_events (entity_type, entity_id, seq)",
    "CREATE INDEX ix_audit_events_actor ON audit_events (actor_kind, actor_id, seq)",
    "CREATE INDEX ix_audit_events_person ON audit_events (person_id, seq)",
    """
CREATE TRIGGER audit_events_no_update BEFORE UPDATE ON audit_events
BEGIN
    SELECT RAISE(ABORT, 'audit is append-only');
END""",
    """
CREATE TRIGGER audit_events_no_delete BEFORE DELETE ON audit_events
BEGIN
    SELECT RAISE(ABORT, 'audit is append-only');
END""",
    # ------------------------------------------------------------------ 4.6 idempotency (D17)
    f"""
CREATE TABLE idempotency_records (
    id TEXT PRIMARY KEY,
    actor_kind TEXT NOT NULL CHECK (actor_kind IN ('user','agent','system')),
    actor_id TEXT NOT NULL,
    operation TEXT NOT NULL,
    key_sha256 TEXT NOT NULL,
    request_fingerprint TEXT NOT NULL,
    response_status INTEGER NOT NULL CHECK (response_status BETWEEN 200 AND 299),
    response_body TEXT NOT NULL CHECK (json_valid(response_body)),
    resource_type TEXT,
    resource_id TEXT,
    request_id TEXT,
    created_at TEXT NOT NULL DEFAULT {NOW},
    expires_at TEXT NOT NULL,
    UNIQUE (actor_kind, actor_id, operation, key_sha256)
)""",
    "CREATE INDEX ix_idempotency_records_expires_at ON idempotency_records (expires_at)",
    # ------------------------------------------------------------------ 4.6 search (D10)
    """
CREATE TABLE search_docs (
    doc_rowid INTEGER PRIMARY KEY,
    work_id TEXT NOT NULL UNIQUE REFERENCES works (id) ON DELETE RESTRICT
)""",
    """
CREATE VIRTUAL TABLE search_index USING fts5(
    title, creators, series, releases, identifiers,
    tokenize = 'unicode61 remove_diacritics 2',
    prefix = '2 3'
)""",
]


def upgrade() -> None:
    bind = op.get_bind()
    for statement in STATEMENTS:
        # exec_driver_sql: no bind-parameter parsing of the literal SQL (e.g. strftime formats).
        bind.exec_driver_sql(statement.strip())


def downgrade() -> None:
    raise NotImplementedError(
        "Migrations are forward-only; restore the pre-migration snapshot (D12)."
    )
