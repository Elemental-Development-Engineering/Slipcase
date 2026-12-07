"""SQLAlchemy 2 ORM models for the DB-001, DB-002, DB-004, DB-005 and DB-006 schema
(domain-model §4).

The Alembic migrations are the source of truth for constraints (CHECKs, partial indexes,
triggers, FTS). These models mirror the columns, keys and server defaults so services can use the
ORM; ``tests/integration/test_migrations.py`` fails if a model and the migrated table disagree on
column names. The FTS5 table ``search_index`` is not mapped; ``accession.services.search_index``
uses SQL for it.
"""

from __future__ import annotations

from sqlalchemy import Float, ForeignKey, Integer, MetaData, PrimaryKeyConstraint, String, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

__all__ = [
    "ActivitySession",
    "AgentToken",
    "AgentTokenPersonAccess",
    "AppSetting",
    "AuditEvent",
    "Base",
    "DigitalProvider",
    "Holding",
    "IdempotencyRecord",
    "Identifier",
    "Image",
    "Job",
    "Location",
    "MediaFormat",
    "MetadataCandidate",
    "Person",
    "Proposal",
    "ProposalOperation",
    "ProviderCache",
    "Release",
    "ReleaseContent",
    "ReleaseFormat",
    "ReleaseSeasonCoverage",
    "SearchDoc",
    "SeriesGroup",
    "SeriesMember",
    "User",
    "UserPersonAccess",
    "UserSession",
    "Work",
    "WorkCreator",
    "WorkType",
]

NOW = text("(strftime('%Y-%m-%dT%H:%M:%fZ','now'))")

