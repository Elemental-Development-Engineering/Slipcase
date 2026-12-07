# Accession — Domain model (M0-02)

Status: accepted 2026-11-07 (M1) and extended through M8. Sources: spec §4, plan §5, brief D3–D12 and D21–D27.
The Alembic migrations are the source of truth for the schema; when one lands, keep this document
in step with it. ADR-0002 covers the reasons for Work → Release → Holding, and ADR-0005 covers
provenance.

## 1. Conventions

| Topic | Rule |
|---|---|
| IDs | `TEXT` UUIDv4, lowercase, 36 characters (D3). Exceptions: `media_formats.code` and `work_types.code` (stable codes), `audit_events.seq` (integer sequence), and `search_docs.doc_rowid`. |
| Timestamps | `TEXT` in UTC, written as ISO 8601 with a `Z` suffix, e.g. `2026-11-07T14:03:22.120Z` (D4). Columns are named `*_at`. |
| Calendar dates | `TEXT` in the form `YYYY-MM-DD`, always optional, and the server never fills one in (D4). Columns are named `*_on`. SQL checks the format with `GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'` and the service checks that the date is real. |
| Booleans | `INTEGER NOT NULL CHECK (x IN (0,1))`. |
| JSON | `TEXT CHECK (json_valid(x))`. |
| Enums | `TEXT` plus `CHECK (x IN (…))`, using the exact values in §3. Domain enums are UPPER_SNAKE. Roles, scopes, profile permissions and `actor_kind` are lowercase, as in D21 and D25. |
| Revision | `revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1)` on works, releases, holdings, activity_sessions, locations, digital_providers and proposals (D5). The service adds exactly 1 per committed update. Child value rows (creators, contents, formats, coverage, identifiers, series members) are edited through their parent, and each such edit bumps the parent's revision. |
| Actor columns | `created_by_actor` and `modified_by_actor` are `TEXT NOT NULL` actor labels (`user:<username>`, `agent:<name>`, `system:<job-type>`, D25). The full attribution lives in `audit_events`. |
| Money | `purchase_amount_minor INTEGER` plus `currency_code TEXT` (ISO 4217) (D6). |
| Deletion | Every FK is `ON DELETE RESTRICT`, and **there is no `CASCADE` anywhere**. Holdings are retired through `status` (D7). Works and releases are removed only by the explicit merge/retire services (M2-09+). When a parent edit replaces child value rows (for example a creator list), the service deletes the old rows explicitly. `audit_events` has no FKs, so the log survives merges. |
| Polymorphic owners | Nullable FKs plus `CHECK` that exactly one is non-null (D9). There are no `owner_type/owner_id` columns. |
| Connection | `foreign_keys=ON`, WAL, `busy_timeout=5000`, `synchronous=NORMAL`, and `BEGIN IMMEDIATE` for writes (D11). |
| Text bounds | Each text column below lists its maximum length, enforced by the Pydantic schemas and, where cheap, by SQL `CHECK (length(x) <= n)`. |

## 2. Entity-relationship diagram

```mermaid
erDiagram
  work_types ||--o{ works : "types"
  works ||--o{ work_creators : "credits"
  works ||--o{ series_members : "member of"
  series_groups ||--o{ series_members : "contains"
  works ||--o{ release_contents : "appears in"
  releases ||--|{ release_contents : "contains (>=1)"
  release_contents ||--o{ release_season_coverage : "TV seasons"
  releases ||--o{ release_formats : "components"
  media_formats ||--o{ release_formats : "code"
  releases ||--o{ holdings : "owned as"
  locations ||--o{ holdings : "shelves"
  locations ||--o{ locations : "parent"
  digital_providers ||--o{ holdings : "hosts"
  people ||--o{ holdings : "owner (optional)"
  works ||--o{ identifiers : "work ids"
  releases ||--o{ identifiers : "printed/edition ids"
  works ||--o{ images : "images"
  releases ||--o{ images : "images"
  holdings ||--o{ images : "images"
  people ||--o{ activity_sessions : "history"
  works ||--o{ activity_sessions : "read/watched"
  releases |o--o{ activity_sessions : "edition context"
  holdings |o--o{ activity_sessions : "copy context"
  people |o--o| users : "linked profile"
  users ||--o{ user_person_access : "grants"
  people ||--o{ user_person_access : "granted"
  users ||--o{ user_sessions : "sessions"
  users ||--o{ agent_tokens : "sponsors"
  people |o--o{ agent_tokens : "default person"
  agent_tokens ||--o{ agent_token_person_access : "grants"
  people ||--o{ agent_token_person_access : "granted"
  proposals ||--|{ proposal_operations : "operations"
  users |o--o{ proposals : "reviews"
  works |o--o{ metadata_candidates : "matched work"
  releases |o--o{ metadata_candidates : "matched release"
  jobs |o--o{ metadata_candidates : "produced by"
  works ||--|| search_docs : "FTS doc"
```

These tables have no relationships drawn above: `audit_events` (no FKs by design), `idempotency_records`, `provider_cache`, `app_settings`, `search_index` (FTS5, keyed by `search_docs.doc_rowid`) and `alembic_version`.

## 3. Enumerations (exact values)

| Enum | Values | Used by |
|---|---|---|
| Work type (rows of `work_types`) | `BOOK` (activity `READ`), `FILM` (`WATCH`), `TV_SERIES` (`WATCH`) | `works.type` |
| Metadata state (D8) | `VERIFIED`, `PROVISIONAL`, `NEEDS_VERIFICATION` (UI: Known / Provisional / Needs verification) | works, releases |
| Confidence category (D8) | `EXACT_IDENTIFIER`, `PROBABLE_WORK`, `TITLE_ONLY`, `UNVERIFIED_RELEASE` | candidates, proposals, resolve results |
| Creator role | `AUTHOR`, `EDITOR`, `TRANSLATOR`, `ILLUSTRATOR`, `NARRATOR`, `DIRECTOR`, `WRITER`, `CREATOR`, `PRODUCER`, `OTHER` (free-text `role_detail`) | `work_creators.role` |
| Series kind | `BOOK_SERIES`, `FILM_FRANCHISE`, `OTHER` | `series_groups.kind` |
| Content role | `MAIN`, `BONUS`, `OTHER` | `release_contents.content_role` |
| Cut | `THEATRICAL`, `EXTENDED`, `DIRECTORS_CUT`, `UNRATED`, `OTHER`, `UNKNOWN` | `releases.cut` |
| Coverage status | `COMPLETE`, `PARTIAL`, `UNKNOWN` | `release_season_coverage.coverage_status` |
| Format kind | `PHYSICAL`, `DIGITAL` | `media_formats.kind` |
| Built-in formats (physical) | `HARDCOVER`, `PAPERBACK`, `MASS_MARKET_PAPERBACK`, `OTHER_PRINT`, `DVD`, `BLU_RAY`, `UHD_4K_BLURAY`, `CD`, `OTHER_PHYSICAL` | `media_formats.code` |
| Built-in formats (digital) | `EBOOK`, `AUDIOBOOK`, `DIGITAL_VIDEO_FILE`, `DIGITAL_VIDEO_LICENSE`, `OTHER_DIGITAL`. Custom codes must match `^CUSTOM_[A-Z0-9_]{1,32}$`. | `media_formats.code` |
| Ownership kind | `PHYSICAL`, `OWNED_FILE`, `STOREFRONT_ENTITLEMENT` | `holdings.ownership_kind` |
| Holding status | `OWNED`, `NO_LONGER_OWNED`, `LOST` | `holdings.status` |
| Condition | `NEW`, `LIKE_NEW`, `GOOD`, `FAIR`, `POOR`, `DAMAGED` (NULL = not recorded) | `holdings.condition` |
| Digital provider kind | `STOREFRONT`, `LOCAL_STORAGE`, `OTHER` | `digital_providers.kind` |
| Identifier scheme (stored) | `ISBN_13`, `UPC_A`, `EAN_13`, `EAN_8`, `GTIN_14`, `OPEN_LIBRARY_WORK`, `OPEN_LIBRARY_EDITION`, `GOOGLE_BOOKS_VOLUME`, `TMDB_MOVIE`, `TMDB_TV`, `CUSTOM` | `identifiers.scheme` |
| Identifier input scheme | All stored schemes plus `ISBN_10` and `UPC_E`. These two are accepted as input but are canonicalised before storage (§6). | `identifiers.input_scheme`, API inputs |
| Symbology | `EAN_13`, `EAN_8`, `UPC_A`, `UPC_E`, `ITF_14`, `CODE_128`, `OTHER` (NULL = not read optically) | `identifiers.symbology` |
| Identifier source | `OPTICAL_SCAN`, `MANUAL_ENTRY`, `PROVIDER`, `AI_INFERRED`, `IMPORT` | `identifiers.source` |
| Validation state | `VALID` (check digit passed), `UNCHECKED` (scheme has no check digit), `INVALID_CHECKSUM` (stored only as `CUSTOM` after explicit confirmation) | `identifiers.validation_state` |
| Image role | `COVER`, `BACK`, `SPINE`, `PACKAGING`, `CONDITION`, `OTHER` | `images.role` |
| Image source | `USER_UPLOAD`, `PROVIDER` | `images.source` |
| Activity type | `READ`, `WATCH` | `activity_sessions.activity_type` |
| READ states | `WANT_TO_READ`, `READING`, `PAUSED`, `COMPLETED`, `DID_NOT_FINISH` | `activity_sessions.state` |
| WATCH states | `PLAN_TO_WATCH`, `WATCHING`, `COMPLETED`, `STOPPED` | `activity_sessions.state` |
| User role (D21) | `admin`, `editor`, `viewer` | `users.role` |
| Profile permission | `view`, `edit` | `user_person_access`, `agent_token_person_access` |
| Scope (spec §7.4) | `catalog:read`, `catalog:write`, `activity:read`, `activity:write`, `images:write`, `proposals:write`, `proposals:approve`, `admin` | `agent_tokens.scopes` |
| Actor kind (D25) | `user`, `agent`, `system` | audit, idempotency, jobs, proposals |
| Proposal status | `PENDING`, `APPROVED` (approved and applied in the same transaction), `REJECTED`, `WITHDRAWN` | `proposals.status` |
| Proposal origin | `DIRECT` (submitted through `POST /proposals`), `REVIEW_FALLBACK` (filed by the server because of `review_fallback=proposal`) | `proposals.origin` |
| Candidate source / kind / status | `PROVIDER`, `AI` / `WORK`, `RELEASE`, `WORK_AND_RELEASE` / `OPEN`, `ACCEPTED`, `DECLINED`, `EXPIRED` | `metadata_candidates` |
| Provider cache outcome | `FOUND`, `NOT_FOUND`, `ERROR` | `provider_cache.outcome` |
| Job type | `METADATA_FETCH`, `IMAGE_VARIANTS`, `AI_CANDIDATE`, `EXPORT_CREATE`, `BACKUP_CREATE` | `jobs.type` |
| Job state | `PENDING`, `RUNNING`, `SUCCEEDED`, `FAILED`, `CANCELLED` | `jobs.state` |

