# M0 decisions brief (input to ADR-0001…0012)

Status: accepted by maintainer-delegated implementer, 2026-11-07. Each item below is a **locked
convention** for M1+. ADRs expand on rationale/alternatives; if an ADR and this brief disagree,
fix the ADR. The [MCP SDK ADR](ADR-0009-mcp-sdk-compatibility.md) and the
[barcode decoder ADR](ADR-0012-barcode-decoder-selection.md) record the relevant findings.

Maintainer decisions (2026-11-07): plain-HTTP degraded mode supported; change feed is P0;
music/games stay out of the model (Work types table-driven). GitHub owner:
`Elemental-Development-Engineering` (repo private until v1.0) → image
`ghcr.io/elemental-development-engineering/slipcase`.

## Tooling
- D1. Layout per implementation plan §4.1. Backend package `slipcase`; Python ≥3.12; `uv` + lock;
  Ruff; **mypy --strict** (chosen over Pyright); pytest. Frontend: React 19 + Vite + TS strict +
  Tailwind v4 + shadcn/ui (Radix) + React Router + TanStack Query; types/client generated with
  `openapi-typescript` + `openapi-fetch` from a checked-in `backend/openapi.json` snapshot; pnpm.
- D2. CLIs (`slipcase-admin` in server package, `slipcasectl` separate distribution in
  `clients/slipcasectl`) use stdlib `argparse`; `slipcasectl` depends only on `httpx` (+ `mcp`
  for the stdio bridge).

## Data conventions
- D3. IDs: UUIDv4, canonical lowercase 36-char text. `media_formats` keyed by stable `code`.
- D4. Timestamps stored UTC, serialized ISO 8601 with `Z`. Calendar dates (`started_on`,
  `acquired_on`, …) are ISO `YYYY-MM-DD`, optional, never invented.
- D5. Optimistic concurrency: integer `revision` starts at 1, +1 per committed update on
  Work/Release/Holding/ActivitySession/Location/DigitalProvider/Proposal. PATCH requires
  `If-Match: "<revision>"` **or** body `expected_revision`; missing → `428 PRECONDITION_REQUIRED`;
  stale → `409 REVISION_CONFLICT` with `details.current_revision` and `details.current`.
- D6. Money: `purchase_amount_minor` integer + ISO 4217 `currency_code`.
- D7. Deletion: `ON DELETE RESTRICT` on catalog relationships. Holdings are retired via
  `status` (`OWNED`, `NO_LONGER_OWNED`, `LOST`), not deleted. Work/Release deletion only via
  explicit merge/retire services (M2-09+), never cascading.
- D8. Metadata state enum for Work and Release: `VERIFIED`, `PROVISIONAL`, `NEEDS_VERIFICATION`
  (UI: Known / Provisional / Needs verification). Confidence categories:
  `EXACT_IDENTIFIER`, `PROBABLE_WORK`, `TITLE_ONLY`, `UNVERIFIED_RELEASE`.
- D9. Identifiers & images: nullable owner FKs + `CHECK` exactly one non-null (plan §5.1).
  Identifiers indexed on `(scheme, normalized_value)` and on `match_key` (zero-padded GTIN-14 for
  valid GTIN-family/ISBN codes, else NULL). Unique only per owner: `(owner, scheme,
  normalized_value)`, plus partial `UNIQUE (release_id, match_key)` (the same GTIN cannot be
  attached twice to one Release under different schemes); never globally.
  Local barcode lookup is `match_key = ?`; provider/custom lookup is `(scheme, normalized_value)`.