NAMING = {
    "ix": "ix_%(table_name)s_%(column_0_name)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)


def _fk(target: str) -> ForeignKey:
    return ForeignKey(target, ondelete="RESTRICT")


class _Created:
    created_at: Mapped[str] = mapped_column(String, server_default=NOW)


class _Timestamps(_Created):
    updated_at: Mapped[str] = mapped_column(String, server_default=NOW)


class _Revisioned(_Timestamps):
    revision: Mapped[int] = mapped_column(Integer, server_default=text("1"))
    created_by_actor: Mapped[str] = mapped_column(String)
    modified_by_actor: Mapped[str] = mapped_column(String)


# --------------------------------------------------------------------------- identity and access


class WorkType(_Created, Base):
    __tablename__ = "work_types"

    code: Mapped[str] = mapped_column(String, primary_key=True)
    display_name: Mapped[str] = mapped_column(String)
    activity_type: Mapped[str] = mapped_column(String)
    sort_order: Mapped[int] = mapped_column(Integer)


class Person(_Timestamps, Base):
    __tablename__ = "people"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    display_name: Mapped[str] = mapped_column(String)
    notes: Mapped[str | None] = mapped_column(String)
    is_active: Mapped[int] = mapped_column(Integer, server_default=text("1"))


class User(_Timestamps, Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    username: Mapped[str] = mapped_column(String, unique=True)
    display_name: Mapped[str] = mapped_column(String)
    password_hash: Mapped[str] = mapped_column(String)
    role: Mapped[str] = mapped_column(String)
    can_review: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    person_id: Mapped[str | None] = mapped_column(String, _fk("people.id"), unique=True)
    is_active: Mapped[int] = mapped_column(Integer, server_default=text("1"))
    password_changed_at: Mapped[str] = mapped_column(String, server_default=NOW)
    last_login_at: Mapped[str | None] = mapped_column(String)


class UserPersonAccess(_Created, Base):
    __tablename__ = "user_person_access"
    __table_args__ = (PrimaryKeyConstraint("user_id", "person_id"),)

    user_id: Mapped[str] = mapped_column(String, _fk("users.id"))
    person_id: Mapped[str] = mapped_column(String, _fk("people.id"))
    permission: Mapped[str] = mapped_column(String)
    granted_by_actor: Mapped[str] = mapped_column(String)


class UserSession(Base):
    __tablename__ = "user_sessions"

    session_hash: Mapped[str] = mapped_column(String, primary_key=True)
    user_id: Mapped[str] = mapped_column(String, _fk("users.id"))
    csrf_token: Mapped[str] = mapped_column(String)
    created_at: Mapped[str] = mapped_column(String, server_default=NOW)
    last_seen_at: Mapped[str] = mapped_column(String, server_default=NOW)
    idle_expires_at: Mapped[str] = mapped_column(String)
    absolute_expires_at: Mapped[str] = mapped_column(String)
    client_ip: Mapped[str | None] = mapped_column(String)
    user_agent: Mapped[str | None] = mapped_column(String)


class AgentToken(_Timestamps, Base):
    __tablename__ = "agent_tokens"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    public_id: Mapped[str] = mapped_column(String, unique=True)
    secret_sha256: Mapped[str] = mapped_column(String)
    name: Mapped[str] = mapped_column(String)
    description: Mapped[str | None] = mapped_column(String)
    sponsor_user_id: Mapped[str] = mapped_column(String, _fk("users.id"))
    scopes: Mapped[str] = mapped_column(String)  # JSON array text
    default_person_id: Mapped[str | None] = mapped_column(String, _fk("people.id"))
    expires_at: Mapped[str | None] = mapped_column(String)
    last_used_at: Mapped[str | None] = mapped_column(String)
    created_by_user_id: Mapped[str] = mapped_column(String, _fk("users.id"))
    revoked_at: Mapped[str | None] = mapped_column(String)
    revoked_by_user_id: Mapped[str | None] = mapped_column(String, _fk("users.id"))
    rotated_at: Mapped[str | None] = mapped_column(String)  # DB-006


class AgentTokenPersonAccess(_Created, Base):
    __tablename__ = "agent_token_person_access"
    __table_args__ = (PrimaryKeyConstraint("token_id", "person_id"),)

    token_id: Mapped[str] = mapped_column(String, _fk("agent_tokens.id"))
    person_id: Mapped[str] = mapped_column(String, _fk("people.id"))
    permission: Mapped[str] = mapped_column(String)


class AppSetting(_Timestamps, Base):
    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String, primary_key=True)
    value: Mapped[str] = mapped_column(String)  # JSON text
    updated_by_actor: Mapped[str] = mapped_column(String)


# --------------------------------------------------------------------------- catalog core


class Work(_Revisioned, Base):
    __tablename__ = "works"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    type: Mapped[str] = mapped_column(String, _fk("work_types.code"))
    title: Mapped[str] = mapped_column(String)
    sort_title: Mapped[str | None] = mapped_column(String)
    description: Mapped[str | None] = mapped_column(String)
    original_year: Mapped[int | None] = mapped_column(Integer)
    primary_language: Mapped[str | None] = mapped_column(String)
    metadata_state: Mapped[str] = mapped_column(String, server_default=text("'PROVISIONAL'"))
    #: DB-004 (ADR-0005 §3): ``{field: {source, evidence, confidence, user_confirmed, …}}``.
    field_provenance: Mapped[str | None] = mapped_column(String)  # JSON object text


class Release(_Revisioned, Base):
    __tablename__ = "releases"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    display_name: Mapped[str | None] = mapped_column(String)
    edition_name: Mapped[str | None] = mapped_column(String)
    publisher_or_studio: Mapped[str | None] = mapped_column(String)
    release_year: Mapped[int | None] = mapped_column(Integer)
    release_date: Mapped[str | None] = mapped_column(String)
    region_code: Mapped[str | None] = mapped_column(String)
    language: Mapped[str | None] = mapped_column(String)
    packaging: Mapped[str | None] = mapped_column(String)
    cut: Mapped[str | None] = mapped_column(String)
    metadata_state: Mapped[str] = mapped_column(String, server_default=text("'PROVISIONAL'"))
    notes: Mapped[str | None] = mapped_column(String)
    #: DB-004 (ADR-0005 §3), as on ``works``.
    field_provenance: Mapped[str | None] = mapped_column(String)  # JSON object text


class ReleaseContent(_Created, Base):
    __tablename__ = "release_contents"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    release_id: Mapped[str] = mapped_column(String, _fk("releases.id"))
    work_id: Mapped[str] = mapped_column(String, _fk("works.id"))
    sequence: Mapped[int] = mapped_column(Integer)
    content_role: Mapped[str] = mapped_column(String, server_default=text("'MAIN'"))
    notes: Mapped[str | None] = mapped_column(String)
    #: DB-002. Only for ``TV_SERIES`` content (else NULL, INV-11); 1 = every season listed.
    all_seasons_known: Mapped[int | None] = mapped_column(Integer)


class WorkCreator(_Created, Base):
    """DB-002. Ordered credits; a child value row edited through its Work (no revision)."""

    __tablename__ = "work_creators"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    work_id: Mapped[str] = mapped_column(String, _fk("works.id"))
    name: Mapped[str] = mapped_column(String)
    role: Mapped[str] = mapped_column(String)
    role_detail: Mapped[str | None] = mapped_column(String)
    position: Mapped[int] = mapped_column(Integer)


class SeriesGroup(_Timestamps, Base):
    """DB-002. Book series / film franchise; unique on ``(name COLLATE NOCASE, kind)``."""

    __tablename__ = "series_groups"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String)
    kind: Mapped[str] = mapped_column(String)
    description: Mapped[str | None] = mapped_column(String)


