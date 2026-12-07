"""DB-006 (M6): proposals, their typed operations, and ``agent_tokens.rotated_at``.

Adds the tables of docs/domain-model.md §4.6 and api-contract §13:

* ``proposals``: status ``PENDING``/``APPROVED``/``REJECTED``/``WITHDRAWN``, origin
  ``DIRECT``/``REVIEW_FALLBACK``, the submitter (``user``/``agent``; an agent always has a
  sponsor), rationale, confidence category, evidence and review reasons (JSON), the reviewer
  and decision (recorded exactly when decided), ``withdrawn_at``, ``break_glass`` (approval
  only, INV-28), ``modified_by_reviewer``, ``applied_result`` (exactly when APPROVED) and a
  revision;
* ``proposal_operations``: one typed command per row (``seq`` ≥1, unique per proposal), its
  target and the revision it expects (``CHECK ((target_id IS NULL) = (expected_revision IS
  NULL))``, INV-28), the validated payload, the field diff at submission, the revisions of every
  entity it relies on (``base_revisions``) and, once applied, its result;
* ``agent_tokens.rotated_at`` (NULL on existing rows).

The new tables start empty and the new column is NULL: no data rewrite, no audit row, no
search-index rebuild.

Forward-only (D12). Everything runs in the single upgrade transaction (SQLite transactional DDL),
so a failure leaves the database exactly at ``db005_activity``.

Recovery notes:

* **Before the upgrade** the app takes a pre-migration snapshot automatically when
  ``AUTO_MIGRATE=true`` and the database is not empty
  (``$BACKUP_DIR/pre-migration-db005_activity-<UTC stamp>.sqlite3``, or ``$DATA_DIR/backups``).
  ``accession-admin migrate`` does the same.
* **The upgrade failed**: nothing was committed; the database is still at ``db005_activity``.
  Fix the cause (the log names the failing statement) and restart, or keep running the previous
  image.
* **The upgrade succeeded but the release must be rolled back**: stop the container, restore the
  pre-migration snapshot with ``accession-admin restore-snapshot --force <file>`` and start the
  previous image. Proposals filed after the upgrade are lost; there is no down-migration.

Revision ID: db006_proposals
Revises: db005_activity
Create Date: 2026-11-08
"""

from __future__ import annotations

from alembic import op

revision = "db006_proposals"
down_revision = "db005_activity"
branch_labels = None
depends_on = None

NOW = "(strftime('%Y-%m-%dT%H:%M:%fZ','now'))"
STATUSES = "('PENDING','APPROVED','REJECTED','WITHDRAWN')"
CONFIDENCE = "('EXACT_IDENTIFIER','PROBABLE_WORK','TITLE_ONLY','UNVERIFIED_RELEASE')"


def _json(col: str, *, nullable: bool = True) -> str:
    null = f"{col} IS NULL OR " if nullable else ""
    return f"CHECK ({null}json_valid({col}))"


SCHEMA: list[str] = [
    "ALTER TABLE agent_tokens ADD COLUMN rotated_at TEXT",
    f"""
CREATE TABLE proposals (
    id TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN {STATUSES}),
    origin TEXT NOT NULL CHECK (origin IN ('DIRECT','REVIEW_FALLBACK')),
    submitter_actor_kind TEXT NOT NULL CHECK (submitter_actor_kind IN ('user','agent')),
    submitter_actor_id TEXT NOT NULL,
    submitter_label TEXT NOT NULL,
    sponsor_user_id TEXT REFERENCES users (id) ON DELETE RESTRICT,
    rationale TEXT CHECK (rationale IS NULL OR length(rationale) <= 4000),
    confidence_category TEXT CHECK (confidence_category IS NULL
        OR confidence_category IN {CONFIDENCE}),
    evidence TEXT NOT NULL DEFAULT '{{}}' {_json("evidence", nullable=False)},
    review_reasons TEXT NOT NULL DEFAULT '[]' {_json("review_reasons", nullable=False)},
    reviewer_user_id TEXT REFERENCES users (id) ON DELETE RESTRICT,
    reviewed_at TEXT,
    review_note TEXT CHECK (review_note IS NULL OR length(review_note) <= 2000),
    withdrawn_at TEXT,
    break_glass INTEGER NOT NULL DEFAULT 0 CHECK (break_glass IN (0, 1)),
    modified_by_reviewer INTEGER NOT NULL DEFAULT 0 CHECK (modified_by_reviewer IN (0, 1)),
    applied_result TEXT {_json("applied_result")},
    source_request_id TEXT,
    revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    created_at TEXT NOT NULL DEFAULT {NOW},
    updated_at TEXT NOT NULL DEFAULT {NOW},
    CHECK (submitter_actor_kind <> 'agent' OR sponsor_user_id IS NOT NULL),
    CHECK ((status IN ('APPROVED','REJECTED')) = (reviewer_user_id IS NOT NULL)),
    CHECK ((reviewer_user_id IS NULL) = (reviewed_at IS NULL)),
    CHECK ((status = 'WITHDRAWN') = (withdrawn_at IS NOT NULL)),
    CHECK ((status = 'APPROVED') = (applied_result IS NOT NULL)),
    CHECK (break_glass = 0 OR status = 'APPROVED'),
    CHECK (modified_by_reviewer = 0 OR status = 'APPROVED'),
    CHECK (break_glass = 1 OR submitter_actor_kind <> 'user' OR reviewer_user_id IS NULL
        OR reviewer_user_id <> submitter_actor_id)
)""",
    "CREATE INDEX ix_proposals_status_created ON proposals (status, created_at)",
    "CREATE INDEX ix_proposals_submitter ON proposals (submitter_actor_kind, submitter_actor_id)",
    f"""
CREATE TABLE proposal_operations (
    id TEXT PRIMARY KEY,
    proposal_id TEXT NOT NULL REFERENCES proposals (id) ON DELETE RESTRICT,
    seq INTEGER NOT NULL CHECK (seq >= 1),
    command TEXT NOT NULL CHECK (length(command) BETWEEN 1 AND 64),
    target_entity_type TEXT,
    target_id TEXT,
    expected_revision INTEGER CHECK (expected_revision IS NULL OR expected_revision >= 1),
    payload TEXT NOT NULL DEFAULT '{{}}' {_json("payload", nullable=False)},
    diff TEXT NOT NULL DEFAULT '[]' {_json("diff", nullable=False)},
    base_revisions TEXT NOT NULL DEFAULT '[]' {_json("base_revisions", nullable=False)},
    result TEXT {_json("result")},
    created_at TEXT NOT NULL DEFAULT {NOW},
    UNIQUE (proposal_id, seq),
    CHECK ((target_id IS NULL) = (expected_revision IS NULL)),
    CHECK ((target_id IS NULL) = (target_entity_type IS NULL))
)""",
    "CREATE INDEX ix_proposal_operations_target ON proposal_operations (target_id)",
]


def upgrade() -> None:
    bind = op.get_bind()
    for statement in SCHEMA:
        bind.exec_driver_sql(statement.strip())
    problems = bind.exec_driver_sql("PRAGMA foreign_key_check").all()
    if problems:  # pragma: no cover - the new tables are empty
        raise RuntimeError(f"foreign key check failed after DB-006: {problems[:5]}")


def downgrade() -> None:
    raise NotImplementedError(
        "Migrations are forward-only; restore the pre-migration snapshot (D12)."
    )