## 4. Tables

Key: **N** = nullable. "FK→t" is always `ON DELETE RESTRICT`. Every table has `created_at`, plus `updated_at` where it is mutable; these are not repeated in each table unless they carry a special rule.

### 4.1 Identity and access (DB-001)

**`users`**

| Column | Type | N | Constraints / notes |
|---|---|---|---|
| id | TEXT PK | | UUID |
| username | TEXT | | `UNIQUE`; stored lowercase (`CHECK (username = lower(username))`); `^[a-z0-9][a-z0-9._-]{2,31}$` |
| display_name | TEXT | | 1–100 |
| password_hash | TEXT | | Argon2id PHC string (D22) |
| role | TEXT | | `admin`/`editor`/`viewer` |
| can_review | INTEGER | | bool, default 0; `CHECK (can_review = 0 OR role = 'editor')`. Admins approve implicitly. |
| person_id | TEXT | N | FK→people, `UNIQUE` (each person has at most one linked login) |
| is_active | INTEGER | | bool, default 1. Disabling a user deletes their sessions and disables their agent tokens (D24). |
| password_changed_at, last_login_at | TEXT | –/N | |

**`people`**: `id` PK, `display_name` TEXT 1–100 with `UNIQUE (display_name COLLATE NOCASE)` (lets agents resolve a person by name), `notes` N ≤1000, `is_active` bool. A person can exist without a login, for example a child.

**`user_person_access`**: `user_id` FK→users, `person_id` FK→people, `permission` `view|edit`, `granted_by_actor`. PK `(user_id, person_id)`; index `(person_id)`. Creating a user with `person_id` also inserts an `edit` row for that person. Access is decided only from these rows, plus the implicit rule that an admin may edit every profile (D21).

**`user_sessions`** (D22)

| Column | Type | N | Notes |
|---|---|---|---|
| session_hash | TEXT PK | | hex SHA-256 of the cookie value (the 32-byte random session id). The raw id is never stored. |
| user_id | TEXT | | FK→users; index |
| csrf_token | TEXT | | 32 random bytes, base64url (D23) |
| created_at, last_seen_at | TEXT | | |
| idle_expires_at | TEXT | | `last_seen_at` + 30 days (sliding; refreshed at most once per minute) |
| absolute_expires_at | TEXT | | `created_at` + 90 days |
| client_ip | TEXT | N | |
| user_agent | TEXT | N | truncated to 200 characters |

Logout deletes the row. Expired rows are purged at startup and once a day. Index `(idle_expires_at)`.

**`agent_tokens`** (D24; spec §4.3)

| Column | Type | N | Constraints / notes |
|---|---|---|---|
| id | TEXT PK | | UUID; this is the `actor_id` for agent actors |
| public_id | TEXT | | `UNIQUE`; 12 characters `[a-z0-9]`. The token is `acc_<public_id>_<secret>`, 60 characters in total. |
| secret_sha256 | TEXT | | hex SHA-256 of the 43-character secret; compared in constant time |
| name | TEXT | | `^[a-z0-9][a-z0-9_-]{0,39}$`; partial `UNIQUE (name) WHERE revoked_at IS NULL`; label `agent:<name>` |
| description | TEXT | N | ≤500 |
| sponsor_user_id | TEXT | | FK→users; required (SC-13) |
| scopes | TEXT | | JSON array of scope strings; `admin` and `proposals:approve` are not grantable in MVP (security.md §3) |
| default_person_id | TEXT | N | FK→people; must be within this token's grants |
| expires_at | TEXT | N | NULL = no expiry |
| last_used_at | TEXT | N | updated at most once a minute |
| created_by_user_id | TEXT | | FK→users (an admin) |
| revoked_at, revoked_by_user_id | TEXT | N | FK→users; `CHECK ((revoked_at IS NULL) = (revoked_by_user_id IS NULL))` |
| rotated_at | TEXT | N | added in DB-006. Rotation replaces `public_id` and `secret_sha256` in the same row. |

Index `(sponsor_user_id)`.

**`agent_token_person_access`**: `token_id` FK→agent_tokens, `person_id` FK→people, `permission` `view|edit`. PK `(token_id, person_id)`. At creation each grant must be ⊆ the sponsor's access, and the check is repeated on every request (D24).

**`app_settings`**: `key` TEXT PK (known keys only: `base_url`, `timezone`, `mcp_enabled`, `ai_enabled`, `providers.*.enabled`, …), `value` JSON, `updated_by_actor`. When an environment variable is set it overrides the stored value, and the Settings page shows it read-only. Provider API keys entered in the UI are **not** stored here; they go to `$DATA_DIR/secrets/` (D27, security.md §6).

### 4.2 Catalog core

**`work_types`** (DB-001, seeded): `code` TEXT PK, `display_name`, `activity_type` `READ|WATCH`, `sort_order`. There is no API to write it; a new media type means a migration plus a provider adapter (maintainer decision on table-driven types).

**`works`** (DB-001)

| Column | Type | N | Constraints / notes |
|---|---|---|---|
| id | TEXT PK | | |
| type | TEXT | | FK→work_types(code) |
| title | TEXT | | trimmed, 1–500 |
| sort_title | TEXT | N | ≤500. The sort key is `COALESCE(sort_title, title) COLLATE NOCASE`. |
| description | TEXT | N | ≤10 000 |
| original_year | INTEGER | N | `CHECK (original_year BETWEEN 1 AND 9999)` |
| primary_language | TEXT | N | BCP 47, ≤35 |
| metadata_state | TEXT | | default `PROVISIONAL` |
| field_provenance | TEXT | N | JSON object added in DB-004 (`CHECK (json_valid(x) AND json_type(x) = 'object')`): `{field: {source, evidence, confidence, user_confirmed, accepted_by, at, candidate_id?, provider?, ai?}}` (ADR-0005 §3). `ai` (M7, no migration: the column has no key CHECK) is set only when `source` is `AI_INFERRED`: `{model, endpoint_host, prompt_version, schema_version, analysis_id}` (api-contract §14.6). Keys are the tracked Work field names (`title`, `sort_title`, `description`, `original_year`, `primary_language`, `creators`; api-contract §11.1); identifiers are not tracked here, each identifier row records its own `source`. NULL (all pre-DB-004 rows) or a missing key means "entered by a person", which is treated as user-confirmed. Written by the catalog commands (`MANUAL_ENTRY` for values a client sends, `PROVIDER` for values taken from a provider candidate, `AI_INFERRED` from an AI candidate) and by `AcceptCandidate` (api-contract §11). `user_confirmed` is true when a person sent or accepted the value and false when an agent did. |
| revision, created_by_actor, modified_by_actor | | | |

Indexes: `(type, COALESCE(sort_title,title) COLLATE NOCASE, id)`, `(updated_at)`, `(metadata_state)`.

**`work_creators`** (DB-002): `id` PK, `work_id` FK→works, `name` 1–300, `role` (enum), `role_detail` N ≤100, `position` INTEGER ≥0. `UNIQUE (work_id, position)`; index `(work_id)`.

**`series_groups`** (DB-002): `id` PK, `name` 1–300, `kind` (enum), `description` N ≤2000; `UNIQUE (name COLLATE NOCASE, kind)`. The API resolves a membership's `{name, kind}` to the existing group case-insensitively, or creates the group (api-contract §8.12).
**`series_members`** (DB-002): `id` PK, `series_group_id` FK, `work_id` FK, `label` N ≤50 (e.g. "Book 2"), `sort_index` REAL N; `UNIQUE (series_group_id, work_id)`; index `(work_id)`. TV seasons are never modelled as series members.

**`releases`** (DB-001; columns marked † added in DB-002)