class SeriesMember(_Created, Base):
    """DB-002. A Work's membership of a series group (never a TV season)."""

    __tablename__ = "series_members"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    series_group_id: Mapped[str] = mapped_column(String, _fk("series_groups.id"))
    work_id: Mapped[str] = mapped_column(String, _fk("works.id"))
    label: Mapped[str | None] = mapped_column(String)
    sort_index: Mapped[float | None] = mapped_column(Float)


class MediaFormat(_Timestamps, Base):
    """DB-002. Format registry keyed by stable ``code``; built-ins are seeded and immutable."""

    __tablename__ = "media_formats"

    code: Mapped[str] = mapped_column(String, primary_key=True)
    display_name: Mapped[str] = mapped_column(String)
    kind: Mapped[str] = mapped_column(String)
    built_in: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    sort_order: Mapped[int] = mapped_column(Integer, server_default=text("1000"))


class ReleaseFormat(_Created, Base):
    """DB-002. One media component of a Release (unique per ``(release, format_code)``)."""

    __tablename__ = "release_formats"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    release_id: Mapped[str] = mapped_column(String, _fk("releases.id"))
    format_code: Mapped[str] = mapped_column(String, _fk("media_formats.code"))
    quantity: Mapped[int | None] = mapped_column(Integer)
    description: Mapped[str | None] = mapped_column(String)
    technical_notes: Mapped[str | None] = mapped_column(String)
    position: Mapped[int] = mapped_column(Integer)


class ReleaseSeasonCoverage(_Created, Base):
    """DB-002. TV season coverage of one ``release_contents`` row (season 0 = specials)."""

    __tablename__ = "release_season_coverage"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    release_content_id: Mapped[str] = mapped_column(String, _fk("release_contents.id"))
    season_number: Mapped[int] = mapped_column(Integer)
    coverage_status: Mapped[str] = mapped_column(String)
    verified: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    episode_subset: Mapped[str | None] = mapped_column(String)
    notes: Mapped[str | None] = mapped_column(String)


# --------------------------------------------------------------------------- inventory


class Location(_Timestamps, Base):
    """DB-002. Hierarchical place (room → bookcase → shelf); no cycles, depth ≤ 8 (INV-13)."""

    __tablename__ = "locations"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String)
    parent_id: Mapped[str | None] = mapped_column(String, _fk("locations.id"))
    sort_order: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    notes: Mapped[str | None] = mapped_column(String)
    revision: Mapped[int] = mapped_column(Integer, server_default=text("1"))


class DigitalProvider(_Timestamps, Base):
    """DB-002. Where a digital holding lives; a provider row is not proof of ownership."""

    __tablename__ = "digital_providers"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    label: Mapped[str] = mapped_column(String)
    kind: Mapped[str] = mapped_column(String)
    website_url: Mapped[str | None] = mapped_column(String)
    notes: Mapped[str | None] = mapped_column(String)
    revision: Mapped[int] = mapped_column(Integer, server_default=text("1"))


