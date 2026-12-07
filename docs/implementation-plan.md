# Accession — Full Implementation Plan

**Version:** 0.3 (revised implementation baseline; see Changelog)  
**Date:** 2026-11-07  
**Based on:** `docs/spec.md` (Accession spec v0.3, 2026-11-07)  
**License:** MIT  
**Status:** Proposed execution plan; no repository or deployed application exists yet  
**Deployment target:** Any Linux Docker host (amd64/arm64), one Docker *application* container from a published image, local persistent `/data`, optional `/backups`  
**Reference deployment:** `garage-agent` (maintainer's homelab) with the Hermes agent "Malcador" on the same host  
**Clients:** Household web browsers; any authorized agent via REST, CLI and MCP (reference: Hermes)  
**Scope:** MVP/P0 from the product specification; Jellyfin and Obsidian synchronization excluded

> **Product thesis:** One authoritative household catalog for books, films and television—accurate about works, releases and owned copies—equally usable through a clear web interface and explicit, safe agent operations. Barcode scanning is a primary workflow, not an add-on. AI enriches entries only when enabled and never replaces verification.

---

## Contents

1. Scope, decisions and specification clarifications
2. Deliverable, release gates and dependency order
3. Architecture and technology decisions
4. Repository and developer workflow
5. Domain model and migration sequence
6. Service contracts, HTTP API and errors
7. Identity, permissions, audit and proposals
8. Human interface and design system
9. Mobile scanning and metadata resolution
10. Images, background jobs and optional AI
11. Reading/viewing history
12. Agent CLI and MCP implementation
13. Deployment, backup, restore and operations
14. Milestone implementation backlog
15. Testing, fixture matrix and traceability
16. Risk register and guardrails
17. Agent-assisted development instructions
18. Launch checklist and first-use walkthrough
19. Post-MVP backlog
20. References

---

## 1. Scope, decisions and specification clarifications

### 1.1 Decisions retained from the specification

| Decision | Implementation choice |
|---|---|
| Project | New repository and independent implementation; ideas from Shelf/OpenShelf/DiscVault, no code transplant assumed |
| Frontend | React + TypeScript + Vite; Tailwind CSS + shadcn/ui/Radix primitives |
| Backend | Python 3.12+, FastAPI, Pydantic v2, SQLAlchemy 2, Alembic |
| Storage | SQLite with foreign keys, WAL, busy timeout and FTS5; images on disk |
| Scanner | Scanner abstraction; native `BarcodeDetector` + self-hosted `zxing-wasm` polyfill proposed, `@zxing/browser` as alternative, decided by M0 device spike; photo-capture and typed entry as fallbacks |
| Search | FTS5 plus SQL filters; no Elastic/Meilisearch |
| Agent contract | One domain service layer behind HTTP, CLI and MCP; no direct SQLite file access |
| MCP | Official Python MCP SDK (v2.x stable line, `MCPServer`) mounted into FastAPI/Starlette at `/mcp` when enabled; tested pinned release |
| Agent transport | Streamable HTTP MCP + scoped bearer token (primary; works with Hermes `url` + `headers`), `accessionctl mcp` stdio bridge (fallback), REST/CLI |
| AI | Optional text/vision adapter; no AI required for core workflows |
| Providers | Open Library for books, optional Google Books fallback; TMDB for movie/TV work metadata |
| Runtime | Exactly one application Docker container; TLS via reverse proxy/Tailscale outside it, or optional built-in TLS with operator-supplied cert files |
| Distribution | Public multi-arch image (`linux/amd64`, `linux/arm64`), semver tags, reference `compose.yaml`; building from source is a developer path |
| Telemetry | None |
| Initial scope | One shared household collection; users and people/profiles distinguished |
| License | MIT (decided 2026-11-07); `THIRD_PARTY_NOTICES` for components bundled in the published image |
| Name | **Accession** (decided 2026-11-07); image `ghcr.io/<owner>/accession`; CLI `accessionctl`; operator command `accession-admin`; full table in spec §8.6 |

Use locked dependencies, not unbounded `latest` tags. Version choices must pass the build and compatibility tests when the repository is created; this plan does not fabricate precise current package versions.

### 1.2 Necessary clarifications (small spec addendum)

**SC-01 — ISBN-10 and barcode symbologies.** Camera scanners read physical barcode symbols such as EAN-13, UPC-A, UPC-E, etc. Most book barcodes encode ISBN-13 as EAN-13. ISBN-10 is supported as *typed/scanned text input and normalized identifier*, not as a distinct camera barcode format. Preserve scanned symbology separately from semantic identifier classification.

**SC-02 — Edition uncertainty.** A Work may exist without a Release; a Release may exist as `PROVISIONAL` with incomplete format/date/region; a Holding must reference a Release. Never manufacture a disc SKU because TMDB identified the movie. Unknown coverage is distinct from known incomplete coverage.

**SC-03 — Concurrency.** Mutable top-level records carry integer `revision`. Clients submit `If-Match` or an explicit expected revision; stale edits return a typed conflict. A review proposal records the revisions it was based upon and cannot overwrite newly changed records without re-review.

**SC-04 — Idempotency.** Create/commit actions support `Idempotency-Key`; unique scope is actor + endpoint/operation + key, with a request fingerprint and persisted result. Retry with the same fingerprint returns the original result; reuse with a different request returns `409`.

**SC-05 — Agent review policy.** An agent may write only within granted scopes. Verified, non-destructive copy creation can be direct when authorized. Uncertain edition mapping, changes to user-corrected fields, merges, deletes, coverage claims, and bulk edits require a human-reviewed proposal by default. Approval revalidates all invariants.

**SC-06 — Portable picture storage.** Images use generated IDs and immutable/content-addressed storage or versioned filenames. Database metadata, originals and variants are backed up together; upload/removal must not leave broken references.

**SC-07 — TV coverage.** Store release-to-series membership and explicit season-coverage rows, with `COMPLETE`, `PARTIAL`, `UNKNOWN` and separately `coverage_unverified`; do not treat a marketing claim of “complete series” as verified episode coverage.

**SC-08 — Person vs account.** A `person` is the owner of a reading/watch history; a `user` is a login identity. A household user may track a linked profile; admin-granted access may allow managing additional profiles. This remains a single household, not a multi-tenant access platform.

**SC-09 — Current MCP APIs.** The official Python SDK's v2 line is stable (FastMCP renamed `MCPServer`; serves the 2026-07-28 protocol revision and 2025-era clients). Use the verified ASGI/mount/lifespan pattern from the version actually pinned, and test legacy and current client compatibility. A private fixed agent token or local STDIO bridge does **not** constitute a public OAuth-compatible remote MCP server.

**SC-10 — Digital ownership.** Different Holdings may exist for the same Work and even the same Release: physical copy, locally owned file, and purchased storefront entitlement. A digital license is not automatically a perpetual right, and a Jellyfin file is not evidence of purchase. Do not ingest/copy digital movie files in MVP.

**SC-11 — Generic product, reference deployment.** Normative requirements, docs and defaults are host- and agent-agnostic. `garage-agent`, Hermes and "Malcador" appear only as the reference deployment used for dogfooding and acceptance evidence. A ticket is not done if it only works because of something specific to the reference host.

**SC-12 — Secure-context degradation.** Live camera scanning requires a secure context. Plain-HTTP installs are supported: the UI detects `window.isSecureContext`, disables live scanning with guidance, and keeps photo-capture scanning (file input with camera capture, decoded on device) and typed codes working.

**SC-13 — Agent token sponsorship.** Every agent token has a sponsoring user. Effective permissions = token scopes ∩ sponsor's role and profile grants; disabling the sponsor disables the token. A token may carry a `default_person_id` within those grants.

**SC-14 — Dry run and review fallback.** All mutating commands accept `dry_run` (full validation, permission, duplicate and review-policy checks; no commit, no idempotency-key consumption, no mutation audit). When review is required, the default is a typed `REVIEW_REQUIRED` error carrying a ready-to-submit proposal body; with `review_fallback=proposal` the server files it and returns `202` with the proposal ID.

**SC-15 — Book barcode realities.** EAN-13 with prefix 978/979 is classified as ISBN-13 (979 has no ISBN-10). EAN-2/EAN-5 add-ons are never concatenated into the identifier. Mass-market paperbacks may carry a retail UPC on the cover and the ISBN inside; a non-resolving UPC in book context prompts for the inside ISBN.

### 1.3 Non-goals for MVP

No Jellyfin sync, Obsidian integration, OCR-based shelf sweeps, loan management, public marketplace, commercial SaaS tenancy, multi-library federation, DRM bypass, video streaming, ebook reading, automatic episode-level watch tracking, social network, offline-first PWA or mobile native application. No “AI agent that autonomously modifies the database” outside explicitly scoped catalog operations. Also out of MVP: built-in ACME/Let's Encrypt certificate issuance, reverse-proxy subpath hosting, OIDC/SSO login, and telemetry of any kind (the last permanently).

### 1.4 Guiding implementation rules

1. Implement **one full vertical path** before broad architecture work: authenticate → create Work/Release/Holding → search → display → act through CLI.
2. Treat domain services as the only mutation boundary; routes, MCP and jobs are adapters.
3. Keep every state representable with **AI and external providers disabled**.
4. Never silently collapse or overwrite ambiguous identifiers, works, editions or physical copies.
5. Put tests alongside each slice, not in a final cleanup phase.
6. Prefer minimal, predictable tools over infrastructure: one process, one database, filesystem images, no broker.
7. Document the user-visible behavior and operator instructions as the corresponding capability lands.

---

## 2. Deliverable, release gates and dependency order

### 2.1 MVP definition

The deployable MVP is a responsive, authenticated catalog where an authorized household member can manually add or phone-scan books and discs, identify or manually verify editions, add physical/digital copies and TV boxes, attach photos, track individual reading and basic viewing history, and search reliably. An authorized agent (reference: Malcador via Hermes) can perform the equivalent permitted operations through CLI/MCP, dry-run changes, submit uncertain changes for review, and inspect an audit trail. The system survives restart, provider outages and a demonstrated backup/restore drill. A homelab operator other than the maintainer can install it from the published image using only the README.

### 2.2 Dependency-ordered milestones

| ID | Milestone | User-visible / agent-visible outcome | Release gate |
|---|---|---|---|
| M0 | Architectural spikes & contract freeze | Validated phone HTTPS/camera, DB design, API conventions | Spike results + accepted ADRs |
| M1 | First running vertical slice | Log in, manually create one Work → Release → Holding; find it through UI, REST, CLI | End-to-end path works in single container |
| M2 | Complete catalog core | Formats, physical/digital holdings, multi-work packs, TV season coverage, full search; read-only HTTP MCP + draft agent skill | Required model invariants and examples pass; reference agent answers catalog questions via MCP |
| M3 | Scan intake | Phone scanner, local match, duplicate handling, batch continuation, manual fallback | Test on Android and iOS through HTTPS |
| M4 | Metadata & images | Open Library/TMDB candidates, editable confirmation, uploads/photos/thumbnails | No invented disc edition; photo safety tests pass |
| M5 | Household activity | Profiles, reading sessions/rereads, basic viewing history | Two people + unowned title scenario passes |
| M6 | Full agent collaboration | MCP write tools, dry-run/review fallback, proposals, review UI, agent onboarding page, change feed, published skill | Human/CLI/MCP policy-parity tests pass |
| M7 | Optional AI assist | Photo/text candidate extraction and review, with model disabled by default | No model output bypasses validation |
| M8 | Hardening & MVP release | Backup/restore, scheduled backups, upgrade path, security, performance, published multi-arch image, docs | All eighteen spec acceptance scenarios pass |

**Agent-first adjustment:** M1 already contains an authenticated agent-readable and agent-writable REST vertical slice plus CLI. M2 adds read-only Streamable HTTP MCP and a draft agent skill so the reference agent can be dogfooded against the real model early (read tools are cheap once the domain queries exist). M6 completes MCP writes, proposals and onboarding; it does not introduce agent architecture from zero.

**Review principle:** Any milestone may reveal a necessary schema/API correction. Record it in an ADR and migrate/test it before building more features on a broken assumption.

### 2.3 Required artifacts in the repository

- `docs/spec.md` — approved product/technical specification.
- `docs/implementation-plan.md` — this plan, updated with actual decisions and milestone checkmarks.
- `docs/adr/` — short architecture decision records.
- `docs/domain-model.md` — diagrams, invariants, examples and constraints.
- `docs/api-contract.md` — endpoint semantics, error codes, auth, versioning, examples.
- `docs/agent-guide.md` — agent setup for any MCP/CLI client, scopes, safe/unsafe operations, dry-run/review conventions, commands and outputs; Hermes reference example. Served by the app at `/api/v1/agent-guide` and as an MCP resource.
- `docs/scanning.md` — scanner behavior, duplicate policy and supported symbologies.
- `docs/deployment.md` — generic Docker install (quick start, network/HTTPS profiles, UID/permissions, configuration reference), migrations and troubleshooting; appendix for the `garage-agent` reference deployment.
- `docs/backup-restore.md` — tested procedure, checksums and restore drill.
- `docs/provider-policy.md` — metadata caching, attribution, rate limits and API keys.
- `docs/security.md` — security model, threat assumptions and deployment defaults.
- `CHANGELOG.md`, `README.md` (with a five-step quick start), `LICENSE` (MIT), `THIRD_PARTY_NOTICES.md` (generated), `CONTRIBUTING.md`, `SECURITY.md`, `.env.example`, `compose.yaml` (published image), `compose.dev.yaml` (source build), `Dockerfile`.
- `clients/agent-skill/accession/SKILL.md` — agentskills.io-format skill (loads in Hermes and other skill-aware agents).

---

## 3. Architecture and technology decisions

### 3.1 Runtime topology

```mermaid
flowchart TB
  H[Household browsers / phone camera] -->|HTTPS| TLS[Existing trusted HTTPS front door]
  TLS -->|loopback or private link| APP
  M[Agent on same host, e.g. Hermes 'Malcador'] -->|HTTP MCP over loopback + bearer token, or accessionctl / stdio bridge| APP
  MCPCLIENT[Other MCP client on private network] -->|HTTPS MCP + bearer token| APP
  subgraph GARAGE[Docker host, e.g. garage-agent — one catalog app container]
    APP[FastAPI / Uvicorn single worker]
    UI[Compiled React SPA]
    REST[REST v1]
    MCPS[MCP ASGI adapter]
    JOB[Durable in-process jobs]
    DOMAIN[Shared domain services]
    APP --- UI
    APP --- REST
    APP --- MCPS
    APP --- JOB
    REST --> DOMAIN
    MCPS --> DOMAIN
    JOB --> DOMAIN
    DOMAIN --> DB[(SQLite WAL + FTS5)]
    DOMAIN --> IMG[(Images and cache /data)]
  end
  APP -. optional authorized lookups .-> META[Open Library / TMDB]
  APP -. optional explicit AI requests .-> AI[Configured model provider]
  GARAGE -. scheduled versioned backups via /backups mount .-> NAS[NAS or other backup destination]
```

**Interpretation of “one container”:** React is compiled at build time; FastAPI serves the files and API; SQLite, image data and job state persist in one host-mounted directory. TLS termination can stay in Tailscale Serve or an existing trusted reverse proxy—not a second required *application* container—or the app can serve TLS itself from operator-supplied certificate files. The CLI/STDIO bridge runs as a client on the agent's host, not another server.

### 3.2 Backend module boundaries

- **API (`api/v1`)**: HTTP transport, authentication dependencies, request/response DTOs, pagination, status codes.
- **Domain (`domain`)**: invariants, typed commands/queries, permissions-facing operations, state transitions.
- **Repositories (`repositories`)**: SQLAlchemy queries, persistence, FTS indexing, transactions.
- **Services (`services`)**: intake orchestration, metadata candidates, image processing, proposals, audit, backups.
- **Providers (`providers`)**: Open Library, TMDB, optional Google Books and optional model adapters; never write canonical fields directly.
- **Security (`security`)**: login sessions, CSRF, password hashes, token scopes, actor resolution.
- **Agents (`mcp`, CLI client)**: thin structured adapters; no second business-logic implementation.
- **Jobs (`jobs`)**: persisted tasks, bounded retries and progress; same domain services.

Endpoints must *not* issue raw SQL for domain changes. Database migration scripts can use SQL intentionally; authenticated app clients cannot.

### 3.3 Database runtime practices

- SQLite one database on local SSD, under `/data/db/catalog.sqlite3`; not on NFS.
- Enable `foreign_keys=ON`, `journal_mode=WAL`, `busy_timeout`, and an explicitly set transaction strategy on every connection.
- Begin with one Uvicorn process and one job-runner loop in its lifespan. Use short write transactions and no provider/API calls inside DB transactions.
- Use `INTEGER` revision counters for optimistic concurrency. Store timestamps in UTC, serialize ISO 8601 with offset.
- `FTS5` for title/creator/series search; joins/indexes for owner/format/location filters. Make search index rebuildable from canonical rows.
- Use Alembic migrations; record schema version; refuse application readiness when the schema is incompatible. Before destructive migrations, take a verified backup.
- Store money as integer minor units and currency code (or a documented decimal encoding), not binary float.

### 3.4 Background jobs without a broker

Use a durable `jobs` table with `PENDING`, `RUNNING`, `SUCCEEDED`, `FAILED` and `CANCELLED`; lease/claimed-at and attempt count, retry delay, last error and completion result. Claims are transactional. On restart, expired `RUNNING` jobs are reclaimed or safely failed according to type. Job handlers must be idempotent and bounded.

Good job candidates: metadata provider calls, thumbnail generation, AI requests and export/backup. Interactive search and human edit operations remain synchronous. A basic in-process runner is adequate at household scale; no Redis or Celery.

### 3.5 Architectural decision records to write in M0

- `ADR-0001-greenfield-single-container.md`
- `ADR-0002-work-release-holding.md`
- `ADR-0003-api-first-ui-cli-mcp.md`
- `ADR-0004-sqlite-and-fts.md`
- `ADR-0005-uncertain-edition-and-provenance.md`
- `ADR-0006-agent-permissions-and-proposal-policy.md`
- `ADR-0007-image-storage-and-backups.md`
- `ADR-0008-mobile-https-and-scanner.md`
- `ADR-0009-mcp-sdk-compatibility.md`
- `ADR-0010-distribution-config-and-first-run.md` (image, env vars, UID, volumes, setup code)
- `ADR-0011-agent-transport-sponsorship-and-onboarding.md`
- `ADR-0012-barcode-decoder-selection.md`
- `ADR-0013-ai-endpoint-and-outbound.md` (M7: AI settings, LAN opt-in, plain-HTTP rule, people-only analyses)

ADRs should record decision, alternatives, rationale, consequences, date, and tests that would cause reconsideration.

---

## 4. Repository and developer workflow

### 4.1 Source tree

```text
accession/
├── backend/
│   ├── pyproject.toml
│   ├── uv.lock
│   ├── alembic.ini
│   ├── migrations/
│   ├── accession/
│   │   ├── main.py
│   │   ├── config.py
│   │   ├── api/v1/
│   │   ├── schemas/
│   │   ├── domain/
│   │   ├── services/
│   │   ├── repositories/
│   │   ├── db/
│   │   ├── security/
│   │   ├── providers/
│   │   ├── jobs/
│   │   └── mcp/
│   └── tests/{unit,integration,contract}/
├── frontend/
│   ├── package.json
│   ├── pnpm-lock.yaml
│   ├── src/
│   │   ├── app/
│   │   ├── features/{auth,library,intake,scan,activity,review,settings}/
│   │   ├── components/ui/
│   │   ├── lib/api/           # generated typed client + handwritten wrappers
│   │   ├── lib/scanner/
│   │   └── styles/
│   └── tests/
├── clients/
│   ├── accessionctl/           # Python CLI / stdio MCP bridge
│   └── agent-skill/
│       └── accession/        # SKILL.md + references (agentskills.io format)
├── tests/
│   ├── e2e/
│   ├── fixtures/
│   └── fixtures/media/
├── docs/
│   ├── adr/
│   └── ...
├── scripts/
├── Dockerfile
├── compose.yaml              # end users: published image
├── compose.dev.yaml          # developers: build from source
├── .github/workflows/
├── CONTRIBUTING.md
├── SECURITY.md
├── .env.example
├── Makefile
├── LICENSE                   # MIT
├── THIRD_PARTY_NOTICES.md    # generated from locked dependencies
├── README.md
└── CHANGELOG.md
```

### 4.2 Reproducible tooling

- Python dependency manager: `uv`, lock committed. Formatting/lint: Ruff; types: mypy or Pyright (choose one initially and enforce). Tests: pytest with integration fixtures and HTTPX client.
- Frontend package manager: `pnpm` with committed lock. TypeScript strict mode; ESLint; Vitest and React Testing Library; Playwright for browser acceptance.
- Contract generation: generate TypeScript types/client from the checked-in OpenAPI snapshot (e.g., `openapi-typescript` + `openapi-fetch`), with CI checking no drift.
- E2E fixtures use deterministic local images and mock metadata provider responses; live provider tests are separately opt-in and rate-limited.
- GitHub Actions (or equivalent): backend format/lint/types/tests; frontend lint/types/unit/build; OpenAPI contract; dependency-license check (flag licenses incompatible with distributing the MIT project and its image, and regenerate `THIRD_PARTY_NOTICES.md` from the lockfiles); multi-arch Docker build (`buildx`, amd64 + arm64); install smoke test (fresh volume, arbitrary UID, setup code, `/readyz`); E2E smoke; image/dependency scan before release. Tagged releases publish images to a public registry with SBOM/provenance attestations where the registry supports them.

### 4.3 Planned developer commands (must be implemented, not assumed to exist)

```bash
make dev              # frontend + backend local development
make lint             # Ruff/ESLint/type checks
make test             # unit and integration
make test-e2e         # Playwright smoke suite
make api-schema       # generate and check OpenAPI snapshot / TS types
make migrate          # Alembic upgrade to current
make seed-demo        # obviously non-production example dataset
make build            # production image build
make backup           # supported consistent local backup command
make restore-test     # restore archive into disposable test instance
```

The `Makefile` documents and wraps actual commands; it is not another runtime dependency.

### 4.4 Branch and review convention

- Main branch always has green tests and a bootable development app.
- One milestone feature per short-lived branch/PR; cross-cutting schema changes get their own migration and tests.
- A PR must contain: task IDs, behavior summary, tests, API/migration impact, screenshots for UI, threat/privacy impact where relevant, and a rollback note.
- Avoid multi-day agent-generated mega-PRs. A coding agent should work on bounded tasks and run local test commands before claiming completion.


---

## 5. Domain model and migration sequence

### 5.1 Entity inventory and relational rules

| Entity/table | Implementation responsibility | Most important constraints |
|---|---|---|
| `users` | Authenticated household accounts | unique normalized login; Argon2id hash; disabled state |
| `people` | Personal activity profiles | profile may exist without login |
| `user_person_access` | Which people a user may manage | explicit relationship + permission; admin exception |
| `agent_tokens` | Named machine principals and scoped secret hashes | sponsor_user_id required; optional default_person_id; rotate/revoke/expire; `last_used_at`; never store raw secret |
| `works` | `BOOK`, `FILM`, `TV_SERIES` | UUID PK, title/type required, revision, metadata state |
| `work_creators` | Ordered author/director/etc. credits | ordered per work; role typed/freeform where needed |
| `series_groups`, `series_members` | Book series / film franchise | no confusion with TV season coverage |
| `releases` | Physical/digital edition, box/package | UUID PK, edition info, `VERIFIED`/`PROVISIONAL` state, revision |
| `release_contents` | Release-to-Work many-to-many | each committed release has at least one Work; sequence/order |
| `release_formats` | One or multiple media components | release + format code; quantity ≥ 1 where specified |
| `release_season_coverage` | TV season coverage per release/series link | season 0 allowed; verified vs partial vs unknown |
| `media_formats` | Built-in and custom format registry | stable code; avoid mutable IDs exposed to clients |
| `holdings` | Owned physical copy, file or entitlement | each references one release; ownership kind required; revision |
| `locations` | Room/bookcase/shelf hierarchy | parent cannot introduce cycles |
| `digital_providers` | Local files / purchased storefront references | provider name not proof of ownership |
| `identifiers` | UPC/EAN/ISBN/provider/custom IDs | one owner FK to Work or Release; non-global duplicate policy |
| `images` | User and permitted provider images | exactly one owner FK; path generated internally; checksum |
| `activity_sessions` | Person reading/watching specific Work | may reference optional edition/holding; no ownership required |
| `metadata_candidates` | Uncommitted provider/model suggestions | provenance, source payload hash, expiry/status |
| `proposals`, `proposal_operations` | Human-reviewable change sets | proposed changes conditional on entity revisions |
| `audit_events` | Append-only actor-attributed mutations | no secrets or unredacted tokens in diff |
| `jobs` | Durable metadata/image/AI/export jobs | states and bounded retry/recovery |
| `idempotency_records` | Retry-safe create/commit requests | actor + operation + key unique; request hash checked |
| `provider_cache` | Cache and throttling metadata | provider/key TTL, status, attribution, payload provenance |
| `schema_info` or Alembic version | Database compatibility | start refuses unknown/mismatched migration state |

**Prefer real foreign keys over generic polymorphic strings.** For `identifiers` and `images`, use two/three nullable owner FKs with a SQL `CHECK` enforcing *exactly one* non-null owner, or explicit association tables. Avoid a bare `owner_type, owner_id` pair that SQLite cannot enforce. Use `ON DELETE RESTRICT` for valuable catalog relationships and explicit merge/retire services; no accidental cascading deletion of owned copies or history.

### 5.2 Proposed meaningful fields

**Work:** `id`, `type`, `title`, `sort_title`, `description`, `original_year`, `primary_language`, `metadata_state`, `created_at`, `updated_at`, `revision`, `created_by_actor`, `modified_by_actor`.

**Release:** `id`, `display_name`, `edition_name`, `publisher_or_studio`, `release_date` (optional precision), `region_code`, `language`, `packaging`, `cut` (for film as applicable), `metadata_state`, `notes`, timestamps, `revision`. Printed identifiers live in `identifiers`, not as a single fixed barcode column.

**ReleaseContent:** `id`, `release_id`, `work_id`, `sequence`, `content_role`, `notes`. **ReleaseSeasonCoverage:** `release_content_id`, `season_number`, `coverage_status`, `verified` plus optional notes/episode subset. Multiple films in one trilogy release require multiple ReleaseContent rows, but one Holding for one physical box.

**ReleaseFormat:** `release_id`, `format_code`, `quantity`, `description`, optional region/resolution/technical note. A DVD + Blu-ray combination pack contains two format entries but represents one retail Release.

**Holding:** `id`, `release_id`, `ownership_kind` (`PHYSICAL`, `OWNED_FILE`, `STOREFRONT_ENTITLEMENT`), `owner_person_id`, `location_id`, `digital_provider_id`, `condition`, `status` (`OWNED`, `NO_LONGER_OWNED`, optionally `LOST`), `acquired_on`, `purchase_amount_minor`, `currency_code`, `notes`, timestamps, revision. No media file bytes in the database.

**Identifier:** `id`, exactly one of `work_id` or `release_id`, `scheme`, `raw_value`, `normalized_value`, `symbology`, `source`, `validation_state`, `evidence`, timestamps. Index on `(scheme, normalized_value)`; **do not make it globally unique**: imperfect external sources and legitimate ambiguities exist. Prevent exact duplicate identifier rows on the *same* entity via an appropriate unique constraint when safe.

**ActivitySession:** `id`, `person_id`, `work_id`, `activity_type` (`READ`, `WATCH`), `state`, `started_on`, `completed_on`, optional `release_id`, `holding_id`, timestamps and revision. A person can have multiple sessions for rereading/rewatching. Support an unowned Work with no Release or Holding.

**Proposal:** `id`, `submitter_actor`, `status`, `rationale`, `confidence_band`, `evidence`, `created_at`, `reviewed_at`, `reviewer_actor`, and versioned proposed operations. Each operation includes `target_entity`, `target_id`, `expected_revision`, an explicit command or patch and human-readable diff. Approval uses one transaction and records the exact applied result.

**AuditEvent:** `id`, `actor_kind`, `actor_id`, `request_id`, `idempotency_key_hash` (not raw if avoidable), `entity_type`, `entity_id`, `action`, `before`/`after` redacted JSON summary, `timestamp`, `proposal_id` optional. Make append-only at the service boundary.

### 5.3 Identifier resolution rules

1. Capture raw symbol/text, scanner symbology and optional user-specified media kind.
2. Trim/normalize allowable presentation separators; preserve original text.
3. Validate check digits. Use ISBN-10/13 equivalence for book searches; normalize UPC-A against equivalent 13-digit EAN leading-zero representation, preserving original scheme. Expand UPC-E when decode gives enough information.
4. Look up local exact identifiers first; return **all** matching candidates (work/release/holding counts), not just first.
5. A known identifier attached to a Release is stronger than matching a Work title. “Known Work” is not “known retail Release.”
6. Metadata results are candidates. Disc UPC without verified provider release metadata may resolve only to a Film/TV Work; user supplies or confirms physical format/edition.
7. Invalid known check-digit input returns a specific validation error and supports a separately confirmed `CUSTOM`/unverified identifier path; never quietly repair arbitrary digits.
8. Do not coalesce two different releases merely because they share a title, cover artwork or provider result.
9. Classify EAN-13 with prefix 978/979 as ISBN-13; derive ISBN-10 only for 978. Drop EAN-2/EAN-5 add-on digits from matching (keep as raw evidence only).
10. When a UPC scanned with a book hint does not resolve, return a typed `TRY_INSIDE_ISBN` warning so the UI can prompt for the ISBN barcode inside the cover.

### 5.4 Database migration path

- **DB-001 (M1):** users, people, user-to-profile access, minimal works/releases/release_contents/holdings, audit, token, idempotency and migration baseline.
- **DB-002 (M2):** creators, media formats, release formats, identifiers, series groups, TV coverage, locations, digital providers; add revision constraints, indexes and search corpus/FTS5.
- **DB-003 (M3):** scan/intake state only if durable pending scan queue is required; scanner requests otherwise remain stateless + idempotent commit.
- **DB-004 (M4):** candidate cache, provider cache, image records/files and job system.
- **DB-005 (M5):** activity sessions with profile access and state indexes.
- **DB-006 (M6):** full proposal ops, review state, agent scope metadata and additional audit fields.
- **DB-007 (M7):** optional AI provenance columns/tables only if not covered by metadata candidate design.
- **DB-008 (M8):** performance indexes, constraints and cleanups justified by actual tests, not speculative premature denormalization.

Migration scripts must include: forward migration, invariant tests, sample-data preservation checks and recovery notes. Prefer forward-only schema migrations + restore from a pre-migration backup instead of inventing fragile down-migrations for destructive changes.

### 5.5 Seed and fixture collection

Use **fictional/test-coded metadata** for automated tests and a small separate user-approved real-world smoke dataset for manual validation. Scenarios must include:

- Two different ISBN releases of one Book Work; two physical copies of one edition.
- A book completed twice by Person A and once by Person B, with an unowned read.
- One Film Work with DVD, Blu-ray and UHD 4K Releases; same Work separately owned as storefront license and local file.
- One physical DVD/Blu-ray combo Release with one Holding.
- A trilogy pack whose one Release contains three Film Works.
- A TV Work with a seasons 1–5 package, a seasons 6–9 package, specials (0), and unknown/partial coverage.
- An unknown valid UPC and one invalid code; a collision between two provider candidates.
- Agent attempted stale update, unauthorized write, duplicate idempotent submission and pending proposal approval.
- HEIC, JPEG, PNG, WebP, oversized/corrupt/decompression-bomb examples.
- A mass-market paperback with cover UPC + inside ISBN; a book barcode image with an EAN-5 add-on; a 979-prefix ISBN.
- An agent token whose sponsor is disabled; a dry-run that would require review.

---

## 6. Service contracts, HTTP API and errors

### 6.1 API-first contract

Every operation has a Pydantic input/output model and a domain command/query handler. Generate OpenAPI as part of CI and check in a versioned contract snapshot. Generate the TypeScript client from it; do not hand-maintain the same schema in both languages. The CLI and MCP return these same domain results with transport-appropriate wrappers.

**Shared conventions**

- Prefix: `/api/v1`. IDs: UUID. Dates: ISO 8601. List responses: cursor or offset pagination (choose and lock in M0), stable sort and bounded page size.
- Unknown fields: reject on write command schemas where practicable. User-provided string length, number and enum bounds documented.
- Pagination and sorting must be deterministic. Filtering on nested entities has explicit semantics.
- `Idempotency-Key` on create/commit operations that could be retried. `If-Match`/`revision` precondition on edits.
- Typed error response: `{ "error": { "code": "...", "message": "...", "details": {...}, "hint": "...", "request_id": "..." } }`. `hint` is a short, stable, agent-actionable next step (e.g., "submit the proposal in details.proposal").
- `dry_run=true` on every mutating route (SC-14); response shape identical to the real call plus `"dry_run": true`.
- `review_fallback=proposal` on mutating routes subject to review policy (SC-14).
- Response includes machine-readable `metadata_state` / `confidence` where uncertainty matters; never derive “exact edition” from a vague title match.
- Sensitive provider payloads and access tokens are not echoed in errors/logs.

### 6.2 Initial route inventory (contract work item)

| Domain | Methods / routes | Milestone |
|---|---|---|
| Runtime | `GET /healthz`, `GET /readyz`, `GET /api/v1/version` | M1 |
| Auth | `POST /api/v1/auth/login`, `POST .../logout`, `GET .../me`, `GET .../csrf` if adopted | M1 |
| Works | `GET /api/v1/works`, `POST /api/v1/works`, `GET/PATCH /api/v1/works/{id}` | M1–M2 |
| Releases | `POST /api/v1/releases`, `GET/PATCH /api/v1/releases/{id}`, `GET /api/v1/works/{id}/releases` | M1–M2 |
| Holdings | `POST /api/v1/holdings`, `GET/PATCH /api/v1/holdings/{id}`, `GET /api/v1/releases/{id}/holdings` | M1–M2 |
| Search | `GET /api/v1/search` with type/format/ownership/location/activity filters | M1–M2 |
| Locations/formats | CRUD for permitted formats/locations/providers and read-only built-in lists | M2 |
| Reference data | `GET /api/v1/reference-data` (formats, locations, providers, people the caller may act for) | M2 |
| Agent guide | `GET /api/v1/agent-guide` (Markdown; same text as MCP resource) | M2 |
| Identifiers | `GET /api/v1/identifiers/lookup`, selected edit endpoints | M2 |
| Intake | `POST /api/v1/intake/resolve`, `POST /api/v1/intake/resolve-batch` (≤ 50 codes, read-only), `POST /api/v1/intake/commit` | M3–M4 |
| Metadata | `GET /api/v1/metadata/candidates/{id}`, `POST /api/v1/metadata/search`, optional enrichment job | M4 |
| Images | `POST /api/v1/images`, `GET /api/v1/images/{id}/variant/{size}`, `DELETE ...` with policy | M4 |
| People/activity | `GET /api/v1/people`, `GET /api/v1/people/{id}/activity`, `POST /api/v1/activity-sessions`, `PATCH .../{id}` | M5 |
| Proposals | `POST /api/v1/proposals`, `GET /api/v1/proposals`, `GET .../{id}`, `POST .../{id}/approve`, `POST .../{id}/reject` | M6 |
| Agent credentials | Admin-only create/list/revoke/rotate, with secret shown once; connection-snippet generation | M1 minimal; M6 UX |
| Change feed | `GET /api/v1/changes?cursor=` (audit-derived, scope-filtered, redacted) | M6 |
| Jobs | `GET /api/v1/jobs/{id}` and admin filtered list | M4 |
| Export/backups | `GET /api/v1/export`, admin-only backup execution/status; restore CLI | M8 |
| MCP | Private ASGI `/mcp` mount, tool descriptions and structured responses | Spike M0; read tools M2; write/proposal tools M6 |

**M1 bootstrap route:** Implement a single atomic `POST /api/v1/catalog-entries` composite command to create Work + Release + Holding together, with nested validated data and idempotency. Keep the domain layer's separate entity commands too. Later intake confirmation reuses the same composite transaction logic; do not write a second importer that bypasses it.

### 6.3 Example atomic intake shape (illustrative, contract to finalize in M0)

```json
{
  "work": { "type": "BOOK", "title": "Example Novel", "creators": [{"name":"A. Writer","role":"AUTHOR"}] },
  "release": {
    "edition_name": "Paperback",
    "formats": [{"code": "PAPERBACK", "quantity": 1}],
    "identifiers": [{"scheme":"ISBN_13","value":"9780000000002","validation_state":"UNVERIFIED"}]
  },
  "holding": {"ownership_kind":"PHYSICAL", "location_id": "<uuid>"},
  "confirmed_fields": ["work.title", "release.formats"]
}
```

**Note:** the example is deliberately synthetic. Test code must validate actual check digits and must not treat the sample digits as real metadata. Create operations referencing an existing Work/Release use explicit `existing_work_id` / `existing_release_id` alternatives. Define the exact discriminated-union schema so clients cannot accidentally submit inconsistent mixes.

### 6.4 Error and conflict contract

| HTTP | Code | Meaning / client behavior |
|---|---|---|
| 400 | `INVALID_IDENTIFIER` | Wrong checksum or unsupported normalization, manual override path shown |
| 401 | `UNAUTHENTICATED` | Missing/expired user session or token |
| 403 | `INSUFFICIENT_SCOPE` / `PROFILE_FORBIDDEN` | Authenticated actor lacks permission; never fallback to admin |
| 403 | `REVIEW_REQUIRED` | Policy requires human review; `details.proposal` holds a ready-to-submit proposal body |
| 202 | *(success, not an error)* | `review_fallback=proposal` was set and a proposal was filed; body carries `proposal_id` |
| 404 | `NOT_FOUND` | Resource is absent or not visible under actor policy |
| 409 | `REVISION_CONFLICT` | Fetch latest and show merge/review diff |
| 409 | `IDEMPOTENCY_MISMATCH` | Same key used for different request payload |
| 409 | `POSSIBLE_DUPLICATE` | Suggested existing release/holding requires explicit confirmation (when strict mode chosen) |
| 413 | `UPLOAD_TOO_LARGE` | Image max size exceeded |
| 422 | `VALIDATION_FAILED` | Structured field errors from domain invariants |
| 429 | `RATE_LIMITED` | Retry only after indicated backoff |
| 502/503 | `PROVIDER_UNAVAILABLE` | Keep manual/local path usable |
| 503 | `SCHEMA_NOT_READY` | Migration/maintenance/backup critical section |

Return typed warnings for harmless ambiguities; do not force every suspicious provider result into an HTTP exception if a safe candidate list can be shown.

### 6.5 Critical service commands

Implement these in the domain layer independent of HTTP:

```text
SearchCatalog(query, filters, actor)
CreateCatalogEntry(work, release, holding?, actor, idempotency)
AddWork(...) / UpdateWork(expected_revision, ...)
AddRelease(existing_or_new_contents, formats, identifiers, ...)
AddHolding(release_id, ownership_kind, location_or_provider, ...)
ResolveBarcode(code, symbology, hinted_type, actor)
CommitIntake(candidate_id?, selected_work/release?, confirmed_fields, ...)
RecordActivity(person_id, work_id, session, actor)
CreateProposal(operations, evidence, expected_revisions, actor)
ReviewProposal(id, decision, reviewer, expected_revision)
AttachImage(entity_id, image_role, bytes, actor)
```

**Cross-cutting behavior:** On every successful mutation: validate permissions → check revision/idempotency → enforce constraints → write canonical records → write audit record → update/requeue search index → commit atomically (file handling is staged/compensated). Do not issue external provider calls inside that transaction.

---

## 7. Identity, permissions, audit and proposals

### 7.1 Actors and authentication

- **Humans** log in through local accounts. Store Argon2id password hashes; use secure, HTTP-only, SameSite cookies for browser sessions; protect state-changing cookie-authenticated requests from CSRF.
- **Agents** use independently issued high-entropy API tokens whose hashes are stored in SQLite. Create/revoke/rotate through administrator operation; token is shown once. Never place tokens in URLs or repo files.
- **Background jobs** run with an internal constrained service principal and retain initiating actor/provenance; the job cannot silently inherit admin rights.
- **Bootstrapping:** No default password, public signup or unauthenticated open setup. With an empty database the app generates a one-time **setup code**, prints it to the container log, and the web setup wizard requires it; `docker exec <container> accession-admin create-admin` is the alternative. Close setup after creation.
- **Agent sponsorship:** Agent tokens are created by an admin for a named agent and a sponsoring user (SC-13). Audit records both.

### 7.2 Permission matrix (initial proposal)

| Action | Admin | Editor | Viewer | Read agent | Trusted write agent |
|---|---:|---:|---:|---:|---:|
| Search shared catalog | Yes | Yes | Yes | Yes | Yes |
| Add/edit ordinary Work/Release/Holding | Yes | Yes | No | No | Yes, bounded |
| View personal history | All, subject to household policy | Authorized profile | Own/authorized profile | Only granted profiles | Only granted profiles |
| Log reading/viewing activity | Yes | Granted profiles | Own/authorized profile | No | Only with `activity:write` and profile grant |
| Upload image | Yes | Yes | No | No | Only with `images:write` |
| Submit proposal | Yes | Yes | No | No/optional | Yes |
| Approve proposal | Yes | Explicitly allowed reviewer | No | No | No by default |
| Manage users/tokens/providers | Yes | No | No | No | No |
| Bulk merge/delete/overwrite confirmed data | Admin-reviewed | Proposal | No | No | Proposal only |

Model grants explicitly: `catalog:read`, `catalog:write`, `activity:read`, `activity:write`, `images:write`, `proposals:write`, `proposals:approve`, `admin`. Scope alone is insufficient to cross a profile ACL; an agent's effective permissions never exceed its sponsor's. Anonymous browsing is **off** by default.

### 7.3 Safeguards on reviews

- Proposal is a typed list of allowed commands with evidence, field-level differences, affected entity IDs and expected revisions; **never arbitrary SQL** or code to execute.
- A reviewer sees current/desired values, supporting photos/identifiers, submitter, rationale and confidence label.
- Accept, reject or adjust-before-accept; each result is recorded in audit.
- Applying stale proposal returns conflict and a preview of new current state, rather than overwriting it.
- Agent attempting high-risk direct operation receives `REVIEW_REQUIRED` with instructions for `CreateProposal`.
- Prevent an agent from approving its own proposals, including by token scope inheritance, absent an explicit break-glass admin action.
- Treat suspicious external metadata/AI text as untrusted data, not instructions. MCP tool descriptions are authored code, never copied wholesale from provider records.

### 7.4 Audit and data safety

Audit all committed mutations and proposal decisions. Record actor kind/ID, request ID, changed entity IDs, previous/new meaningful field values, outcome and source. Avoid recording passwords, tokens, model API keys, photo bytes or unnecessarily verbose metadata payloads. Admin audit view is searchable by actor/date/entity. Prefer soft retirement for Holdings and explicit merges with redirects/references; no user-facing casual hard delete.


---

## 8. Human interface and design system

### 8.1 Visual direction

A restrained, responsive “personal library” interface: clear typography, quiet neutral surfaces, one restrained accent, cover artwork as the visual focus, simple empty states and limited chrome. Avoid dashboards full of charts, badges and decorative cards. UI implementation defaults:

- React Router for routes; TanStack Query for server-state caching/invalidation; forms validated against API-derived types (a lightweight schema/form library is optional).
- Tailwind + shadcn/ui primitives, accessible focus states, reduced-motion support, WCAG AA contrast goal and >=44px mobile interactive targets.
- CSS design tokens for light and dark themes; system font stack (Inter optional); no font downloads required for installation.
- Avoid multiple nested dialogs; edits should be guided but not force users through long forms for a single book.
- Display `Known`, `Provisional`, `Needs verification` as plain readable status, not falsely reassuring automated labels.
- Desktop supports cover grid and compact table; phone is intentionally designed for one-handed scan/add.

### 8.2 Navigation map

```text
/
├── /library                 Search + filter + cover grid/table
│   ├── /works/:id           Work details, releases, activity
│   ├── /releases/:id        Exact edition/package/content
│   └── /holdings/:id        Individual physical/digital instance
├── /scan                    Full-screen camera + pending/last result
├── /add                     Guided manual creation
├── /activity                Person-specific reading/viewing history
├── /review                  Proposed changes; admin/editor reviewer
├── /settings                Profiles, locations, formats, agents, providers, backups
└── /login
```

Primary mobile nav: **Library / Scan / Activity**. Review and Settings live in menu; a pending-review count is useful, not a flashing badge. Deep links should remain stable and appear in agent tool results.

### 8.3 Screen-by-screen requirements

| Screen | Required states and interactions | QA emphasis |
|---|---|---|
| Library | Search, media type tabs, format/ownership/location filters, recently added, grid/table | Search parity with API, compact mobile |
| Work | Cover, title/creators, owned formats, releases, reading/watch activity; add release/copy | Clearly distinguish Work and Release |
| Release | Edition metadata, identifiers, all constituent works, format components, verified/unknown TV coverage | Combo boxes and season coverage |
| Holding | Individual copy/location/condition, acquired date, owner, digital provider, photos; change location/status | Never confuse two copies |
| Manual Add | Create Work only, or Work + Release + Holding, or add Holding to existing Release | Progressive disclosure and duplicate detection |
| Scan | Camera, last result, duplicate status, confirmation, continue scanning, fallback; non-secure-context state with photo capture | Continuous scanning without duplicate commits; plain-HTTP path |
| Activity | Profile selector, currently reading, completed history, rereads, viewing state | Independent per-person results |
| Review | Proposed/current values, evidence, approve/edit/reject | Stale revisions and unsafe operations |
| Settings | Account, household profiles, storage locations, formats, metadata/AI integrations, backups (schedule, last result), **Agents** (create, scopes, sponsor, profile grants, default person, revoke/rotate, copy-paste connection snippets for Hermes / generic MCP JSON / `accessionctl` env) | Secret handling, limited permissions, snippet correctness |

### 8.4 UI content rules

- Show **“Format not verified”** rather than interpreting a film title as a disc pressing.
- Show **“Seasons 1–5 listed; episode coverage unverified”** rather than “Complete 1–5” without evidence.
- A Work search card may show `Owned: DVD ×1, UHD 4K ×1, Digital ×1`; tapping reveals concrete Holdings.
- When scan finds an owned Release: primary choice `Add another copy`; never automatically duplicate on repeated scan detection.
- Uploaders are explicitly told whether a picture will be sent to an optional AI provider.
- Keep capability discovery simple: the same identifier can be typed if camera access fails.

---

## 9. Mobile scanning and metadata resolution

### 9.1 M0 proof-of-concept (must precede UI investment)

Build a disposable prototype behind the planned `BarcodeScanner` interface using the planned trusted HTTPS hostname. Compare at least two decoders: native `BarcodeDetector` with the `barcode-detector` polyfill over a **self-hosted** `zxing-wasm` build (no CDN fetch at runtime), and `@zxing/browser` (whose underlying `zxing-js` library is in maintenance mode). Record decode speed, accuracy on glossy/curved items, bundle size and iOS behavior. Verify:

1. iPhone Safari and at least one Android Chrome/Firefox device can grant rear-camera permission.
2. EAN-13 book barcode, UPC-A DVD and UPC-E if available decode correctly.
3. Decoder reports format and raw text; torch support is feature-detected (never mandatory).
4. Camera stays active across successful scans; pause/resume is reliable, including tab backgrounding/navigation.
5. Manual text entry and barcode-photo upload work when permission is denied or the camera is unavailable.
6. Repeated frames of the same symbol do not produce multiple catalog writes.
7. Over **plain HTTP** on the LAN, photo capture (`<input type="file" accept="image/*" capture="environment">`) opens the camera on both platforms and the still image decodes on device.
8. EAN-5 add-ons on book barcodes are not merged into the decoded ISBN.

**Stop/go criterion:** If the chosen decoder is unreliable on a target device, switch to the other candidate *behind the same scanner interface*. Do not rewrite backend contracts for a browser decoding change. Record the decision in ADR-0012.

### 9.2 Frontend scanner abstraction

```ts
interface ScanResult {
  rawValue: string;
  symbology: string;
  capturedAt: string;
}

interface BarcodeScanner {
  start(onDetected: (result: ScanResult) => void): Promise<void>;
  pause(): void;
  resume(): Promise<void>;
  stop(): void;
  supportsTorch(): boolean;
  setTorch?(enabled: boolean): Promise<void>;
}
```

Design `CameraScanner`, `UploadedImageDecoder`, and `ManualCodeInput` to converge on the same `ScanResult`. Avoid hardwiring scanning into catalog form components.

### 9.3 Intake state machine

```text
IDLE → CAMERA_ACTIVE → CODE_DETECTED → RESOLVING
                                      ├→ ALREADY_OWNED
                                      ├→ KNOWN_RELEASE
                                      ├→ CANDIDATE_SELECTION
                                      └→ UNKNOWN / MANUAL_ENTRY
                                   → CONFIRM_EDIT → COMMITTING
                                   → ADDED / ERROR → CAMERA_ACTIVE
```

Implementation details:

- Decode locally; send barcode text, symbology and optional media hint, not camera video.
- Debounce scanner and pause callback after a stable result. Use in-flight deduplication to avoid concurrent lookup calls.
- When scan occurs, local catalog exact matches are returned first, then provider candidates as available.
- User confirmation is required to add a *copy*; use idempotency key generated for that confirmed action.
- `Skip`, `Retry`, `Manual entry`, `Add another copy`, `Edit existing` and `Continue scanning` always have clear semantics.
- When `window.isSecureContext` is false, the state machine starts in a `PHOTO_CAPTURE` mode instead of `CAMERA_ACTIVE`; photo and typed paths converge on the same `ScanResult`.
- Batch tally tracks successful *Holdings added*, not number of decode events. Preserve pending results in memory during a session; no offline persistence in MVP.
- Do not re-request camera permissions on each successful item; release camera on navigation or page background according to browser behavior.

### 9.4 Metadata lookup pipeline

```text
Incoming identifier
  → classify/normalize/validate
  → local identifier / exact Release lookup
  → local Work candidates + duplicates
  → provider-specific lookup (optional)
      → Open Library: ISBN / edition / work
      → TMDB: movie or series title metadata, NOT disc SKU
      → optional Google Books fallback
  → normalize into uncommitted candidate(s)
  → confidence + provenance assessment
  → user/agent reviews and confirms
  → domain service commits canonical records
```

**Book provider:** Use Open Library with a named User-Agent/contact and cache; enforce conservative request throttling and backoff. Edition and Work are distinct; preserve both source IDs. If ISBN resolves only a Work or conflicting edition data, show uncertainty.

**Film/TV provider:** TMDB requires configured credentials and its own attribution/usage rules. Its results should populate Work descriptions/year/creators/posters as permitted. A UPC scan cannot be assumed to identify an exact Blu-ray/DVD/4K release; the confirmation flow lets users attach format, region, packaging and contents.

**Provider outages:** Return local matches, explicit `Provider unavailable` notice, and a complete manual entry flow. Never block the scan operation waiting indefinitely on remote services; use timeouts/cached results and a background enrichment option.

### 9.5 Metadata candidates and merging

Store `provider`, `provider_item_id`, `source_url` if appropriate, `retrieved_at`, per-field proposed values and evidence, confidence band, normalized fingerprint and cached raw response if lawful. The `CommitIntake` command must accept exactly which fields the user confirmed. User-confirmed local data wins over later provider refresh unless a proposed change is reviewed.

Do not make confidence a fake scientific percentage if provider evidence is weak. Use explainable categories: `EXACT_IDENTIFIER`, `PROBABLE_WORK`, `TITLE_ONLY`, `UNVERIFIED_RELEASE`. A matching UPC in the **local** catalog is a strong release match; a matching TMDB title is only a Work match.

---

## 10. Images, background jobs and optional AI

### 10.1 Image ingestion

- Allow phone camera capture or upload for Work, Release or Holding, with roles: `COVER`, `BACK`, `SPINE`, `PACKAGING`, `CONDITION`, `OTHER`.
- Upload may be multipart to an authenticated route; stream to bounded temporary file, validate by decode/signature (not filename), reject corrupt and unsupported files, enforce size/pixel limits.
- Minimum format set JPEG/PNG/WebP; include HEIC/HEIF decoder if the selected Python build supports it. Set a proposed per-file limit of 15 MB and tune by real mobile photo tests.
- Strip EXIF/GPS and convert to safe display variants (e.g. 320px thumbnail and 1200px viewing image) with Pillow; preserve a sanitized original or high-quality master according to explicit policy.
- Use generated IDs and content hash/versioned paths under `/data/images`; never put user-controlled path segments in filesystem paths.
- Expose images through authenticated, permission-checked endpoints; return proper caching headers. No directory listing and no raw `/data` static mount.
- When replacing an image, commit DB reference to a fully written new file, then retire the previous file. Run orphan reconciliation and checksum verification in maintenance tests.
- Provider artwork is separately flagged, attributed and retained only as permitted by its terms; never assume all web poster images are freely redistributable.

### 10.2 AI-assisted candidate creation

**MVP optional feature, M7:** The user selects an already uploaded cover/back/spine image or supplies descriptive text. If configured and approved, an AI adapter extracts **candidate** fields with visible evidence (title/creator/possible identifier/type/format). Validate returned JSON with strict Pydantic models, check high-value IDs against catalog/providers, then present a review screen. Never directly treat model content as a verified release or execute model-generated text/commands.

- Set `AI_ENABLED=false` by default; ordinary lookup and manual entry remain functional.
- Support an explicitly configured OpenAI-compatible endpoint or local model adapter (e.g., a model server the operator already runs on the LAN); do not assume a GPU or resident model on the host.
- UI must say if images/text will leave the homelab. Never send them to a provider without configured integration and intentional action.
- Do not send passwords, API keys, profile history or raw filesystem paths in model prompts.
- Keep prompt and schema versions, field evidence and model source in candidate provenance; redact sensitive data in logs.
- Provide failure/timeout/invalid-JSON fallback to manual entry; agent- and browser-originated AI candidates must pass the same review logic.

### 10.3 Job processing contract

Every job has type, request payload (excluding secrets), actor, state, attempts, created/updated times, lease, last error and result reference. Enqueue jobs outside user-critical transaction boundaries when safe (or atomically write job record in transaction), with retry and dedupe policy. On crash/restart, reclaim expired leases; do not duplicate a Holding if a job retries. Expose job state to UI and agent. Initial job types: `METADATA_FETCH`, `IMAGE_VARIANTS`, `AI_CANDIDATE`, `EXPORT_CREATE`, `BACKUP_CREATE`.

---

## 11. Reading/viewing history

### 11.1 Activity rules

- Activity links **Person + Work**, not Holding. A release/holding may be referenced for context, but is optional.
- `READ` states: `WANT_TO_READ`, `READING`, `PAUSED`, `COMPLETED`, `DID_NOT_FINISH`.
- `WATCH` states: `PLAN_TO_WATCH`, `WATCHING`, `COMPLETED`, `STOPPED`.
- A new reread creates a new session, not an overwrite of previous completed sessions.
- A Work without Releases/Holdings can have activity, enabling borrowed-library and unowned books.
- A profile's current summary is derived from its latest relevant session/event with a well-defined ordering; history remains immutable except explicit authorized correction.
- Date precision: user may know month/year rather than full date in a future extension; MVP supports optional dates and never silently invents a completion date.
- Basic TV activity is series-level. UI must not present episode-by-episode completion without corresponding tracked data.
- Shared collection can be browseable while private activity access is granted per person/profile.

### 11.2 Required UI and API interactions

- `Mark as reading`, `Finished book`, `Paused`, `Did not finish`, `Read again`.
- `Plan to watch`, `Mark watched`, `Start rewatch` where appropriate.
- Person selector visible to admins/authorized multi-person managers; otherwise only the current accessible profile.
- Activity timeline with start/finish and release (if known), plus `Completed this year` filter.
- API filters `person_id`, `type`, `state`, `completed_from/to`, `work_type` and pagination.
- Tests: two people reading same Work; repeated reads; unowned Work; unauthorized cross-profile access; date order and timezone boundaries.

---

## 12. Agent CLI and MCP implementation

### 12.1 CLI comes first

**M1** ships an executable `accessionctl` client using only HTTP(S)/REST, with structured `--json` output and stable exit codes. This immediately gives agents that can run shell commands (Hermes included) a working tool before MCP lands. Install with `uv tool install` / `pipx`, or run it from the published image (`docker run --rm <image> accessionctl …`).

Proposed commands:

```bash
accessionctl auth check --json
accessionctl search "Without Remorse" --json
accessionctl work show <work-id> --json
accessionctl catalog add --file entry.json --json
accessionctl holding add --release <release-id> --kind physical --location <id> --json
accessionctl scan resolve --code <code> --symbology EAN_13 --json
accessionctl activity log-read --person <id> --work <id> --state completed --json
accessionctl proposals create --file proposal.json --json
accessionctl proposals list --status pending --json
accessionctl holding add ... --dry-run --json      # any mutating command
accessionctl mcp                                   # stdio MCP bridge (M6)
```

Commands beyond M1 are added with their feature milestones. Provide `--api-url`, `ACCESSION_URL`, token via `ACCESSION_TOKEN` or permission-restricted local config; do not embed credentials in source or command-line arguments likely to leak into process lists. Never open the DB through the CLI. Outputs expose `status`, stable IDs, structured warning/error codes and `ui_url`; human-friendly output is the default when `--json` is absent.

### 12.2 MCP surface

Implement tools as thin adapters around the same domain services/REST client semantics:

| MCP tool | Result shape / safety policy |
|---|---|
| `catalog_search` | bounded list of works/releases/owned format summaries, filters, links |
| `catalog_get_work` | canonical Work, related Releases, explicit verification states |
| `catalog_get_release` | exact formats, contents, identifiers, holdings and TV coverage |
| `catalog_get_holding` | owned instance, kind and location/provider within permissions |
| `catalog_get_reference_data` | formats, locations, providers and people the caller may act for (IDs + names) |
| `catalog_resolve_barcode` | local exact matches plus candidate/provenance warnings |
| `catalog_add_holding` | idempotent, permission checked, only to verified Release or explicit provisional confirmation; `dry_run` |
| `catalog_update_holding` | move location, change status/condition; revision-checked; `dry_run`; bulk moves go through a proposal |
| `catalog_create_entry` | create Work/Release/Holding composite under policy |
| `catalog_record_reading` | per-person activity with profile grant check |
| `catalog_record_viewing` | basic viewing history |
| `catalog_query_activity` | per-person sessions/states with type, state and date filters, within profile grants (e.g., "finished this year") |
| `catalog_propose_change` | typed operations, evidence, diff and expected revisions |
| `catalog_list_pending_proposals` | filtered review items within actor permissions |
| `catalog_get_proposal` | current/proposed diff and review status |

**MCP resources:** `accession://agent-guide` (same text as `/api/v1/agent-guide`) and `accession://reference-data`. **Tool budget:** keep the MVP surface at roughly 15 tools or fewer with precise descriptions; agents pay context per loaded tool, and clients such as Hermes let operators allowlist a subset per server. Search must support "owned only in format X" semantics (e.g., `owned_formats_only=[DVD]`) so "films only on DVD" is a single query, not client-side joining.

Start with tools that map exactly to mature REST operations; do not expose a generic `query_sql`, `run_python`, filesystem editor or unrestricted HTTP proxy. For write tools, default to idempotent commands and return an explicit `requires_review` result when applicable.

### 12.3 Transport and authorization

- **Primary:** private **Streamable HTTP MCP** inside the existing ASGI app at `/mcp`, authenticated with a scoped agent token in the `Authorization: Bearer` header. Hermes supports this directly (`url` + `headers` in `~/.hermes/config.yaml`), as do many other clients. A same-host agent uses loopback (`http://127.0.0.1:<port>/mcp`); network clients use HTTPS. Use the official Python SDK pinned to a tested version; mount it using the SDK's prescribed session-manager lifespan. Configure host/origin allowlists (loopback included by default) and request/session limits, not wildcards. Disabled until an admin enables agent access.
- **Fallback:** `accessionctl mcp`, a local **STDIO MCP bridge** for clients that only launch stdio servers; it is a client of catalog REST and reads a scoped token from protected environment/config.
- Ensure the MCP HTTP transport checks every request's actor identity and scopes; never rely solely on the network being private.
- Do not present a custom API token scheme as OAuth-compliant MCP authorization; for broadly compatible remote protected clients, implement the required OAuth resource metadata/authorization integration as a subsequent explicit project.
- Run SDK interop tests with the reference Hermes configuration, the official SDK's client, and one independent MCP client. Check legacy and current protocol clients supported by the selected SDK.
- MCP tool responses contain structured JSON fields and short explanations, not massive raw provider payloads. Include a UI deep link for ambiguous cases.

### 12.4 Agent permission examples

- “Which films do I own only on DVD?” → `catalog_search` plus structured filter/grouping over releases/holdings, no filesystem access.
- “I finished *Without Remorse*” → identify the Work, confirm the profile if needed, `catalog_record_reading`; log a new completed session.
- “Scan these UPCs” → `catalog_resolve_barcode`; write only when a specific release is verified or submit candidate/proposal.
- “Correct this 4K set to include seasons 1–5” → proposal with evidence and affected revision, reviewed by human if unverified.
- “Move all garage DVDs to new shelf” → `catalog_search` + a single bulk proposal of `catalog_update_holding` operations (dry-run first), not a loop of silent unrelated writes.

### 12.5 Agent skill and onboarding

- Ship `clients/agent-skill/accession/SKILL.md` in agentskills.io format (frontmatter `name`, `description`; body under ~150 lines with a `references/` folder for detail). Content: Work/Release/Holding primer; "never invent an edition, UPC→disc mapping or season coverage"; resolve names via reference data before writing; dry-run bulk or uncertain writes; prefer proposals when confidence is not `EXACT_IDENTIFIER`; how to pick the person for activity; how to cite `ui_url` back to the human.
- Hermes can install it from the repository path or by copying the folder into `~/.hermes/skills/`; other skill-aware agents load the same folder. The skill is advisory: agents can edit their own skills, so the server enforces every rule regardless.
- Settings → Agents generates connection snippets from the instance's actual base URL and the new token (Hermes `mcp_servers` entry with `${ENV_VAR}` token reference, generic MCP JSON, `accessionctl` env vars) and never writes the token into a file for the user.

### 12.6 Reference integration: Hermes "Malcador" on `garage-agent`

- Malcador runs under its own Unix account on the same host, **not** in the `docker` group, with no read access to the data directory (owned by the container UID, mode 0700). Token in Malcador's own env file (mode 0600), referenced from Hermes config.
- Connect via loopback HTTP MCP; allowlist the catalog tools Malcador should see in Hermes's per-server tool filter.
- Scope progression: `catalog:read` + `proposals:write` → add `catalog:write`, `activity:write` (named profiles), `images:write` after M6 agent acceptance; never `proposals:approve` or `admin`.
- Because Hermes can be reached through chat gateways (Telegram, Slack, etc.), whoever can message the agent can request catalog actions within its scopes; keep scopes narrow and rely on proposals for anything uncertain.

---

## 13. Deployment, backup, restore and operations

### 13.1 Docker image and process

Use a multi-stage Dockerfile: Node build stage compiles Vite/React; Python slim runtime stage installs pinned backend dependencies, copies static frontend assets, creates unprivileged user and starts one Uvicorn process. Runtime contains **no Node server**.

A representative end-user `compose.yaml` *design*, to be implemented and validated (not an executable guarantee yet). Only the image owner remains a placeholder:

```yaml
services:
  accession:
    image: ghcr.io/<owner>/accession:0.1.0     # pinned version, never :latest in docs
    container_name: accession
    restart: unless-stopped
    user: "1000:1000"                          # match the owner of the host data directory
    env_file: .env
    ports:
      - "127.0.0.1:8080:8080"                  # see network profiles below
    volumes:
      - ./data:/data                           # local disk only
      - ./backups:/backups                     # optional; may be a NAS mount
    read_only: true
    tmpfs:
      - /tmp:rw,nosuid,nodev,size=128m
    security_opt:
      - no-new-privileges:true
    cap_drop:
      - ALL
    healthcheck:
      test: ["CMD", "python", "-m", "accession.healthcheck"]
      interval: 30s
      timeout: 5s
      retries: 3
```

The image must run under an arbitrary UID/GID supplied with `user:` (no entrypoint that needs root to drop privileges; no hard dependency on a named user), so operators can match host directory ownership. `.env` holds non-committed secrets; the session secret is auto-generated under `/data` if absent. Pin image tags/versions for release upgrades, not `latest`. `compose.dev.yaml` builds from source for contributors.

**Network profiles** (documented in `docs/deployment.md`):

1. **Reverse proxy container on the same Docker network** (Caddy, Traefik, Nginx Proxy Manager…): remove `ports:` and join the proxy's network.
2. **Host proxy or Tailscale Serve:** keep the loopback binding shown above.
3. **LAN with built-in TLS:** publish on the LAN interface, set `TLS_CERT_FILE`/`TLS_KEY_FILE`, and restrict with the host firewall. Never broadly expose port 8080 to the internet.

For the proxy profiles (1 and 2), set `TRUSTED_PROXIES` to the proxy's address or CIDR. Only then are `X-Forwarded-For`/`X-Forwarded-Proto` honoured, which gives correct client IPs for throttling and logs, and HTTPS detection (the `Secure` cookie flag) when the effective base URL is not `https` (ADR-0010 §4).

**Configuration reference** (proposed names; finalized in ADR-0010):

| Variable | Default | Purpose |
|---|---|---|
| `BASE_URL` | none (wizard asks) | Public URL used in links, `ui_url` fields and agent snippets |
| `PORT` | `8080` | Listen port |
| `TZ` | `UTC` | Household timezone for "this year" and date boundaries |
| `TLS_CERT_FILE` / `TLS_KEY_FILE` | unset | Enable built-in HTTPS with operator-supplied files |
| `TRUSTED_PROXIES` | unset | Proxy IPs/CIDRs whose forwarded headers are trusted; recommended for every reverse-proxy profile |
| `ALLOWED_HOSTS` | unset (extra hosts only) | Extra hosts for the runtime Host/Origin allowlist, which always includes the `BASE_URL` host and loopback; see ADR-0010 |
| `MCP_ENABLED` | `false` | Agent MCP endpoint (also toggled in Settings) |
| `AI_ENABLED` | `false` | Optional AI-assisted intake |
| `TMDB_API_KEY` | unset | Film/TV enrichment (each install uses its own key) |
| `OPENLIBRARY_CONTACT` | unset | Contact appended to the Open Library User-Agent |
| `BACKUP_SCHEDULE` / `BACKUP_RETENTION` | daily / 7 | Scheduled backups to `/backups` |
| `LOG_LEVEL` | `info` | Structured log verbosity |

**Filesystem layout** (example; reference deployment uses `/srv/accession` on `garage-agent` local SSD):

```text
<install dir>/
  compose.yaml          # pinned image version
  .env                  # mode 0600
  data/                 # -> /data, local disk only
    db/catalog.sqlite3
    images/originals/
    images/variants/
    cache/
    jobs/
    secrets/            # generated session key etc., mode 0600, excluded from exports/backups
  backups/              # -> /backups, optional, may be a NAS mount
```

### 13.2 HTTPS on phones

Use trusted HTTPS through an existing reverse proxy, Tailscale Serve, or built-in TLS with operator-supplied certificate files (e.g., `tailscale cert`, an internal CA such as step-ca, or mkcert with its root installed on the phones). The actual access path must be tested from the phone browsers intended for scanning. Local `http://192.168...` URLs do **not** satisfy the browser secure-context requirement for live camera access; they remain usable with photo-capture scanning (SC-12). Restrict to household LAN/Tailscale; do not create public internet routing by default. The app never requests certificates itself in MVP.

### 13.3 Bootstrap and upgrade commands

Document exact, tested commands when the repository exists:

1. Create the install directory and `data/` on local disk; `chown` it to the UID/GID used in `user:`.
2. Copy `compose.yaml` and `.env.example` (as restricted `.env`); set `BASE_URL` and `TZ`; everything else is optional.
3. `docker compose up -d` (pulls the pinned published image). Developers use `compose.dev.yaml` to build from source.
4. Read the one-time setup code from `docker compose logs accession`, open the setup wizard and create the first administrator (or use `accession-admin create-admin`). Setup closes afterwards.
5. Configure HTTPS (proxy, Tailscale Serve or built-in TLS) and verify live camera permission; or accept plain-HTTP photo-capture mode.
6. Add provider credentials only if wanted, create person profiles, locations and formats.
7. Optionally enable agent access: Settings → Agents → create an agent with `catalog:read` first, paste the generated snippet into the agent, then widen scopes after acceptance tests.
8. Create and validate an initial backup (and check the schedule); only then begin serious inventory entry.

**Upgrades:** Take pre-upgrade backup, stop/quiet incompatible writers, apply migrations once, verify `/readyz`, run smoke tests, retain previous image and backup for recovery. A schema downgrade is not guaranteed; rollback means restore the paired database/assets archive and previous compatible image.

### 13.4 Consistent backup/restore

**Baseline:** SQLite online Backup API produces a consistent DB snapshot even in WAL mode. But the full application backup must also contain images and references in a mutually consistent state.

Recommended MVP procedure (inside the single app's controlled backup job):

1. Acquire application-level catalog/image mutation maintenance gate; keep reads available where safe. No new canonical mutations start until snapshot manifest is fixed.
2. Flush/stabilize completed image writes; use SQLite's backup API to snapshot DB to temporary archival location. Record DB schema/app version and asset paths/checksums referenced by that snapshot.
3. Ensure all referenced asset bytes are captured. Simplest correct MVP is to hold the gate while copying needed files; optimize later with immutable/retained assets and snapshot manifest semantics.
4. Build versioned archive containing database snapshot, images/variants as needed, checksum manifest and a machine-readable metadata export. Exclude secrets and API tokens (redact or explicitly omit).
5. Verify archive integrity and sample references, release maintenance gate, then copy/archive backup to NAS (encrypted storage policy as configured).
6. On restore into a **clean disposable instance**, verify schema, checksums, foreign keys, FTS rebuild, selected images, reading history and count totals. Record outcome.

Backups residing solely on the Docker host's disk do not protect against its loss; mount `/backups` on a NAS or other device (or copy archives off-host) and maintain more than one generation. Scheduled backups run as a durable job (`BACKUP_SCHEDULE`, default daily) with retention pruning (`BACKUP_RETENTION`), and the diagnostics page shows the last success. Restore is run against a stopped instance via `docker compose run --rm accession accession-admin restore <archive>`. Never naively `cp` a live SQLite database while ignoring its WAL sidecar.

### 13.5 Operations and diagnostics

- `/healthz`: process alive. `/readyz`: DB usable, storage writable, migrations compatible, critical app initialized.
- Admin diagnostics show SQLite schema/app version, storage usage, provider state, last successful backup/restore drill, queue failures, image integrity check and FTS index status. `accession-admin doctor` prints the same checks plus: `/data` on a network/FUSE filesystem (warning), backups sharing the data disk (warning), effective base URL not HTTPS (scanner will use photo-capture mode), and data-directory permissions wider than 0700.
- Structured logs with request ID; redact tokens/passwords and do not include image contents, user-private activity or model prompts by default.
- Bound API rate limits (human login, token endpoints, identifier lookup, image upload, provider relay); protect external providers from burst scan traffic.
- A single instance must not run multiple competing in-process job runners; if scaling beyond a single process later, redesign job claim/lease and process coordination deliberately.


---

## 14. Milestone implementation backlog

This is the **execution checklist**. Each numbered ticket is a bounded engineering deliverable, not a claim that work is complete. A ticket is done only when code, tests, contract/docs and applicable UI review are merged. Tickets listed in the same milestone may run in parallel if their dependencies are satisfied; milestone gates are mandatory.

### M0 — Architectural spikes, fixtures and contract freeze

Legend: `[x]` done, `[~]` done locally with a human/device step pending in `docs/verification-pending.md` or a stated carry-over.

**Goal:** Remove the riskiest assumptions before building the permanent application structure.

- [~] **M0-01 — Repository + license.** Create repository structure and baseline README, `CONTRIBUTING.md` (contributions accepted under MIT, inbound = outbound), `SECURITY.md`, and the MIT `LICENSE`. Name is decided (Accession, spec §8.6): choose the GitHub owner, create the `accession` repository, and confirm the ghcr.io namespace, the PyPI name `accessionctl` and a basic trademark search before publishing anything. Establish versioning/release rules. **Verify:** project builds/CI starts; MIT license committed before outside contributions. *(Done 2026-11-07: owner `Elemental-Development-Engineering`, repo private until v1.0. CI starts with M1-01. PyPI/trademark → V-07.)*
- [x] **M0-02 — Schema workshop.** Produce ERD, example rows for book editions, DVD/UHD combo, three-film box set, TV coverage, digital ownership and unowned reading activity. Resolve foreign-key/delete decisions. **Verify:** all examples representable without fake data.
- [~] **M0-03 — REST command/response contract.** Define initial Pydantic DTOs, ID/revision/idempotency semantics, error envelope, actor context and API version. **Verify:** machine-readable OpenAPI and human examples. *(Contract in `docs/api-contract.md`; Pydantic DTOs + generated `backend/openapi.json` land as code in M1-06.)*
- [~] **M0-04 — Phone camera spike.** Build minimal secure-context demo comparing `BarcodeDetector` + self-hosted `zxing-wasm` against `@zxing/browser` (§9.1) on target Android/iPhone; include the plain-HTTP photo-capture path. Record symbologies, EAN-5 handling, camera resume and torch behavior. **Verify:** real ISBN/EAN + UPC reads; manual and photo fallbacks; ADR-0012 written. *(Automated evidence in `spikes/scanner/RESULTS.md`, ADR-0012; real-device reads → V-01/V-02.)*
- [~] **M0-05 — TLS route and host placement spike.** For the reference deployment, decide Tailscale Serve vs existing reverse proxy; also prove built-in TLS with operator-supplied cert files. Demonstrate trusted HTTPS from both household phone types; confirm no public exposure. **Verify:** camera API allowed on final hostname; built-in TLS works with a `tailscale cert` or internal-CA certificate. *(Built-in TLS proven, `spikes/RESULTS-infra.md`; reference route + phone trust → V-03.)*
- [~] **M0-06 — MCP compatibility spike.** Pin/test the official Python MCP SDK v2.x, ASGI embedding/lifespan, one tool over loopback HTTP with a bearer header and over a stdio bridge; connect the reference Hermes agent with a `url` + `headers` entry. **Verify:** one tool returns a typed sample to Hermes without running a separate app container; unauthenticated call rejected. *(SDK 2.3.0: bare `/mcp`, bearer gate, POST-only, host allowlist and stdio bridge pass with the official client; Hermes → V-04.)*
- [x] **M0-07 — Security/threat baseline.** Document admins, profiles, agent scopes, secrets, host restrictions, upload/provider threats and first-run admin setup. **Verify:** reviewable auth matrix and threat notes.
- [~] **M0-08 — Fixture and acceptance harness.** Add synthetic media records, barcode fixture images, provider mock payloads and deterministic sample exports. **Verify:** fixture validator and isolated test-db factory. *(Catalog/provider/barcode fixtures + validator done. Carry-overs: isolated test-DB factory → M1-03; agent stale-update / unauthorized-write / duplicate-idempotency fixtures → M1-07; dry-run-requires-review and proposal-approval fixtures → M6-04/M6-05; HEIC/JPEG/PNG/WebP and oversized/corrupt/decompression-bomb images → M4-06.)*
- [x] **M0-09 — Record ADRs and approved deltas.** Lock implementation conventions and document any differences from product spec. **Verify:** no unresolved architectural blocker for M1.
- [x] **M0-10 — Distribution and configuration contract.** Fix env var names, volume layout, arbitrary-UID behavior, setup-code flow and image naming (ADR-0010); prove a multi-arch build of the backend dependencies (including the HEIC decoder) on arm64. **Verify:** throwaway image starts as a non-default UID on amd64 and arm64. *(arm64 + amd64 throwaway image as UID 4321, read-only root, pillow-heif OK; M4 R1-10 swapped it for the decode-only pi-heif, ADR-0007.)*

**M0 gate:** Architecture, hosting, scanning, baseline contracts and agent path are credible. Do not pursue full UI until camera/HTTPS spike succeeds.

### M1 — A complete human + agent vertical slice

**Goal:** Run the real app locally and on the reference host; create and find one item through multiple clients.

- [x] **M1-01 — Toolchain + CI.** Configure uv/pnpm, Ruff/types/ESLint/Vitest/pytest, multi-arch Docker build, install smoke test and CI checks. **Verify:** fresh clone runs tests and builds amd64 + arm64 images.
- [x] **M1-02 — FastAPI + SPA skeleton.** Build single runtime process serving compiled React, `/healthz`, `/readyz`, `/api/v1/version`; functional navigation. **Verify:** one container serves UI and JSON API.
- [x] **M1-03 — SQLite/Alembic baseline.** Implement first migration, connection PRAGMAs, transaction boundaries and DB readiness guard. **Verify:** first boot and restart persist records. *Carried over from M0-08 (to build here): the isolated test-DB factory that loads `tests/fixtures/catalog/catalog.json`.*
- [x] **M1-04 — Human auth and bootstrap.** Add setup-code-gated one-time admin setup (code printed to log) and `accession-admin create-admin`, Argon2id password hashing, protected sessions, CSRF and logout. **Verify:** no default login; setup impossible without the code; unauthenticated write blocked.
- [x] **M1-05 — Agent token bootstrap.** Named, hashed, scoped read/write tokens with sponsoring user and optional default person; `accession-admin` issuance; separate actor from browser login. **Verify:** token is displayed once; revoked token fails; token cannot exceed sponsor's permissions; disabling sponsor disables token.
- [x] **M1-06 — Work/Release/Holding commands.** Implement minimum composite create, read, edit, list; enforce foreign keys and revisions. **Verify:** one transaction creates three linked records, failed command creates none.
- [x] **M1-07 — Idempotency and basic audit.** Create the atomic idempotency record and actor-attributed audit on writes. **Verify:** repeated same key returns same holding; mismatched payload conflicts. *Carried over from M0-08 (to build here): the agent stale-update, unauthorized-write and duplicate-idempotency fixtures.*
- [x] **M1-08 — Manual add and detail UI.** Provide short create form, library view, one Work detail and owned Holding. **Verify:** human can add and revisit a title without dev tools.
- [x] **M1-09 — CLI client baseline.** `accessionctl auth check`, `search`, `work show`, `catalog add --file ... --json` with `--dry-run`; no direct DB access. **Verify:** an agent token creates and finds the same record; dry-run commits nothing.
- [x] **M1-10 — Early backup safety.** Document/implement a consistent DB snapshot command sufficient for development, prior to full image-archive system. **Verify:** restore single Work/Release/Holding to disposable DB.
- [~] **M1-11 — First reference deployment.** Install a development instance on `garage-agent` local SSD with trusted HTTPS and restricted interface, using the published-image compose path rather than a source build. **Verify:** browser + CLI use same persistent DB; restart safe.
- [~] **M1-12 — README quick-start dry run.** Follow the README on a clean VM (not the reference host) with no prior context. **Verify:** first item added; every gap found is fixed in docs.

**M1 gate:** *(Scripted as `scripts/m1_gate_demo.sh` — PASS against the real image; phone search is V-08, reference deployment V-05, clean-VM README run V-06. M1-11/M1-12 are `[~]`: everything is prepared, the external step is pending.)* Demonstrate: setup code → human login → add book manually → search on phone → search via `accessionctl` → agent dry-runs then adds second copy with permission → audit shows agent and sponsor → restart without loss.

### M2 — Complete ownership model and searchable catalog

**Goal:** Correctly represent the entire media inventory before adding automated discovery.

- [x] **M2-01 — Full Work and creator models.** `BOOK`, `FILM`, `TV_SERIES`, author/creator fields, tags/series membership and user corrections. **Verify:** same Work can have multiple Releases.
- [x] **M2-02 — Media format registry.** Built-ins and custom stable codes; multi-format Releases with quantity and notes. **Verify:** a DVD/Blu-ray combo is one Release with two format entries.
- [x] **M2-03 — Release content and TV coverage.** Multi-work box sets; per-series season coverage and verification; specials season 0. **Verify:** trilogy/TV 1–5 / unknown-season fixture queries correct.
- [x] **M2-04 — Identifiers and canonicalization.** ISBN-10/13, UPC-A/E, EAN-13, GTIN-14, TMDB/Open Library/custom; raw + canonical + symbology + provenance. **Verify:** check digits, UPC/EAN equivalences and collisions tested.
- [x] **M2-05 — Physical and digital Holdings.** Separate `PHYSICAL`, `OWNED_FILE`, `STOREFRONT_ENTITLEMENT`; status, condition, acquisition and optional price. **Verify:** same film exists in all three kinds without merging.
- [x] **M2-06 — Locations/providers/preferences.** Hierarchical shelves; digital providers; per-Holding location/provider UI. **Verify:** copy moves and multiple copies do not rewrite Release.
- [x] **M2-07 — Search indexing.** FTS5 materialization or triggers, Work/title/creator/series/identifier index; filters and paginated results; rebuild command. **Verify:** fixture search and index recovery match DB.
- [x] **M2-08 — Complete browse/detail/edit UI.** Library grid/table, Work/Release/Holding details, navigation, filter UI, inline correction. **Verify:** no hidden attributes necessary to manage a Holding.
- [x] **M2-09 — Conflicts and duplicates.** Optimistic lock in UI/API, duplicate-release suggestion, never silent merge; optional merge-preview foundation. **Verify:** concurrent human/agent updates produce conflict rather than loss.
- [x] **M2-10 — Full catalog API/CLI parity.** Expose all model CRUD through scoped commands; generate TypeScript contract client. **Verify:** one scenario run through UI and CLI yields same validation and state.
- [x] **M2-11 — Reference data, agent guide and search semantics.** `GET /api/v1/reference-data`, `GET /api/v1/agent-guide`, and `owned_formats_only` / format-presence filters. **Verify:** "films owned only on DVD" is one query returning the fixture set.
- [~] **M2-12 — Read-only HTTP MCP + draft skill.** Mount `/mcp` (bearer auth, host allowlist, disabled by default) with `catalog_search`, `catalog_get_work`, `catalog_get_release`, `catalog_get_holding`, `catalog_get_reference_data`, plus `accession://agent-guide` resource; draft `SKILL.md`. **Verify:** reference Hermes agent answers DVD-only and location questions; read token cannot call anything that mutates. *(Read-only MCP + `clients/agent-skill/accession/SKILL.md` done; the gate questions run through the official SDK client in `backend/tests/integration/test_mcp.py`; the Hermes run → V-04.)*

**M2 gate:** *(Passed locally 2026-11-07: §4.7 structural examples in `tests/integration/test_m2_worked_examples.py`; DVD-only and shelf questions over REST and MCP; `make ci` green incl. the scripted M1 gate on the M2 image. Hermes → V-04. Review: `docs/reviews/m2-review.md`.)* All structural examples in spec §4.7 pass; local catalog remains fully editable with provider calls disabled. Search by title, UPC/ISBN, format, shelf and ownership kind works. The reference agent can query the catalog through MCP read tools.

### M3 — Excellent scanning workflows

**Goal:** Add a shelf of physical items from a phone without repetitive form entry or accidental duplicates.

- [x] **M3-01 — Scanner abstraction.** Camera + photo capture/upload + typed code input with shared result interface; secure-context detection selects live or photo mode. **Verify:** all three enter same resolution flow; plain-HTTP install adds an item via photo capture.
- [~] **M3-02 — Camera controls and lifecycle.** Rear camera selection, pause/resume, torch feature detection, clean stop/background recovery, permission errors. **Verify:** Android/iOS manual tests pass. *(Lifecycle, torch, switch and permission paths built and unit-tested with fakes; phones → V-09.)*
- [x] **M3-03 — Decode stability.** Limit symbologies to supported inventory codes, debounce repeated frames, avoid duplicate in-flight resolution. **Verify:** holding count never increases from decoder repeats.
- [x] **M3-04 — Local resolver.** Identifier normalization, check digits, exact Release/Work lookup, duplicate Holding flag and candidate list. **Verify:** local known barcode works offline.
- [x] **M3-05 — Guided intake UI.** Already-owned/known-release/possible/unknown states, editable confirmation, add copy, edit, skip and manual path. **Verify:** no auto-commit on decode.
- [x] **M3-06 — Atomic intake commit.** Reuse M1 composite domain transaction; idempotency key per confirmed add; concurrency guard. **Verify:** network retry never duplicates Holding.
- [x] **M3-07 — Continuous scan session.** Preserve active camera, list recent results and successful addition count, clean continue flow. **Verify:** scan at least five items without reloading.
- [~] **M3-08 — Physical device matrix.** Glossy covers, dim light, curved packaging, permission denied, camera switch, app background, unknown UPC, invalid code, mass-market cover UPC, EAN-5 add-on. **Verify:** documented passes/fallbacks. *(Checklist written as V-09 in `docs/verification-pending.md`; run at the first garage-agent install.)*
- [x] **M3-09 — Batch resolve for agents.** `POST /api/v1/intake/resolve-batch` (≤ 50 codes, read-only, per-code results) and `accessionctl scan resolve --file`. **Verify:** mixed known/unknown/invalid list returns per-code statuses without any writes.

**M3 gate:** *(Passed locally 2026-11-07: Playwright typed/photo/retry suites against the real backend incl. plain-HTTP photo capture; five-in-a-row without reload; retry never duplicates. Phones over HTTPS → V-01/V-02/V-08/V-09. Review: `docs/reviews/m3-review.md`, 4 rounds + verification.)* A person can scan ISBN/EAN and UPC packages through HTTPS on both phone platforms, verify and add them, and immediately scan another item. No provider integration is required for a local hit or unknown-manual entry.

### M4 — Metadata enrichment and image management

**Goal:** Reduce manual typing while preserving truth about releases and storing user photographs safely.

- [x] **M4-01 — Provider adapter contract.** `lookup_identifier`, `search_work`, `fetch_work`, `fetch_release_if_available`, `resolve_image`, policy/attribution. **Verify:** mock provider swap without domain changes. *(Adapter protocol, outbound client (HTTPS only, exact + one-label suffix allowlist, public-IP check pinned per hop, deadlines, bounded decompression), throttle, cache, registry; mock swap in tests.)*
- [~] **M4-02 — Open Library adapter.** ISBN edition/work results, rate limits, User-Agent, cache, field provenance and fallback. **Verify:** exact edition vs partial Work match exposed honestly. *(Edition-level ISBN candidates vs Work-only search, polite rate limit, contact User-Agent, cache, provenance; mocked upstream. Live run → V-11.)*
- [~] **M4-03 — TMDB adapter.** Movie/TV Work search and details, credentials, license/attribution page; no fabricated UPC→pressing. **Verify:** Work title can be identified while Release stays provisional. *(Work-only candidates, never a Release field or a barcode lookup; key via `TMDB_API_KEY`; attribution + official logo on About data sources. Live run → V-12.)*
- [x] **M4-04 — Candidate selection/merge preview.** Provider responses normalized and staged; confirmed fields not overwritten by refresh. **Verify:** two conflicting candidates display separately; choose/decline. *(Candidates staged separately, field-by-field accept/decline, confirmed fields protected, field provenance; UI cards.)*
- [x] **M4-05 — Provider cache and resilient jobs.** Cache with TTL, throttling, backoff, failure states, retry after restart. **Verify:** provider outage does not block local edit/add. *(Durable job queue with leases, backoff, restart recovery; provider cache TTLs; providers-off and outage paths tested.)*
- [~] **M4-06 — Image upload ingestion.** JPEG/PNG/WebP/HEIC where supported; MIME/decode/size/pixel checks; strip EXIF/GPS. **Verify:** malicious and oversized files rejected. *Carried over from M0-08 (to build here): the HEIC/JPEG/PNG/WebP image fixtures and the oversized, corrupt and decompression-bomb fixtures.* *(Type sniffing, 15 MB / 50 MP caps, bomb and corrupt rejection, EXIF/GPS/XMP/ICC stripped, decode concurrency bound, decode-only `pi-heif`; synthetic fixtures. Real phone HEIC → V-10.)*
- [x] **M4-07 — Stored images and variants.** Secure generated paths, hashes, 320px and 1200px variants, role mapping and authorization. **Verify:** reload, replacement and image ownership all correct. *(Generated storage keys inside the images dir, sha256, 320/1200 WebP variants by job, roles/primary/order, owner authorization, replace/delete after commit.)*
- [~] **M4-08 — Phone photo UX.** Capture cover/spine/back and attach to Work/Release/Holding; preview/reorder/default cover selection. **Verify:** photo visible on mobile and desktop. *(Capture/library pick, roles, progress, previews, lightbox, reorder, main photo; Playwright at phone and desktop widths; ≥44 px phone targets. Real phones → V-10.)*
- [x] **M4-09 — Metadata + scan integration.** Resolver adds provider candidates and editable confirmation without losing scan session. **Verify:** book enriches when possible, disc SKU uncertainty remains visible. *(Resolve stages provider candidates; scan commit with `candidate_id` + `confirmed_fields`; disc results say title-level only and require a format; scan session preserved.)*

**M4 gate:** *(Passed locally 2026-11-07: `backend/tests/integration/test_m4_gate.py` runs the real Open Library and TMDB adapters over a fake upstream — scanned ISBN → Open Library metadata with provenance; disc UPC → no match, TMDB search Work-only, Release stays provisional; GPS-tagged photo → EXIF-free stored master and variants; providers off → resolve/add/edit/search intact, search/enrich 503. Playwright photo flow at phone and desktop widths. Real phones and live providers → V-10/V-11/V-12. Review: `docs/reviews/m4-review.md`, 4 rounds + verification.)* A freshly scanned book can show Open Library metadata; a disc can show TMDB Work data without a false edition claim; a phone photo persists with sensitive EXIF stripped. Turning providers off leaves functionality intact.

### M5 — Reading and basic viewing history

**Goal:** Catalog “what we own” and “what each of us read/watched” as independent dimensions.

- [x] **M5-01 — Profiles and grants.** Create people/profiles, link accounts and enforce cross-profile read/write rules. **Verify:** unauthorized activity view fails. *(People with or without logins, account links, per-user view/edit grants, admin-only people and grant writes, last-admin protection; every activity read/write path checks scope and grant (REST, search, Work detail, MCP).)*
- [x] **M5-02 — Session schema + commands.** Reading/watch session statuses, start/finish, repeat sessions and optional Release/Holding context. **Verify:** Work-only history without ownership. *(Sessions on a Work with optional Release/Holding context; Work-only (unowned) history; one open session per person and Work; rereads are new sessions.)*
- [x] **M5-03 — State transitions.** Explicit command/state rules; preserved history; no invented dates. **Verify:** PAUSED/COMPLETED/DNF and reread semantics. *(Explicit transition table, terminal states final, dates never invented (incl. complete), future-date rule in the household time zone; `alongside_open` for separate past sessions.)*
- [x] **M5-04 — Activity UI.** Profile switch, currently reading, completed this year, activity timeline, one-click completion and reread. **Verify:** family member history remains separate. *(Activity page (profile switch, current, completed this year, timeline, household view), Work panel with one-click finish and read again, admin people/accounts/access, password change; phone sweep.)*
- [~] **M5-05 — Activity search and agents.** REST filters, CLI `activity log-read`, reading summaries/Work details. **Verify:** scoped token handles only permitted people. *(Activity filters and search, Work-detail summaries, MCP `catalog_query_activity`, CLI `activity log-read/log-watch/list/show/update/set-state/summary`; tokens act only for granted people. Hermes run → V-13.)*
- [x] **M5-06 — Basic TV/film watch state.** Film/series-level plans and completed sessions; do not imply episode coverage. **Verify:** correct semantics and filtering. *(Film plans and watches; TV tracked at series level only, no episode fields or wording.)*

**M5 gate:** *(Passed locally 2026-11-08: `backend/tests/integration/test_m5_gate.py` — two people log the same book, one rereads it with history kept, an unowned book is logged, and ungranted view/edit is refused for users and scoped/view-only/no-grant tokens; UI flow in `frontend/e2e/activity.spec.ts`. Hermes → V-13. Review: `docs/reviews/m5-review.md`, 2 rounds.)* Two people log the same book, one rereads it, an unowned book is logged, and no person sees or edits ungranted history.

### M6 — Full agent-facing service and human review

**Goal:** Any authorized agent (reference: Malcador via Hermes) uses a stable and safe tool surface, with no hidden powers absent from the UI's domain service.

- [x] **M6-01 — MCP hardening.** Version-pinned SDK; host/origin restrictions, request-size and session limits, idle-session expiry, token revocation effective on next request. **Verify:** MCP tool call succeeds, unauthorized and revoked calls fail.
- [~] **M6-02 — Local STDIO bridge.** `accessionctl mcp` works under an unprivileged account that is not in the `docker` group and cannot read the data directory. **Verify:** stdio smoke test with an independent MCP client; reference Hermes setup documented for both HTTP and stdio.
- [x] **M6-03 — Read tool suite completion.** Resolve barcode, `catalog_query_activity`, proposals read tools, `accession://reference-data` resource. **Verify:** responses match REST permissions and ambiguity labels.
- [x] **M6-04 — Write tool suite.** Add/update Holding, create entry, log reading/viewing with idempotency, profile scopes, `dry_run` and `review_fallback`. **Verify:** forbidden, duplicate, dry-run and review-required calls tested. *Carried over from M0-08 (to build here): the dry-run-requires-review fixture.*
- [x] **M6-05 — Proposal schema/service.** Typed diff, source/evidence, original revisions, submitter and status. **Verify:** no arbitrary code/SQL; stale application blocked. *Carried over from M0-08 (to build here): the pending-proposal-approval fixture.*
- [x] **M6-06 — Review UI.** Pending list, side-by-side changes, evidence/photo, approve/reject/modify and conflict resolution. **Verify:** human edits are not silently overwritten.
- [~] **M6-07 — Agent administration and onboarding.** Settings → Agents: issue/rotate/revoke tokens, sponsor, profile grants, default person, audit, and generated connection snippets (Hermes, generic MCP JSON, `accessionctl` env). **Verify:** revoked token fails immediately; read token cannot write; pasted Hermes snippet connects without edits other than the env var.
- [x] **M6-08 — Agent guide, skill and contracts.** Publish exact tool JSON schemas, examples, safe-use policy, CLI exit/error codes, MCP connection instructions; finalize `clients/agent-skill/accession/`. **Verify:** a new agent (not the reference one) completes sample tasks from docs, skill and tool descriptions alone (spec scenario 18).
- [~] **M6-09 — Agent acceptance scenarios.** The reference agent queries DVD-only films and finished books, records authorized reading, dry-runs and adds a holding, submits an uncertain media correction (directly and via review fallback) and sees approval state. **Verify:** audit clearly attributes every action to agent and sponsor.
- [x] **M6-10 — Change feed.** `GET /api/v1/changes` from audit events: cursor, scope/profile filtering, redaction. **Verify:** an agent sees its own and human changes since a cursor, and never sees ungranted activity.

**M6 gate:** *(Passed locally 2026-11-08: `backend/tests/integration/test_m6_gate.py` — the reference agent story over the official MCP client (DVD-only films, a person's finished books, authorized reading with no invented date, dry-run then add with exact-identifier evidence, a correction filed directly and via review fallback, sponsor approves/rejects, every action attributed to agent and sponsor, change feed without ungranted activity), identical `REVIEW_REQUIRED` over REST/MCP/CLI, agent image delete and destructive holding changes reviewed; `test_mcp_writes.py`, `test_proposals_api.py`; review UI in `frontend/e2e/review.spec.ts` (a person's edit is never silently overwritten). Scenario 18: a fresh agent completed the sample tasks from the guide, skill and tool schemas alone. Hermes → V-04 (incl. stdio), V-13, V-14. Review: `docs/reviews/m6-review.md`, 4 rounds (round 4 by user choice) plus verification.)* Human, REST, CLI and MCP read/write the same authoritative records through identical rules. Uncertain and destructive modifications are reviewed; no direct DB, filesystem or Docker privileges given to any agent, including the reference one.

### M7 — Optional AI-assisted intake

**Goal:** A photo or description can suggest an entry, without making the application dependent on model availability.

- [x] **M7-01 — Model-provider configuration.** Disabled by default; support explicit endpoint/API-key settings, HTTPS, timeouts and allowed image transfer policy. **Verify:** no model network requests when disabled. *(Env-only `AI_*` settings, read-only Settings view without the key, `EndpointPolicy` in `OutboundClient` with the `AI_ALLOW_PRIVATE_ENDPOINT` LAN opt-in (ADR-0013); `test_ai.py` disabled spy: no client, no DNS.)*
- [x] **M7-02 — Typed extraction contract.** Pydantic schema for candidate title/type/creator/possible identifiers/formats/evidence and uncertainty; strict validation. **Verify:** malformed or adversarial output rejected as data. *(`schemas/ai.py`, `ai/client.py` `parse_completion`; api-contract §14.5.)*
- [x] **M7-03 — Image-to-candidate job.** User selects image and starts analysis; job records actor, schema/model versions and result. **Verify:** retries do not create canonical records. *(`POST /ai/analyses`, `AI_CANDIDATE` job, one attempt, people only; api-contract §14.3–14.4.)*
- [x] **M7-04 — Cross-check candidate.** Compare extracted identifiers with local data and permitted provider sources; provisional release when uncertain. **Verify:** nonexistent identifiers never silently become verified. *(Local and provider cross-check, `UNCONFIRMED` stays, `ai_candidate_not_verifiable`; DB-007 not needed.)*
- [x] **M7-05 — Human confirmation.** Candidate preview, editable fields, explicit accept/decline, provenance and no-AI fallback. **Verify:** user can finish manual entry when provider/model fails. *(`features/ai/`: notice gate, progress, review with evidence/certainty/cross-check, every field editable; new entries from a typed description or a photo (multipart `POST /ai/analyses`, ephemeral staging, opt-in "Keep this photo", I19–I21); existing items via accept with `edited_values` (MANUAL_ENTRY), a VERIFIED target moves to NEEDS_VERIFICATION when an AI value is applied as-is (I22); "Continue manually" keeps the input; Vitest and e2e `ai.spec.ts` incl. a 500 from the model.)*
- [~] **M7-06 — Privacy and injection tests.** Explicit outbound-media notice, no secret leakage, no provider prompt interpreted as instructions. **Verify:** disabling AI leaves normal scan/manual/API behavior unchanged. *(Notice from `GET /ai/status` shown before any send, with an explicit tick; key never logged or returned; strict extraction, invisible/bidi/tag characters stripped (§14.5); model text rendered as plain text; AI-off: backend spy test and every non-AI e2e project runs with AI off (`ai-off.spec.ts`). Live endpoint run V-15.)*

**M7 gate:** From a cover photo, optional AI proposes structured metadata and a human confirms it; the app remains fully operable with AI disabled. *(Passed locally 2026-11-08 against a fake OpenAI-compatible server through the real `OutboundClient`: e2e `ai.spec.ts` uploads a cover on /add, confirms the notice, edits a suggested field and commits a NEEDS_VERIFICATION entry with the photo kept; an existing item accepts an edited value; a model 500 is finished by hand; every other e2e project runs with AI disabled. Review: `docs/reviews/m7-review.md`, 3 rounds. Live model run: V-15.)*

### M8 — Hardening, data portability and release

**Goal:** A trustworthy household application, not just a successful demo.

- [x] **M8-01 — Complete export.** JSON plus CSV table exports with schema version, relationships, formats, identifiers, activity and provenance as appropriate. **Verify:** export roundtrip reproduces fixture data without collisions. *(`GET /export` JSON and CSV zip and `accession-admin export`, api-contract §15; `test_export.py` incl. `test_export_roundtrip_reproduces_the_data_without_collisions` and the secret-free checks; CLI files `0600`.)*
- [x] **M8-02 — Full backup archive and schedule.** Consistent SQLite snapshot + referenced image bytes, version/checksum manifest and secrets exclusion; scheduled job with retention to `/backups`. **Verify:** no dangling images in backup; retention prunes only old generations. *(Archive with manifest/checksums, maintenance gate, `BACKUP_CREATE` job, schedule and retention, Settings → Backups; `test_backup_archive.py` (every referenced image, secrets excluded, retention, disk full), `backups.spec.ts`. Real host: V-16.)*
- [x] **M8-03 — Restore drill.** Clean instance restore with archive verification, FTS rebuild and image integrity check. **Verify:** user accounts/tokens handling documented and all expected data restored safely. *(`accession-admin restore` with verification, FTS rebuild and image check; tokens restored as identities to rotate, sessions dropped (api-contract §15 B9, ADR-0007 amendment); `test_restore.py`, `scripts/restore_drill.sh` (`make restore-test`, run locally 2026-11-09: OK). Real-host drill: V-16.)*
- [x] **M8-04 — Migration/upgrade rehearsal.** Seed old schema, run upgrade, verify data, simulate failure/rollback via full restore. **Verify:** safe failure and reproducible recovery. *(`test_upgrade_rehearsal.py`: a db001 archive upgraded, a failed migration leaves the DB untouched and the app not ready, recovery by restore is reproducible; the rollback rehearsal on the host is part of V-16.)*
- [x] **M8-05 — Security hardening.** CSRF/cookies, login throttling, scopes, SSRF/redirect control on provider fetches, image validation, dependency audit, host/origin checks. **Verify:** negative test suite passes. *(Agent permission negative suite over every REST route, MCP tool and CLI command (`test_permission_matrix.py`, 427/78/15 generated cases); `docs/security-test-matrix.md` maps T1–T19 to tests (T6/T7 rows added at M8-10); `make audit`/`make image-scan` clean 2026-11-08 (security.md §11); R2-02 and R1-23 done.)* *Carried over from M1 review: send `Connection: close` with body-limit 413s (R2-02); pin GitHub Actions to commit SHAs and base images to digests (R1-23).*
- [~] **M8-06 — Performance load test.** Synthetic 10,000 Works and 20,000 Holdings, search/filter, scan response, job queue and concurrent readers/writers on the reference hardware and one arm64 host; measure idle memory. **Verify:** normal indexed searches approach ≤500ms target; idle memory target checked; document measured results. *(`make perf`; `docs/performance.md` from the arm64 run: every sequential metric far inside 500 ms, idle about 137 MB; FTS + ownership filter fixed (0.5 s → 16 ms). Open: `database is locked` under a saturating load (not at household pace). Reference amd64 host: V-17.)*
- [~] **M8-07 — Accessibility/device pass.** Desktop keyboard and Firefox/Chrome/Safari, mobile Android/iPhone; focus and screen-reader labels; theme contrast. **Verify:** real-device scanning and editing are comfortable. *(axe-core sweep on every main screen as admin and viewer, light and dark, desktop and phone (`a11y.spec.ts`); keyboard-only flows in Chromium, Firefox and WebKit (`keyboard.spec.ts`); skip link, label and focus fixes. Real devices with VoiceOver/TalkBack: V-18.)*
- [x] **M8-08 — Outage and restart tests.** Provider/AI offline, SQLite busy, disk full, interrupted upload, killed job, restart, token revocation. **Verify:** no silent corruption or duplicate Holding. *(`docs/resilience.md` and `test_resilience.py`: provider/AI offline, SQLite busy, disk full (`503 STORAGE_UNAVAILABLE`), interrupted upload (`400`), killed jobs, restart with a key, token revoked mid-flow; no duplicate Holding in any case.)*
- [~] **M8-09 — Documentation complete.** Install, update, HTTPS, CLI/MCP, common errors, provider keys, privacy/security, backup and disaster recovery. **Verify:** follow install on clean host without hidden knowledge. *(README quick start, `docs/deployment.md` (release-asset install, tokens and CLI, provider keys, upgrades, disaster recovery, common errors, privacy and security), docs index; `unit/test_doc_links.py`. The clean-host run without hidden knowledge is the maintainer's: V-06 and the M8-12 guide.)*
- [~] **M8-10 — Release verification.** Run all eighteen spec acceptance scenarios; security/privacy review; initial tag and change log. **Verify:** all pass with evidence; known deviations documented before shipping. *(`docs/acceptance.md`: all 18 scenarios PASS (automated), none a GAP, each with the V-items it still needs; new end-to-end tests `test_acceptance_scenarios.py::test_scenario_{01,02,10,13,14,15,18}_*` and `scenario-17.spec.ts`; `unit/test_acceptance_doc.py` keeps the record honest; release security/privacy review (T6/T7 evidence gap closed, no P0–P2 finding); M8 gate status. Tag and change log prepared (`CHANGELOG.md`, `docs/release.md`), not tagged. Pending V-01, V-02, V-04, V-05, V-06, V-09, V-10, V-11, V-13–V-16, V-18.)*
- [~] **M8-11 — Distribution.** Publish versioned multi-arch images with attestations; versioned `compose.yaml` and `.env.example`; README quick start; install test by someone other than the maintainer on amd64 and arm64. **Verify:** spec scenario 16 passes from the public instructions. *Carried over from M1 review (R2-04): smoke-test and scan the pushed per-platform digests (amd64 and arm64) rather than a separate local single-arch build.* *Before going public: re-enable the CI `push`/`pull_request` triggers in `.github/workflows/ci.yml` (manual-only during the build-from-scratch phase to save Actions minutes; `make ci` is the local equivalent).* *(The release workflow pushes by digest with attestations, smokes and scans the pushed amd64 and arm64 digests, then tags the verified digest and attaches pinned `compose.yaml`/`.env.example` (R2-04, `unit/test_release_workflow.py`); `docs/release.md` and the `CHANGELOG.md` 1.0.0 entry. Pending publication: the repository and ghcr package are private until v1.0, so the non-maintainer install (V-06) and re-enabling the CI triggers follow going public.)*
- [~] **M8-12 — Maintainer homelab guide (requested 2026-11-07).** Write `docs/guides/garage-agent-hermes.md`: an end-to-end, copy-pasteable guide that installs v1.0 on `garage-agent` **through the same public path every user follows** (published ghcr image, the release's `compose.yaml` + `.env.example`, pinned semver tag; no source build, no maintainer-only shortcuts) so the host receives updates exactly as users do (§13.3 upgrade flow: pre-upgrade backup, bump tag, `docker compose pull && docker compose up -d`, auto-migrate with pre-migration snapshot, `/readyz` check, rollback by restore + previous tag). The guide adds only the host-specific layers on top: put it behind trusted HTTPS for phone scanning, create the admin, create Malcador's Unix account and scoped token (§12.6 progression), connect Hermes over loopback MCP with the tool filter, verify read → proposal → write flows, take a first backup, and begin entering the real collection. **Verify:** the maintainer follows it without other docs open; every gap fixed. *(`docs/guides/garage-agent-hermes.md` written: public-path install, trusted HTTPS, lab rehearsal, scoped token progression, backups and restore drill, upgrade/rollback, every pending V-item named at its step, sign-off checklist. Pending the maintainer's run at the first install.)*

**M8 gate:** *(Status 2026-11-09, `docs/acceptance.md` "M8 gate status": not yet passed. The full agent permission negative suite passes; the restore drill passes locally (tests and `make restore-test`), on the real host it is V-16; real phone scanning per platform is V-01/V-02/V-09; the clean-host install from the published image is V-06, after publication. Review closed 2026-11-09 after 4 rounds, P3s only open: `docs/reviews/m8-review.md`.)* Release only after a *successful restore drill*, at least one real phone-scanning pass per platform, the full agent permission negative test suite, and a clean-host install from the published image. “It runs on my machine” is not sufficient.


---

## 15. Testing, fixture matrix and traceability

### 15.1 Testing layers

| Layer | Tooling | What it proves |
|---|---|---|
| Unit | pytest / Vitest | Check digit, normalization, statuses, permission decisions, UI reducers |
| DB integration | pytest + temporary SQLite + Alembic | FK constraints, migrations, transactions, FTS updates, job recovery |
| HTTP contract | HTTPX/pytest + generated OpenAPI | Schemas, idempotency, status/errors, cookies, scoped permissions |
| Provider contract | HTTPX mocked transports, recorded sanitized examples | Adapter normalization, caching, failure/rate-limit logic, provenance |
| Agent contract | `accessionctl` integration and official MCP SDK client | Human/CLI/MCP result parity, read vs write scopes, stale conflicts |
| Component | React Testing Library/Vitest | Form validation, duplicate cards, accessible controls, state changes |
| Browser E2E | Playwright Chrome/Firefox/WebKit desktop + mobile emulation | Navigation and CRUD, UI flows, review queue; emulation is not physical camera validation |
| Real device | Physical iPhone Safari and Android Chrome/Firefox | Camera permissions, decode quality, torch/focus, lifecycle, photo formats |
| Operability | Docker + archive restore on disposable instance | Actual persistence, migrations, backups, image integrity, crash behavior |
| Install | Published image on clean amd64/arm64 hosts, arbitrary UID, empty volume | Setup code flow, permissions, `/readyz`, README accuracy |
| Security | Targeted negative tests + dependency scanning | No unintended cross-profile access, token leaks, unsafe uploads/SSRF |
| Performance | Deterministic 10k/20k dataset on reference hardware + one arm64 host | Search latency, useful page load, scan confirmation, concurrent writes, idle memory |

**Continuous integration is provider- and AI-independent.** Never rely on a third-party API or model to pass the normal test suite. Keep live smoke tests opt-in with per-provider throttling.

### 15.2 Traceability: product spec acceptance scenarios

| Spec scenario | Milestone primarily responsible | Final proof |
|---|---|---|
| 1. Book barcode → edition → owned copy → duplicate warning | M3 + M4 | iPhone/Android E2E, edition confirmation, second scan count |
| 2. Unknown barcode → manual provisional release | M3 | Identifier preserved; searchable; no invented source data |
| 3. Film DVD and 4K distinct releases/holdings | M2 | One Work, separate Release/format/holding rows |
| 4. Combo pack as one owned box | M2 | One Holding, two formats |
| 5. TV seasons 1–5 with honest coverage | M2 | Explicit coverage; unknown episode state |
| 6. Physical and digital ownership together | M2 | Separate Holdings, provider/location correct |
| 7. iPhone/Android photo upload with EXIF stripped | M4 | Attachment + secure display + metadata inspection |
| 8. Two people and one reread + unowned Work | M5 | Three activity sessions, distinct profiles |
| 9. Optional AI cover candidate, approval, disabled mode | M7 | Candidate review; no-AI completion |
| 10. Agent reads DVD-only and completed books | M2/M5/M6 | CLI + MCP tool outputs reflect same data (reference: Hermes) |
| 11. Agent dry-run, write vs proposal; audited | M6 | Scope, dry-run, review-fallback and approval tests |
| 12. Secure phone HTTPS scanning | M0/M3/M8 | Actual browsers on configured trusted hostname |
| 13. Restart + complete backup/restore | M1/M8 | Clean restore with photos and history |
| 14. No provider/AI connectivity | Every milestone / M8 | Offline manual/lookup/search/history tests |
| 15. Invalid/read token denial + duplicate idempotency | M1/M6/M8 | HTTP/CLI/MCP negative contract tests |
| 16. Fresh third-party install (amd64 + arm64) | M0/M1/M8 | Install test from public README; setup code; backup to `/backups` |
| 17. Plain-HTTP degraded mode | M3 | Photo-capture add over HTTP on both phone platforms |
| 18. Agent onboarding from generated snippet | M6 | Non-reference agent completes search, dry-run and proposal from docs |

### 15.3 Release performance and quality targets

These are **targets requiring measurement**, not asserted benchmark results:

- Search on a realistically seeded 10,000-Work/20,000-Holding catalog generally returns common filtered results in under 500 ms on the reference hardware under normal load.
- UI first-use flow is responsive on an ordinary modern phone; live scanner does not unnecessarily reload or recreate camera session between items.
- One confirmed intake creates exactly one intended Holding, including retries/double submissions and intermittent network failures.
- No unauthenticated write; no read-scoped agent mutation; no unauthorized activity-profile access.
- Zero knowingly fabricated disc editions, season completeness or ISBN/UPC associations in accepted canonical records.
- No silent truncation/corruption of photos, duplicate records, failed migrations or backup archive references.
- No secrets in exported catalog or published debug logs.
- All 18 acceptance scenarios pass with test evidence and device notes.

### 15.4 Test strategy for API/agent parity

Create a shared table of actions (`create Work`, `add release`, `add holding`, `record session`, `resolve identifier`, `submit proposal`, `approve proposal`, `stale update`) and execute them through browser-backed REST, direct REST, CLI and MCP as applicable. Compare canonical DB state, audit outcome and error code, not merely response text. Make role/scope matrix parametrized. Idempotency test should intentionally issue concurrent identical requests.

### 15.5 Outage, recovery and operator drills

- Kill provider network access and confirm search/local add/history continue.
- Cut off remote AI during a queued job; verify fallback and bounded retries.
- Simulate Uvicorn/container restart after a committed Holding write; confirm no duplicate from client retry.
- Induce concurrent edits on Work/Release/Holding; verify typed revision conflict.
- Simulate invalid or missing thumbnails; repair through thumbnail job, not destructive DB mutation.
- Fill a disposable test `/data` filesystem; verify graceful upload/write failure and explicit health status.
- Run archive backup during normal reads and controlled edits; restore to a clean test directory and compare counts/checksums.
- Revoke the reference agent's token during a session (HTTP MCP and stdio); subsequent requests denied.
- Disable an agent's sponsoring user; the agent's next request is denied.

---

## 16. Risk register and guardrails

| Risk | Likelihood/impact | Mitigation | Owner milestone |
|---|---|---|---|
| UPC cannot identify exact retail disc release | High / High | Show Work candidate only; verified manual Release selection; record provenance | M2–M4 |
| Poor glossy/low-light scanning | Medium / High | Device spike, format-limited decode, manual/photo fallbacks, stable camera lifecycle | M0/M3 |
| Too-flexible model yields inconsistent bundles | Medium / High | ReleaseContent + explicit ReleaseFormat and TV coverage constraints, realistic fixtures | M0/M2 |
| AI invents release/season/edition attributes | High / High | Strict candidate schema, evidence labels, local/provider cross-check, human approval | M4/M7 |
| Agent overwrites a human correction | Medium / High | Revisions, immutable evidence, review and approval, audit, constrained scopes | M1/M6 |
| MCP SDK/API compatibility changes | Medium / Medium | Pin a tested v2.x SDK release, adapter isolation, client compatibility tests (reference Hermes + independent client), no reliance on private internals | M0/M2/M6 |
| User activity privacy exposed through broad token | Medium / High | Person ACL in *domain* as well as route, restrictive token defaults, negative tests | M1/M5/M6 |
| SQLite contention, job duplication | Medium / Medium | Single app worker initially, short transactions, WAL/busy timeout, durable idempotent jobs | M1/M4 |
| Backup DB and photo bytes out of sync | Medium / High | Controlled write gate + manifest/checksums + complete restore drill | M4/M8 |
| HEIC or malicious images crash worker | Medium / Medium | Explicit decoder, memory/dimension limits, signature verification, thumbnail job isolation | M4 |
| Provider rate limits or unlicensed image caching | Medium / Medium | Identified/cache/throttle, attribution/terms, optional enrichment, no dependence | M4 |
| Frontend scope creep undermines “simple” | High / Medium | Primary navigation limited to three destinations; progressive forms; no dashboard detours | M1–M8 |
| App exposed on untrusted network | Medium / High | Bind loopback/private, HTTPS, host/origin checks, no public defaults, scope enforcement | M0/M8 |
| Unrecoverable schema migration | Low / High | Alembic checks, backup before upgrade, clean restore drill, pinned app images | M1/M8 |
| Agent host has DB filesystem, `/data` or Docker-socket access | Medium / High | API-only integration; separate token; no `/data` bind into agent; agent user outside `docker` group; `doctor` permission check; documented in §12.6 | M1/M6 |
| Barcode library maintenance stalls (`zxing-js` maintenance mode) | Medium / Medium | Decoder behind `BarcodeScanner`; prefer actively maintained WASM build; self-host WASM; ADR-0012 | M0/M3 |
| Homelab operators lack trusted HTTPS | High / Medium | Built-in TLS with supplied certs, HTTPS guide, supported plain-HTTP photo-capture mode | M0/M3/M8 |
| Install friction for non-maintainers | Medium / High | Published multi-arch image, arbitrary UID, setup code, README dry run in M1, install test in CI | M0/M1/M8 |
| arm64 build failures on native deps | Medium / Medium | Multi-arch CI from M1; HEIC decoder optional at runtime | M0/M1 |

**Explicit project stop conditions:** A scanner that cannot work with trusted HTTPS on the target phones; a data model that cannot represent a mixed-format TV/film box set without false ownership; an API where a read-scoped token mutates data; a backup that cannot restore images; an agent integration that bypasses the domain permission checks; and a published image that cannot be installed from the README on a clean host. Resolve these before claiming MVP readiness.

---

## 17. Agent-assisted development instructions

The project is well suited to Codex/Claude Code/Malcador collaboration if work is broken into small, verifiable units. This section is a handoff contract for those agents, not an instruction to automatically deploy or create credentials.

### 17.1 Documents to load before touching code

1. `docs/spec.md` — product behavior and out-of-scope boundaries.
2. `docs/implementation-plan.md` — current milestone, ticket IDs, gate tests.
3. Relevant `docs/adr/*.md` — decisions that apply to the ticket.
4. `docs/domain-model.md` and `docs/api-contract.md` — before schema/service/API work.
5. `docs/security.md` and `docs/agent-guide.md` — before credentials, profiles, MCP or external providers.

### 17.2 Definition of done for each coding-agent ticket

- Work stays within named ticket(s) and does not introduce unrelated refactoring.
- Implementation follows shared domain commands, permissions and revision/idempotency conventions.
- New behavior has positive, negative and edge-case tests at the right layer.
- Database changes include Alembic migration and migration tests.
- API changes update OpenAPI snapshot, generated client and developer docs.
- UI changes include mobile/desktop screenshots or descriptions, keyboard/a11y checks where applicable.
- User data is never modified in production or on the live homelab without explicit authorization and a current backup.
- No secrets, user media files or copied production DB are committed to the repository.
- Run and report concrete tests; if a test wasn't run, say so. Never claim unexecuted tests are passing.
- PR states any deviation from the spec, unresolved risk and rollback/restore consideration.

### 17.3 Suggested prompt template for a coding agent

```text
Implement Accession ticket <ID>: <short description>.

Before coding, read docs/spec.md, docs/implementation-plan.md,
the applicable ADRs, and docs/domain-model.md / docs/api-contract.md.

Stay within the ticket and its declared dependencies. Preserve human/agent
parity: all mutations must use the domain service layer with authorization,
audit, idempotency, and expected-revision checks as applicable.

Deliver:
1. Code and any migrations.
2. Positive/negative/edge tests, including any acceptance scenario mapping.
3. Documentation and OpenAPI/typed-client changes if needed.
4. Actual executed commands and results.
5. A concise summary of scope, risks, and any decisions needing approval.

Do not change production data, expose new public ports, create long-lived
secrets, or modify the running reference deployment without approval.
Nothing may work only because of the reference host or agent (SC-11).
```

### 17.4 Preferred human/agent collaboration

- **Codex/Claude Code:** primary feature implementation, local tests, migration reviews and UI screenshots.
- **Malcador (reference Hermes agent):** project knowledge/documentation, test case generation, structured smoke tests, API/CLI/MCP dogfooding from M2 onward, and authorized operational checks on the reference host.
- **Human developer:** approve ADRs, security boundaries, UI decisions, schema migrations and production deployment; review AI agent PRs.

No agent should independently publish the project, open firewall ports, access live private catalog contents, or mutate the production database as a side effect of a “test.”

### 17.5 Issue organization proposal

One epic per milestone (`M0`–`M8`), one issue per `M*-NN` ticket. Each issue includes dependencies, acceptance checks, linked spec scenario numbers, UI/API impact, test evidence and completion state. A milestone gate issue verifies the epic as a whole. Do not open all tickets for parallel implementation before M0's contracts are settled.

---

## 18. Launch checklist and first-use walkthrough

### 18.1 Pre-release checklist

- [ ] Full spec and this plan reflect implemented behavior; known gaps documented.
- [ ] One container serves SPA, REST and optional embedded MCP, with persistence outside image.
- [ ] First-admin bootstrap safe; all default credentials absent; token and cookie protections tested.
- [ ] No public port exposure; trusted HTTPS from desired mobile browsers.
- [ ] Local catalog handles books, movies, TV series, box sets, formats, multiple Holdings and digital entries.
- [ ] Scanning handles supported UPC/EAN symbologies with manual/unknown fallback and reliable duplicate guard.
- [ ] Metadata providers only suggest; ambiguous physical releases require confirmation.
- [ ] Phone image capture, HEIC if enabled, EXIF stripping, variants and protected serving pass.
- [ ] Family activity is person-specific, independent of ownership.
- [ ] CLI and MCP exposed to scoped principals; agents (including the reference agent) can read and write only permitted catalog records, never beyond their sponsor's permissions.
- [ ] Agent onboarding page generates working snippets; agent guide and skill published; dry-run and review fallback behave as documented.
- [ ] Proposal review and auditing cover uncertain/destructive agent actions.
- [ ] AI off mode functional; if enabled, explicit transfer notice and review checks pass.
- [ ] Backup archive written beyond the host's local disk (via `/backups`) on schedule and restored successfully to a clean instance.
- [ ] Full eighteen-scenario acceptance suite, cross-browser smoke, security negatives and realistic-performance test pass.
- [ ] Version tagged; multi-arch image published and pinned in `compose.yaml`; upgrade/rollback instructions recorded.
- [ ] README quick start verified on a clean host by someone other than the maintainer; plain-HTTP degraded mode documented and working.
- [ ] No telemetry or third-party runtime requests (CSP verified; decoder WASM self-hosted).

### 18.2 Household onboarding walkthrough

1. Admin starts the published image, claims the instance with the setup code from the container log, configures trusted HTTPS (or accepts photo-capture mode) and the `/backups` destination.
2. Admin creates at least one household Person profile and initial locations (e.g., `Office / Bookcase 1`, `Living Room / Movies`).
3. On phone, choose **Scan**. Scan an ISBN/EAN book. Select/confirm edition, choose location, add one Holding.
4. Scan the same book again. App clearly says `Already owned`; choose `Add another copy` only intentionally.
5. Scan a DVD barcode. Match film Work if possible; enter/confirm physical format, DVD region or pressing details as available. Save `Provisional` if uncertain.
6. Add a TV season box set and explicitly mark which seasons are known versus unverified.
7. Attach a cover/packaging photo from phone camera.
8. Log a completed reading session for a household Person; log another for another Person without adding a second book Work.
9. In Settings → Agents, create a read-scoped agent (reference: `malcador`), paste the generated snippet into the agent's config, and verify a search. Grant narrowly bounded write scopes after tests.
10. Ask the agent to find DVD-only films and to submit an uncertain correction proposal; approve it in the Review UI.
11. Create a backup and restore it to a disposable test instance before importing the rest of the household's inventory.

---

## 19. Post-MVP backlog (deliberately deferred)

### P1 — improvements to the catalog

- Batch shelf audit (scan-to-check, move, locate missing copies, printable labels).
- Optional human-readable accession numbers per copy (e.g., `A-000123`) printed on labels and used by shelf audits; the UUID remains the identity.
- CSV/JSON bulk imports with duplicate-preview and dry run.
- More provider adapters for exact physical edition metadata where terms/licensing allow.
- Advanced yearly reading goals/statistics and timeline.
- Better creator/series normalization and book edition recognition.
- Undo of safe single-item mutations, metadata re-enrichment diff and richer history.
- Improved offline/slow-network behavior without a full PWA architecture.
- Dedicated app-to-app OAuth-compatible protected HTTP MCP authorization if external remote clients need it.
- OIDC single sign-on for homelabs running an identity provider (local accounts remain).
- Reverse-proxy subpath hosting.
- Community install templates (Unraid, TrueNAS, Portainer) generated from the reference compose file.
- Importer mappings for common exports (e.g., Goodreads/StoryGraph CSV) and agent-driven imports via batch proposals.
- Optional built-in ACME certificate issuance (e.g., DNS challenge) if operators need it.

### P2 — integrations and expanded functionality

- Jellyfin **read-only** match/discovery and optional synchronization, preserving the distinction between a Jellyfin library entry and an owned release.
- Agent-managed links to Obsidian reviews; no second copy of review text in catalog DB.
- Offline-first PWA and queued scans.
- Lending/loan management.
- Per-episode viewing and special editions/disc-specific chapter data if users truly need it.
- Multi-household/multi-library support only if a real requirement emerges.
- Webhooks built on the change feed.
- Additional media types (music albums, video games) via table-driven Work types plus provider adapters.

These items should not be smuggled into the MVP implementation under the guise of “future-proofing.” Extend interfaces only where a concrete P0 need justifies it.

---

## 20. References

Primary source of product requirements: **Accession — Product & Technical Specification v0.3 (2026-11-07)**. This plan is subordinate to that specification unless a difference is explicitly recorded in §1.2 and an ADR.

Technology and policy references verified during plan preparation:

- MCP Python SDK — ASGI embedding, mount, lifespan and transport security: https://py.sdk.modelcontextprotocol.io/run/asgi/
- MCP Python SDK v2, protocol changes and compatibility: https://py.sdk.modelcontextprotocol.io/whats-new/
- MCP authorization concepts and resource server: https://py.sdk.modelcontextprotocol.io/run/authorization/
- ZXing JS browser decoding: https://github.com/zxing-js/browser
- ZXing supported barcode formats and maintenance-mode notice: https://github.com/zxing-js/library
- Barcode Detection API polyfill over `zxing-wasm`: https://github.com/Sec-ant/barcode-detector
- Hermes Agent MCP configuration (stdio, HTTP `url` + `headers`, tool filtering): https://hermes-agent.nousresearch.com/docs/user-guide/features/mcp
- Hermes Agent skills (agentskills.io-compatible `SKILL.md`): https://hermes-agent.nousresearch.com/docs/user-guide/features/skills
- Browser camera secure contexts: https://developer.mozilla.org/en-US/docs/Web/API/MediaDevices/getUserMedia
- SQLite online backup: https://sqlite.org/backup.html
- SQLite FTS5: https://www.sqlite.org/fts5.html
- Open Library API policies and rate limits: https://openlibrary.org/developers/api
- TMDB terms, attribution and commercial-use rules: https://developer.themoviedb.org/docs/faq
- FastAPI: https://fastapi.tiangolo.com/
- SQLAlchemy 2: https://docs.sqlalchemy.org/en/20/
- Alembic: https://alembic.sqlalchemy.org/
- Playwright: https://playwright.dev/

---

## Final execution instruction

**Start at M0, not M2.** The first real work is a short technical discovery/contract pass proving camera + HTTPS, sample Work/Release/Holding modeling, and the intended MCP/CLI integration. Then build M1's complete end-to-end create/search flow in one Docker image. Every subsequent milestone adds value while preserving a functioning, inspectable, agent-accessible catalog.

**Definition of success:** One household, one trusted source of inventory truth, accurate edition and ownership semantics, a fast phone scanner, genuine reading history, and safe local AI agent access—without another mini-platform to administer—installable by any homelab operator from one published image.

---

## Changelog

### v0.3 — 2026-11-07 (project name)

- Project named **Accession**; plan aligned to spec v0.3 (§8.6 naming table). Title and header updated; §1.1 gains a Name row.
- Renamed throughout: `accessionctl` → `accessionctl`, `accession-admin` → `accession-admin`, `ACCESSION_URL` / `ACCESSION_TOKEN` → `ACCESSION_URL` / `ACCESSION_TOKEN`, `accession://` resources → `accession://`, backend package `catalog` → `accession` (including the compose healthcheck module), skill folder → `clients/agent-skill/accession/`, compose service/container and image → `accession` / `ghcr.io/<owner>/accession`, reference path → `/srv/accession`. MCP tool names keep the `catalog_*` prefix.
- M0-01 now covers choosing the GitHub owner and confirming repository, ghcr.io, PyPI `accessionctl` and trademark availability instead of choosing a name.
- P1 backlog: optional human-readable per-copy accession numbers for labels and shelf audits.

### v0.2.1 — 2026-11-07 (license decision)

- License decided: **MIT**. Header gains a License line; §1.1 "Distribution: MIT proposed" row replaced by a decided License row.
- M0-01 no longer includes a license choice; it commits the MIT `LICENSE` and states in `CONTRIBUTING.md` that contributions are accepted under MIT (inbound = outbound, no CLA).
- Added a generated `THIRD_PARTY_NOTICES.md` (§2.3, §4.1) and a CI dependency-license check (§4.2). An MIT project's Docker image still bundles third-party components that carry their own license terms.

### v0.2 — 2026-11-07 (review revision)

**Aligned to spec v0.2**
- Header now targets any Linux Docker host (amd64/arm64) and names `garage-agent` / Hermes "Malcador" as the reference deployment only. New SC-11 makes this normative; Malcador-specific wording in §2.1, §3.1, §12, §13, §14, §15, §16, §17 and §18 generalized (reference examples kept where useful).
- Acceptance scope raised from fifteen to eighteen scenarios (fresh third-party install, plain-HTTP degraded mode, agent onboarding); traceability table, M8 gate, quality targets and launch checklist updated.

**Homelab distribution and operations**
- §1.1: added Distribution (published multi-arch image), Agent transport and Telemetry (none) decisions; Runtime row allows optional built-in TLS.
- §13.1: end-user compose uses a pinned published image with `user:`, `/data` + optional `/backups`; arbitrary-UID requirement; `compose.dev.yaml` for source builds; three documented network profiles; proposed configuration reference table; generic filesystem layout with secrets under `/data/secrets`.
- §13.2–13.5: built-in TLS option, plain-HTTP photo-capture mode, setup-code first run, scheduled backups with retention, `catalog-admin restore` on a stopped instance, `doctor` checks (network filesystem, backups on data disk, non-HTTPS base URL, permissive data-dir mode).
- §4: CI builds amd64 + arm64 images and runs an install smoke test; tree adds `compose.dev.yaml`, workflows, `CONTRIBUTING.md`, `SECURITY.md`, `clients/agent-skill/`.
- New tickets: M0-10 (distribution/config contract, arm64 dependency proof), M1-12 (README dry run on a clean VM), M8-11 (publish images; install test by a non-maintainer). M1-01, M1-04, M1-11, M8-02, M8-06 extended accordingly. New ADR-0010.
- §1.3 non-goals: built-in ACME, subpath hosting, OIDC (all moved to post-MVP), telemetry (never).

**Agent management**
- New SC-13 (agent token sponsorship and default person) and SC-14 (dry run and review fallback); `REVIEW_REQUIRED` and `202` review-fallback added to the error contract (it was referenced in §7.3 but missing from §6.4); error envelope gains an agent-actionable `hint`.
- MCP moved earlier: read-only HTTP MCP and a draft agent skill in M2 (new M2-11, M2-12); M6 reworked to hardening, stdio bridge, write tools with `dry_run`/`review_fallback`, onboarding page with copy-paste snippets (M6-07), skill publication (M6-08) and a change feed (new M6-10).
- §12.2: added `catalog_get_reference_data`, `catalog_update_holding` and `catalog_query_activity` (spec scenario 10 needed an activity read tool), MCP resources, tool budget and `owned_formats_only` search semantics.
- §12.3: Streamable HTTP MCP with scoped bearer header is now the primary transport (Hermes supports `url` + `headers`); stdio bridge is the fallback; interop tests include an independent client.
- New §12.5 (agent skill in agentskills.io format; onboarding snippets) and §12.6 (reference Hermes integration: separate Unix user outside the `docker` group, no data-dir access, scope progression, chat-gateway caveat).
- Routes: `reference-data`, `agent-guide`, `intake/resolve-batch` (new M3-09), `changes`.

**Scanning and identifiers**
- Decoder no longer fixed to `@zxing/browser`; M0 compares native `BarcodeDetector` + self-hosted `zxing-wasm` against it (new ADR-0012); spike adds plain-HTTP photo capture and EAN-5 checks.
- New SC-12 (secure-context degradation) and SC-15 (978/979 classification, EAN-2/5 add-ons, mass-market cover UPC); identifier rules 9–10, `TRY_INSIDE_ISBN` warning, fixtures and device-matrix items added.

**Other**
- SC-09 and §1.1 updated: MCP Python SDK v2.x is the stable line (`MCPServer`, 2026-07-28 protocol revision with 2025-era client support).
- Risk register: five new risks (barcode library maintenance, HTTPS availability, install friction, arm64 deps, agent host Docker access); stop conditions add clean-host install.
- Post-MVP backlog: OIDC, subpath hosting, community templates, importer mappings, optional ACME, webhooks, additional media types.
- References: zxing-js maintenance notice, `barcode-detector`, Hermes MCP and skills docs.