| Column | Type | N | Constraints / notes |
|---|---|---|---|
| id | TEXT PK | | |
| display_name | TEXT | N | ≤300. When NULL, the API shows a computed label (edition → formats → "Unidentified release"); the server never invents a name. |
| edition_name | TEXT | N | ≤200 |
| publisher_or_studio | TEXT | N | ≤200 |
| release_year | INTEGER | N | 1–9999 |
| release_date | TEXT | N | `YYYY-MM-DD`; `CHECK (release_date IS NULL OR (release_year IS NOT NULL AND release_year = CAST(substr(release_date,1,4) AS INTEGER)))`. The explicit `release_year IS NOT NULL` is required: SQLite treats a CHECK that evaluates to NULL as passing, so `release_year = …` alone would admit a date with no year. |
| region_code | TEXT | N | ≤16, free text ("1", "A", "B", "FREE") |
| language | TEXT | N | BCP 47 |
| packaging | TEXT | N | ≤100, free text |
| cut | TEXT | N | enum |
| metadata_state | TEXT | | default `PROVISIONAL` |
| notes | TEXT | N | ≤4000 |
| field_provenance | TEXT | N | JSON object, added in DB-004; same shape and rules as `works.field_provenance` |
| revision, actors | | | |

Indexes: `(metadata_state)`, `(updated_at)`. Printed identifiers live in `identifiers`; a release has no barcode column.

**`release_contents`** (DB-001; `all_seasons_known` added in DB-002)

| Column | Type | N | Constraints / notes |
|---|---|---|---|
| id | TEXT PK | | |
| release_id | TEXT | | FK→releases |
| work_id | TEXT | | FK→works; index |
| sequence | INTEGER | | ≥1; `UNIQUE (release_id, sequence)` |
| content_role | TEXT | | default `MAIN` |
| notes | TEXT | N | ≤1000 |
| all_seasons_known | INTEGER | N | Used only when the work is `TV_SERIES` (otherwise NULL). 1 = the coverage rows list every season in this release; 0 = seasons unknown or incomplete. For TV content it is never NULL: the service defaults it to 0, and DB-002 backfilled 0 on existing TV content. |

`UNIQUE (release_id, work_id)`. Two cuts of the same film in one box are a single content row, with the difference recorded in `notes`.

**`release_season_coverage`** (DB-002)

| Column | Type | N | Constraints / notes |
|---|---|---|---|
| id | TEXT PK | | |
| release_content_id | TEXT | | FK→release_contents |
| season_number | INTEGER | | `CHECK (season_number >= 0)`; 0 = specials |
| coverage_status | TEXT | | `COMPLETE`/`PARTIAL`/`UNKNOWN` |
| verified | INTEGER | | bool, default 0; `CHECK (NOT (coverage_status = 'UNKNOWN' AND verified = 1))` |
| episode_subset | TEXT | N | ≤500, free text (e.g. `E1–E12`). Never derived. |
| notes | TEXT | N | ≤1000 |

`UNIQUE (release_content_id, season_number)`.