class Holding(_Revisioned, Base):
    __tablename__ = "holdings"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    release_id: Mapped[str] = mapped_column(String, _fk("releases.id"))
    ownership_kind: Mapped[str] = mapped_column(String)
    owner_person_id: Mapped[str | None] = mapped_column(String, _fk("people.id"))
    #: DB-002 (INV-04): PHYSICAL only.
    location_id: Mapped[str | None] = mapped_column(String, _fk("locations.id"))
    #: DB-002 (INV-04): OWNED_FILE / STOREFRONT_ENTITLEMENT only.
    digital_provider_id: Mapped[str | None] = mapped_column(String, _fk("digital_providers.id"))
    status: Mapped[str] = mapped_column(String, server_default=text("'OWNED'"))
    condition: Mapped[str | None] = mapped_column(String)
    acquired_on: Mapped[str | None] = mapped_column(String)
    purchase_amount_minor: Mapped[int | None] = mapped_column(Integer)
    currency_code: Mapped[str | None] = mapped_column(String)
    notes: Mapped[str | None] = mapped_column(String)


# --------------------------------------------------------------------------- activity (DB-005)


class ActivitySession(_Revisioned, Base):
    """A person's reading/watching attempt at a Work (domain-model §4.5). Rereads are new rows."""

    __tablename__ = "activity_sessions"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    person_id: Mapped[str] = mapped_column(String, _fk("people.id"))
    work_id: Mapped[str] = mapped_column(String, _fk("works.id"))
    activity_type: Mapped[str] = mapped_column(String)
    state: Mapped[str] = mapped_column(String)
    started_on: Mapped[str | None] = mapped_column(String)
    completed_on: Mapped[str | None] = mapped_column(String)
    release_id: Mapped[str | None] = mapped_column(String, _fk("releases.id"))
    holding_id: Mapped[str | None] = mapped_column(String, _fk("holdings.id"))
    external_reference_url: Mapped[str | None] = mapped_column(String)


# --------------------------------------------------------------------------- identifiers


class Identifier(_Created, Base):
    """DB-002. Exactly one owner (Work or Release); immutable (corrections delete + re-add).

    ``scheme`` / ``normalized_value`` are the canonical storage form and ``match_key`` the
    zero-padded GTIN-14 of GTIN-family/ISBN codes (domain-model §4.4, §6).
    """

    __tablename__ = "identifiers"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    work_id: Mapped[str | None] = mapped_column(String, _fk("works.id"))
    release_id: Mapped[str | None] = mapped_column(String, _fk("releases.id"))
    scheme: Mapped[str] = mapped_column(String)
    input_scheme: Mapped[str | None] = mapped_column(String)
    raw_value: Mapped[str] = mapped_column(String)
    normalized_value: Mapped[str] = mapped_column(String)
    match_key: Mapped[str | None] = mapped_column(String)
    symbology: Mapped[str | None] = mapped_column(String)
    source: Mapped[str] = mapped_column(String)
    source_detail: Mapped[str | None] = mapped_column(String)
    custom_label: Mapped[str | None] = mapped_column(String)
    validation_state: Mapped[str] = mapped_column(String)
    evidence: Mapped[str | None] = mapped_column(String)  # JSON text
    created_by_actor: Mapped[str] = mapped_column(String)


class Image(_Timestamps, Base):
    """DB-004. A stored image with exactly one owner (INV-22); files live under
    ``$DATA_DIR/images`` at the server-generated ``storage_key`` (ADR-0007)."""

    __tablename__ = "images"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    work_id: Mapped[str | None] = mapped_column(String, _fk("works.id"))
    release_id: Mapped[str | None] = mapped_column(String, _fk("releases.id"))
    holding_id: Mapped[str | None] = mapped_column(String, _fk("holdings.id"))
    role: Mapped[str] = mapped_column(String)
    storage_key: Mapped[str] = mapped_column(String, unique=True)
    mime_type: Mapped[str] = mapped_column(String)
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    byte_size: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String)
    variants: Mapped[str] = mapped_column(String, server_default=text("'[]'"))  # JSON array
    source: Mapped[str] = mapped_column(String)
    provider: Mapped[str | None] = mapped_column(String)
    attribution: Mapped[str | None] = mapped_column(String)
    source_url: Mapped[str | None] = mapped_column(String)
    is_primary: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    position: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    created_by_actor: Mapped[str] = mapped_column(String)