- D10. Search: FTS5 table `search_index` (one document per Work: titles, creators, series,
  release names, identifiers' normalized values) **maintained by the service layer inside the
  same write transaction** (not SQL triggers), plus `slipcase-admin reindex` to rebuild from
  canonical rows. Structured filters in SQL.

## SQLite runtime
- D11. DB at `$DATA_DIR/db/catalog.sqlite3`. Every connection: `foreign_keys=ON`,
  `journal_mode=WAL`, `busy_timeout=5000`, `synchronous=NORMAL`. Write transactions use
  `BEGIN IMMEDIATE` (SQLAlchemy connect/begin event hooks). No provider/network calls inside a
  transaction. One Uvicorn worker; one in-process job runner.
- D12. Alembic owns schema; `/readyz` returns 503 `SCHEMA_NOT_READY` unless DB is at head.
  App applies migrations on startup only when `AUTO_MIGRATE=true` (default true) after taking a
  pre-migration snapshot via the SQLite backup API when the DB is non-empty.

## API conventions
- D13. Prefix `/api/v1`. `GET /api/v1/version` → `{app_version, api_version: "1", schema_revision}`.
- D14. Pagination: **offset/limit** for entity lists and search (`limit` default 50, max 200;
  response `{items, total, limit, offset}`; stable sort with `id` tiebreaker). The change feed
  (`/api/v1/changes`) alone uses an opaque `cursor` (monotonic audit sequence).
- D15. Error envelope `{ "error": {code, message, details, hint, request_id} }`; codes per plan
  §6.4 plus `428 PRECONDITION_REQUIRED`, `403 CSRF_FAILED`, `409 SETUP_ALREADY_COMPLETE`,
  `404 MCP_DISABLED`, `409 IDEMPOTENCY_IN_PROGRESS` (reserved; see D17). Write schemas reject
  unknown fields (`extra="forbid"`).
- D16. Request IDs: accept `X-Request-ID` (≤64 chars `[A-Za-z0-9._-]`) else generate; echo in
  response header and error envelope; include in logs and audit.
- D17. Idempotency: `Idempotency-Key` header (1–200 visible ASCII). Scope = (actor_kind,
  actor_id, operation, key). Fingerprint = SHA-256 of canonical JSON of (method, route template,
  path params, body, mutation-relevant query params excluding `dry_run`). The check, the mutation
  and the idempotency record insert happen in **one `BEGIN IMMEDIATE` transaction**, so SQLite's
  writer lock serializes concurrent retries; the second sees the stored record and replays the
  stored status+body. Same key + different fingerprint → `409 IDEMPOTENCY_MISMATCH`. Records kept
  ≥ 7 days. Dry-runs neither read-consume nor write records. Pipeline order (ADR-0003 §2):
  authenticate → authorise → idempotency lookup (replay or 409) → revision precondition →
  domain invariants (validate and stage writes) → ReviewPolicy (if review is required: roll back
  the staged writes, then 403 or file the proposal and 202) → audit → FTS → idempotency record
  insert → commit. A proposal is never filed for an invalid change; a replay never re-evaluates
  revision or review policy and never files a second proposal.
- D18. Dry run: `?dry_run=true` (MCP `dry_run`, CLI `--dry-run`). Implementation: run the full
  domain command inside the write transaction, then **roll back**; skip audit and idempotency.
  Response identical in shape plus `"dry_run": true`; generated IDs are not reserved. A dry run
  never writes to the filesystem (images validated in memory/temp then discarded; backups only
  report what would be done; ADR-0007).
- D19. Review policy: domain-level `ReviewPolicy.evaluate(command, actor)` returning
  `requires_review` + reasons, evaluated **after** domain invariants pass (D17 order), so invalid
  changes fail with their own error and dry runs report invariant errors before
  `requires_review`. If review is required the staged writes are rolled back. Default response `403 REVIEW_REQUIRED` with `details.proposal`;
  `?review_fallback=proposal` (requires `proposals:write`) files it and returns `202 {proposal_id}`;
  operations are validated as the submitter at filing and re-validated under the reviewer's
  permissions at approval (ADR-0006 §6). M1 ships the hook with
  humans never requiring review; full policy lands in M6.
- D20. Composite create `POST /api/v1/catalog-entries`: discriminated unions
  `work: {mode:"new", …} | {mode:"existing", work_id}`,
  `release: {mode:"new", …} | {mode:"existing", release_id}` (existing release ⇒ work must be
  `existing` with a matching content link or omitted), optional `holding`. Later intake commit
  reuses the same domain transaction.

## Identity & security
- D21. Roles `admin`, `editor`, `viewer`; `editor` may carry `can_review` (grants
  `proposals:approve`). Role capability sets: viewer = {catalog:read, activity:read,
  activity:write (own/granted profiles only)}; editor = viewer ∪ {catalog:write, images:write,
  proposals:write}; admin = all scopes incl. `proposals:approve`, `admin`. Profile access via
  `user_person_access` (view|edit); admin implicitly edits all profiles.
- D22. Human sessions: server-side `user_sessions` table (store SHA-256 of session id), cookie
  `slipcase_session` (HttpOnly, SameSite=Lax, `Secure` when the request is HTTPS or effective base URL is
  https), idle expiry 30 days sliding, absolute 90 days. Password hashing Argon2id
  (argon2-cffi defaults, rehash-on-login when params change). Login throttling: 5 failures per
  username+client IP per 15 min → `429 RATE_LIMITED`.
- D23. CSRF: synchronizer token stored on the session, returned by `POST /auth/login` and
  `GET /auth/me`; cookie-authenticated unsafe methods require matching `X-CSRF-Token`, else
  `403 CSRF_FAILED`. Requests with `Authorization: Bearer` are token-authenticated (cookies
  ignored) and CSRF-exempt. Defence in depth (security.md §4.3): the origin is matched on
  scheme+host+port against the allowlisted origins (base-URL scheme and port; loopback any port;
  host-only against the `Host` header while no base URL is configured, D28);
  `Origin: null` is rejected on state-changing requests; with no `Origin`, `Referer` is checked
  instead, and if both are absent the request is rejected. Bearer requests are CSRF-exempt, but
  `/mcp` still rejects a present foreign `Origin` (`403 CSRF_FAILED`).
- D24. Agent tokens: `slp_<12-char public id>_<43-char urlsafe secret>` (32 random bytes).
  Store public id + SHA-256(secret) (high-entropy secret → fast hash OK), compare in constant
  time. Fields per spec §4.3. Effective scopes = token scopes ∩ sponsor role capabilities;
  profile grants ⊆ sponsor's profile access; `default_person_id` must be within grants.
  Revoked / expired / sponsor disabled → `401 UNAUTHENTICATED` with `details.reason`.
  Token shown once at creation. `last_used_at` updated at most once per minute.
- D25. Actor labels: `user:<username>`, `agent:<name>`, `system:<job-type>`. Audit stores
  actor_kind, actor_id, actor_label, sponsor_user_id (agents), request_id, proposal_id.
- D26. First run: while `users` is empty, the app generates a one-time setup code
  `XXXX-XXXX-XXXX` (Crockford base32, 60 bits) **per boot**, keeps only its hash in memory and
  prints it to the log. `POST /api/v1/setup`
  `{setup_code, username, password, display_name, base_url?, confirm_origin_change?}` creates the
  admin + linked person (and stores `base_url` when none is configured, D28); constant-time
  compare; throttled; afterwards `409 SETUP_ALREADY_COMPLETE`. `slipcase-admin create-admin
  [--base-url URL]` is the alternative; `slipcase-admin set-base-url URL` is the recovery path.
- D27. Generated secrets (session/CSRF signing key if needed) under `$DATA_DIR/secrets/`
  mode 0600, excluded from exports/backups.

## Configuration (ADR-0010)
- D28. Env vars (unprefixed, as plan §13.1): `BASE_URL`, `PORT` (8080), `TZ` (UTC),
  `DATA_DIR` (/data), `BACKUP_DIR` (/backups), `TLS_CERT_FILE`/`TLS_KEY_FILE`,
  `TRUSTED_PROXIES`, `ALLOWED_HOSTS` (optional extra hosts), `MCP_ENABLED` (false),
  `AI_ENABLED` (false), `TMDB_API_KEY`, `OPENLIBRARY_CONTACT`,
  `BACKUP_SCHEDULE` (daily) / `BACKUP_RETENTION` (7), `LOG_LEVEL` (info), `AUTO_MIGRATE` (true).
  Proven in spike: arbitrary `user:` UID, read-only root, `/tmp` tmpfs.
  **Host allowlist** is enforced by our own `HostOriginMiddleware` on every route, `/mcp`
  included, against a **runtime** set = `ALLOWED_HOSTS` (if set) ∪ host of the effective base URL
  (`BASE_URL` env, else `app_settings.base_url`) ∪ loopback (`localhost`, `127.0.0.1`, `[::1]`,
  any port). A `base_url` change in Settings takes effect immediately. `/healthz` and `/readyz`
  are **always** exempt from the Host allowlist. **First-run exemption: until a base URL is
  configured** (`BASE_URL` env or `app_settings.base_url`), the Host check is not enforced, so the
  wizard (and the UI after `create-admin` without `--base-url`) is reachable through a proxy
  hostname or LAN IP. The unauthenticated routes reachable then are read-only/non-sensitive
  (SPA shell, version, setup status, health) or secret-guarded (setup code, login); while the
  exemption lasts, Origin checks compare the Origin's host with the `Host` header's host only
  (scheme/port not compared, since a proxy may terminate TLS). Setup (or, failing that, the first
  non-loopback admin browser login) stores `base_url` per ADR-0010 "Base URL derivation"
  (validated `Origin`, never loopback; explicit value overrides), which ends the exemption. Without it the UI shows a Settings banner and `doctor`
  warns. Setting `base_url` (setup or Settings) to an origin other than the request's reference origin
  (validated `Origin`, else `Referer`; skipped for non-browser clients) →
  `422 VALIDATION_FAILED` (`base_url_origin_mismatch`) unless `confirm_origin_change: true`.
  Recovery: `slipcase-admin set-base-url URL`, or the `BASE_URL` env var (env wins; restart).
  Set `TRUSTED_PROXIES` for every proxy profile (client IPs for throttling/logs; HTTPS detection
  when the effective base URL is not https).
- D29. Built-in TLS: when both `TLS_CERT_FILE` and `TLS_KEY_FILE` are set, Uvicorn serves HTTPS
  on `PORT` (proven in spike). App never obtains certificates itself.

## MCP (ADR-0009)
- D30. `mcp` 2.3.x pinned. `MCPServer` mounted at `/mcp`; the mount wrapper serves `/mcp`
  without the Starlette 307 slash redirect. Our ASGI bearer gate authenticates before the SDK;
  each tool re-resolves the actor from `ctx.headers` (no contextvars). Host/Origin enforcement on
  `/mcp` is done by our `HostOriginMiddleware` (D28); the SDK's `TransportSecuritySettings`
  DNS-rebinding protection is **disabled**, so there is no stale second copy of the allowlist. Use
  `stateless_http=True, json_response=True` (no server-side MCP session state; per-request auth);
  revisit only if a needed client requires server-initiated streams. `/mcp` accepts only `POST`;
  the mount wrapper answers other methods with `405 METHOD_NOT_ALLOWED` (`Allow: POST`) before the
  SDK. `MCP_ENABLED=false` ⇒ `/mcp` returns `404 MCP_DISABLED`. Tool names `catalog_*`; resources
  `slipcase://…`.

## Scanner (ADR-0012)
- D31. Decoder: native `BarcodeDetector` first, else `barcode-detector` ponyfill over self-hosted `zxing-wasm` (ADR-0012). Server classifier is authoritative over client `symbology` (UPC-A may arrive as 0-prefixed EAN-13; UPC-E as 8 or 13 digits).