**`media_formats`** (DB-002, built-ins seeded): `code` TEXT PK; `display_name` 1–60; `kind`; `built_in` bool; `sort_order` (default 1000; built-ins 10–140); `CHECK (built_in = 1 OR code GLOB 'CUSTOM_*')`, plus CHECKs for the custom pattern `^CUSTOM_[A-Z0-9_]{1,32}$` and that no built-in code starts with `CUSTOM_`. Built-in rows cannot be modified or deleted. A custom code can never be renamed, because codes are stable API values (D3). Triggers enforce both: `media_formats_built_in_immutable` and `media_formats_built_in_no_delete` (any UPDATE/DELETE of a built-in row aborts), and `media_formats_stable_code` (`code`, `built_in` and `kind` never change; a custom format's kind is fixed because INV-05 depends on it). Only `display_name` and `sort_order` of a custom row are editable. There is no `revision` (D5 does not list formats), so `PATCH /media-formats/{code}` takes no precondition.

**`release_formats`** (DB-002): `id` PK, `release_id` FK→releases, `format_code` FK→media_formats(code), `quantity` INTEGER N `CHECK (quantity IS NULL OR quantity >= 1)` (NULL = count unknown), `description` N ≤200, `technical_notes` N ≤500 (region/resolution/audio), `position` INTEGER ≥0 (the service writes 1..n in request order). `UNIQUE (release_id, format_code)`; index `(format_code)`.

### 4.3 Inventory

**`locations`** (DB-002): `id` PK, `name` 1–100, `parent_id` N FK→locations, `sort_order` INTEGER default 0, `notes` N ≤1000, `revision`. `CHECK (parent_id IS NULL OR parent_id <> id)`; `UNIQUE INDEX (COALESCE(parent_id,''), name COLLATE NOCASE)`; index `(parent_id)`.

**`digital_providers`** (DB-002): `id` PK, `label` 1–100 `UNIQUE COLLATE NOCASE`, `kind` (enum), `website_url` N (`http(s)://` only, ≤500), `notes` N ≤1000, `revision`. A provider row records where something is held; it is not proof of ownership.

**`holdings`** (DB-001; `location_id` and `digital_provider_id`, with their FKs and CHECKs, added in DB-002 by an Alembic batch rebuild)

| Column | Type | N | Constraints / notes |
|---|---|---|---|
| id | TEXT PK | | |
| release_id | TEXT | | FK→releases; index |
| ownership_kind | TEXT | | enum |
| owner_person_id | TEXT | N | FK→people; index |
| location_id | TEXT | N | FK→locations; index |
| digital_provider_id | TEXT | N | FK→digital_providers; index |
| status | TEXT | | default `OWNED`; index `(status)` |
| condition | TEXT | N | `CHECK (condition IS NULL OR ownership_kind = 'PHYSICAL')` |
| acquired_on | TEXT | N | date |
| purchase_amount_minor | INTEGER | N | ≥0 |
| currency_code | TEXT | N | `GLOB '[A-Z][A-Z][A-Z]'`; `CHECK ((purchase_amount_minor IS NULL) = (currency_code IS NULL))` |
| notes | TEXT | N | ≤2000 |
| revision, actors | | | |

Kind/place CHECK: `(ownership_kind = 'PHYSICAL' AND digital_provider_id IS NULL) OR (ownership_kind IN ('OWNED_FILE','STOREFRONT_ENTITLEMENT') AND location_id IS NULL)`. Location and provider are both optional within their kind. The rule tying kind to the release's formats is INV-04.

### 4.4 Identifiers and images

**`identifiers`** (DB-002)

| Column | Type | N | Constraints / notes |
|---|---|---|---|
| id | TEXT PK | | |
| work_id / release_id | TEXT | N | FK→works / FK→releases; `CHECK ((work_id IS NULL) <> (release_id IS NULL))` |
| scheme | TEXT | | stored-scheme enum |
| input_scheme | TEXT | N | how the value was presented (e.g. `ISBN_10`, `UPC_E`, `EAN_13`) |
| raw_value | TEXT | | ≤64, exactly as scanned or typed (separators kept, add-on digits excluded) |
| normalized_value | TEXT | | ≤64, canonical value for `scheme` (§6) |
| match_key | TEXT | N | Zero-padded **GTIN-14** (14 digits) for valid GTIN-family/ISBN identifiers (`ISBN_13`, `UPC_A`, `EAN_13`, `EAN_8`, `GTIN_14`), taken from `ClassifiedIdentifier.match_keys[0]`; NULL for provider IDs, `CUSTOM` and invalid codes. `CHECK ((match_key IS NULL) = (scheme NOT IN ('ISBN_13','UPC_A','EAN_13','EAN_8','GTIN_14')))` and `CHECK (match_key IS NULL OR (length(match_key) = 14 AND match_key NOT GLOB '*[^0-9]*'))`. Local barcode lookups use it (§6). |
| symbology | TEXT | N | enum; NULL if not read optically |
| source | TEXT | | enum |
| source_detail | TEXT | N | ≤100 (e.g. `openlibrary`) |
| custom_label | TEXT | N | ≤100; only when `scheme = 'CUSTOM'` (e.g. "Publisher catalogue no.") |
| validation_state | TEXT | | computed by the server; `CHECK (validation_state <> 'INVALID_CHECKSUM' OR scheme = 'CUSTOM')` |
| evidence | TEXT | N | JSON (e.g. `{"addon":{"symbology":"EAN_5","value":"52495"}}`, the scan device, the provider record) |
| created_by_actor | TEXT | | |

Owner-by-scheme CHECK: `(scheme IN ('ISBN_13','UPC_A','EAN_13','EAN_8','GTIN_14','OPEN_LIBRARY_EDITION','GOOGLE_BOOKS_VOLUME') AND release_id IS NOT NULL) OR (scheme IN ('OPEN_LIBRARY_WORK','TMDB_MOVIE','TMDB_TV') AND work_id IS NOT NULL) OR scheme = 'CUSTOM'`.
Consistency CHECKs (DB-002, stricter than the column rules above and implied by INV-20): `match_key = substr('0000000000000' || normalized_value, -14)` when set; a GTIN-family/ISBN `normalized_value` is all digits with its scheme's length (13/12/13/8/14); `validation_state = 'VALID'` exactly for the GTIN-family/ISBN schemes (provider IDs and custom values are `UNCHECKED`, flagged codes `INVALID_CHECKSUM`); `custom_label` only on `CUSTOM`.
Indexes: `(scheme, normalized_value)` (non-unique, D9); `ix_identifiers_match_key` on `(match_key)` (non-unique); partial `UNIQUE (release_id, match_key) WHERE release_id IS NOT NULL AND match_key IS NOT NULL` (the same GTIN cannot be attached twice to one Release under different schemes, e.g. `UPC_A` and `EAN_8`); partial `UNIQUE (release_id, scheme, normalized_value) WHERE release_id IS NOT NULL`; partial `UNIQUE (work_id, scheme, normalized_value) WHERE work_id IS NOT NULL`. Identifier rows are immutable: a correction deletes the row and adds a new one, both audited. The trigger `identifiers_immutable` aborts every UPDATE.

**`images`** (DB-004)

| Column | Type | N | Constraints / notes |
|---|---|---|---|
| id | TEXT PK | | used as the file stem |
| work_id / release_id / holding_id | TEXT | N | FKs; `CHECK ((work_id IS NOT NULL) + (release_id IS NOT NULL) + (holding_id IS NOT NULL) = 1)` |
| role | TEXT | | enum |
| storage_key | TEXT | | `UNIQUE`; generated relative path under `/data/images/` and never user-supplied (ADR-0007). `CHECK`: 1–300 characters, not absolute (no leading `/`), no `..`, no backslash |
| mime_type | TEXT | | MIME type of the stored sanitised master: `image/jpeg`, `image/png` or `image/webp` (masters are re-encoded on ingestion, so HEIC never reaches storage) |
| width, height, byte_size | INTEGER | | >0 |
| sha256 | TEXT | | hex digest of the stored master |
| variants | TEXT | | JSON array, default `[]` (filled by the `IMAGE_VARIANTS` job), e.g. `[{"size":320,"key":"…","sha256":"…","width":…,"height":…}]` |
| source | TEXT | | `USER_UPLOAD`/`PROVIDER`; `CHECK (source = 'USER_UPLOAD' OR (attribution IS NOT NULL AND provider IS NOT NULL))` |
| provider, attribution, source_url | TEXT | N | ≤64 / ≤500 / ≤1000; `source_url` is `https://` only and is never fetched from user input |
| is_primary | INTEGER | | bool; partial `UNIQUE (work_id) WHERE is_primary = 1 AND work_id IS NOT NULL` (and the same for release_id and holding_id) |
| position | INTEGER | | ≥0, default 0 |
| created_by_actor | TEXT | | |

Indexes on each owner FK. `created_at` and `updated_at` as usual (role, position and `is_primary` are editable).

### 4.5 Activity (DB-005)

**`activity_sessions`** (file `backend/migrations/versions/0004_db005_activity.py`, revision
`db005_activity`)

| Column | Type | N | Constraints / notes |
|---|---|---|---|
| id | TEXT PK | | |
| person_id | TEXT | | FK→people |
| work_id | TEXT | | FK→works |
| activity_type | TEXT | | `READ`/`WATCH`; always the Work type's `work_types.activity_type` (INV-15) |
| state | TEXT | | `CHECK ((activity_type = 'READ' AND state IN ('WANT_TO_READ','READING','PAUSED','COMPLETED','DID_NOT_FINISH')) OR (activity_type = 'WATCH' AND state IN ('PLAN_TO_WATCH','WATCHING','COMPLETED','STOPPED')))` |
| started_on | TEXT | N | date (`GLOB` format check). Not allowed on a planned session: `CHECK (started_on IS NULL OR state NOT IN ('WANT_TO_READ','PLAN_TO_WATCH'))` |
| completed_on | TEXT | N | The end date for terminal states only: `CHECK (completed_on IS NULL OR state IN ('COMPLETED','DID_NOT_FINISH','STOPPED'))`; `CHECK (started_on IS NULL OR completed_on IS NULL OR completed_on >= started_on)` |
| release_id | TEXT | N | FK→releases (edition context) |
| holding_id | TEXT | N | FK→holdings (copy context); `CHECK (holding_id IS NULL OR release_id IS NOT NULL)` (INV-17 sets the release from the holding) |
| external_reference_url | TEXT | N | `http(s)://`, ≤500 (for example a library loan or a streaming page) |
| revision, actors | | | |

Indexes: `(person_id, work_id)`, `(person_id, state)`, `(person_id, completed_on)`, `(work_id)`,
`(release_id)`, `(holding_id)`, and the partial unique index
`ux_activity_sessions_open ON (person_id, work_id) WHERE state NOT IN ('COMPLETED','DID_NOT_FINISH','STOPPED')`
(INV-31: at most one open session per person and Work).

There is no notes or rating column and no date-precision column in the MVP: the spec asks for
state and optional dates only. A later precision column (`*_precision`) is an additive change.
There are no episode or season columns: TV activity is series-level (INV-33).

**People and access (DB-001, unchanged tables; M5 adds the write paths).**

- `people` rows are created and edited by admins only (`POST/PATCH /api/v1/people`). They are
  never deleted; `is_active = 0` hides a person from lists and refuses new activity for them,
  while their history stays readable by whoever has a grant.
- A user is linked to at most one person (`users.person_id UNIQUE`). Linking a person to a user
  inserts, or upgrades to, an `edit` row in `user_person_access` for that pair (INV-26), and the
  server refuses to remove or downgrade that row while the link exists
  (`linked_person_requires_edit`). Unlinking keeps the row, which then is an ordinary grant.
- Grants (`user_person_access`, `agent_token_person_access`) are written by admins only. The user
  grant set is replaced as a whole (`PUT /api/v1/users/{id}/person-access`); a token's grants are
  fixed at issue (M1).

**Activity state machine (INV-32).** A session can be created in any state of its activity type.
After that, `state` moves only along these edges; the terminal states have none:

| From | READ: allowed next states | From | WATCH: allowed next states |
|---|---|---|---|
| `WANT_TO_READ` | `READING`, `COMPLETED` | `PLAN_TO_WATCH` | `WATCHING`, `COMPLETED` |
| `READING` | `PAUSED`, `COMPLETED`, `DID_NOT_FINISH` | `WATCHING` | `COMPLETED`, `STOPPED` |
| `PAUSED` | `READING`, `COMPLETED`, `DID_NOT_FINISH` | | |
| `COMPLETED`, `DID_NOT_FINISH` | none (terminal) | `COMPLETED`, `STOPPED` | none (terminal) |

Open states are every non-terminal state. Reading, watching or trying again after a terminal state
is a **new** session (a reread or rewatch); the earlier session is never rewritten.

### 4.6 Review, audit and infrastructure

**`proposals`** (DB-006)

| Column | Type | N | Constraints / notes |
|---|---|---|---|
| id | TEXT PK | | |
| status | TEXT | | default `PENDING`; index `(status, created_at)` |
| origin | TEXT | | `DIRECT`/`REVIEW_FALLBACK` |
| submitter_actor_kind | TEXT | | `user`/`agent` |
| submitter_actor_id, submitter_label | TEXT | | index `(submitter_actor_kind, submitter_actor_id)` |
| sponsor_user_id | TEXT | N | FK→users; `CHECK (submitter_actor_kind <> 'agent' OR sponsor_user_id IS NOT NULL)` |
| rationale | TEXT | N | ≤4000 |
| confidence_category | TEXT | N | D8 |
| evidence | TEXT | | JSON (identifiers, image ids, provider refs, notes); default `'{}'` |
| review_reasons | TEXT | | JSON array returned by `ReviewPolicy.evaluate` (D19); default `'[]'` |
| reviewer_user_id | TEXT | N | FK→users; `CHECK ((status IN ('APPROVED','REJECTED')) = (reviewer_user_id IS NOT NULL))` |
| reviewed_at, review_note | TEXT | N | `CHECK ((reviewer_user_id IS NULL) = (reviewed_at IS NULL))`; `review_note` ≤2000 also holds a withdraw note |
| withdrawn_at | TEXT | N | M6: `CHECK ((status = 'WITHDRAWN') = (withdrawn_at IS NOT NULL))` |
| modified_by_reviewer | INTEGER | | M6: bool, default 0; set when the reviewer's approval resolutions changed anything (kept a current value, edited a value or skipped an operation; api-contract §13.1 P8) |
| break_glass | INTEGER | | bool, default 0 (an admin approving their own proposal); `CHECK (break_glass = 0 OR status = 'APPROVED')`; INV-28 `CHECK (break_glass = 1 OR submitter_actor_kind <> 'user' OR reviewer_user_id IS NULL OR reviewer_user_id <> submitter_actor_id)` |
| applied_result | TEXT | N | JSON, set exactly when the proposal is APPROVED (`CHECK`) |
| source_request_id | TEXT | N | |
| revision | INTEGER | | ≥1; +1 per decision |
| created_at, updated_at | TEXT | | |

**`proposal_operations`** (DB-006): `id` PK, `proposal_id` FK→proposals, `seq` INTEGER ≥1, `command` TEXT (must be in the domain command registry, e.g. `UpdateHolding`, `CreateCatalogEntry`, `AttachIdentifier`; unknown commands are rejected both at submit and at approval), `target_entity_type` N, `target_id` N, `expected_revision` N ≥1, `payload` JSON, `diff` JSON (field-level `[{field, original, proposed}]`, `original` as stored before the proposal; the API adds `current` on read), `base_revisions` JSON (M6: `[{entity_type, id, revision}]` of every existing entity the operation targets or relies on, at its revision before the proposal, checked once per entity at approval; api-contract §13.1 P5), `result` JSON N. `UNIQUE (proposal_id, seq)`; `CHECK ((target_id IS NULL) = (expected_revision IS NULL))`, so a create has no target and an update must name the revision it expects (SC-03). The closed command set is api-contract §13.1 P2.

**`audit_events`** (DB-001)

| Column | Type | N | Notes |
|---|---|---|---|
| seq | INTEGER PK AUTOINCREMENT | | monotonic; the change-feed cursor (D14) |
| id | TEXT | | UUID, `UNIQUE` |
| occurred_at | TEXT | | index |
| command_id | TEXT | | UUID shared by all rows written by one domain command |
| actor_kind, actor_id, actor_label | TEXT | | D25; `actor_id` is the users.id, agent_tokens.id or job type |
| sponsor_user_id | TEXT | N | `CHECK (actor_kind <> 'agent' OR sponsor_user_id IS NOT NULL)` |
| request_id | TEXT | N | D16 |
| idempotency_key_sha256 | TEXT | N | |
| proposal_id | TEXT | N | not an FK |
| action | TEXT | | `<entity>.<verb>`, e.g. `holding.created`, `holding.updated`, `proposal.approved`, `agent_token.revoked`, `setup.completed` |
| entity_type, entity_id | TEXT | | index `(entity_type, entity_id, seq)` |
| work_id, person_id | TEXT | N | denormalised for change-feed filtering. `person_id` is set on activity events and drives profile filtering. |
| before, after | TEXT | N | JSON with redacted meaningful fields (security.md §7) |
| summary | TEXT | | ≤500 |

Append-only: the service never updates or deletes rows, and the triggers `audit_events_no_update` and `audit_events_no_delete` (`BEFORE UPDATE/DELETE … SELECT RAISE(ABORT,'audit is append-only')`) enforce it. Indexes: `(actor_kind, actor_id, seq)`, `(person_id, seq)`.

**`idempotency_records`** (DB-001; D17)

| Column | Type | N | Notes |
|---|---|---|---|
| id | TEXT PK | | |
| actor_kind, actor_id | TEXT | | |
| operation | TEXT | | `<METHOD> <route template>`, e.g. `POST /api/v1/catalog-entries`. An MCP write tool uses the operation of the REST route it mirrors. |
| key_sha256 | TEXT | | SHA-256 of the `Idempotency-Key` value; the raw key is never stored |
| request_fingerprint | TEXT | | hex SHA-256 (D17) |
| response_status | INTEGER | | only committed 2xx outcomes (including 202 review fallback) |
| response_body | TEXT | | JSON replayed verbatim |
| resource_type, resource_id | TEXT | N | |
| request_id | TEXT | N | of the original request |
| expires_at | TEXT | | `created_at` + 7 days; index; purged daily |

`UNIQUE (actor_kind, actor_id, operation, key_sha256)`.

**`metadata_candidates`** (DB-004): `id` PK, `source_kind`, `provider` (e.g. `openlibrary`, `tmdb`, `google_books`, `ai:<adapter>`), `provider_item_id` N, `candidate_kind`, `lookup_scheme` N, `lookup_value` N, `matched_work_id` N FK→works, `matched_release_id` N FK→releases, `suggested` JSON (`{field: {value, evidence, confidence}}`), `confidence_category`, `provenance` JSON (`retrieved_at`, `source_url`, `payload_sha256`, plus the model, prompt and schema versions for AI candidates, which is why DB-007 is expected to be a no-op), `provider_cache_key` N, `status` default `OPEN`, `job_id` N FK→jobs, `expires_at`, `decided_at` N, `decided_by_actor` N, `created_by_actor` (the initiating actor, also for job-produced rows). CHECKs: `lookup_scheme` (input-scheme enum) and `lookup_value` are set together; `decided_at` and `decided_by_actor` are set together, exactly when `status` is `ACCEPTED` or `DECLINED` (`EXPIRED` is set by the server, not decided); `source_kind = 'AI'` exactly when `provider` is `ai:<adapter>`. `suggested` and `provenance` are JSON objects; `suggested` keys are dotted target fields (`work.title`, `release.publisher_or_studio`, …; api-contract §11.1). Indexes: `(lookup_scheme, lookup_value)`, `(status, expires_at)`, `(matched_work_id)`, `(job_id)`. Candidates are observations, never canonical data.

**`provider_cache`** (DB-004): PK `(provider, cache_key)` (e.g. `('openlibrary','isbn:9780000000019')`); `outcome`; `http_status` N; `payload` JSON N (sanitised, ≤256 KiB); `payload_sha256` N; `attribution` N; `fetched_at`; `expires_at` (index); `created_at`/`updated_at` (rows are upserted). `CHECK ((payload IS NULL) = (payload_sha256 IS NULL))`; `outcome` `NOT_FOUND`/`ERROR` rows are the negative cache (shorter TTLs, `accession.providers.cache`). Per-provider throttle state is held in memory (single process, D11).

**`jobs`** (DB-004; plan §3.4/§10.3): `id` PK, `type`, `state` default `PENDING`, `payload` JSON (no secrets), `actor_kind`, `actor_id`, `actor_label` (the initiating actor; jobs never escalate), `attempts` default 0, `max_attempts` default 5, `run_after`, `lease_expires_at` N, `claimed_at` N, `last_error` N (≤2000, redacted), `result` JSON N, `dedupe_key` N, `completed_at` N. `CHECK (state <> 'RUNNING' OR lease_expires_at IS NOT NULL)`, `CHECK (attempts <= max_attempts)`, partial `UNIQUE (type, dedupe_key) WHERE dedupe_key IS NOT NULL AND state IN ('PENDING','RUNNING')`, index `(state, run_after)`. `payload` and `result` are JSON objects; `max_attempts` is 1–100; `dedupe_key` ≤200; `created_at`/`updated_at`. `attempts` counts claims (it is incremented when a worker leases the job, so a crash mid-run still uses up an attempt). Semantics in `accession.jobs` and api-contract §11.5.

**`search_docs`** + **`search_index`** (DB-001; D10)
- `search_docs(doc_rowid INTEGER PRIMARY KEY, work_id TEXT NOT NULL UNIQUE FK→works)` gives each Work a rowid that VACUUM cannot change.
- `CREATE VIRTUAL TABLE search_index USING fts5(title, creators, series, releases, identifiers, tokenize = 'unicode61 remove_diacritics 2', prefix = '2 3')`, where `rowid = search_docs.doc_rowid`. There is one document per Work. In DB-001 it indexes the title and release names; DB-002 adds creators, series and identifiers (the normalised values, the derived ISBN-10 for 978 ISBNs and the GTIN-14 `match_key` of barcodes) and triggers a rebuild. Formats, locations and providers are structured search filters, not document text.
- The service rewrites a Work's document inside the same write transaction (no SQL triggers). `accession-admin reindex` rebuilds the index from canonical rows. **Activity data is never indexed.**

**`alembic_version`**: Alembic's revision table. `/readyz` reports not-ready unless it is at head (D12).

## 5. Invariants

Enforcement: **SQL** = CHECK, UNIQUE, FK or trigger; **S** = domain service, checked inside the write transaction before commit, which fails with `422 VALIDATION_FAILED` and a field code; **API** = schema validation.

| # | Invariant | Enforcement |
|---|---|---|
| INV-01 | Every committed Release has ≥1 `release_contents` row. Removing the last content is rejected (`release_requires_content`). | S |
| INV-02 | A Work may have zero Releases (SC-02); a Release may have zero Holdings. | design |
| INV-03 | Each Holding references exactly one Release. | SQL (NOT NULL FK) |
| INV-04 | Holding kind vs place: PHYSICAL ⇒ no `digital_provider_id`; OWNED_FILE/STOREFRONT_ENTITLEMENT ⇒ no `location_id`. Location and provider are optional. | SQL |
| INV-05 | Holding kind vs release formats, when the Release has ≥1 format: PHYSICAL requires ≥1 `PHYSICAL` format, and STOREFRONT_ENTITLEMENT requires ≥1 `DIGITAL` format (a digital release, or a disc that includes a digital code). OWNED_FILE is allowed on any Release (spec §4.1 "owned ripped file"; a rip of a household disc is an OWNED_FILE Holding of that disc's Release). Violation code: `ownership_kind_incompatible_with_formats`. | S (M2) |
| INV-06 | `condition` applies only to PHYSICAL holdings. Amount and currency are given together or not at all, and currency is a 3-letter ISO 4217 code (the service checks the code list). | SQL + S |
| INV-07 | Holdings are never deleted. `status` moves freely among `OWNED`, `NO_LONGER_OWNED` and `LOST`, and every move is audited. | S + SQL RESTRICT |
| INV-08 | A Release with `metadata_state = VERIFIED` has ≥1 `release_formats` row. Releases with no formats show "Format not verified". DB-002 downgrades any M1 VERIFIED release that has no formats to `NEEDS_VERIFICATION`. | S (M2) |
| INV-09 | Format codes reference `media_formats`. Custom codes start with `CUSTOM_`. Built-ins are immutable. `quantity` is NULL or ≥1, with one row per (release, format). | SQL + S |
| INV-10 | `release_contents` is unique on (release, work) and on (release, sequence). | SQL |
| INV-11 | Season coverage rows exist only under content whose Work is `TV_SERIES`. `season_number >= 0` (0 = specials). Rows are unique per (content, season). `UNKNOWN` can never be `verified`. `all_seasons_known` is non-NULL exactly for TV content (default 0 = unknown). | S + SQL |
| INV-12 | Coverage is never inferred. The server never writes `COMPLETE`, `verified = 1` or `episode_subset` unless the actor supplied them; a packaging claim alone gives `UNKNOWN`/unverified ("Seasons 1–5 listed; episode coverage unverified"). | S + review policy (M6) |
| INV-13 | Location parents may not form a cycle (the service walks ancestors in the write transaction); a location cannot be its own parent; depth ≤ 8; sibling names are unique case-insensitively. | S + SQL |
| INV-14 | An activity `state` is valid for its `activity_type`. | SQL |
| INV-15 | `activity_type` equals `work_types.activity_type` of the Work (BOOK→READ; FILM, TV_SERIES→WATCH). | S |
| INV-16 | `completed_on` is set only for terminal states, and `completed_on >= started_on`. The server never fills in either date. Dates more than 1 day after "today" in the household `TZ` are rejected. | SQL + S |
| INV-17 | An activity's `release_id`, if set, must contain its `work_id`. If `holding_id` is set, `release_id` is set to that holding's release, and a different value sent by the client is rejected. Ownership is never required. When a Holding's `release_id` is changed, the same transaction rewrites `release_id` on every `activity_sessions` row with that `holding_id` to the new Release (each rewrite audited and revision-bumped); if the new Release does not contain a referencing session's `work_id` (via `release_contents`), the Holding change is rejected with `422` (`holding_referenced_by_activity_for_other_work`). | S |
| INV-18 | Multiple sessions per (person, work) are allowed, and rereads are new rows. A person's current status is their open session if they have one (INV-31 allows at most one), else the latest session ordered by (`COALESCE(started_on, completed_on, date(created_at))` DESC, `created_at` DESC, `id` DESC). A separate past session logged next to an open one (`alongside_open`) therefore never hides it. | design + S |
| INV-19 | An identifier has exactly one owner, and the scheme decides which kind of owner (§4.4). There is no global uniqueness; a duplicate on the same owner is rejected by the unique index, and the service treats it as an idempotent no-op that returns the existing row. | SQL + S |
| INV-20 | `normalized_value` follows the canonical rules for its scheme, including a valid check digit for GTIN/ISBN. `INVALID_CHECKSUM` values exist only as `CUSTOM`, after explicit `accept_invalid: true`. `match_key` is the zero-padded GTIN-14 of the value for GTIN-family/ISBN schemes and NULL for every other scheme. | S + SQL |
| INV-21 | No ISBN-10 is ever stored, and an ISBN-10 is derived for display only from 978-prefixed ISBN-13s. EAN-2/EAN-5 add-ons never enter `raw_value` or `normalized_value`. | S |
| INV-22 | An image has exactly one owner and at most one primary per owner. Provider images carry attribution. `storage_key` is generated by the server. | SQL + S |
| INV-23 | `revision` increases by exactly 1 per committed update, and an edit to a child row bumps its parent's revision. A stale `expected_revision` gives `409 REVISION_CONFLICT` (D5). | S |
| INV-24 | Work `type` may change only while the Work has no activity sessions and no season coverage rows (`release_season_coverage` under any of its `release_contents`); otherwise `422` (`work_type_change_blocked`). When the type moves away from `TV_SERIES`, the same transaction sets `release_contents.all_seasons_known` to NULL on every content row of the Work; when it moves *to* `TV_SERIES`, it sets them to 0 (unknown). Each affected Release's revision is bumped and audited, so INV-11 keeps holding. | S |
| INV-25 | Agent tokens: a sponsor is required. At creation, scopes are a subset of the grantable set and of the sponsor's capabilities, and person grants are a subset of the sponsor's access. `default_person_id` must be one of the token's grants. Names are unique among non-revoked tokens. Effective permissions are recomputed on every request (D24). | SQL + S |
| INV-26 | `can_review` is set only for editors. A linked person is unique and has an `edit` access row. | SQL + S |
| INV-27 | Audit is append-only, and agent events record their sponsor. Every committed mutation writes ≥1 audit row in the same transaction. | SQL trigger + S |
| INV-28 | A proposal operation that has a target carries `expected_revision`. A reviewer is recorded exactly when the proposal is decided. The reviewer is not the submitter unless `break_glass = 1` (admin only). | SQL + S |
| INV-29 | Idempotency is unique per (actor_kind, actor_id, operation, key_sha256). | SQL |
| INV-30 | `search_index` holds exactly one document per Work and is written in the same transaction as the canonical change. | S |
| INV-31 | A person has at most one **open** (non-terminal) session per Work. While one is open, creating any session for that person and Work, in any state (terminal ones included), gives `409 ACTIVE_SESSION_EXISTS` naming the open session, unless the request explicitly asks to record a separate terminal session alongside it (`alongside_open`; a non-terminal state with it is `422`). A reread or rewatch is a new session created after the previous one reached a terminal state. | SQL (partial unique index) + S |
| INV-32 | `state` changes only along the §4.5 state machine; terminal states (`COMPLETED`, `DID_NOT_FINISH`, `STOPPED`) are final. Dates, the Release/Holding context and `external_reference_url` stay editable on every session (explicit, audited correction). A planned session (`WANT_TO_READ`, `PLAN_TO_WATCH`) has no `started_on`. | S + SQL |
| INV-33 | TV activity is series-level. A `TV_SERIES` session records the person's state for the series as a whole and never implies which seasons or episodes were watched; there are no episode fields, and nothing reads `release_season_coverage` to describe activity. | design |
| INV-34 | Activity is never in `search_index`, and catalog reads never carry activity, except the per-caller `activity` block of `GET /works/{id}` (filtered by grants, api-contract §12). Every activity read and write checks the effective scope and the person grant, in the service as well as the route. | S |

## 6. Identifier canonicalisation (summary; full rules in plan §5.3)

Implemented by `accession.domain.identifiers.classify()` (input classification → `input_scheme`) and `ClassifiedIdentifier.canonical()` (stored `scheme` / `normalized_value`). For valid GTIN-family/ISBN codes, `ClassifiedIdentifier.match_keys[0]` (the zero-padded GTIN-14) is stored as `identifiers.match_key` and drives local barcode lookups (lookup rule below).

| Input (after trimming spaces/hyphens) | Classified as | Stored `scheme` / `normalized_value` | Notes |
|---|---|---|---|
| 13 digits, prefix 978 or 979, valid check digit | ISBN-13 | `ISBN_13` / 13 digits | For 978, the API also returns the derived `isbn_10` (display only). For 979, `isbn_10` is `null`. |
| 10 characters `[0-9]{9}[0-9X]`, valid ISBN-10 check digit | ISBN-10 | `ISBN_13` / `978` + 9 digits + recomputed check digit | `input_scheme = ISBN_10`; raw value kept |
| 13 digits starting with `0`, valid | UPC-A carried in EAN-13 | `UPC_A` / last 12 digits | `input_scheme = EAN_13`. Some platforms report a UPC-A as a 13-digit EAN. |
| 12 digits, valid | UPC-A | `UPC_A` / 12 digits | |
| 8 digits read as UPC-E (number system 0/1) | UPC-E | `UPC_A` / expanded 12 digits | `input_scheme = UPC_E`, `symbology = UPC_E` |
| 13 digits, other prefixes, valid | EAN-13 | `EAN_13` / 13 digits | |
| 8 digits read as EAN-8, valid | EAN-8 | `EAN_8` / 8 digits | An 8-digit code with no symbology is EAN-8 when its EAN-8 check digit is valid, else UPC-E; if both are valid it is EAN-8 with warning `AMBIGUOUS_8_DIGIT` |
| 14 digits, indicator `0` | GTIN-14 | the 13-digit remainder, then classified again | |
| 14 digits, indicator 1–8, valid | GTIN-14 | `GTIN_14` / 14 digits | |
| 14 digits, indicator `9` | — (`UNSUPPORTED`) | `400 INVALID_IDENTIFIER` (normalisation unsupported); never stored as `GTIN_14` | Indicator 9 marks a variable-measure trade item, which is not a catalog identifier. The classifier returns `validation_state = UNSUPPORTED` with no match keys, whatever the check digit. `accept_invalid: true` does not apply (it only covers `INVALID_CHECKSUM`). |
| Main code plus a 2- or 5-digit add-on | add-on is ignored | main code only | add-on kept in `evidence.addon` |
| Symbology declaring an add-on (`UPC-A+2`, `EAN-13+5`, …) or one concatenated digit run | — (`UNSUPPORTED`, warning `ADDON_SYMBOLOGY_UNSUPPORTED` / `POSSIBLE_ADDON_UNCONFIRMED`) | not stored | Never split by guesswork. Clients send the main code in `raw_code` and the add-on in the separate `addon` field; a typed whitespace-separated add-on is still split |
| UPC-E arriving already expanded (12/13 digits, `symbology = UPC_E`) | UPC-E | `UPC_A` / 12 digits | Decoders disagree (ADR-0012); symbology is evidence, digits decide |
| Wrong check digit | — | `400 INVALID_IDENTIFIER`; with `accept_invalid: true` it is stored as `CUSTOM` / `INVALID_CHECKSUM` | the digits are never repaired |
| Provider IDs | as declared | the provider scheme / the provider's canonical ID string | `UNCHECKED` |

**Lookup rule.**

- **Barcodes** (any input that classifies as a valid GTIN-family or ISBN code): `WHERE match_key = ?`, using the input's GTIN-14 `match_keys[0]`. The stored `scheme` is not part of the predicate, because every GTIN-family scheme is a view of the same GTIN-14 number space. A UPC-A and its zero-prefixed EAN-13 form find each other, as does a typed GTIN-14 with indicator 0. A UPC-A such as `000096385074` and the EAN-8 `96385074` share the GTIN-14 `00000096385074`, so they **match**: they are the same GTIN. Codes whose digits differ (for example an `EAN_13` and an `ISBN_13` with different digits) never match.
- **Ambiguous 8-digit codes** (valid both as EAN-8 and as UPC-E; M3): the scanner symbology settles the tie only when it names EAN-8 or UPC-E (the classifier's test; stored values `EAN_8`/`UPC_E`). Without such a symbology (none, `CODE_128`, `OTHER`, …) the code is stored as EAN-8, but it may really be the UPC-E printed on a box, so lookups use two extra keys that are never stored (`identifier_rules.reading_keys`). An EAN-8 input without a settling symbology also matches the UPC-E reading's key. A UPC-A/UPC-E input whose UPC-E form is a valid EAN-8 also matches stored `EAN_8` rows without a settling symbology under that EAN-8 key, but never scanned EAN-8 rows, which are a different product. "Already attached", in-request de-duplication, `POSSIBLE_DUPLICATE`, collision warnings, review evidence, resolve, `/identifiers/lookup` and search's `identifier=` filter all use this rule. Free-text `q=` matches the code as written and its canonical forms only (FTS cannot apply the symbology condition). Known asymmetry: a *declared* `UPC_E` without a symbology is stored as UPC-A with `input_scheme = UPC_E`; a later *scanned* EAN-8 of the same digits is not matched to it (a scanned EAN-8 is definitive).
- **Provider IDs and `CUSTOM`**: `WHERE scheme = ? AND normalized_value = ?` (index `(scheme, normalized_value)`). These rows have `match_key = NULL`, so a barcode lookup never reaches them, and a `CUSTOM` row that holds an invalid code never matches a valid barcode.

## 7. Migration sequence

| Migration | Milestone | Tables / changes |
|---|---|---|
| DB-001 | M1 | Alembic baseline; `work_types` (seeded); `users`; `people`; `user_person_access`; `user_sessions`; `agent_tokens`; `agent_token_person_access`; `works`; `releases`; `release_contents` (without `all_seasons_known`); `holdings` (without location/provider); `audit_events` + append-only triggers; `idempotency_records`; `app_settings`; `search_docs` + `search_index` (FTS5) |
| DB-002 | M2 | `work_creators`; `series_groups`; `series_members`; `media_formats` (built-ins seeded); `release_formats`; `release_season_coverage`; `release_contents.all_seasons_known` (0 backfilled on TV content); `identifiers`; `locations`; `digital_providers`; batch rebuild of `holdings` (adds `location_id`, `digital_provider_id`, their FKs and the kind/place CHECK); INV-08 data downgrade (revision +1, `modified_by_actor = system:migration`, one `release.updated` audit row per Release, actor `system` / `migration:db002`); FTS document extension + reindex. File `backend/migrations/versions/0002_db002_catalog.py`, revision `db002_catalog`. |
| DB-003 | M3 | Reserved. Not expected, because scan intake is stateless plus an idempotent commit. Used only if a durable pending-scan queue becomes necessary. |
| DB-004 | M4 | `images`; `jobs`; `metadata_candidates`; `provider_cache`; `works.field_provenance`, `releases.field_provenance` (NULL on existing rows; no data rewrite, no audit row, no reindex). File `backend/migrations/versions/0003_db004_metadata_images.py`, revision `db004_metadata_images`. |
| DB-005 | M5 | `activity_sessions` + indexes, including the partial unique open-session index (INV-31). People and access tables already exist from DB-001; no existing row changes, no audit row, no reindex. File `backend/migrations/versions/0004_db005_activity.py`, revision `db005_activity`. |
| DB-006 | M6 | `proposals`; `proposal_operations`; `agent_tokens.rotated_at` (NULL on existing rows). New tables start empty: no data rewrite, no audit row, no reindex. File `backend/migrations/versions/0005_db006_proposals.py`, revision `db006_proposals`. |
| DB-007 | M7 | **Not needed (no migration).** DB-004 already allows `jobs.type = 'AI_CANDIDATE'`, `metadata_candidates.source_kind = 'AI'` with `provider = 'ai:openai_compatible'`, `identifiers.source = 'AI_INFERRED'`, and free JSON in `metadata_candidates.provenance` (model, endpoint host, prompt and schema versions) and `field_provenance` (the `ai` sub-object). The analysis itself is the `AI_CANDIDATE` job row (payload and result JSON). api-contract §14.1 I11 |
| DB-008 | M8 | Only performance indexes and constraint cleanups justified by M8-06 measurements |

Each migration ships with a forward migration, invariant tests, a sample-data preservation check and recovery notes. It is forward-only, and rollback means restoring the pre-migration snapshot (D12).

## 8. Worked examples

All titles, people and codes here are **synthetic**. Spec titles appear only as the names of the cases they illustrate. Barcodes use all-zero or all-nine digit patterns with **correct check digits**: every code was recomputed with the GTIN mod-10 and ISBN-10 mod-11 algorithms when this document was written. IDs are shortened (`W1`, `R1`, …); real values are UUIDv4. Omitted columns are NULL or default.

Shared reference rows:

| locations | id | name | parent_id |
|---|---|---|---|
| | L1 | Office | — |
| | L2 | Bookcase 1 | L1 |
| | L3 | Living Room | — |
| | L4 | Movie shelf | L3 |
| | L5 | Garage | — |

| digital_providers | id | label | kind |
|---|---|---|---|
| | D1 | Example Video Store | STOREFRONT |
| | D2 | Home NAS | LOCAL_STORAGE |

| people | id | display_name |
|---|---|---|
| | P1 | Ada |
| | P2 | Ben |

### 8.1 One book, two ISBN releases, two copies of one edition (spec §4.7 Book)

The book stands in for *Without Remorse*.

| works | id | type | title | metadata_state |
|---|---|---|---|---|
| | W1 | BOOK | The Lantern Keeper | VERIFIED |

| releases | id | display_name | release_year | metadata_state |
|---|---|---|---|---|
| | R1 | Hardcover first edition | 1993 | VERIFIED |
| | R2 | Paperback | 1994 | VERIFIED |

| release_contents | release_id | work_id | sequence |
|---|---|---|---|
| | R1 | W1 | 1 |
| | R2 | W1 | 1 |

| release_formats | release_id | format_code | quantity |
|---|---|---|---|
| | R1 | HARDCOVER | 1 |
| | R2 | PAPERBACK | 1 |

| identifiers | release_id | scheme | input_scheme | raw_value | normalized_value | match_key | symbology | source | validation_state |
|---|---|---|---|---|---|---|---|---|---|
| | R1 | ISBN_13 | ISBN_10 | `0-00-000001-9` | `9780000000019` | `09780000000019` | — | MANUAL_ENTRY | VALID |
| | R2 | ISBN_13 | EAN_13 | `9780000000026` | `9780000000026` | `09780000000026` | EAN_13 | OPTICAL_SCAN | VALID |

| holdings | id | release_id | ownership_kind | location_id | status | condition |
|---|---|---|---|---|---|---|
| | H1 | R1 | PHYSICAL | L2 | OWNED | GOOD |
| | H2 | R2 | PHYSICAL | L2 | OWNED | FAIR |
| | H3 | R2 | PHYSICAL | L5 | OWNED | POOR |

H2 and H3 are two copies of one edition: two Holdings on the same Release, with no duplicate Release. For R1, the API returns `isbn_10: "0000000019"`, derived from the 978 ISBN-13 (the typed form `0-00-000001-9` is kept in `raw_value`). For R2 it returns `isbn_10: "0000000027"`.

### 8.2 One film: DVD, Blu-ray and UHD releases, a storefront licence and an owned file (spec §4.7 Movie; scenarios 3 and 6)

The film stands in for *Angels in the Outfield* (1994).

| works | id | type | title | original_year |
|---|---|---|---|---|
| | W2 | FILM | Orchard Field | 1994 |

| releases | id | display_name | region_code | metadata_state | formats (release_formats) | identifiers |
|---|---|---|---|---|---|---|
| | R3 | DVD | 1 | VERIFIED | DVD×1 | UPC_A `099999000016` |
| | R4 | Blu-ray | A | VERIFIED | BLU_RAY×1 | UPC_A `099999000023` |
| | R5 | 4K UHD | — | VERIFIED | UHD_4K_BLURAY×1 | UPC_A `099999000030` |
| | R6 | Digital (storefront) | — | VERIFIED | DIGITAL_VIDEO_LICENSE×1 | — |

Every release has a single content row: (Rn, W2, 1, MAIN). Each stored UPC-A identifier in §8.2–§8.5 has `match_key` = `00` + its 12 digits (e.g. `099999000016` → `00099999000016`).

| holdings | id | release_id | ownership_kind | location_id | digital_provider_id | notes |
|---|---|---|---|---|---|---|
| | H4 | R3 | PHYSICAL | L4 | — | |
| | H5 | R3 | OWNED_FILE | — | D2 | Personal rip of H4 |
| | H6 | R5 | PHYSICAL | L4 | — | |
| | H7 | R6 | STOREFRONT_ENTITLEMENT | — | D1 | Licence; not necessarily perpetual |

R4 is a known Release with no Holding, which is allowed (INV-02). The Work card summarises "Owned: DVD ×1, UHD 4K ×1, Digital ×2". H4 and H5 are different kinds on the same Release (SC-10), and INV-05 permits OWNED_FILE there. Under INV-04, H7 cannot have a `location_id`.

### 8.3 DVD/Blu-ray combo: one release, two formats, one holding (scenario 4)

| works | id | type | title |
|---|---|---|---|
| | W3 | FILM | Night Ferry |

| releases | id | display_name | metadata_state | identifiers |
|---|---|---|---|---|
| | R7 | Blu-ray + DVD Combo Pack | VERIFIED | UPC_A `099999000047` |

| release_formats | release_id | format_code | quantity | position |
|---|---|---|---|---|
| | R7 | BLU_RAY | 1 | 1 |
| | R7 | DVD | 1 | 2 |

| holdings | id | release_id | ownership_kind | location_id | status |
|---|---|---|---|---|---|
| | H8 | R7 | PHYSICAL | L4 | OWNED |

This is one box and one Holding, so `holding_count = 1`. Both format chips appear.

### 8.4 Trilogy: one release, three contents, one holding (spec §4.7 Film collection)

| works | id | type | title |
|---|---|---|---|
| | W4 | FILM | Starfall |
| | W5 | FILM | Starfall: Ascent |
| | W6 | FILM | Starfall: Horizon |

| releases | id | display_name | metadata_state | identifiers |
|---|---|---|---|---|
| | R8 | Starfall Trilogy 4K Collection | VERIFIED | UPC_A `099999000054` |

| release_contents | release_id | work_id | sequence | content_role |
|---|---|---|---|---|
| | R8 | W4 | 1 | MAIN |
| | R8 | W5 | 2 | MAIN |
| | R8 | W6 | 3 | MAIN |

| release_formats | release_id | format_code | quantity |
|---|---|---|---|
| | R8 | UHD_4K_BLURAY | 3 |
| | R8 | BLU_RAY | 3 |

| holdings | id | release_id | ownership_kind | location_id | status |
|---|---|---|---|---|---|
| | H9 | R8 | PHYSICAL | L4 | OWNED |

Each of W4–W6 lists R8 under "Releases" and shows one owned copy, which is the same Holding H9. Counting distinct holdings across the three works gives 1, not 3.

### 8.5 TV: seasons 1–5 and 6–9, specials, and unknown/partial coverage (spec §4.7 TV; scenario 5)

The series stands in for *The X-Files*.

| works | id | type | title |
|---|---|---|---|
| | W7 | TV_SERIES | Field Office |

| releases | id | display_name | metadata_state | identifiers |
|---|---|---|---|---|
| | R9 | Seasons 1–5 Box | VERIFIED | UPC_A `099999000061` |
| | R10 | Seasons 6–9 Box | VERIFIED | UPC_A `099999000078` |
| | R11 | Unlabelled disc set | NEEDS_VERIFICATION | — |

R9 and R10 have DVD formats with unknown quantity (`quantity = NULL`). R11 has no formats, which INV-08 allows because it is not VERIFIED.

| release_contents | id | release_id | work_id | sequence | all_seasons_known |
|---|---|---|---|---|---|
| | C9 | R9 | W7 | 1 | 1 |
| | C10 | R10 | W7 | 1 | 1 |
| | C11 | R11 | W7 | 1 | 0 |

| release_season_coverage | release_content_id | season_number | coverage_status | verified | episode_subset | notes |
|---|---|---|---|---|---|---|
| | C9 | 1 | UNKNOWN | 0 | | Listed on packaging |
| | C9 | 2 | UNKNOWN | 0 | | Listed on packaging |
| | C9 | 3 | UNKNOWN | 0 | | Listed on packaging |
| | C9 | 4 | UNKNOWN | 0 | | Listed on packaging |
| | C9 | 5 | UNKNOWN | 0 | | Listed on packaging |
| | C10 | 0 | PARTIAL | 0 | | Two specials listed on the back cover |
| | C10 | 6 | COMPLETE | 1 | | Disc menus checked by Ada |
| | C10 | 7 | COMPLETE | 1 | | |
| | C10 | 8 | COMPLETE | 1 | | |
| | C10 | 9 | PARTIAL | 1 | E1–E12 | Box contains Season 9 Part 1 only |

C11 has no coverage rows.

| holdings | id | release_id | ownership_kind | location_id |
|---|---|---|---|---|
| | H10 | R9 | PHYSICAL | L4 |
| | H11 | R10 | PHYSICAL | L4 |
| | H12 | R11 | PHYSICAL | L5 |

UI rendering:

- R9: "Seasons 1–5 listed; episode coverage unverified".
- R10: "Seasons 6–8 complete (verified); Season 9 partial (E1–E12); Specials partial (unverified)".
- R11: "Coverage unknown".

The series summary shows seasons 0–9 represented across the owned holdings, each marked with its own verification state. It never claims "complete series".

### 8.6 Unowned book read by two people, including a reread (scenario 8; the M5 gate)

| works | id | type | title | releases / holdings |
|---|---|---|---|---|
| | W8 | BOOK | The Borrowed Atlas | none / none |
| | W1 | BOOK | The Lantern Keeper | R1, R2 / H1, H2, H3 |
| | W9 | TV_SERIES | Field Office | R10 / H10 |

| people | id | display_name | linked user | access rows |
|---|---|---|---|---|
| | P1 | Ada | U1 `ada` (admin) | U1→P1 `edit` (linked) |
| | P2 | Ben | U2 `ben` (viewer) | U2→P2 `edit` (linked) |
| | P3 | Cleo (child, no login) | — | U1 implicit (admin); U2→P3 `view` |

| activity_sessions | id | person_id | work_id | activity_type | state | started_on | completed_on | release_id / holding_id |
|---|---|---|---|---|---|---|---|---|
| | S1 | P1 | W8 | READ | COMPLETED | 2025-03-02 | 2025-03-20 | — / — |
| | S2 | P1 | W8 | READ | COMPLETED | 2026-06-01 | 2026-06-15 | — / — |
| | S3 | P2 | W8 | READ | COMPLETED | — | 2026-02-10 | — / — |
| | S4 | P2 | W1 | READ | READING | 2026-11-01 | — | — / — |
| | S5 | P3 | W1 | READ | PAUSED | 2026-10-12 | — | R1 / H1 |
| | S6 | P1 | W9 | WATCH | COMPLETED | — | — | — / — |

- **Two people log the same book:** S1 (Ada) and S3 (Ben) are both on W8.
- **Reread:** S2 is Ada's reread. It is a new row; S1 is untouched. It was created after S1 was
  terminal; while S2 was still `READING`, a third Ada session on W8 would have been refused
  (INV-31).
- **Unowned book:** W8 has no Release or Holding. S4 shows an owned book (W1) read with no Holding
  reference, because ownership is optional; S5 shows the optional edition and copy context.
- **No invented dates:** S3 has no start date because Ben did not record one; S6 is "watched,
  dates unknown". The server invents nothing.
- **Series-level TV:** S6 says Ada finished *Field Office* as a series; it says nothing about
  seasons or episodes (INV-33), whatever R10's season coverage is.
- **Grants:** Ben (viewer, `edit` on P2, `view` on P3) sees S3, S4 and S5 and may edit only S3
  and S4. A request by Ben for S1 gives `404 NOT_FOUND`; for Ada's activity list
  `403 PROFILE_FORBIDDEN`; a PATCH of S5 `403 PROFILE_FORBIDDEN` (he can view, not edit); a
  `POST /activity-sessions` for P1 `403 PROFILE_FORBIDDEN`. Ada (admin) sees and edits all. An
  agent token sponsored by Ben with grant `P2: edit` handles P2 only: P3 is invisible to it even
  though Ben can view P3, because token grants ∩ sponsor access is what counts.

### 8.7 Unknown UPC saved as a provisional release, with the identifier preserved (scenario 2)

A scan of `099999000085` finds no local match and no provider match (`match_status: NONE`). The user completes guided manual entry:

| Table | Row |
|---|---|
| works | W9: type FILM, title "Harbor Lights", metadata_state PROVISIONAL |
| releases | R12: display_name NULL (shown as "Unidentified release"), metadata_state PROVISIONAL |
| release_contents | (R12, W9, 1, MAIN) |
| release_formats | (R12, DVD, quantity 1), selected by the user |
| identifiers | R12: scheme UPC_A, input_scheme UPC_A, raw `099999000085`, normalized `099999000085`, match_key `00099999000085`, symbology UPC_A, source OPTICAL_SCAN, validation_state VALID |
| holdings | H13: R12, PHYSICAL, location L4, OWNED |

A later search for `099999000085`, or a lookup by identifier, returns R12 with `confidence: EXACT_IDENTIFIER` and `metadata_state: PROVISIONAL`. Nothing about the provider, studio or year was invented.

An invalid code such as `099999000105` (the correct check digit would be 8) gives `400 INVALID_IDENTIFIER`. Only with `accept_invalid: true` is it stored, as `scheme CUSTOM`, `input_scheme UPC_A`, `validation_state INVALID_CHECKSUM`, `raw/normalized 099999000105`, `match_key NULL` (so it never matches a valid barcode).

### 8.8 UPC-A vs EAN-13 leading-zero normalisation

H4's DVD (R3) was first scanned on a phone whose decoder reports UPC-A. A second phone's decoder reports the same barcode as EAN-13:

| Scan | symbology | raw | input_scheme | canonical scheme / value | Result |
|---|---|---|---|---|---|
| Phone A | UPC_A | `099999000016` | UPC_A | UPC_A / `099999000016` | stored on R3 |
| Phone B | EAN_13 | `0099999000016` | EAN_13 | UPC_A / `099999000016` | `match_status: OWNED`, match R3 (H4, H5). Attaching it to R3 again is a no-op (INV-19). |
| Typed GTIN-14 | — | `00099999000016` | GTIN_14 | UPC_A / `099999000016` | same match |

All three rows carry `match_key = 00099999000016`, which is how the lookup finds R3 (§6).

### 8.9 979 ISBN with no ISBN-10

| identifiers | release_id | scheme | raw_value | normalized_value | match_key | symbology |
|---|---|---|---|---|---|---|
| | R13 (paperback of W10 "Quiet Orbit") | ISBN_13 | `9791000000015` | `9791000000015` | `09791000000015` | EAN_13 |

The API returns `isbn_10: null`, and no `ISBN_10` value is stored or shown. A typed 10-character input can never match R13: ISBN-10s convert only to 978.

### 8.10 EAN-5 add-on kept only as raw evidence

The scanner returns the main symbol `9780000000033` plus a 5-digit add-on `52495`:

| identifiers | release_id | scheme | raw_value | normalized_value | match_key | evidence |
|---|---|---|---|---|---|---|
| | R14 (W11 "Salt Roads" mass-market paperback) | ISBN_13 | `9780000000033` | `9780000000033` | `09780000000033` | `{"addon":{"symbology":"EAN_5","value":"52495"}}` |

The value is never stored as `978000000003352495`, and lookups ignore the add-on. A UPC scanned from the same book's cover in a `BOOK` context that does not resolve returns warning `TRY_INSIDE_ISBN` (plan §5.3 rule 10).

## 9. Open points for review

- INV-05/INV-08 apply from M2, because M1 has no formats table.
- Unique (release, work) in `release_contents` means two cuts of one film in a single box are one content row (with notes). Revisit if fixtures show a need for separate rows.