# ------------------------------------------------------------------- metadata and jobs (DB-004)


class Job(_Timestamps, Base):
    """DB-004. A durable background job (plan §3.4, §10.3); see :mod:`accession.jobs`."""

    __tablename__ = "jobs"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    type: Mapped[str] = mapped_column(String)
    state: Mapped[str] = mapped_column(String, server_default=text("'PENDING'"))
    payload: Mapped[str] = mapped_column(String)  # JSON object text (no secrets)
    actor_kind: Mapped[str] = mapped_column(String)
    actor_id: Mapped[str] = mapped_column(String)
    actor_label: Mapped[str] = mapped_column(String)
    attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    max_attempts: Mapped[int] = mapped_column(Integer, server_default=text("5"))
    run_after: Mapped[str] = mapped_column(String, server_default=NOW)
    lease_expires_at: Mapped[str | None] = mapped_column(String)
    claimed_at: Mapped[str | None] = mapped_column(String)
    last_error: Mapped[str | None] = mapped_column(String)
    result: Mapped[str | None] = mapped_column(String)  # JSON object text
    dedupe_key: Mapped[str | None] = mapped_column(String)
    completed_at: Mapped[str | None] = mapped_column(String)


class ProviderCache(_Timestamps, Base):
    """DB-004. Cached provider responses, including negative results (``NOT_FOUND``/``ERROR``)."""

    __tablename__ = "provider_cache"
    __table_args__ = (PrimaryKeyConstraint("provider", "cache_key"),)

    provider: Mapped[str] = mapped_column(String)
    cache_key: Mapped[str] = mapped_column(String)
    outcome: Mapped[str] = mapped_column(String)
    http_status: Mapped[int | None] = mapped_column(Integer)
    payload: Mapped[str | None] = mapped_column(String)  # JSON text, ≤256 KiB
    payload_sha256: Mapped[str | None] = mapped_column(String)
    attribution: Mapped[str | None] = mapped_column(String)
    fetched_at: Mapped[str] = mapped_column(String)
    expires_at: Mapped[str] = mapped_column(String)


class MetadataCandidate(_Timestamps, Base):
    """DB-004. A provider/AI observation staged for review; never canonical data."""

    __tablename__ = "metadata_candidates"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    source_kind: Mapped[str] = mapped_column(String)
    provider: Mapped[str] = mapped_column(String)
    provider_item_id: Mapped[str | None] = mapped_column(String)
    candidate_kind: Mapped[str] = mapped_column(String)
    lookup_scheme: Mapped[str | None] = mapped_column(String)
    lookup_value: Mapped[str | None] = mapped_column(String)
    matched_work_id: Mapped[str | None] = mapped_column(String, _fk("works.id"))
    matched_release_id: Mapped[str | None] = mapped_column(String, _fk("releases.id"))
    suggested: Mapped[str] = mapped_column(String)  # JSON object text
    confidence_category: Mapped[str] = mapped_column(String)
    provenance: Mapped[str] = mapped_column(String)  # JSON object text
    provider_cache_key: Mapped[str | None] = mapped_column(String)
    status: Mapped[str] = mapped_column(String, server_default=text("'OPEN'"))
    job_id: Mapped[str | None] = mapped_column(String, _fk("jobs.id"))
    expires_at: Mapped[str] = mapped_column(String)
    decided_at: Mapped[str | None] = mapped_column(String)
    decided_by_actor: Mapped[str | None] = mapped_column(String)
    created_by_actor: Mapped[str] = mapped_column(String)


# --------------------------------------------------------------------------- review (DB-006)


