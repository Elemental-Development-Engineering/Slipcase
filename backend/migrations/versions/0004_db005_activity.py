"""DB-005 (M5): reading and viewing activity sessions.

Adds ``activity_sessions`` exactly as docs/domain-model.md §4.5 specifies:

* one row per attempt of a person at a Work (rereads and rewatches are new rows, INV-18);
* ``activity_type`` ``READ``/``WATCH`` with the state set of that type (INV-14); the service also
  checks that it matches the Work's type (INV-15);
* optional ``started_on``/``completed_on`` calendar dates (format-checked; never filled in by the
  server): ``completed_on`` only on terminal states, ``completed_on >= started_on``, no
  ``started_on`` on a planned session (INV-16, INV-32);
* optional edition/copy context (``release_id``, ``holding_id``; a holding implies its release,
  INV-17) and ``external_reference_url`` (``http(s)://``, ≤500);
* revision and actor columns (D5);
* indexes ``(person_id, work_id)``, ``(person_id, state)``, ``(person_id, completed_on)``,
  ``(work_id)``, ``(release_id)``, ``(holding_id)``, and the partial UNIQUE
  ``ux_activity_sessions_open`` that allows at most one open (non-terminal) session per person
  and Work (INV-31).

People, ``user_person_access`` and ``agent_token_person_access`` already exist (DB-001). No
existing row changes: the new table starts empty, so there is no data rewrite, no audit row and
no search-index rebuild (activity is never in the FTS document, INV-34).

Forward-only (D12). Everything runs in the single upgrade transaction (SQLite transactional DDL),
so a failure leaves the database exactly at ``db004_metadata_images``.

Recovery notes:

* **Before the upgrade** the app takes a pre-migration snapshot automatically when
  ``AUTO_MIGRATE=true`` and the database is not empty
  (``$BACKUP_DIR/pre-migration-db004_metadata_images-<UTC stamp>.sqlite3``, or
  ``$DATA_DIR/backups``). ``accession-admin migrate`` does the same.
* **The upgrade failed**: nothing was committed; the database is still at
  ``db004_metadata_images``. Fix the cause (the log names the failing statement) and restart, or
  keep running the previous image.
* **The upgrade succeeded but the release must be rolled back**: stop the container, restore the
  pre-migration snapshot with ``accession-admin restore-snapshot --force <file>`` and start the
  previous image. Activity sessions recorded after the upgrade are lost; there is no
  down-migration.

Revision ID: db005_activity
Revises: db004_metadata_images
Create Date: 2026-11-07
"""

from __future__ import annotations

from alembic import op

revision = "db005_activity"
down_revision = "db004_metadata_images"
branch_labels = None
depends_on = None

NOW = "(strftime('%Y-%m-%dT%H:%M:%fZ','now'))"
DATE_GLOB = "'[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'"
READ_STATES = "('WANT_TO_READ','READING','PAUSED','COMPLETED','DID_NOT_FINISH')"
WATCH_STATES = "('PLAN_TO_WATCH','WATCHING','COMPLETED','STOPPED')"
TERMINAL_STATES = "('COMPLETED','DID_NOT_FINISH','STOPPED')"
PLANNED_STATES = "('WANT_TO_READ','PLAN_TO_WATCH')"


def _date(col: str) -> str:
    return f"{col} TEXT CHECK ({col} IS NULL OR {col} GLOB {DATE_GLOB})"


SCHEMA: list[str] = [
    f"""
CREATE TABLE activity_sessions (
    id TEXT PRIMARY KEY,
    person_id TEXT NOT NULL REFERENCES people (id) ON DELETE RESTRICT,
    work_id TEXT NOT NULL REFERENCES works (id) ON DELETE RESTRICT,
    activity_type TEXT NOT NULL CHECK (activity_type IN ('READ','WATCH')),
    state TEXT NOT NULL,
    {_date("started_on")},
    {_date("completed_on")},
    release_id TEXT REFERENCES releases (id) ON DELETE RESTRICT,
    holding_id TEXT REFERENCES holdings (id) ON DELETE RESTRICT,
    external_reference_url TEXT CHECK (external_reference_url IS NULL OR (
        length(external_reference_url) <= 500
        AND (external_reference_url GLOB 'http://?*'
             OR external_reference_url GLOB 'https://?*'))),
    revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    created_by_actor TEXT NOT NULL,
    modified_by_actor TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT {NOW},
    updated_at TEXT NOT NULL DEFAULT {NOW},
    CHECK ((activity_type = 'READ' AND state IN {READ_STATES})
        OR (activity_type = 'WATCH' AND state IN {WATCH_STATES})),
    CHECK (completed_on IS NULL OR state IN {TERMINAL_STATES}),
    CHECK (started_on IS NULL OR completed_on IS NULL OR completed_on >= started_on),
    CHECK (started_on IS NULL OR state NOT IN {PLANNED_STATES}),
    CHECK (holding_id IS NULL OR release_id IS NOT NULL)
)""",
    "CREATE INDEX ix_activity_sessions_person_work ON activity_sessions (person_id, work_id)",
    "CREATE INDEX ix_activity_sessions_person_state ON activity_sessions (person_id, state)",
    "CREATE INDEX ix_activity_sessions_person_completed ON activity_sessions "
    "(person_id, completed_on)",
    "CREATE INDEX ix_activity_sessions_work_id ON activity_sessions (work_id)",
    "CREATE INDEX ix_activity_sessions_release_id ON activity_sessions (release_id)",
    "CREATE INDEX ix_activity_sessions_holding_id ON activity_sessions (holding_id)",
    "CREATE UNIQUE INDEX ux_activity_sessions_open ON activity_sessions (person_id, work_id) "
    f"WHERE state NOT IN {TERMINAL_STATES}",
]


def upgrade() -> None:
    bind = op.get_bind()
    for statement in SCHEMA:
        # exec_driver_sql: no bind-parameter parsing of the literal SQL (e.g. strftime formats).
        bind.exec_driver_sql(statement.strip())
    problems = bind.exec_driver_sql("PRAGMA foreign_key_check").all()
    if problems:  # pragma: no cover - nothing references the new table yet
        raise RuntimeError(f"foreign key check failed after DB-005: {problems[:5]}")


def downgrade() -> None:
    raise NotImplementedError(
        "Migrations are forward-only; restore the pre-migration snapshot (D12)."
    )