class Proposal(_Timestamps, Base):
    """DB-006. A typed change awaiting a human decision (ADR-0006 §6, api-contract §13)."""

    __tablename__ = "proposals"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    status: Mapped[str] = mapped_column(String, server_default=text("'PENDING'"))
    origin: Mapped[str] = mapped_column(String)
    submitter_actor_kind: Mapped[str] = mapped_column(String)
    submitter_actor_id: Mapped[str] = mapped_column(String)
    submitter_label: Mapped[str] = mapped_column(String)
    sponsor_user_id: Mapped[str | None] = mapped_column(String, _fk("users.id"))
    rationale: Mapped[str | None] = mapped_column(String)
    confidence_category: Mapped[str | None] = mapped_column(String)
    evidence: Mapped[str] = mapped_column(String, server_default=text("'{}'"))  # JSON
    review_reasons: Mapped[str] = mapped_column(String, server_default=text("'[]'"))  # JSON
    reviewer_user_id: Mapped[str | None] = mapped_column(String, _fk("users.id"))
    reviewed_at: Mapped[str | None] = mapped_column(String)
    review_note: Mapped[str | None] = mapped_column(String)
    withdrawn_at: Mapped[str | None] = mapped_column(String)
    break_glass: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    modified_by_reviewer: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    applied_result: Mapped[str | None] = mapped_column(String)  # JSON
    source_request_id: Mapped[str | None] = mapped_column(String)
    revision: Mapped[int] = mapped_column(Integer, server_default=text("1"))


class ProposalOperation(_Created, Base):
    """DB-006. One typed command of a proposal (closed set, api-contract §13.1 P2)."""

    __tablename__ = "proposal_operations"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    proposal_id: Mapped[str] = mapped_column(String, _fk("proposals.id"))
    seq: Mapped[int] = mapped_column(Integer)
    command: Mapped[str] = mapped_column(String)
    target_entity_type: Mapped[str | None] = mapped_column(String)
    target_id: Mapped[str | None] = mapped_column(String)
    expected_revision: Mapped[int | None] = mapped_column(Integer)
    payload: Mapped[str] = mapped_column(String)  # JSON
    diff: Mapped[str] = mapped_column(String, server_default=text("'[]'"))  # JSON
    base_revisions: Mapped[str] = mapped_column(String, server_default=text("'[]'"))  # JSON
    result: Mapped[str | None] = mapped_column(String)  # JSON


# ------------------------------------------------------------------- audit and infrastructure


class AuditEvent(Base):
    __tablename__ = "audit_events"

    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    id: Mapped[str] = mapped_column(String, unique=True)
    occurred_at: Mapped[str] = mapped_column(String, server_default=NOW)
    command_id: Mapped[str] = mapped_column(String)
    actor_kind: Mapped[str] = mapped_column(String)
    actor_id: Mapped[str] = mapped_column(String)
    actor_label: Mapped[str] = mapped_column(String)
    sponsor_user_id: Mapped[str | None] = mapped_column(String)
    request_id: Mapped[str | None] = mapped_column(String)
    idempotency_key_sha256: Mapped[str | None] = mapped_column(String)
    proposal_id: Mapped[str | None] = mapped_column(String)
    action: Mapped[str] = mapped_column(String)
    entity_type: Mapped[str] = mapped_column(String)
    entity_id: Mapped[str] = mapped_column(String)
    work_id: Mapped[str | None] = mapped_column(String)
    person_id: Mapped[str | None] = mapped_column(String)
    before: Mapped[str | None] = mapped_column(String)
    after: Mapped[str | None] = mapped_column(String)
    summary: Mapped[str] = mapped_column(String)


class IdempotencyRecord(Base):
    __tablename__ = "idempotency_records"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    actor_kind: Mapped[str] = mapped_column(String)
    actor_id: Mapped[str] = mapped_column(String)
    operation: Mapped[str] = mapped_column(String)
    key_sha256: Mapped[str] = mapped_column(String)
    request_fingerprint: Mapped[str] = mapped_column(String)
    response_status: Mapped[int] = mapped_column(Integer)
    response_body: Mapped[str] = mapped_column(String)
    resource_type: Mapped[str | None] = mapped_column(String)
    resource_id: Mapped[str | None] = mapped_column(String)
    request_id: Mapped[str | None] = mapped_column(String)
    created_at: Mapped[str] = mapped_column(String, server_default=NOW)
    expires_at: Mapped[str] = mapped_column(String)


class SearchDoc(Base):
    __tablename__ = "search_docs"

    doc_rowid: Mapped[int] = mapped_column(Integer, primary_key=True)
    work_id: Mapped[str] = mapped_column(String, _fk("works.id"), unique=True)
