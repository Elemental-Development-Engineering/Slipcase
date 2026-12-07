# Accession — HTTP API contract (M0-03)

Status: accepted 2026-11-07 (M1) and extended in every milestone through M8 (§15 is M8).
Sources: spec §7, plan §6, brief D13–D25.

**Source of truth.** From M1 on, the OpenAPI snapshot `backend/openapi.json`, generated from the
FastAPI/Pydantic code and checked for drift in CI (`make api-schema`), is the machine-readable
contract. The TypeScript client and the `accessionctl` models are generated from it. This document
explains the semantics and must be kept consistent with the snapshot. When they disagree, the
snapshot is fixed or this document is corrected in the same PR. Domain types and enums are defined
in `docs/domain-model.md`. Authorization rules are in `docs/security.md`.

## 1. Conventions

| Topic | Rule | Ref |
|---|---|---|
| Base | `/api/v1`, JSON (UTF-8). Health routes sit at the root. MCP is at `/mcp`. | D13 |
| Version | `GET /api/v1/version` returns `{app_version, api_version: "1", schema_revision}`. Within v1, changes are additive only (new optional fields, routes or enum values documented as open). Breaking changes go to `/api/v2`. | D13 |
| IDs | UUIDv4 strings, lowercase. Format codes are stable strings. | D3 |
| Time | Timestamps are UTC ISO 8601 with `Z`. Dates are `YYYY-MM-DD`. A date is never filled in by the server. | D4 |
| Enums | Domain enums are UPPER_SNAKE. Roles and scopes are lowercase. | domain-model §3 |
| Writes | Write schemas reject unknown fields with `422 VALIDATION_FAILED` (`extra="forbid"`). On mutating routes, unknown **query** parameters are also rejected, so a typo such as `dryrun=true` cannot turn into a real write. Booleans in query strings accept only `true` or `false`. | D15 |
| PATCH | JSON merge-patch semantics. An absent field is unchanged, `null` clears a nullable field, and arrays replace the whole set. Accepts `application/json` or `application/merge-patch+json`. | |
| Concurrency | Mutable resources carry `revision`. PATCH requires `If-Match: "<revision>"` or body `expected_revision`, otherwise `428 PRECONDITION_REQUIRED`. A stale value gives `409 REVISION_CONFLICT`. If the header and the body value are both present and differ, the result is `422`. A GET of a single resource returns `ETag: "<revision>"`. | D5 |
| Idempotency | Every mutating route accepts `Idempotency-Key` (§5), except setup, login, logout and routes whose response contains a secret. | D17 |
| Dry run | `?dry_run=true` on every mutating domain route (§6). | D18 |
| Review | `ReviewPolicy` may require review: `403 REVIEW_REQUIRED`, or `202` with `?review_fallback=proposal` (§6). | D19 |
| Pagination | `limit` and `offset` (§4). Only the change feed uses a cursor. | D14 |
| Errors | One envelope (§3). | D15 |
| Request IDs | `X-Request-ID` is accepted or generated, then echoed in the response, the error body, the logs and the audit trail. | D16 |
| Deep links | Resources include `ui_url`. It is absolute when `base_url` is configured, otherwise a root-relative path. | plan §12.1 |
| Body limits | JSON bodies are limited to 1 MiB (`413 REQUEST_TOO_LARGE`). Image uploads are limited to 15 MB (`413 UPLOAD_TOO_LARGE`). Every `413` is sent with `Connection: close` (M8-05), so the server drops the connection rather than reading the rest of the body. | |
| Caching | `/api/*` responses carry `Cache-Control: no-store`. Image variants are cacheable privately (`private, max-age=31536000, immutable`, with content-addressed URLs). | |
| CORS | None. The server never emits `Access-Control-Allow-*`. | security.md |

### 1.1 Headers

| Header | Direction | Rules |
|---|---|---|
| `Authorization: Bearer acc_<public>_<secret>` | request | Agent token (D24). When present, cookies are ignored and the request is exempt from CSRF (D23). A token is accepted only in this header. A query parameter named `access_token` or `token` is rejected with `422 VALIDATION_FAILED`. |
| `Cookie: __Host-accession_session=…` / `accession_session=…` | request | Human session (D22). Set as `__Host-accession_session` (with `Secure`) over HTTPS and as `accession_session` over plain HTTP; when both are sent the `__Host-` one is used (ADR-0014). |
| `X-CSRF-Token` | request | Required on cookie-authenticated `POST/PUT/PATCH/DELETE`. A missing or mismatched token gives `403 CSRF_FAILED` (D23). |
| `Idempotency-Key` | request | 1–200 visible ASCII characters (`[\x21-\x7E]`) (D17). |
| `If-Match` | request | `"<revision>"`. A quoted integer. Weak validators are rejected. |
| `X-Request-ID` | both | ≤64 characters of `[A-Za-z0-9._-]`. An invalid value is replaced by a generated one. |
| `ETag` | response | `"<revision>"` on GETs of single revisioned resources. |
| `Idempotent-Replayed: true` | response | Present when the body is a replay of a stored result. |
| `Retry-After` | response | Seconds. Sent with `429` and `503`. |
| `Location` | response | On `201`, the URL of the created primary resource. |
| `WWW-Authenticate: Bearer` | response | On `401` from bearer-authenticated paths and `/mcp`. |

## 2. Authentication summary

| Actor | Credential | CSRF | Label (D25) |
|---|---|---|---|
| Human | session cookie (`__Host-accession_session` over HTTPS, `accession_session` over HTTP) from `POST /auth/login` or `POST /setup` | required on unsafe methods | `user:<username>` |
| Agent | Bearer token | exempt | `agent:<name>` (sponsor recorded) |
| Job | internal; carries the initiating actor | n/a | `system:<job-type>` |

Effective permissions follow D21 and D24 and are listed in security.md §3. A route marked
"scope X" requires the effective capability X. For humans that comes from the role. For agents
it is token scopes ∩ sponsor capabilities. Profile-bound routes also need a `view` or `edit` grant
on the person.

## 3. Errors

```json
{
  "error": {
    "code": "REVISION_CONFLICT",
    "message": "Holding was modified by another actor.",
    "details": { "current_revision": 4, "current": { "id": "…", "revision": 4, "status": "OWNED" } },
    "hint": "GET the resource, reapply your change, and retry with If-Match: \"4\".",
    "request_id": "req_7f3a9c"
  }
}
```

- `message` is for humans. `hint` is a short, stable, agent-actionable next step. `details` is
  code-specific (table below).
- `VALIDATION_FAILED` details: `{"errors": [{"loc": ["body","holding","ownership_kind"], "code": "ownership_kind_incompatible_with_formats", "message": "…"}]}`.
  Field codes are stable snake_case strings. They cover Pydantic errors and domain invariants
  (domain-model §5).
- Errors never echo secrets, tokens, passwords or raw provider payloads.

| HTTP | Code | When / client behaviour | `details` |
|---|---|---|---|
| 400 | `INVALID_IDENTIFIER` | The check digit is wrong or normalisation is unsupported. When only the check digit is wrong, the client may resubmit with `accept_invalid: true` (a body field of the identifier input, §8.16) to store a flagged `CUSTOM` identifier on a Release (not available for unsupported normalisation). A malformed provider ID (M2) comes with warning `MALFORMED_PROVIDER_ID`. | `scheme_guess`, `raw`, `expected_check_digit?`, `warnings[]` (classifier codes, §3.1); M2: `loc` (where the value was sent) and `declared_scheme` (§8.16) |
| 400 | `HOST_NOT_ALLOWED` | The `Host` header is not in the runtime allowlist: `ALLOWED_HOSTS` ∪ Settings → Other addresses (`app_settings.allowed_hosts`) ∪ host of the effective base URL (`BASE_URL` env, else `app_settings.base_url`) ∪ every valid `HTTPS_HOSTS` entry ∪ loopback ∪ any private IP literal (RFC 1918, CGNAT `100.64/10`, link-local, IPv6 ULA; strict parsing), all on any port. Our `HostOriginMiddleware` runs before routing on every route, including `/mcp`. `/healthz` and `/readyz` are always exempt. A browser navigation (`GET`/`HEAD` whose `Accept` lists `text/html`) gets a small static `text/html` page with the same status instead of this JSON body; the page names neither the host nor the allowlist. The `hint` points to Settings → Other addresses (and `accession-admin hosts add`). **First-run exemption:** until the first account exists, while no base URL is configured (`BASE_URL` env or `app_settings.base_url`), the check is not enforced at all, and Origin checks compare only the Origin's host with the `Host` header (security.md §4.3, §5). | `host` |
| 401 | `UNAUTHENTICATED` | The credential is missing, invalid, expired or revoked, the sponsor is disabled, the login failed, or the setup code is wrong. | `reason`: `missing` · `invalid` · `expired` · `revoked` · `sponsor_disabled` · `user_disabled` · `session_expired` · `invalid_credentials` · `invalid_setup_code` |
| 403 | `INSUFFICIENT_SCOPE` | The caller is authenticated but lacks the capability. There is never a fallback to admin. | `required_scope`, `effective_scopes` |
| 403 | `PROFILE_FORBIDDEN` | No `view` or `edit` grant on the person. | `person_id`, `required_permission` |
| 403 | `CSRF_FAILED` | A cookie-authenticated unsafe request without a matching `X-CSRF-Token`, or whose origin fails the check in security.md §4.3: once a base URL is configured the origin must be loopback, the base-URL origin, or the origin the browser addressed (same host and port as the `Host` header; a `Host` without a port means the scheme's default; plain `http` is refused on a request the server knows is HTTPS); `Origin: null`, or neither `Origin` nor `Referer` on a cookie request, also fail. Bearer requests are exempt, except that `/mcp` rejects a *present* foreign `Origin` with this code. | `reason`: `missing_token` · `mismatch` · `origin` |
| 403 | `REVIEW_REQUIRED` | Policy requires review (§6.2, §13.2). | `reasons[]`, `proposal` (a ready-to-submit `ProposalCreate`, or `null` when the command cannot be proposed, §13.1 P3) |
| 403 | `SELF_APPROVAL_FORBIDDEN` (M6) | The reviewer is the submitter, on approve (without admin `break_glass`) or reject (§13.1 P9). | `proposal_id` |
| 403 | `HUMAN_REQUIRED` (M7) | The route needs a person signed in; an agent token cannot make the choice (`POST /ai/analyses`, §14.1 I4). | `actor_kind` |
| 404 | `NOT_FOUND` | Unknown route or resource, or a resource not visible to the actor. | `resource_type?`, `id?` |
| 404 | `MCP_DISABLED` | `/mcp` while `MCP_ENABLED=false` (D30). | — |
| 405 | `METHOD_NOT_ALLOWED` | The method is not supported on the route (for `/mcp`, anything but `POST`). Sent with an `Allow` header. | `allowed[]` |
| 409 | `REVISION_CONFLICT` | `If-Match` or `expected_revision` is stale (D5). | `current_revision`, `current` |
| 409 | `IDEMPOTENCY_MISMATCH` | The same key was used with a different fingerprint (D17). | `original_request_id` |
| 409 | `IDEMPOTENCY_IN_PROGRESS` | Reserved and not emitted while D17's single-transaction design holds. | — |
| 409 | `POSSIBLE_DUPLICATE` | A new Release's identifiers exactly match an existing Release (M2+; `CUSTOM` values never count; §8.13). Resend with `acknowledge_duplicates: true` or use `release: {mode: "existing"}`. | `matches[]` (`release_id`, `work_ids`, `scheme`, `normalized_value`, `owned_count`) |
| 409 | `SETUP_ALREADY_COMPLETE` | `POST /setup` after a user exists (D26). | — |
| 409 | `ACTIVE_SESSION_EXISTS` (M5) | `POST /activity-sessions`, for any requested state, while the person already has an open (non-terminal) session on that Work (INV-31, §12.1 A7). Resend with `complete_open: true` and a terminal state to finish or end that session in the same request (A25; or PATCH it), or with `alongside_open: true` to record a separate past session. | `session_id`, `state`, `revision`, `person_id`, `work_id` |
| 409 | `CANDIDATE_NOT_OPEN` (M4) | Accept, decline or commit from a metadata candidate that is not `OPEN` (§11.1). | `candidate_id`, `status` |
| 409 | `PROPOSAL_NOT_PENDING` (M6) | Approve, reject or withdraw on a proposal that is not pending. | `status` |
| 409 | `PROPOSAL_SUBMITTER_INACTIVE` (M6) | Approve on a proposal whose submitter is no longer active (agent token revoked or expired, sponsor disabled, or human submitter disabled). The proposal stays `PENDING`; the reviewer may reject it. | `proposal_id`, `reason`: `revoked` · `expired` · `sponsor_disabled` · `user_disabled` |
| 413 | `REQUEST_TOO_LARGE` | The JSON body is over 1 MiB (`/mcp` included, declared or streamed). | `limit_bytes` |
| 413 | `UPLOAD_TOO_LARGE` (M4) | The image is over the limit. | `limit_bytes` |
| 415 | `UNSUPPORTED_MEDIA_TYPE` | Wrong `Content-Type`, or an image type that is not accepted. | `accepted[]` |
| 422 | `VALIDATION_FAILED` | Schema or domain invariant violation. | `errors[]` |
| 428 | `PRECONDITION_REQUIRED` | PATCH without `If-Match` or `expected_revision` (D5). | `current_revision` |
| 429 | `RATE_LIMITED` | Login, setup, lookup, upload or provider-relay limits; `/mcp` requests over 300 per token per minute (M6-01). | `retry_after_seconds` |
| 500 | `INTERNAL_ERROR` | Unexpected failure. The transaction was rolled back. | — |
| 503 | `PROVIDER_UNAVAILABLE` (M4) | A route that needs a metadata provider found none enabled, or every provider asked failed (§11.2, §11.4). Local and manual paths stay usable. Sent with `Retry-After` when upstream gave one. | `reason`: `none_enabled` · `all_failed` · `invalid_credentials` (every provider asked refused its API key: fix the key, retrying cannot help; no `Retry-After`); `failures[]` (`{provider, reason, retry_after_seconds?}`) |
| 503 | `AI_UNAVAILABLE` (M7) | `POST /ai/analyses` while AI-assisted intake is not usable (§14.1 I16). Manual entry and every other route are unaffected. | `reason`: `disabled` · `not_configured` · `key_file_unreadable` |
| 503 | `SCHEMA_NOT_READY` | The DB is not at the Alembic head (D12). | `current`, `head` |
| 503 | `STORAGE_UNAVAILABLE` | `/data` is not writable (`/readyz`, writes). M8-08: a write that finds the volume full (`ENOSPC` on an image file, `SQLITE_FULL` in the database) gets this code with `reason: disk_full` and `Retry-After: 60`; nothing was kept, so retry with the same `Idempotency-Key` once space is freed (docs/resilience.md). A write that waited the full 5 s `busy_timeout` for the SQLite writer lock gets it with `reason: database_busy` and `Retry-After: 1`; the transaction rolled back and no idempotency record was stored, so retry with the same key. MCP tools return the same body as a tool error. | `path`; or `reason: disk_full` / `database_busy` (no path) |
| 503 | `MAINTENANCE_IN_PROGRESS` (M8) | The backup gate is holding writes (ADR-0007). | `retry_after_seconds` |

`202 Accepted` is the success status for review fallback. It is not an error.

### 3.1 Warnings

Harmless ambiguity is reported, not raised. Every mutation response and every resolve result
carries `warnings: [{code, message, details}]`, which is an empty array when there is nothing to
report.

| Warning | Meaning |
|---|---|
| `POSSIBLE_DUPLICATE_WORK` | A new Work's type and normalised title match existing Works. `details.work_ids` |
| `ALREADY_OWNED` | The Release already has `OWNED` holdings. `details.owned_count` |
| `FORMAT_NOT_VERIFIED` | The Release has no formats or is not VERIFIED. |
| `COVERAGE_UNVERIFIED` | TV content has unverified or `UNKNOWN` seasons. |
| `TRY_INSIDE_ISBN` | A UPC scanned in a `BOOK` context did not resolve (plan §5.3 rule 10). |
| `PROVIDER_UNAVAILABLE` | A provider failed or was skipped. The local result (and other providers' candidates) stands. `details`: `provider`, `reason` (`provider_unavailable` · `provider_rate_limited` · `timeout` · `provider_error` · `invalid_credentials`: the provider answered `401` to a request that carried its API key, so it refused that key; never cached, so a corrected key works at once. Any other `401`/`403`, e.g. Open Library, which takes no key, behind a CDN block, is `provider_unavailable` like a `5xx`: a cooldown, a short error cache, and the lookup job retries), `retry_after_seconds?` |
| `PROVIDERS_OFF` | A resolve found no local Release and no metadata provider could answer: `details.reason` is `none_enabled` (no provider is enabled) or `offline` (`PROVIDERS_OFFLINE=true` and the cache had no answer). Never sent when a provider was enabled and simply had no match, nor with a local match. |
| `AI_VALUE_DOWNGRADED_VERIFIED` | An accept (§11.3) took an AI-inferred value into a `VERIFIED` Work or Release, which is now `NEEDS_VERIFICATION` (§14.1 I22). `details.entity`: `work` or `release` |

M2 adds `IDENTIFIER_SCHEME_RECLASSIFIED`, `IDENTIFIER_STORED_AS_CUSTOM`, `IDENTIFIER_ALREADY_ATTACHED`, `IDENTIFIER_COLLISION`, `SERIES_CREATED` and `MALFORMED_PROVIDER_ID` (the last only inside a `400 INVALID_IDENTIFIER`), with their `details` in §8.11.

Identifier classifier warnings (`accession.domain.identifiers`, `WARN_*`) appear in resolve
results and in mutation responses that attach identifiers. Those marked † come with an
`UNSUPPORTED` classification, so they arrive in `details.warnings` of a `400 INVALID_IDENTIFIER`
rather than on a success:

| Warning | Meaning |
|---|---|
| `AMBIGUOUS_ADDON` | A valid main code was followed by a separate 2- or 5-digit token, and the concatenation is also a valid code. The token was treated as an add-on (evidence only). |
| `AMBIGUOUS_8_DIGIT` | An 8-digit code is valid both as EAN-8 and as UPC-E, and its symbology (if any) names neither. It is stored as EAN-8, but resolve, lookup, search's `identifier=` filter and the duplicate checks match either reading (domain-model §6). |
| `ADDON_SYMBOLOGY_UNSUPPORTED` † | The client declared an add-on symbology (e.g. `UPC-A+2`). Send the main code in `raw_code` and the add-on in `addon`. |
| `POSSIBLE_ADDON_UNCONFIRMED` † | A 15- or 18-digit input looks like a main code with an unseparated add-on, but nothing confirmed one. Rescan, or enter the main code alone. |
| `UPC_A_AS_EAN13` | A 13-digit EAN starting with `0` was canonicalised to its 12-digit UPC-A. |
| `UPCE_EXPANDED_INPUT` | The decoder reported UPC-E but delivered the expanded 12/13 digits. |
| `SYMBOLOGY_MISMATCH` | The reported symbology (for example EAN-8 versus UPC-E) fails its check digit while the other reading passes. The digits decide. |
| `GTIN14_VARIABLE_MEASURE` † | A GTIN-14 with indicator `9` (variable-measure trade item), which is not a catalog identifier. |
| `BOOK_HINT_NON_ISBN` | `media_hint` is `BOOK`, but the code is not an ISBN. |
| `ISBN_WITH_VIDEO_HINT` | `media_hint` is `FILM` or `TV_SERIES`, but the code is an ISBN. |
| `ADDON_ONLY_SCAN` † | Only a 2- or 5-digit add-on symbol was read, with no main code. Rescan the main barcode. |

The classifier's input-rejection codes (`EMPTY_INPUT`, `UNRECOGNIZED_CHARACTERS`,
`UNSUPPORTED_LENGTH`, `UPCE_UNSUPPORTED_NUMBER_SYSTEM`,
`X_ONLY_VALID_AS_ISBN10_CHECK_DIGIT`) accompany a `400 INVALID_IDENTIFIER` rather than a
success.

## 4. Pagination and sorting

Requests take `?limit=50&offset=0`. The default `limit` is 50 and the maximum is 200
(`limit>200` gives `422`). `offset` must be ≥0. Responses:

```json
{ "items": [ … ], "total": 137, "limit": 50, "offset": 50 }
```

Sorts are deterministic and always end in an `id` tiebreaker. Each list documents its `sort`
values (prefix `-` for descending). `total` is exact. The change feed (M6) instead uses
`?cursor=<opaque>&limit=` and returns `{items, next_cursor, has_more}`. The cursor encodes
`audit_events.seq`.

## 5. Idempotency (D17)

- **Scope**: (actor_kind, actor_id, operation, key), where operation is `"<METHOD> <route template>"`.
  An MCP write tool uses the operation of the REST route it mirrors, together with the tool's
  `idempotency_key` argument.
- **Fingerprint**: SHA-256 of canonical JSON (sorted keys, no insignificant whitespace) of
  `{method, route, path_params, body, query}`. `query` holds only the mutation-relevant parameters
  (`review_fallback`, …), never `dry_run`. (`accept_invalid` is a body field from M2, §8.16, so it is covered by `body`.)
- **Flow**: in one `BEGIN IMMEDIATE` transaction, look up the record, then perform the mutation,
  then insert the record. A retry with the same key and fingerprint replays the stored
  status and body with `Idempotent-Replayed: true`. This includes a replayed `202` proposal
  result. The same key with a different fingerprint gives `409 IDEMPOTENCY_MISMATCH`.
- **Pipeline notes** (ADR-0003 "Pipeline notes"): ReviewPolicy reads the pre-change state; staged steps never touch the filesystem; the `202` path does not update `search_index`.
- **Pipeline order** (ADR-0003 §2): authenticate → authorise (scopes and profile grants) →
  **idempotency lookup** (replay the stored result, or `409 IDEMPOTENCY_MISMATCH`) → revision
  precondition (`428`/`409 REVISION_CONFLICT`) → **domain invariants** (`422`; validate and stage
  the canonical writes) → **`ReviewPolicy`** (if review is required, the staged writes are rolled
  back, then `403 REVIEW_REQUIRED`, or the proposal is filed and `202` returned) → audit →
  `search_index` update → idempotency record insert → commit. A proposal is therefore never filed
  for an invalid change. A replay never re-evaluates the revision precondition or the review policy,
  and never files a second proposal: a retry of a request that returned `202` replays that `202`
  with the original `proposal_id`, even if the target's revision has since moved.
- **Only committed outcomes are stored.** Errors (4xx/5xx) leave no record, so a corrected retry
  with the same key is evaluated afresh. Records are kept for ≥7 days, and only the SHA-256 of the
  key is stored.
- **Not accepted on** `POST /setup`, `POST /auth/login`, `POST /auth/logout`,
  `POST /agent-tokens` and `POST /agent-tokens/{id}/rotate`. Their responses contain session or
  token secrets, which must never be persisted for replay. Sending the header to these routes
  gives `422 VALIDATION_FAILED` (`idempotency_not_supported`).
- Dry runs neither read nor write records. The key is not consumed.

## 6. Dry run and review

### 6.1 Dry run (D18, SC-14)

`?dry_run=true` runs authentication, authorization, schema and domain validation, duplicate checks
and then `ReviewPolicy` (in the §5 pipeline order) inside the write transaction, then **rolls
back**. Nothing is audited and the
idempotency record is not touched. The response status is **200**, because nothing was created.
The body has the same shape as the real response, plus:

```json
{ "dry_run": true, "requires_review": false, "review": null, "warnings": [] }
```

A dry run **never writes to the filesystem** (ADR-0007). An image upload is validated and decoded
in memory or in a temp file that is discarded before the response; no master, variant or job is
created. A backup dry run only reports what would be done (destination, estimated size, file
counts) and creates no archive, snapshot or gate.

IDs in a dry-run body are not reserved, and the real call generates new ones. Errors during a dry
run are returned exactly as the real call would return them, except `REVIEW_REQUIRED`. Because
invariants run before the review policy, an invalid change returns its `422` (or other error), not
`requires_review`. For a valid dry run that would need review, the response is 200 with `"requires_review": true,
"review": {"reasons": [...], "proposal": {...}}`. Real (non-dry-run) responses omit `dry_run`,
`requires_review` and `review`.

### 6.2 Review required and fallback (D19, SC-14)

M1 ships the hook, and no command requires review yet. From M6, agent commands listed in ADR-0006
require it (the matrix is §13.2). The policy is evaluated only after the command has passed its domain invariants
(§5); its staged writes are then rolled back, so neither response below changes canonical rows,
and no proposal is ever filed for an invalid change. Default response:

```http
HTTP/1.1 403 Forbidden
X-Request-ID: req_91b2

{ "error": {
    "code": "REVIEW_REQUIRED",
    "message": "This change needs human review.",
    "details": {
      "reasons": ["UNVERIFIED_RELEASE_MAPPING"],
      "proposal": {
        "rationale": null,
        "confidence_category": "PROBABLE_WORK",
        "evidence": {"identifiers": [{"scheme": "UPC_A", "value": "099999000085"}]},
        "operations": [
          {"command": "CreateCatalogEntry", "target_entity_type": null, "target_id": null,
           "expected_revision": null, "payload": { "work": {"mode": "existing", "work_id": "…"},
           "release": {"mode": "new", "display_name": "DVD", "metadata_state": "VERIFIED"},
           "holding": {"ownership_kind": "PHYSICAL"} }}
        ]
      }
    },
    "hint": "POST details.proposal to /api/v1/proposals, or retry with ?review_fallback=proposal.",
    "request_id": "req_91b2"
} }
```

The same request with `?review_fallback=proposal` returns:

```http
HTTP/1.1 202 Accepted
Location: /api/v1/proposals/6a0d…

{ "proposal_id": "6a0d…", "status": "PENDING", "origin": "REVIEW_FALLBACK",
  "reasons": ["UNVERIFIED_RELEASE_MAPPING"], "ui_url": "https://catalog.example.lan/review/6a0d…",
  "warnings": [] }
```

Review reason codes (open set, M6): `UNVERIFIED_RELEASE_MAPPING`, `COVERAGE_CLAIM`,
`USER_CONFIRMED_FIELD_CHANGE`, `IDENTIFIER_CONFLICT`, `DESTRUCTIVE_OPERATION`, `BULK_OPERATION`.
`details.proposal` is `null` when the command cannot be proposed (§13.1 P3); `?review_fallback=proposal`
then also answers `403 REVIEW_REQUIRED`.

### 6.3 Proposal authorisation (M6; ADR-0006 §6)

- **Submitting.** `?review_fallback=proposal` and `POST /api/v1/proposals` both require
  `proposals:write`. For `review_fallback` the scope is checked in the authorise step, whether or
  not review turns out to be needed; without it the request gets `403 INSUFFICIENT_SCOPE`.
- **Validation at submission.** Each operation is validated as if the submitter performed it
  directly: effective scopes (for agents, token scopes ∩ sponsor capabilities), profile grants for
  activity operations, and every domain invariant. Only the review policy is not applied. A failure
  returns the error the direct call would return (`403 INSUFFICIENT_SCOPE`,
  `403 PROFILE_FORBIDDEN`, `422 VALIDATION_FAILED`, …), and nothing is filed. For
  `review_fallback`, this validation is the pipeline's invariant step, which runs before
  `ReviewPolicy` (§5); the proposal is filed only after the staged writes are rolled back.
- **Validation at approval** (`POST /proposals/{id}/approve`), in one transaction:
  1. the reviewer has `proposals:approve` and is not the submitter (`403 SELF_APPROVAL_FORBIDDEN`
     unless admin `break_glass`);
  2. the submitter is still active, otherwise `409 PROPOSAL_SUBMITTER_INACTIVE`;
  3. every operation is **re-validated under the reviewer's permissions**: the reviewer needs
     each capability and profile grant the operation needs (`403 INSUFFICIENT_SCOPE` /
     `403 PROFILE_FORBIDDEN`), and all invariants are re-checked (`422`);
  4. each operation's `expected_revision` is checked against the target; a stale one gives
     `409 REVISION_CONFLICT` with the current state.

  Any of these failures leaves the proposal `PENDING` and applies nothing. The reviewer can
  adjust, retry or reject it.

## 7. Route inventory

Columns: **Auth/scope** is the effective capability required ("session" = cookie only; "any" =
any authenticated actor; "profile:view/edit" = an additional per-person grant). **Idem** means
`Idempotency-Key` is accepted. **Dry** means `dry_run` is accepted. A dash means the route does not
mutate.

| MS | Method | Path | Auth / scope | Idem | Dry |
|---|---|---|---|---|---|
| M1 | GET | `/healthz` | none (exempt from host allowlist) | – | – |
| M1 | GET | `/readyz` | none (exempt from host allowlist) | – | – |
| M1 | GET | `/api/v1/version` | none (host allowlist not enforced until the instance is claimed) | – | – |
| 1.0 | GET | `/api/v1/connection` | none (host allowlist not enforced until the instance is claimed) | – | – |
| M1 | GET | `/openapi.json` | any | – | – |
| M1 | GET | `/`, `/assets/*`, SPA deep links | none (static SPA; data loads via the API; host allowlist not enforced until the instance is claimed) | – | – |
| M1 | GET | `/api/v1/setup` | none (host allowlist not enforced until the instance is claimed) | – | – |
| M1 | POST | `/api/v1/setup` | setup code (D26; host allowlist not enforced until the instance is claimed) | no | no |
| M1 | POST | `/api/v1/auth/login` | none (credentials) | no | no |
| M1 | POST | `/api/v1/auth/logout` | session | no | no |
| M1 | GET | `/api/v1/auth/me` | any | – | – |
| M1 | GET / PATCH | `/api/v1/settings` (PATCH of `base_url` to an origin other than the request's reference origin (ADR-0010 "Base URL derivation" step 2) needs `confirm_origin_change: true`, else `422 base_url_origin_mismatch`; env-set values are read-only; `allowed_hosts`, §8.24) | admin | yes | yes |
| M1 | POST | `/api/v1/catalog-entries` | catalog:write | yes | yes |
| M1 | GET | `/api/v1/works` | catalog:read | – | – |
| M2 | POST | `/api/v1/works` | catalog:write | yes | yes |
| M1 | GET | `/api/v1/works/{id}` | catalog:read | – | – |
| M1 | PATCH | `/api/v1/works/{id}` | catalog:write | yes | yes |
| M2 | GET | `/api/v1/works/{id}/releases` | catalog:read | – | – |
| M2 | POST | `/api/v1/releases` | catalog:write | yes | yes |
| M1 | GET | `/api/v1/releases/{id}` | catalog:read | – | – |
| M1 | PATCH | `/api/v1/releases/{id}` | catalog:write | yes | yes |
| M2 | GET | `/api/v1/releases/{id}/holdings` | catalog:read | – | – |
| M1 | POST | `/api/v1/holdings` | catalog:write | yes | yes |
| M1 | GET | `/api/v1/holdings/{id}` | catalog:read | – | – |
| M1 | PATCH | `/api/v1/holdings/{id}` | catalog:write | yes | yes |
| M1 | GET | `/api/v1/search` (M1: `q`, `type`; M2: format/ownership/location/state/`owned_formats_only`/… filters) | catalog:read (activity filters also need activity:read + profile:view) | – | – |
| M2 | GET | `/api/v1/identifiers/lookup?scheme=&value=` (GTIN-family/ISBN input matches on `match_key`, the GTIN-14; provider/custom schemes match on `(scheme, normalized_value)`; domain-model §6) | catalog:read | – | – |
| M2 | POST | `/api/v1/releases/{id}/identifiers`, `/api/v1/works/{id}/identifiers` | catalog:write | yes | yes |
| M2 | DELETE | `/api/v1/identifiers/{id}` | catalog:write | yes | yes |
| M2 | GET / POST | `/api/v1/media-formats` (POST: custom only) | read: catalog:read; write: catalog:write | yes | yes |
| M2 | GET | `/api/v1/media-formats/{code}` (added in M2 contract, §8.17) | catalog:read | – | – |
| M2 | PATCH | `/api/v1/media-formats/{code}` (custom display name) | catalog:write | yes | yes |
| M2 | GET / POST | `/api/v1/locations` | catalog:read / catalog:write | yes | yes |
| M2 | GET / PATCH | `/api/v1/locations/{id}` | catalog:read / catalog:write | yes | yes |
| M2 | GET / POST | `/api/v1/digital-providers` | catalog:read / catalog:write | yes | yes |
| M2 | GET / PATCH | `/api/v1/digital-providers/{id}` | catalog:read / catalog:write | yes | yes |
| M2 | GET | `/api/v1/series-groups` (added in M2 contract, §8.20) | catalog:read | – | – |
| M2 | GET | `/api/v1/reference-data` | catalog:read (people list = names; `can_act_for` per actor grants) | – | – |
| M2 | GET | `/api/v1/agent-guide` | any | – | – |
| M2 | PATCH | `/api/v1/settings` gains `mcp_enabled` | admin | yes | yes |
| M4 | GET, PATCH | `/api/v1/settings` gains `providers` (§8.24 "Metadata providers") | admin | yes | yes |
| 1.0 | PUT / DELETE | `/api/v1/settings/providers/{name}/credential` (write-only provider key, §8.24 "Provider keys"); `GET /settings` providers gain `credentials_source` | admin | no | yes |
| 1.0 | POST | `/api/v1/setup` gains optional `timezone` and `enable_book_lookups`; the `201` body gains `book_lookups` (§8.3) | setup code | no | no |
| M2 | POST | `/mcp` (Streamable HTTP, stateless JSON; served at `/mcp` with no slash redirect; only `POST` is accepted, and the mount wrapper answers `GET`, `DELETE` and every other method with `405 METHOD_NOT_ALLOWED` + `Allow: POST` before the SDK, because stateless mode needs no standalone SSE stream and no session `DELETE`) | bearer token only; per-tool scope (read tools M2, write tools M6) | tool arg | tool arg |
| M3 | POST | `/api/v1/intake/resolve` (§9.1) | catalog:read (read-only) | – | – |
| M3 | POST | `/api/v1/intake/resolve-batch` (≤50 codes, §9.2) | catalog:read (read-only) | – | – |
| M3–M4 | POST | `/api/v1/intake/commit` (§9.3; the `catalog-entries` body + `scan`) | catalog:write | **required** on real requests | yes |
| M4 | GET | `/api/v1/metadata/candidates` (§11.1; `work_id`, `release_id`, `status`, `job_id` filters) | catalog:read | – | – |
| M4 | GET | `/api/v1/metadata/candidates/{id}` (§11.1; with a merge `preview`) | catalog:read | – | – |
| M4 | POST | `/api/v1/metadata/search` (§11.2) | catalog:read (rate-limited; outbound) | – | – |
| M4 | POST | `/api/v1/metadata/candidates/{id}/accept`, `/api/v1/metadata/candidates/{id}/decline` (§11.3) | catalog:write | yes | yes |
| M4 | POST | `/api/v1/works/{id}/enrich` (§11.4; queues `METADATA_FETCH`, `202`) | catalog:write | yes | yes |
| M4 | POST | `/api/v1/images` (§11.6, multipart; wave 2) | images:write + catalog:read on the owner | yes | yes |
| M4 | GET | `/api/v1/images/{id}`, `/api/v1/images/{id}/variant/{size}` (§11.6; `size` 320 or 1200; wave 2) | catalog:read | – | – |
| M4 | PATCH / DELETE | `/api/v1/images/{id}` (§11.6; wave 2) | images:write | yes | yes |
| M4 | GET | `/api/v1/jobs/{id}` (§11.5) | initiating actor, admin, `catalog:write` while the Work exists for `METADATA_FETCH` (anyone who could queue it), or `catalog:read` while the image exists for `IMAGE_VARIANTS` (a deliberate relaxation, see §11.5) | – | – |
| M4 | GET | `/api/v1/jobs` (§11.5) | admin | – | – |
| M5 | GET | `/api/v1/people` (§12.2; display names; admin-only fields are `null` for others) | catalog:read | – | – |
| M5 | POST | `/api/v1/people` (§12.2) | admin | yes | yes |
| M5 | PATCH | `/api/v1/people/{id}` (§12.2; no revision, `If-Match` rejected) | admin | yes | yes |
| M5 | GET | `/api/v1/people/{id}/activity` (§12.5; sessions plus a summary) | activity:read + profile:view | – | – |
| M5 | GET | `/api/v1/activity-sessions` (§12.5; only people the caller may view) | activity:read (+ profile:view per person) | – | – |
| M5 | POST | `/api/v1/activity-sessions` (§12.4; `complete_open` moves the open session instead, `200`, A25) | activity:write + profile:edit | yes | yes |
| M5 | GET | `/api/v1/activity-sessions/{id}` (§12.4; `404` when not viewable) | activity:read + profile:view | – | – |
| M5 | PATCH | `/api/v1/activity-sessions/{id}` (§12.4; state machine and corrections) | activity:write + profile:edit | yes | yes |
| M5 | GET | `/api/v1/users` (§12.3) | admin | – | – |
| M5 | POST | `/api/v1/users` (§12.3; the body holds a password, so no `Idempotency-Key`) | admin | **no** | yes |
| M5 | GET | `/api/v1/users/{id}` (§12.3) | admin | – | – |
| M5 | PATCH | `/api/v1/users/{id}` (§12.3; role, can_review, is_active, person_id, display_name) | admin | yes | yes |
| M5 | PUT | `/api/v1/users/{id}/person-access` (§12.3; replaces the grant set) | admin | yes | yes |
| M5 | POST | `/api/v1/auth/password` (§12.3; own password change) | session | no | no |
| M6 | POST | `/api/v1/proposals` (§13.4) | proposals:write, plus each operation's own permissions (§6.3, §13.1 P4) | yes | yes |
| M6 | GET | `/api/v1/proposals?status=` (§13.3) | proposals:write (own) or proposals:approve (all) | – | – |
| M6 | GET | `/api/v1/proposals/{id}` (§13.3) | submitter or proposals:approve | – | – |
| M6 | POST | `/api/v1/proposals/{id}/approve` (§13.5; body `resolutions`, `seen_revisions`) | proposals:approve (humans only in MVP); approve also needs every permission its operations need (§6.3) | yes | yes |
| M6 | POST | `/api/v1/proposals/{id}/reject` (§13.5) | proposals:approve (humans only in MVP) | yes | yes |
| M6 | POST | `/api/v1/proposals/{id}/withdraw` (§13.5) | submitter | yes | yes |
| M1 | POST | `/api/v1/agent-tokens` | admin | **no** (secret) | yes (returns `token: null`) |
| M1 | GET | `/api/v1/agent-tokens`, `/api/v1/agent-tokens/{id}` | admin | – | – |
| M1 | POST | `/api/v1/agent-tokens/{id}/revoke` | admin | yes | yes |
| M6 | PATCH | `/api/v1/agent-tokens/{id}` (§8.10; name, description, scopes, person grants, default person, expiry; no revision, `If-Match` rejected) | admin | yes | yes |
| M6 | POST | `/api/v1/agent-tokens/{id}/rotate` | admin | **no** (secret) | yes |
| M6 | GET | `/api/v1/agent-tokens/{id}/snippets` (Hermes, generic MCP JSON, `accessionctl` env; `${ACCESSION_TOKEN}` placeholder) | admin | – | – |
| M6 | GET | `/api/v1/agent-tokens/{id}/audit-events` (§8.10; events by or about the token, newest first) | admin | – | – |
| M6 | GET | `/api/v1/changes?cursor=` (§13.6) | catalog:read; activity events only with activity:read + profile:view | – | – |
| M6 | GET | `/api/v1/audit-events` | admin | – | – |
| M7 | GET | `/api/v1/ai/status` (§14.2; whether AI is usable, where data goes, the outbound notice) | catalog:read | – | – |
| M7 | POST | `/api/v1/ai/analyses` (§14.3; queues `AI_CANDIDATE`, `202`; `send_to_ai: true` required; JSON, or `multipart/form-data` with a photo of a new item, I19) | catalog:write, persons only (an agent gets `403 HUMAN_REQUIRED`) | yes | yes |
| M7 | GET | `/api/v1/ai/analyses/{id}` (§14.4; extraction, cross-check and staged candidates) | the analysis's actor, or admin | – | – |
| M7 | GET | `/api/v1/settings` gains `ai` (§14.6; read-only, never the key) | admin | – | – |
| M8 | GET | `/api/v1/export` (§15.2; `format` `json` or `csv`; a streamed download, secrets excluded) | admin | – | – |
| M8 | GET | `/api/v1/admin/backups` (§15.1; destination, schedule, last outcomes, archives) | admin | – | – |
| M8 | POST | `/api/v1/admin/backups` (§15.1; queues `BACKUP_CREATE`, `202`) | admin | yes | yes |
| M8 | GET | `/api/v1/admin/diagnostics` (not in M8, §15 B14) | admin | – | – |

M2 rows are specified in §8.11–§8.24 and indexed in §8.25. M3 intake rows are specified and indexed in §9. M4 rows are specified in §11 and indexed by `M4_ROUTES` / `M4_IMAGE_ROUTES` (the image rows are served from M4 wave 2). M5 rows are specified in §12 and indexed by `M5_ROUTES`. The M6 proposal and change-feed rows are specified in §13 and indexed by `M6_REVIEW_ROUTES`. The M7 AI rows are specified in §14 and indexed by `M7_ROUTES`. The M8 backup and export rows are specified in §15 and indexed by `M8_ROUTES`. The M1 rows for works, releases, holdings, catalog entries, search and settings change shape in M2 (§8.11 "Changed M1 shapes").

Not adopted: `GET /api/v1/auth/csrf`, because the CSRF token comes back from login, setup and `/auth/me` (D23).
Interactive API docs (`/api/docs`) are served only if the Swagger/ReDoc assets are bundled into the image. FastAPI's default pulls them from a CDN, which the CSP forbids.

## 8. Routes in detail (M1 §8.1–§8.10, M2 §8.11–§8.25; M3 in §9, M4 in §11, M5 in §12, M6 in §13, M7 in §14, M8 in §15)

### 8.1 Shared resource shapes

```jsonc
// ActorRef
{ "kind": "user", "id": "0b7e…", "label": "user:ada" }

// WorkSummary (list/search item)
{ "id": "5c1d…", "type": "BOOK", "title": "The Lantern Keeper", "sort_title": null,
  "original_year": 1993, "metadata_state": "VERIFIED", "revision": 2,
  "release_count": 2, "owned_holding_count": 3,
  "ui_url": "https://catalog.example.lan/works/5c1d…" }
// M2 adds (§8.11, §8.12): "creators": [{"name","role"}], "owned_formats": ["HARDCOVER","PAPERBACK"], "matched_on": ["title"]

// ReleaseSummary
{ "id": "a41e…", "label": "Paperback", "display_name": "Paperback", "edition_name": null,
  "release_year": 1994, "metadata_state": "VERIFIED", "owned_holding_count": 2, "revision": 1 }
// M2 adds (§8.11, §8.12): "formats": [FormatBrief], "identifiers": [IdentifierSummary], "coverage_label", "ui_url"

// Holding
{ "id": "e93f…", "release": {"id": "a41e…", "label": "Paperback"},
  "works": [{"id": "5c1d…", "type": "BOOK", "title": "The Lantern Keeper"}],
  "ownership_kind": "PHYSICAL", "status": "OWNED",
  "owner_person": {"id": "77aa…", "display_name": "Ada"},
  "condition": "GOOD", "acquired_on": "2026-10-01",
  "purchase_amount_minor": 1899, "currency_code": "USD", "notes": null,
  "revision": 1, "created_at": "2026-11-07T14:03:22.120Z", "updated_at": "2026-11-07T14:03:22.120Z",
  "created_by": "user:ada", "modified_by": "user:ada",
  "ui_url": "https://catalog.example.lan/holdings/e93f…" }
// M2 adds (§8.11, §8.14): "location": {"id","name","path":["Office","Bookcase 1"]}|null,
//          "digital_provider": {"id","label","kind"}|null
```

### 8.2 Runtime

`GET /healthz` returns `200 {"status": "ok"}`. It only proves the process is alive and never touches the DB.

`GET /readyz` returns `200 {"status": "ready", "checks": {"database": "ok", "schema": "ok", "storage": "ok"}}`
when everything is ready. Otherwise it returns `503` with the error envelope: `SCHEMA_NOT_READY`, which wins when the schema is wrong (`details.checks` and `details.current/head`), or `STORAGE_UNAVAILABLE`.

`GET /api/v1/version` returns `200 {"app_version": "0.1.0", "api_version": "1", "schema_revision": "db005_activity"}`.

`GET /api/v1/connection` (ADR-0014, no authentication, non-sensitive) says whether the automatic
HTTPS listener is serving and on which port a browser reaches it:

```json
{"auto_https": true, "https_port": 8443}
```

`https_port` is `PUBLISHED_HTTPS_PORT`, else `HTTPS_PORT`; the secure address of a page is
`https://<the host the browser used>:<https_port><same path>`. `{"auto_https": false,
"https_port": null}` when `AUTO_HTTPS=false`, when `TLS_CERT_FILE`/`TLS_KEY_FILE` are set (the
main port is HTTPS then), or when the listener could not start. Nothing about the certificate
is returned here (its fingerprint is in the log and `doctor`).

### 8.3 Setup (D26)

`GET /api/v1/setup` returns `200 {"setup_required": true}` while the `users` table is empty.

```http
POST /api/v1/setup
{ "setup_code": "7KQ2-M9XA-4VTD", "username": "ada", "password": "correct horse battery staple",
  "display_name": "Ada", "base_url": null, "confirm_origin_change": false,
  "timezone": "Europe/Berlin", "enable_book_lookups": true }
// base_url: optional http(s) origin typed by the operator; ignored when the BASE_URL env var is set
// confirm_origin_change: required (true) when base_url's origin (scheme, host, port) differs from the request's validated Origin
// timezone: optional IANA zone (the web app sends the browser's); ignored when TZ is set; absent, null or "" stores nothing
// enable_book_lookups: optional strict boolean, default false; true switches Open Library on (as Settings does)
```

- **Setup link.** The startup banner prints `ACCESSION SETUP CODE: XXXX-XXXX-XXXX` and the link
  `<address>/setup#code=XXXX-XXXX-XXXX`. The code is in the URL fragment, which is never sent to
  the server; the web app reads it, fills the field in and removes the fragment from the address
  bar. The request is the same as with a typed code.
- **`timezone`.** Validated against the server's time zone database (`422 invalid_timezone` at
  `body.timezone`, before the code is checked; nothing is created). Stored as the `timezone`
  setting, audited `settings.updated` (`entity_id: "timezone"`), only when `TZ` is not set.
- **`enable_book_lookups`.** `true` stores `providers.openlibrary.enabled = true`, audited
  `settings.updated` (`entity_id: "providers.openlibrary.enabled"`), exactly as
  `PATCH /settings` with `{"providers": {"openlibrary": {"enabled": true}}}` would (§8.24). While
  `PROVIDERS_ENABLED` is set the request is ignored (not an error). Omitting it keeps the old
  behaviour: nothing is switched on.
- Both are stored in the setup transaction, only after the code matched.

- Until the instance is claimed (no account yet, no base URL), the Host allowlist is not
  enforced, so the wizard works through a proxy hostname or LAN IP. The setup code is the
  protection (security.md §4.1, §5).
- **Origin check.** While that lasts, the Origin's **host** must equal the host of
  the request's `Host` header. Scheme and port are not compared, because a proxy may terminate
  TLS. Otherwise the base URL's origin, loopback, or the origin the browser addressed (same host
  and port as `Host`) is accepted, but never a plain-`http` Origin on an HTTPS request
  (security.md §4.3).
  A failure gives `403 CSRF_FAILED` (`reason: origin`).
- `201`: the same body as login (§8.4) plus `book_lookups` (and `warnings`). The user is an admin,
  a linked person (`display_name`) is created with an `edit` grant, the session cookie is set, and
  audit records `setup.completed`. `book_lookups` says what came of `enable_book_lookups`, so the
  client can tell the truth:
  `{"requested": bool, "enabled": bool, "read_only": bool, "offline": bool}`, where `enabled` is
  the Open Library switch after setup (`PROVIDERS_ENABLED` when set, else the stored value),
  `read_only` is true while `PROVIDERS_ENABLED` decides (the request was not applied) and
  `offline` is true while `PROVIDERS_OFFLINE` keeps every lookup from leaving the server.
  `GET /api/v1/setup` is unchanged (`{"setup_required": bool}` only).
  When no base URL is configured, `base_url` is stored per ADR-0010 "Base URL derivation": from
  the validated `Origin` (never a loopback Origin), or an explicit body `base_url`. The host is in
  the allowlist from the next request on. The first-run exemption ends with the new account
  either way. If nothing is derived (loopback Origin, or neither an `Origin` nor a body
  `base_url`), the UI shows a Settings banner, and the first non-loopback admin login on an
  allowed `Host` derives it (§8.4).
- `422 VALIDATION_FAILED` (`details.reason = "base_url_origin_mismatch"`, also the field code at
  `body.base_url`): the body `base_url`'s origin (scheme, host, effective port) differs from the
  request's reference origin (validated `Origin`, else `Referer` origin; the guard is skipped when
  neither is present) and `confirm_origin_change` is not `true`. Nothing is created.
- `401 UNAUTHENTICATED` (`reason: invalid_setup_code`), compared in constant time.
- `409 SETUP_ALREADY_COMPLETE`. The existence check runs inside the `BEGIN IMMEDIATE` transaction,
  so two concurrent claims cannot both succeed.
- `429 RATE_LIMITED`: 10 attempts per client IP per 15 minutes.
- `422`: username or password policy (security.md §4.1).

### 8.4 Auth

```http
POST /api/v1/auth/login
{ "username": "ada", "password": "…" }

200 OK
Set-Cookie: __Host-accession_session=<opaque>; Path=/; HttpOnly; SameSite=Lax; Secure
{ "user": { "id": "0b7e…", "username": "ada", "display_name": "Ada", "role": "admin",
            "can_review": false, "person_id": "77aa…" },
  "csrf_token": "q8Jt…",
  "session": { "idle_expires_at": "2026-12-07T14:03:22Z", "absolute_expires_at": "2027-02-05T14:03:22Z" } }
```

`Secure` is decided per request (D22, security.md §4.2): set when the request is HTTPS (scheme
after trusted-proxy handling), or when the effective base URL (`BASE_URL` env, else
`app_settings.base_url`) is `https` and the request's `Host` is the base URL's host; not set
otherwise, so a plain-HTTP LAN address such as `http://192.168.1.20:8090` can hold a session
beside an `https` base URL. Logout clears the cookie with the same attributes. The response is always
the same for an unknown user and for a wrong password: `401 UNAUTHENTICATED`
(`reason: invalid_credentials`). Five failures per username and client IP within 15 minutes give
`429` (D22). A fresh session id is issued on every login.

Base URL derivation side effect (ADR-0010 "Base URL derivation" step 3): when no base URL is
configured and the user is an admin logging in from a non-loopback validated `Origin`, the login
transaction (`BEGIN IMMEDIATE`) re-checks that `app_settings.base_url` is still unset and only
then stores it from that Origin, audited as `settings.base_url_derived`; the `200` body then also
carries the optional `"notice": {"code": "BASE_URL_DERIVED", "base_url": "https://…"}`. Non-admin
logins, logins without an `Origin`, and loopback Origins never derive it.

`POST /api/v1/auth/logout` (requires CSRF) returns `204`. It deletes the session row and expires
the cookie. It is idempotent.

`GET /api/v1/auth/me`:

```jsonc
// cookie session
{ "actor": {"kind": "user", "id": "0b7e…", "label": "user:ada"},
  "user": { …as login… }, "csrf_token": "q8Jt…",
  "effective_scopes": ["catalog:read","catalog:write","activity:read","activity:write",
                       "images:write","proposals:write","proposals:approve","admin"],
  "profiles": [{"person_id": "77aa…", "display_name": "Ada", "permission": "edit"}] }
// bearer token
{ "actor": {"kind": "agent", "id": "c2d0…", "label": "agent:malcador"},
  "agent": {"name": "malcador", "sponsor": {"id": "0b7e…", "username": "ada"},
            "expires_at": null, "default_person_id": "77aa…"},
  "effective_scopes": ["catalog:read","proposals:write"],
  "profiles": [{"person_id": "77aa…", "display_name": "Ada", "permission": "view"}] }
```

`accessionctl auth check` calls this route.

### 8.5 `POST /api/v1/catalog-entries` (D20)

This is a composite atomic command that creates or links a Work, a Release and an optional Holding
in one transaction. Intake commit (§9.3) runs the same domain command.

```jsonc
{
  "work":    { "mode": "new", "type": "BOOK", "title": "The Lantern Keeper",
               "sort_title": null, "description": null, "original_year": 1993,
               "primary_language": "en", "metadata_state": "VERIFIED" }
           | { "mode": "existing", "work_id": "<uuid>" },       // optional; see matrix
  "release": { "mode": "new", "display_name": "Paperback", "edition_name": null,
               "publisher_or_studio": null, "release_year": 1994, "release_date": null,
               "region_code": null, "language": "en", "packaging": null, "cut": null,
               "metadata_state": "VERIFIED", "notes": null, "content_role": "MAIN" }
           | { "mode": "existing", "release_id": "<uuid>" },    // required
  "holding": { "ownership_kind": "PHYSICAL", "status": "OWNED", "owner_person_id": null,
               "condition": "GOOD", "acquired_on": "2026-10-01",
               "purchase_amount_minor": 1899, "currency_code": "USD", "notes": null },  // optional
  "acknowledge_duplicates": false                                   // M2+
}
```

- M2 additions to `work.new`, `release.new`, `holding` and the top level are specified in §8.15.
  `additional_works[]` items carry no `sequence`: array order is the sequence (2..n).
- M4 adds `candidate_id` and `confirmed_fields[]`: commit a new entry from a metadata candidate
  (§11.3, "Committing from a candidate"). Without them the body behaves as in M3.
- M7 adds `attach_analysis_image` (the id of the caller's own photo analysis, §14.1 I19–I21):
  its staged photo becomes the new Release's primary image in the same transaction, and the
  response's `attached_image_id` names it (`null` otherwise). It is independent of
  `candidate_id`: a person who retyped every field can still keep the photo.
- `metadata_state` defaults to `PROVISIONAL` when omitted. `status` defaults to `OWNED`.

| `work` | `release` | Valid? | Effect |
|---|---|---|---|
| new | new | yes | New Work, new Release with `release_contents (seq 1)`, optional Holding |
| existing | new | yes | New Release linked to the existing Work |
| existing | existing | only if the Release already contains the Work | Optional Holding. If `holding` is omitted, the request is a no-op and gives `422 nothing_to_do`. |
| omitted | existing | yes (`holding` required) | Adds a Holding to an existing Release |
| new | existing | no: `422 work_release_mismatch` | — |
| omitted | new | no: `422 release_requires_content` | — |
| existing | existing, no content link | no: `422 release_does_not_contain_work` | — |

`201 Created` (`Location` points to the Holding, or to the Release when there is no Holding):

```json
{
  "work":    { "id": "5c1d…", "type": "BOOK", "title": "The Lantern Keeper", "metadata_state": "VERIFIED", "revision": 1, "ui_url": "…" },
  "release": { "id": "a41e…", "label": "Paperback", "metadata_state": "VERIFIED", "revision": 1, "ui_url": "…" },
  "holding": { "id": "e93f…", "ownership_kind": "PHYSICAL", "status": "OWNED", "revision": 1, "ui_url": "…" },
  "created": { "work": true, "release": true, "holding": true },
  "warnings": []
}
```

Errors: `422` (matrix rows and invariants), `404 NOT_FOUND` (unknown `work_id`, `release_id` or
`owner_person_id`), `409 POSSIBLE_DUPLICATE` (M2), `403 INSUFFICIENT_SCOPE`, and `403 REVIEW_REQUIRED` /
`202` (M6). A failure creates nothing.

Dry run with an idempotency key (CLI `accessionctl catalog add --file entry.json --dry-run --json`):

```http
POST /api/v1/catalog-entries?dry_run=true
Authorization: Bearer acc_exampletoken_EXAMPLEonlyEXAMPLEonlyEXAMPLEonlyEXAMPLEonl
Idempotency-Key: 2c0f6f0e-holding-add-001

200 OK
{ "work": {"id": "5c1d…", …}, "release": {"id": "a41e…", …},
  "holding": {"id": "1f0b…", "ownership_kind": "PHYSICAL", "status": "OWNED", "revision": 1, …},
  "created": {"work": false, "release": false, "holding": true},
  "warnings": [{"code": "ALREADY_OWNED", "message": "This release already has 1 owned copy.", "details": {"owned_count": 1}}],
  "dry_run": true, "requires_review": false, "review": null }
```

The dry run leaves the key untouched. Sending the same request without `dry_run` returns `201`,
and a retry of that real request replays `201` with `Idempotent-Replayed: true` and the *same*
Holding id. No second copy is created.

### 8.6 Works

**`GET /api/v1/works`**: `?type=BOOK,FILM` (comma list) `&metadata_state=` `&sort=title|-title|-created_at|-updated_at`
(default `title`, which means `COALESCE(sort_title,title) COLLATE NOCASE`, then `id`) `&limit&offset`.
It returns a page of `WorkSummary`.

**`GET /api/v1/works/{id}`** returns `200` with `ETag: "2"`:

```json
{ "id": "5c1d…", "type": "BOOK", "title": "The Lantern Keeper", "sort_title": null,
  "description": null, "original_year": 1993, "primary_language": "en",
  "metadata_state": "VERIFIED", "revision": 2,
  "created_at": "…Z", "updated_at": "…Z", "created_by": "user:ada", "modified_by": "agent:malcador",
  "releases": [ { "id": "a41e…", "label": "Paperback", "release_year": 1994, "metadata_state": "VERIFIED", "owned_holding_count": 2, "revision": 1 } ],
  "owned_holding_count": 2,
  "ui_url": "https://catalog.example.lan/works/5c1d…" }
```

M2 adds `creators`, `series`, `identifiers`, `holdings`, `owned_formats` and `season_summary`, and extends each `releases[]` item (§8.12). M5
adds `activity` (only the sessions the actor may view).

**`PATCH /api/v1/works/{id}`**:

```http
PATCH /api/v1/works/5c1d…
If-Match: "2"
{ "sort_title": "Lantern Keeper, The", "original_year": 1993 }
```

- Patchable fields: `title`, `sort_title`, `description`, `original_year`, `primary_language`,
  `metadata_state` and `type` (INV-24).
- Changing `type` is rejected with `422` (`work_type_change_blocked`) while the Work has activity
  sessions or TV season coverage rows. Moving away from `TV_SERIES` clears
  `contents[].all_seasons_known` on its Releases in the same transaction.
- `200` returns the updated Work (`revision: 3`) plus `"warnings": []`.
- Errors: `428`, `409 REVISION_CONFLICT`, `422`.

### 8.7 Releases

**`GET /api/v1/releases/{id}`**:

```json
{ "id": "a41e…", "label": "Paperback", "display_name": "Paperback", "edition_name": null,
  "publisher_or_studio": null, "release_year": 1994, "release_date": null, "region_code": null,
  "language": "en", "packaging": null, "cut": null, "metadata_state": "VERIFIED", "notes": null,
  "contents": [ { "work": {"id": "5c1d…", "type": "BOOK", "title": "The Lantern Keeper"},
                  "sequence": 1, "content_role": "MAIN", "notes": null } ],
  "holdings": [ { "id": "e93f…", "ownership_kind": "PHYSICAL", "status": "OWNED", "revision": 1, "ui_url": "…" } ],
  "revision": 1, "created_at": "…Z", "updated_at": "…Z", "created_by": "user:ada", "modified_by": "user:ada",
  "ui_url": "https://catalog.example.lan/releases/a41e…" }
```

M2 adds `formats[]`, `identifiers[]` (`IdentifierView`), `coverage_label`, and per content
`all_seasons_known`, `season_coverage[]` and `coverage_label`; `holdings[]` items gain
`condition`, `owner_person`, `location` and `digital_provider` (§8.13).

**`PATCH /api/v1/releases/{id}`** (with `If-Match`):

- M1 patches only the scalar fields shown above.
- M2 adds whole-set replacement of `contents[]`, `formats[]` and `contents[].season_coverage[]`
  (§8.13). Each replacement bumps the release revision and re-checks INV-01, 05, 08 and 11.
- Identifiers change through their own sub-routes (§8.16).

### 8.8 Holdings

**`POST /api/v1/holdings`**:

```json
{ "release_id": "a41e…", "ownership_kind": "PHYSICAL", "status": "OWNED",
  "owner_person_id": null, "condition": "FAIR", "acquired_on": null,
  "purchase_amount_minor": null, "currency_code": null, "notes": "Second copy, garage" }
```

- M2 adds `location_id`, `digital_provider_id` and `evidence`, checked against INV-04 and INV-05 (§8.14).
- `201` returns a Holding plus `warnings` (`ALREADY_OWNED` when other owned copies exist).
- Errors: `404` (release), `422`.

**`GET /api/v1/holdings/{id}`** returns `200` with a Holding and an `ETag`.

**`PATCH /api/v1/holdings/{id}`** (with `If-Match`):

- Patchable fields: `status`, `condition`, `owner_person_id`, `acquired_on`, purchase fields,
  `notes`, `release_id` (correcting the edition re-checks INV-05), and in M2 `location_id` and
  `digital_provider_id`.
- Changing `release_id` (INV-17): in the same transaction, every `activity_sessions` row with this
  `holding_id` has its `release_id` rewritten to the new Release, provided the new Release
  contains that session's `work_id` (via `release_contents`). If any referencing session's Work
  is not in the new Release, the whole PATCH is rejected with `422 VALIDATION_FAILED` and
  `details.reason = "holding_referenced_by_activity_for_other_work"` (also listed as the field
  code in `details.errors[]`). The error `details` never carry activity session ids or person
  ids (only `holding_id` and the new `release_id`), so a caller without profile grants learns
  only that some session references the Holding (security.md T13). Each rewritten session gets
  its own audit row
  (`activity_session.updated`, same `command_id`) and a revision bump. This fix-up only keeps
  the edition context consistent; it does not change anyone's activity state or dates, so it
  requires `catalog:write` only (no `activity:write` or profile grant).
- `ownership_kind` changes are allowed only together with a consistent place change. **M2 changes
  this** (§8.14): any change whose resulting row satisfies INV-04/05/06 is allowed, and
  `ownership_kind_requires_place_change` is retired.
- Holdings are never deleted. Use `status`.

### 8.9 `GET /api/v1/search` (M1 subset)

`?q=lantern keeper&type=BOOK&limit=20&offset=0`

- `q` is up to 200 characters. It is tokenised on whitespace and punctuation. Each token is quoted
  and prefix-matched, and all tokens must match. FTS5 query syntax from clients is **never** passed
  through, and operators in `q` are treated as text.
- Results are ranked by bm25, then by sort key, then by `id`. An empty or absent `q` lists Works by
  sort key.
- `type` takes a comma list of work types.

```json
{ "items": [ { "id": "5c1d…", "type": "BOOK", "title": "The Lantern Keeper", "sort_title": null,
               "original_year": 1993, "metadata_state": "VERIFIED", "revision": 2,
               "release_count": 2, "owned_holding_count": 3, "ui_url": "…" } ],
  "total": 1, "limit": 20, "offset": 0 }
```

M2 adds these filters (full semantics in §8.23, which supersedes this list):

- `format`
- `ownership_kind`
- `location_id` (includes descendants)
- `owned` (`true`/`false`)
- `owned_formats_only` (Works whose OWNED holdings' releases contain only the listed formats, for
  example "films only on DVD")
- `metadata_state`
- `missing` (`identifiers|images|formats`)
- `year_from` / `year_to`
- `creator`

M2 also adds `matched_on[]` and `owned_formats[]` to each item. Identifier search applies the
canonicalisation in domain-model §6, so `q=0099999000016` finds the UPC-A `099999000016`. M2 also
rejects unknown query parameters (`422 extra_forbidden`). M5 adds
`activity_state` and `person_id`, which require activity:read and a profile:view grant.

### 8.10 Agent tokens (admin; D24)

**`POST /api/v1/agent-tokens`** (no `Idempotency-Key`):

```json
{ "name": "malcador", "description": "Reference Hermes agent",
  "sponsor_user_id": "0b7e…", "scopes": ["catalog:read", "proposals:write"],
  "person_grants": [{"person_id": "77aa…", "permission": "view"}],
  "default_person_id": "77aa…", "expires_at": null }
```

`201 Created`. The token is shown once and never again:

```json
{ "token": "acc_exampletoken_EXAMPLEonlyEXAMPLEonlyEXAMPLEonlyEXAMPLEonl",
  "agent_token": {
    "id": "c2d0…", "name": "malcador", "description": "Reference Hermes agent",
    "public_id": "exampletoken", "status": "ACTIVE",
    "sponsor": {"id": "0b7e…", "username": "ada", "is_active": true},
    "scopes": ["catalog:read", "proposals:write"],
    "effective_scopes": ["catalog:read", "proposals:write"],
    "person_grants": [{"person_id": "77aa…", "display_name": "Ada", "permission": "view"}],
    "default_person_id": "77aa…", "expires_at": null, "last_used_at": null,
    "created_at": "…Z", "created_by": "user:ada", "revoked_at": null },
  "warnings": [] }
```

- The token is `acc_` + a 12-character `[a-z0-9]` public id + `_` + a 43-character base64url secret,
  60 characters in total. Clients parse it by position.
- A dry run returns the same body with `"token": null`.
- `422` cases:
  - the name is taken by an active token;
  - a scope is unknown or ungrantable (`admin`, `proposals:approve`);
  - the scopes exceed the sponsor's capabilities;
  - a grant exceeds the sponsor's access;
  - `default_person_id` is not among the grants;
  - the sponsor is inactive.
- The audit action is `agent_token.created`. The secret is never stored or logged.

**`GET /api/v1/agent-tokens`** takes `?status=ACTIVE|REVOKED|EXPIRED|SPONSOR_DISABLED&limit&offset`, sorted by
`-created_at,id`, and returns a page of `agent_token` objects without secrets. **`GET /api/v1/agent-tokens/{id}`** returns
one of them.

**`POST /api/v1/agent-tokens/{id}/revoke`** takes `{"reason": "rotated out"}` (optional, ≤200) and
returns `200 agent_token` with `status: REVOKED`. Revoking an already revoked token returns the
same 200. The next request using the token gets `401 UNAUTHENTICATED` (`reason: revoked`), on both
REST and `/mcp`.

#### M6 additions (M6-07: Settings → Agents)

All four routes are admin-only (a sponsor who is not an admin cannot read them), indexed by
`accession.schemas.registry.M6_AGENT_TOKEN_ROUTES`. Every change takes effect on the token's next
request over REST, CLI and MCP, because permissions are recomputed per request (ADR-0011 §3).

**`PATCH /api/v1/agent-tokens/{id}`** (idempotent, dry run; tokens have no revision, so `If-Match`
is `422 precondition_not_supported`). Only the fields sent change; `person_grants` and `scopes`
replace the whole set. The sponsor cannot change: issue a new token for another sponsor.

<!-- example: AgentTokenPatch -->
```json
{ "person_grants": [
    {"person_id": "77aa0000-0000-4000-8000-000000000002", "permission": "edit"},
    {"person_id": "77aa0000-0000-4000-8000-000000000003", "permission": "view"} ],
  "default_person_id": "77aa0000-0000-4000-8000-000000000003" }
```

`200`, body `AgentTokenUpdateResponse` (the `agent_token` object plus `warnings`):

<!-- example: AgentTokenUpdateResponse -->
```json
{ "id": "c2d00000-0000-4000-8000-000000000001", "name": "malcador",
  "description": "Reference Hermes agent", "public_id": "exampletoken", "status": "ACTIVE",
  "sponsor": {"id": "0b7e0000-0000-4000-8000-000000000002", "username": "ben", "is_active": true},
  "scopes": ["catalog:read", "activity:read"], "effective_scopes": ["catalog:read", "activity:read"],
  "person_grants": [
    {"person_id": "77aa0000-0000-4000-8000-000000000002", "display_name": "Ben", "permission": "edit"},
    {"person_id": "77aa0000-0000-4000-8000-000000000003", "display_name": "Cleo", "permission": "view"} ],
  "default_person_id": "77aa0000-0000-4000-8000-000000000003", "expires_at": null,
  "last_used_at": "2026-11-08T09:14:00.000Z", "created_at": "2026-11-07T15:00:00.000Z",
  "created_by": "user:ada", "revoked_at": null, "warnings": [] }
```

- Only the fields sent are validated, with the issue-time codes and against the sponsor **now**:
  `invalid_name`, `name_taken` (another active token), `scopes_required`, `unknown_scope`,
  `scope_not_grantable` (`admin`, `proposals:approve`: never), `scope_exceeds_sponsor`,
  `person_not_found`, `duplicate_grant`, `grant_exceeds_sponsor`, `default_person_not_granted`
  (checked when `default_person_id` or `person_grants` is sent), `expires_at_in_past`.
  `name`, `scopes` and `person_grants` cannot be `null` (`invalid_name`, `scopes_required`,
  `grants_required`); an empty body is `nothing_to_do`.
- Changing `scopes` or `person_grants` while the sponsor is disabled is `sponsor_inactive` (loc
  `["sponsor"]`). Name, description and expiry may still change.
- An unchanged grant that the sponsor has since lost is not refused; it is narrowed per request
  (token grants ∩ sponsor access), as before.
- A revoked token cannot be changed: `422` with `details.reason: token_revoked` (field code
  `token_revoked`).
- Values equal to the current ones change nothing and write no audit row. Otherwise the audit
  action is `agent_token.updated`, with `before`/`after` holding only the changed fields.

**`POST /api/v1/agent-tokens/{id}/rotate`** (no body; **no** `Idempotency-Key`, which is
`422 idempotency_not_supported`, because the response holds a secret; dry run returns
`"token": null`). The token keeps its id, name, sponsor, scopes and grants and gets a new
`public_id` and secret on the same row, so the old secret fails on its very next request
(`401`, `reason: invalid`: its public id no longer exists). `last_used_at` restarts at `null`.
`200`:

<!-- example: AgentTokenRotateResponse -->
```json
{ "token": "acc_newexampleid_EXAMPLEonlyEXAMPLEonlyEXAMPLEonlyEXAMPLEonl",
  "agent_token": {
    "id": "c2d00000-0000-4000-8000-000000000001", "name": "malcador",
    "description": "Reference Hermes agent", "public_id": "newexampleid", "status": "ACTIVE",
    "sponsor": {"id": "0b7e0000-0000-4000-8000-000000000002", "username": "ben", "is_active": true},
    "scopes": ["catalog:read"], "effective_scopes": ["catalog:read"], "person_grants": [],
    "default_person_id": null, "expires_at": null, "last_used_at": null,
    "created_at": "2026-11-07T15:00:00.000Z", "created_by": "user:ada", "revoked_at": null },
  "warnings": [] }
```

A revoked token cannot be rotated (`422 token_revoked`). The audit action is `agent_token.rotated`
with the old and new `public_id` (never the secret).

**`GET /api/v1/agent-tokens/{id}/snippets`** returns copy-paste connection config for the token
(ADR-0011 §6). It never contains the secret: YAML and JSON reference `${ACCESSION_TOKEN}`, and the
env file carries the placeholder `paste-the-token-shown-once`. `base_url` is the effective base
URL (`BASE_URL`, else the stored setting); when neither is set it is this request's origin and
`base_url_configured` is `false`. `tools` lists the MCP tools the token's **effective** scopes (token ∩ sponsor role) can use (each
tool's scope is in §13.7), in server order; it is the Hermes `tools.include` allowlist. A revoked,
expired or sponsor-disabled token has no effective scopes, so its stated scopes are used instead.
When the list is empty the Hermes snippets omit the `tools:` block and carry a comment saying the
token can use no MCP tool. The
example is the reference agent (`catalog:read` + `proposals:write`).

<!-- example: AgentTokenSnippets -->
```json
{ "token_id": "c2d00000-0000-4000-8000-000000000001", "name": "malcador",
  "base_url": "http://127.0.0.1:8765", "base_url_configured": true,
  "mcp_url": "http://127.0.0.1:8765/mcp", "mcp_enabled": true,
  "token_env_var": "ACCESSION_TOKEN", "url_env_var": "ACCESSION_URL",
  "tools": ["catalog_search", "catalog_get_work", "catalog_get_release", "catalog_get_holding",
            "catalog_get_reference_data", "catalog_resolve_barcode",
            "catalog_list_pending_proposals", "catalog_get_proposal", "catalog_propose_change"],
  "snippets": [
    { "kind": "hermes_http", "title": "Hermes (HTTP, recommended)", "language": "yaml",
      "target": "~/.hermes/config.yaml",
      "text": "mcp_servers:\n  accession:\n    url: \"http://127.0.0.1:8765/mcp\"\n    headers: { Authorization: \"Bearer ${ACCESSION_TOKEN}\" }\n    tools:\n      include: [catalog_search, catalog_get_work, catalog_get_release, catalog_get_holding, catalog_get_reference_data, catalog_resolve_barcode, catalog_list_pending_proposals, catalog_get_proposal, catalog_propose_change]\n" } ] }
```

The example shows one of the five snippets, always in this order:

| `kind` | `language` | Content |
|---|---|---|
| `hermes_http` | yaml | `mcp_servers.accession`: `url` (`<base>/mcp`), `headers: { Authorization: "Bearer ${ACCESSION_TOKEN}" }`, `tools.include` (the server tool list). The reference shape of docs/deployment.md §2b, with the V-04 recipe values (docs/verification-pending.md). Connects with nothing to edit but the env var. |
| `hermes_stdio` | yaml | `command: "/path/to/accessionctl"` (a placeholder: the CLI path on the agent host), `args: ["mcp"]` (comment: or `["mcp", "--token-file", "/path/to/accession-token"]`), `env: { ACCESSION_URL: "<base>", ACCESSION_TOKEN: "${ACCESSION_TOKEN}" }`, `tools.include`. The M6-02 stdio bridge. |
| `mcp_json_http` | json | `{"mcpServers": {"accession": {"type": "http", "url": …, "headers": {"Authorization": "Bearer ${ACCESSION_TOKEN}"}}}}` |
| `mcp_json_stdio` | json | `{"mcpServers": {"accession": {"command": "/path/to/accessionctl", "args": ["mcp"], "env": {…}}}}` |
| `accessionctl_env` | dotenv | `ACCESSION_URL=<base>` and `ACCESSION_TOKEN=paste-the-token-shown-once` (for `~/.hermes/.env` or the agent's 0600 env file) |

**`GET /api/v1/agent-tokens/{id}/audit-events`** (`?limit` 1–200, default 50, `&offset`) returns
the audit events the token caused (`relation: by_token`: `actor_id` is the token) or that changed
it (`about_token`: created, updated, rotated, revoked), newest first (`-seq`). `404` for an
unknown token. `before`/`after` are not included.

<!-- example: AgentTokenAuditPage -->
```json
{ "items": [
    { "id": "a1e00000-0000-4000-8000-000000000009", "occurred_at": "2026-11-08T09:14:02.120Z",
      "relation": "by_token",
      "actor": {"kind": "agent", "id": "c2d00000-0000-4000-8000-000000000001", "label": "agent:malcador"},
      "sponsor_user_id": "0b7e0000-0000-4000-8000-000000000002",
      "action": "work.created", "entity_type": "work", "entity_id": "9f000000-0000-4000-8000-000000000001",
      "work_id": "9f000000-0000-4000-8000-000000000001", "person_id": null, "proposal_id": null,
      "request_id": "8e2b5a0c-0000-4000-8000-000000000001", "summary": "Work created: Night Freight" },
    { "id": "a1e00000-0000-4000-8000-000000000001", "occurred_at": "2026-11-07T15:00:00.000Z",
      "relation": "about_token",
      "actor": {"kind": "user", "id": "0b7e0000-0000-4000-8000-000000000001", "label": "user:ada"},
      "sponsor_user_id": null,
      "action": "agent_token.created", "entity_type": "agent_token", "entity_id": "c2d00000-0000-4000-8000-000000000001",
      "work_id": null, "person_id": null, "proposal_id": null,
      "request_id": "8e2b5a0c-0000-4000-8000-000000000000", "summary": "Agent token agent:malcador issued" } ],
  "total": 2, "limit": 50, "offset": 0 }
```

### 8.11 M2: conventions, changed M1 shapes and new codes

Sections 8.11–8.25 specify every M2 row of §7. The Pydantic models in `backend/accession/schemas/`
are the machine-readable form, and `accession.schemas.registry.M2_ROUTES` maps each route to its
models (§8.25). Every JSON block preceded by an `example:` marker in these sections is checked
against its model by `tests/contract/test_m2_contract.py`: every key must be documented, and
nothing documented may be missing. IDs in examples are shortened UUIDs from the domain-model §8
universe (`W1`, `R1` and so on, written out as valid UUIDs).

**Rules shared by all M2 routes**

- **Scopes.** Reads need `catalog:read` and writes need `catalog:write`, unless a section says
  otherwise. Writes accept `Idempotency-Key` and `?dry_run=true` and run the §5 pipeline. The
  idempotency operation is `"<METHOD> <route template>"`, for example
  `POST /api/v1/releases/{id}/identifiers`.
- **Arrays are whole sets.** `creators`, `series`, `formats`, `contents` and
  `contents[].season_coverage` are replaced as a whole on PATCH. `[]` clears a set. `null` is
  `422 null_not_allowed`. Array order is stored: creators get `position` 0..n-1, formats get
  `position` 1..n, and contents get `sequence` 1..n.
- **Child edits bump the parent** (INV-23). Changing creators, series membership or a Work
  identifier bumps the Work's `revision`. Changing formats, contents, season coverage or a
  Release identifier bumps the Release's `revision`. Each committed change bumps the revision
  exactly once.
- **Revisions.** Locations and digital providers are revisioned (PATCH needs `If-Match` or
  `expected_revision`, and GET returns `ETag`). Media formats and series groups have no revision
  (D5), so their writes take no precondition.
- **Audit actions** (all in the same transaction, INV-27):
  - `work.created` and `work.updated` (creators and series appear in `before`/`after`);
  - `release.created` and `release.updated` (formats, contents and coverage appear in
    `before`/`after`);
  - `holding.created` and `holding.updated`;
  - `identifier.added` and `identifier.removed`;
  - `media_format.created` and `media_format.updated`;
  - `location.created` and `location.updated`;
  - `digital_provider.created` and `digital_provider.updated`;
  - `series_group.created` (find-or-create through a Work write);
  - `settings.updated`.
- **Search refresh** (INV-30). A command refreshes the search document of every Work whose
  title, creators, series, Releases or identifiers it changed. For Release content changes that
  means the Works before **and** after the change (`search_index.work_ids_for_release`).
- **Unknown referenced ids** give `404 NOT_FOUND` with `details.resource_type` (`work`,
  `release`, `holding`, `person`, `location`, `digital_provider`, `identifier`,
  `media_format`, `series_group`). An unknown **format code** inside a body is a field error
  (`422 unknown_format_code`), because codes are values rather than resources.
- **Not yet wired.** Until wave 2 implements a field, the M1 commands reject it with
  `422 m2_field_not_yet_supported` at its `loc`, so a client never sees an M2 field silently
  dropped (`accession.services.catalog.commands.UNWIRED_M2_FIELDS`).

**Changed M1 shapes.** These changes are additive except the three marked *behaviour*.

| Shape / route | Change in M2 | Section |
|---|---|---|
| `WorkSummary` | adds `creators[{name, role}]`, `owned_formats[]`, `matched_on[]` | 8.12, 8.23 |
| `WorkDetail` (`GET /works/{id}`, `WorkResponse`) | adds `creators`, `series`, `identifiers`, `holdings[]` (every copy of every Release, all statuses, so the UI needs no per-Release call), `owned_formats`, `season_summary` | 8.12 |
| `ReleaseSummary` | adds `formats[]`, `identifiers[]` (`IdentifierSummary`), `coverage_label`, `ui_url` | 8.12 |
| `ReleaseDetail` (`ReleaseResponse`) | adds `formats[]`, `identifiers[]` (`IdentifierView`), `coverage_label`; `contents[]` items add `all_seasons_known`, `season_coverage[]`, `coverage_label` | 8.13 |
| `HoldingBrief` (`ReleaseDetail.holdings[]`) | adds `condition`, `owner_person`, `location`, `digital_provider` | 8.14 |
| `Holding` (`HoldingView`, `HoldingResponse`) | adds `location {id, name, path}` and `digital_provider {id, label, kind}` | 8.14 |
| `release.label` (everywhere) | falls back to the joined format names ("Blu-ray + DVD") before "Unidentified release" | 8.13 |
| `WorkFields` / `work.new` | adds `creators[]`, `series[]`, `identifiers[]` | 8.12, 8.15 |
| `NewReleaseInput` / `release.new` | adds `formats[]`, `identifiers[]`, `additional_works[]`, `season_coverage[]`, `all_seasons_known`, `content_notes` | 8.15 |
| `HoldingFields`, `HoldingPatch` | add `location_id`, `digital_provider_id`; `POST /holdings` adds `evidence` | 8.14 |
| `WorkPatch` | adds `creators`, `series` | 8.12 |
| `ReleasePatch` | adds `contents`, `formats` | 8.13 |
| `CatalogEntryRequest` | adds `evidence`; `acknowledge_duplicates` now acts (`409 POSSIBLE_DUPLICATE`) | 8.15 |
| `CatalogEntryResponse` | adds `additional_works[]`; `created` adds `additional_works[]` | 8.15 |
| `SettingsPatch` | adds `mcp_enabled`; M4 adds `providers`; v1.0 adds `allowed_hosts` | 8.24 |
| *behaviour*: `PATCH /holdings/{id}` `ownership_kind` | any change is allowed when the resulting row satisfies INV-04/05/06; the M1 code `ownership_kind_requires_place_change` is retired | 8.14 |
| *behaviour*: `GET /search` | unknown query parameters give `422 extra_forbidden` (M1 ignored them), so a misspelt filter cannot widen a result | 8.23 |
| *behaviour*: INV-08 | from M2, a `VERIFIED` Release needs ≥1 format on every write (`verified_release_requires_format`), including catalog entries | 8.13 |

**New warnings** (§3.1; each is `{code, message, details}`):

| Warning | Meaning | `details` |
|---|---|---|
| `IDENTIFIER_SCHEME_RECLASSIFIED` | The digits decided a different scheme than the one declared. | `declared`, `input_scheme`, `scheme` |
| `IDENTIFIER_STORED_AS_CUSTOM` | A wrong-check-digit barcode was stored as `CUSTOM`/`INVALID_CHECKSUM` (`accept_invalid`). | `input_scheme`, `expected_check_digit` |
| `IDENTIFIER_ALREADY_ATTACHED` | The identifier was already on this owner, so nothing changed (INV-19). | `identifier_id` |
| `IDENTIFIER_COLLISION` | The same identifier is on other Works or Releases. It is reported, never merged (D9). | `scheme`, `normalized_value`, `matches[{kind, id, identifier_id, scheme, normalized_value}]` |
| `SERIES_CREATED` | A `series[]` item named a group that did not exist, so it was created. | `series_group_id`, `name`, `kind` |
| `FORMAT_NOT_VERIFIED` (M1 code, now emitted) | The Release has no formats. | `release_id` |
| `COVERAGE_UNVERIFIED` (M1 code, now emitted) | TV content has unverified or `UNKNOWN` seasons, or `all_seasons_known: false`. | `release_id`, `work_id` |

**New field codes** (in `VALIDATION_FAILED.details.errors[]`):

| Area | Codes |
|---|---|
| Formats | `unknown_format_code`, `duplicate_format`, `too_many_formats`, `invalid_quantity`, `invalid_custom_format_code`, `format_code_taken`, `built_in_format_immutable`, `precondition_not_supported` |
| INV-05 / INV-08 | `ownership_kind_incompatible_with_formats`, `formats_incompatible_with_holdings`, `verified_release_requires_format` |
| Contents / coverage | `release_requires_content` (M1), `duplicate_release_content` (M1), `season_coverage_requires_tv_series`, `all_seasons_known_requires_tv_series`, `all_seasons_known_requires_coverage`, `duplicate_season`, `unknown_coverage_cannot_be_verified` |
| Works | `duplicate_creator`, `too_many_creators`, `duplicate_series`, `too_many_series`, `invalid_sort_index`, `work_type_change_blocked` (INV-24, now checked) |
| Holdings | `location_requires_physical`, `digital_provider_requires_digital_kind`, `condition_requires_physical` (M1) |
| Identifiers | `identifier_scheme_requires_release`, `identifier_scheme_requires_work`, `identifier_scheme_incompatible_with_work_type`, `blank_identifier`, `custom_label_requires_custom`, `symbology_requires_barcode`, `addon_requires_barcode`, `addon_conflict`, `accept_invalid_requires_barcode`, `evidence_too_large`, `evidence_addon_reserved` |
| Locations | `location_name_taken`, `location_self_parent`, `location_cycle`, `location_depth_exceeded` |
| Providers | `provider_label_taken`, `invalid_website_url` |
| Search | `invalid_<param>` (for example `invalid_format`, `invalid_owned` is `invalid_boolean`), `conflicting_filters`, `filter_not_available`, `invalid_year_range`, `sort_requires_q` |
| Any | `m2_field_not_yet_supported` (interim only, see above) |

### 8.12 Works

**`POST /api/v1/works`** (catalog:write; idempotent; dry run) creates a Work with no Releases
(INV-02). Its body is `WorkFields` (the M1 `work.new` fields plus `creators`, `series` and
`identifiers`) and has no `mode`.

<!-- example: WorkCreateRequest -->
```json
{ "type": "BOOK", "title": "The Lantern Keeper", "sort_title": "Lantern Keeper, The",
  "original_year": 1993, "primary_language": "en", "metadata_state": "VERIFIED",
  "creators": [ { "name": "Mira Example", "role": "AUTHOR", "role_detail": null } ],
  "series": [ { "name": "Lantern Cycle", "kind": "BOOK_SERIES", "label": "Book 1", "sort_index": 1 } ],
  "identifiers": [ { "scheme": "OPEN_LIBRARY_WORK", "value": "OL90001W", "source": "PROVIDER",
                     "source_detail": "openlibrary" } ] }
```

- `201 Created`, `Location: /api/v1/works/{id}`, body `WorkResponse` (a `WorkDetail` plus
  `warnings`).
- Warnings: `POSSIBLE_DUPLICATE_WORK` (M1), `SERIES_CREATED`, and `IDENTIFIER_COLLISION` when a
  provider ID is already on another Work.
- `creators[]` (≤50): `name` 1–300, `role` (creator-role enum), `role_detail` ≤100. The same name
  may appear with different roles. The same name, role and detail twice gives
  `duplicate_creator`.
- `series[]` (≤20): `{name, kind, label ≤50, sort_index}`. The group is matched on `name`
  case-insensitively plus `kind`, or created. `sort_index` is a finite number used to order
  members (a series-filtered search without `q` sorts by it).
- `identifiers[]` (≤20): `IdentifierInput` (§8.16). Only Work schemes (`OPEN_LIBRARY_WORK`,
  `TMDB_MOVIE`, `TMDB_TV`) and `CUSTOM` are allowed. Each provider scheme also needs the
  matching Work type: `OPEN_LIBRARY_WORK` → `BOOK`, `TMDB_MOVIE` → `FILM`, `TMDB_TV` →
  `TV_SERIES` (`identifier_scheme_incompatible_with_work_type`).
- Errors: `422`, and `400 INVALID_IDENTIFIER` (§8.16). A failure creates nothing.

**`GET /api/v1/works/{id}`** returns `200` and `ETag`. The M2 `WorkDetail` for W1 of
domain-model §8.1 looks like this:

<!-- example: WorkDetail -->
```json
{ "id": "5c1d0000-0000-4000-8000-000000000001", "type": "BOOK", "title": "The Lantern Keeper",
  "sort_title": "Lantern Keeper, The", "description": null, "original_year": 1993,
  "primary_language": "en", "metadata_state": "VERIFIED", "revision": 3,
  "created_at": "2026-11-07T14:03:22.120Z", "updated_at": "2026-11-07T14:10:05.004Z",
  "created_by": "user:ada", "modified_by": "user:ada",
  "creators": [ { "name": "Mira Example", "role": "AUTHOR", "role_detail": null } ],
  "series": [ { "series_group_id": "5e000000-0000-4000-8000-000000000001", "name": "Lantern Cycle",
                "kind": "BOOK_SERIES", "label": "Book 1", "sort_index": 1.0 } ],
  "identifiers": [
    { "id": "1d000000-0000-4000-8000-000000000010", "scheme": "OPEN_LIBRARY_WORK",
      "input_scheme": "OPEN_LIBRARY_WORK", "raw_value": "OL90001W", "normalized_value": "OL90001W",
      "isbn_10": null, "symbology": null, "source": "PROVIDER", "source_detail": "openlibrary",
      "custom_label": null, "validation_state": "UNCHECKED", "evidence": null,
      "created_at": "2026-11-07T14:03:22.120Z", "created_by": "user:ada" } ],
  "releases": [
    { "id": "a41e0000-0000-4000-8000-000000000001", "label": "Hardcover first edition",
      "display_name": "Hardcover first edition", "edition_name": null, "release_year": 1993,
      "metadata_state": "VERIFIED", "owned_holding_count": 1, "revision": 2,
      "formats": [ { "code": "HARDCOVER", "display_name": "Hardcover", "kind": "PHYSICAL", "quantity": 1 } ],
      "identifiers": [ { "id": "1d000000-0000-4000-8000-000000000001", "scheme": "ISBN_13",
                         "normalized_value": "9780000000019", "isbn_10": "0000000019" } ],
      "coverage_label": null, "ui_url": "https://catalog.example.lan/releases/a41e0000-0000-4000-8000-000000000001" },
    { "id": "a41e0000-0000-4000-8000-000000000002", "label": "Paperback", "display_name": "Paperback",
      "edition_name": null, "release_year": 1994, "metadata_state": "VERIFIED",
      "owned_holding_count": 2, "revision": 2,
      "formats": [ { "code": "PAPERBACK", "display_name": "Paperback", "kind": "PHYSICAL", "quantity": 1 } ],
      "identifiers": [ { "id": "1d000000-0000-4000-8000-000000000002", "scheme": "ISBN_13",
                         "normalized_value": "9780000000026", "isbn_10": "0000000027" } ],
      "coverage_label": null, "ui_url": "https://catalog.example.lan/releases/a41e0000-0000-4000-8000-000000000002" } ],
  "holdings": [
    { "id": "e93f0000-0000-4000-8000-000000000001", "ownership_kind": "PHYSICAL", "status": "OWNED",
      "condition": "GOOD", "owner_person": null,
      "location": { "id": "1c000000-0000-4000-8000-000000000002", "name": "Bookcase 1",
                    "path": ["Office", "Bookcase 1"] },
      "digital_provider": null, "revision": 1,
      "ui_url": "https://catalog.example.lan/holdings/e93f0000-0000-4000-8000-000000000001",
      "release": { "id": "a41e0000-0000-4000-8000-000000000001", "label": "Hardcover first edition" } },
    { "id": "e93f0000-0000-4000-8000-000000000002", "ownership_kind": "PHYSICAL", "status": "OWNED",
      "condition": "FAIR", "owner_person": { "id": "77aa0000-0000-4000-8000-000000000001", "display_name": "Ada" },
      "location": { "id": "1c000000-0000-4000-8000-000000000002", "name": "Bookcase 1",
                    "path": ["Office", "Bookcase 1"] },
      "digital_provider": null, "revision": 1,
      "ui_url": "https://catalog.example.lan/holdings/e93f0000-0000-4000-8000-000000000002",
      "release": { "id": "a41e0000-0000-4000-8000-000000000002", "label": "Paperback" } },
    { "id": "e93f0000-0000-4000-8000-000000000003", "ownership_kind": "PHYSICAL", "status": "OWNED",
      "condition": "POOR", "owner_person": null,
      "location": { "id": "1c000000-0000-4000-8000-000000000005", "name": "Garage", "path": ["Garage"] },
      "digital_provider": null, "revision": 1,
      "ui_url": "https://catalog.example.lan/holdings/e93f0000-0000-4000-8000-000000000003",
      "release": { "id": "a41e0000-0000-4000-8000-000000000002", "label": "Paperback" } } ],
  "owned_holding_count": 3,
  "owned_formats": ["HARDCOVER", "PAPERBACK"],
  "season_summary": null,
  "field_provenance": {},
  "images": { "total": 1, "cover_id": "1a000000-0000-4000-8000-000000000002",
    "items": [
      { "id": "1a000000-0000-4000-8000-000000000002",
        "owner": { "kind": "WORK", "id": "5c1d0000-0000-4000-8000-000000000001" },
        "role": "COVER", "is_primary": true, "position": 0, "mime_type": "image/jpeg",
        "width": 1200, "height": 1800, "byte_size": 402311,
        "sha256": "9f2c1e0d4b3a5968778695a4b3c2d1e0f9e8d7c6b5a4938271605f4e3d2c1b0a",
        "source": "USER_UPLOAD", "provider": null, "attribution": null, "source_url": null,
        "variants": [
          { "size": 320, "width": 320, "height": 480, "mime_type": "image/webp", "byte_size": 17020,
            "url": "/api/v1/images/1a000000-0000-4000-8000-000000000002/variant/320" },
          { "size": 1200, "width": 1200, "height": 1800, "mime_type": "image/webp", "byte_size": 150112,
            "url": "/api/v1/images/1a000000-0000-4000-8000-000000000002/variant/1200" } ],
        "variants_job_id": null, "created_by": "user:ada",
        "created_at": "2026-11-07T14:10:00.000Z", "updated_at": "2026-11-07T14:10:00.000Z" } ] },
  "activity": [
    {
      "person": {
        "id": "77aa0000-0000-4000-8000-000000000002",
        "display_name": "Ben"
      },
      "is_active": true,
      "permission": "edit",
      "activity_type": "READ",
      "current_session": {
        "id": "5e550000-0000-4000-8000-000000000004",
        "person": {
          "id": "77aa0000-0000-4000-8000-000000000002",
          "display_name": "Ben"
        },
        "work": {
          "id": "5c1d0000-0000-4000-8000-000000000001",
          "type": "BOOK",
          "title": "The Lantern Keeper"
        },
        "activity_type": "READ",
        "state": "READING",
        "tracking_level": "WORK",
        "started_on": "2026-11-01",
        "completed_on": null,
        "release": null,
        "holding": null,
        "external_reference_url": null,
        "is_current": true,
        "allowed_transitions": [
          "PAUSED",
          "COMPLETED",
          "DID_NOT_FINISH"
        ],
        "can_edit": true,
        "revision": 1,
        "created_at": "2026-11-01T18:30:00.000Z",
        "updated_at": "2026-11-01T18:30:00.000Z",
        "created_by": "user:ben",
        "modified_by": "user:ben",
        "ui_url": "https://catalog.example.lan/works/5c1d0000-0000-4000-8000-000000000001"
      },
      "session_count": 1,
      "completed_count": 0,
      "last_completed_on": null
    },
    {
      "person": {
        "id": "77aa0000-0000-4000-8000-000000000003",
        "display_name": "Cleo"
      },
      "is_active": true,
      "permission": "view",
      "activity_type": "READ",
      "current_session": {
        "id": "5e550000-0000-4000-8000-000000000005",
        "person": {
          "id": "77aa0000-0000-4000-8000-000000000003",
          "display_name": "Cleo"
        },
        "work": {
          "id": "5c1d0000-0000-4000-8000-000000000001",
          "type": "BOOK",
          "title": "The Lantern Keeper"
        },
        "activity_type": "READ",
        "state": "PAUSED",
        "tracking_level": "WORK",
        "started_on": "2026-10-12",
        "completed_on": null,
        "release": {
          "id": "a41e0000-0000-4000-8000-000000000001",
          "label": "Hardcover first edition"
        },
        "holding": {
          "id": "e93f0000-0000-4000-8000-000000000001",
          "ownership_kind": "PHYSICAL",
          "status": "OWNED"
        },
        "external_reference_url": null,
        "is_current": true,
        "allowed_transitions": [
          "READING",
          "COMPLETED",
          "DID_NOT_FINISH"
        ],
        "can_edit": false,
        "revision": 2,
        "created_at": "2026-10-12T19:00:00.000Z",
        "updated_at": "2026-10-20T08:15:00.000Z",
        "created_by": "user:ada",
        "modified_by": "user:ada",
        "ui_url": "https://catalog.example.lan/works/5c1d0000-0000-4000-8000-000000000001"
      },
      "session_count": 1,
      "completed_count": 0,
      "last_completed_on": null
    }
  ],
  "ui_url": "https://catalog.example.lan/works/5c1d0000-0000-4000-8000-000000000001" }
```

- `activity` (M5, §12.5): one entry per person the caller may view who has a session on this
  Work; `null` without `activity:read` and in write responses (§12.1 A15).
- `creators`, `series` and `identifiers` come in stored order (creator `position`; series by
  group name then id; identifiers by `scheme`, `normalized_value`, then id). `match_key` is
  never returned.
- `releases[]` keep the M1 order: `release_year` (nulls last), `created_at`, `id`.
- `holdings[]` lists every Holding of every Release of the Work in **all** statuses, ordered by
  the release order above, then `created_at`, then `id`. A Holding in a multi-work Release
  appears under each of its Works. `owned_holding_count` counts **distinct** `OWNED` holdings
  (the trilogy box counts once, domain-model §8.4).
- `owned_formats` lists the distinct format codes of Releases that have ≥1 `OWNED` holding, in
  registry `sort_order`. Releases with no formats contribute nothing.
- `season_summary` is `null` unless `type` is `TV_SERIES`. For TV it is computed over the Work's
  Releases that have ≥1 `OWNED` holding. Each season lists every owned Release that covers it,
  with that row's own status and verification. `best_status` is the strongest of
  `COMPLETE` > `PARTIAL` > `UNKNOWN`, and `verified` is true only when a row with that status is
  verified. `releases_not_fully_listed` lists owned Releases whose content has
  `all_seasons_known: false`. The `label` never claims "complete series". For domain-model §8.5:

<!-- example: SeasonSummary -->
```json
{ "seasons": [
    { "season_number": 0, "label": "Specials", "best_status": "PARTIAL", "verified": false,
      "releases": [ { "release_id": "a41e0000-0000-4000-8000-000000000010", "coverage_status": "PARTIAL",
                      "verified": false, "episode_subset": null } ] },
    { "season_number": 1, "label": "Season 1", "best_status": "UNKNOWN", "verified": false,
      "releases": [ { "release_id": "a41e0000-0000-4000-8000-000000000009", "coverage_status": "UNKNOWN",
                      "verified": false, "episode_subset": null } ] },
    { "season_number": 9, "label": "Season 9", "best_status": "PARTIAL", "verified": true,
      "releases": [ { "release_id": "a41e0000-0000-4000-8000-000000000010", "coverage_status": "PARTIAL",
                      "verified": true, "episode_subset": "E1–E12" } ] } ],
  "owned_release_count": 3,
  "releases_not_fully_listed": ["a41e0000-0000-4000-8000-000000000011"],
  "label": "Seasons 1–9 and specials represented in owned releases; 1 owned release with seasons not fully listed" }
```

(Seasons 2–8 are omitted from this example for brevity; a real response lists every season
present.) The label grammar comes from `accession.domain.coverage.season_summary`.

**`PATCH /api/v1/works/{id}`** (M1, plus M2 fields):

<!-- example: WorkPatch -->
```json
{ "creators": [ { "name": "Mira Example", "role": "AUTHOR", "role_detail": null },
                { "name": "Ben Example", "role": "ILLUSTRATOR", "role_detail": "maps" } ],
  "series": [],
  "expected_revision": 3 }
```

- `creators` and `series` replace the whole set. `[]` clears it, and `null` gives
  `null_not_allowed`.
- Identifiers are not patchable here. Use §8.16.
- `type` (INV-24) is checked from M2: `work_type_change_blocked` while season coverage rows
  exist under the Work's contents, and in M5 also while activity sessions exist. Moving to
  `TV_SERIES` sets `all_seasons_known = 0` on every content row of the Work; moving away sets it
  to NULL. Each affected Release gets a revision bump and a `release.updated` audit row.
  A type change that would break a Work identifier's type rule is
  `identifier_scheme_incompatible_with_work_type` (remove the identifier first).
- `200` returns `WorkResponse`.

**`GET /api/v1/works/{id}/releases`** (catalog:read) returns a page (§4) of `ReleaseSummary`
items: the same items as `WorkDetail.releases`, in the same order, with
`?limit&offset&sort=release_year|-release_year|-created_at` (default `release_year`, which is the
order above). An unknown Work gives `404`.

<!-- example: ReleaseSummaryPage -->
```json
{ "items": [
    { "id": "a41e0000-0000-4000-8000-000000000008", "label": "Starfall Trilogy 4K Collection",
      "display_name": "Starfall Trilogy 4K Collection", "edition_name": null, "release_year": null,
      "metadata_state": "VERIFIED", "owned_holding_count": 1, "revision": 1,
      "formats": [ { "code": "UHD_4K_BLURAY", "display_name": "4K UHD Blu-ray", "kind": "PHYSICAL", "quantity": 3 },
                   { "code": "BLU_RAY", "display_name": "Blu-ray", "kind": "PHYSICAL", "quantity": 3 } ],
      "identifiers": [ { "id": "1d000000-0000-4000-8000-000000000054", "scheme": "UPC_A",
                         "normalized_value": "099999000054", "isbn_10": null } ],
      "coverage_label": null, "ui_url": "https://catalog.example.lan/releases/a41e0000-0000-4000-8000-000000000008" } ],
  "total": 1, "limit": 50, "offset": 0 }
```

**`WorkSummary`** (list and search items) adds `creators` (name and role, in credit order),
`owned_formats` (as in `WorkDetail`) and `matched_on` (§8.23; `[]` outside a text search).

### 8.13 Releases

**`POST /api/v1/releases`** (catalog:write; idempotent; dry run) creates a Release of
**existing** Works. Use `POST /catalog-entries` to create Works and a Release together.

<!-- example: ReleaseCreateRequest -->
```json
{ "display_name": "Seasons 6–9 Box", "edition_name": null, "publisher_or_studio": null,
  "release_year": null, "release_date": null, "region_code": "1", "language": "en",
  "packaging": "Box set", "cut": null, "metadata_state": "VERIFIED", "notes": null,
  "contents": [
    { "work_id": "d0730000-0000-4000-8000-000000000007", "content_role": "MAIN", "notes": null,
      "all_seasons_known": true,
      "season_coverage": [
        { "season_number": 0, "coverage_status": "PARTIAL", "verified": false, "episode_subset": null,
          "notes": "Two specials listed on the back cover" },
        { "season_number": 6, "coverage_status": "COMPLETE", "verified": true, "episode_subset": null,
          "notes": "Disc menus checked by Ada" },
        { "season_number": 7, "coverage_status": "COMPLETE", "verified": true },
        { "season_number": 8, "coverage_status": "COMPLETE", "verified": true },
        { "season_number": 9, "coverage_status": "PARTIAL", "verified": true, "episode_subset": "E1–E12",
          "notes": "Box contains Season 9 Part 1 only" } ] } ],
  "formats": [ { "code": "DVD", "quantity": null, "description": null, "technical_notes": "Region 1" } ],
  "identifiers": [ { "scheme": "UPC_A", "value": "099999000078", "symbology": "UPC_A", "source": "OPTICAL_SCAN" } ],
  "acknowledge_duplicates": false }
```

- `contents[]` (1–50) is required. `sequence` follows array order. Each `work_id` must exist
  (`404`) and may appear once (`duplicate_release_content`). An empty array gives
  `too_short`, the schema form of `release_requires_content`.
- `all_seasons_known` and `season_coverage` apply only to `TV_SERIES` Works (INV-11).
  For TV content, `all_seasons_known` defaults to `false`; for other content, sending either
  field gives `all_seasons_known_requires_tv_series` / `season_coverage_requires_tv_series`.
  `all_seasons_known: true` needs ≥1 coverage row (`all_seasons_known_requires_coverage`).
  `season_number` is 0–999 (0 = specials) and unique per content (`duplicate_season`).
  `UNKNOWN` cannot be `verified` (`unknown_coverage_cannot_be_verified`). Nothing is inferred
  (INV-12): the server stores only what was sent.
- `formats[]` (≤20): `{code, quantity (1–1000 or null = unknown), description ≤200,
  technical_notes ≤500}`. The codes come from the registry (`unknown_format_code`), each once
  (`duplicate_format`). `metadata_state: "VERIFIED"` needs ≥1 format
  (`verified_release_requires_format`, INV-08).
- `identifiers[]` (≤20): `IdentifierInput` (§8.16) with Release schemes or `CUSTOM`.
- **Duplicates.** If an identifier matches one stored on an existing Release (barcodes by
  `match_key`, provider IDs by `(scheme, normalized_value)`; `CUSTOM` values never count), the
  result is `409 POSSIBLE_DUPLICATE`. Resend with `acknowledge_duplicates: true` to create the
  Release anyway (it then carries an `IDENTIFIER_COLLISION` warning), or add a Holding to the
  existing Release instead:

<!-- example: ErrorEnvelope -->
```json
{ "error": { "code": "POSSIBLE_DUPLICATE",
    "message": "A release with this identifier already exists.",
    "details": { "matches": [ { "release_id": "a41e0000-0000-4000-8000-000000000010",
                                "work_ids": ["d0730000-0000-4000-8000-000000000007"],
                                "scheme": "UPC_A", "normalized_value": "099999000078", "owned_count": 1 } ] },
    "hint": "Add a holding to the existing release, or resend with acknowledge_duplicates: true.",
    "request_id": "req_4c1e" } }
```

- `201 Created` returns `ReleaseResponse`, with `Location: /api/v1/releases/{id}`. Warnings:
  `FORMAT_NOT_VERIFIED`, `COVERAGE_UNVERIFIED`, `IDENTIFIER_SCHEME_RECLASSIFIED`,
  `IDENTIFIER_STORED_AS_CUSTOM`, `IDENTIFIER_COLLISION`.

**`GET /api/v1/releases/{id}`** (M2 shape) for R10:

<!-- example: ReleaseDetail -->
```json
{ "id": "a41e0000-0000-4000-8000-000000000010", "label": "Seasons 6–9 Box",
  "display_name": "Seasons 6–9 Box", "edition_name": null, "publisher_or_studio": null,
  "release_year": null, "release_date": null, "region_code": "1", "language": "en",
  "packaging": "Box set", "cut": null, "metadata_state": "VERIFIED", "notes": null,
  "formats": [ { "code": "DVD", "display_name": "DVD", "kind": "PHYSICAL", "quantity": null,
                 "description": null, "technical_notes": "Region 1" } ],
  "identifiers": [
    { "id": "1d000000-0000-4000-8000-000000000078", "scheme": "UPC_A", "input_scheme": "UPC_A",
      "raw_value": "099999000078", "normalized_value": "099999000078", "isbn_10": null,
      "symbology": "UPC_A", "source": "OPTICAL_SCAN", "source_detail": null, "custom_label": null,
      "validation_state": "VALID", "evidence": null,
      "created_at": "2026-11-07T14:03:22.120Z", "created_by": "user:ada" } ],
  "contents": [
    { "work": { "id": "d0730000-0000-4000-8000-000000000007", "type": "TV_SERIES", "title": "Field Office" },
      "sequence": 1, "content_role": "MAIN", "notes": null, "all_seasons_known": true,
      "season_coverage": [
        { "season_number": 0, "coverage_status": "PARTIAL", "verified": false, "episode_subset": null,
          "notes": "Two specials listed on the back cover" },
        { "season_number": 6, "coverage_status": "COMPLETE", "verified": true, "episode_subset": null,
          "notes": "Disc menus checked by Ada" },
        { "season_number": 7, "coverage_status": "COMPLETE", "verified": true, "episode_subset": null, "notes": null },
        { "season_number": 8, "coverage_status": "COMPLETE", "verified": true, "episode_subset": null, "notes": null },
        { "season_number": 9, "coverage_status": "PARTIAL", "verified": true, "episode_subset": "E1–E12",
          "notes": "Box contains Season 9 Part 1 only" } ],
      "coverage_label": "Seasons 6–8 complete (verified); Season 9 partial (E1–E12); Specials partial (unverified)" } ],
  "coverage_label": "Seasons 6–8 complete (verified); Season 9 partial (E1–E12); Specials partial (unverified)",
  "holdings": [
    { "id": "e93f0000-0000-4000-8000-000000000011", "ownership_kind": "PHYSICAL", "status": "OWNED",
      "condition": null, "owner_person": null,
      "location": { "id": "1c000000-0000-4000-8000-000000000004", "name": "Movie shelf",
                    "path": ["Living Room", "Movie shelf"] },
      "digital_provider": null, "revision": 1,
      "ui_url": "https://catalog.example.lan/holdings/e93f0000-0000-4000-8000-000000000011" } ],
  "revision": 1, "created_at": "2026-11-07T14:03:22.120Z", "updated_at": "2026-11-07T14:03:22.120Z",
  "created_by": "user:ada", "modified_by": "user:ada",
  "field_provenance": {
    "display_name": { "source": "MANUAL_ENTRY", "evidence": null, "confidence": null,
      "at": "2026-11-07T14:03:22.120Z", "accepted_by": "user:ada", "user_confirmed": true,
      "candidate_id": null, "provider": null, "ai": null } },
  "images": { "total": 0, "cover_id": null, "items": [] },
  "ui_url": "https://catalog.example.lan/releases/a41e0000-0000-4000-8000-000000000010" }
```

- `label` is `display_name`, else `edition_name`, else the format display names joined with
  " + " in `position` order, else "Unidentified release". It is never stored.
- `formats[]` come in `position` order. `season_coverage[]` is ordered by `season_number`.
  `identifiers[]` follow the `WorkDetail` order. `holdings[]` keep the M1 order (`created_at`,
  `id`).
- `contents[].coverage_label` is the rendered coverage of one TV content
  (`accession.domain.coverage.content_coverage_label`). Seasons with equal status, verification
  and episode subset are grouped into en-dash ranges, specials come last, and `UNKNOWN` rows read
  "listed" with a single trailing "episode coverage unverified". "other seasons unknown" is
  appended when `all_seasons_known` is false, and no rows give "Coverage unknown". Non-TV
  content has `all_seasons_known: null`, `season_coverage: []` and `coverage_label: null`.
- The Release-level `coverage_label` is `null` without TV content, the content label for one TV
  content, and `"<title>: <label>"` joined with " | " for several.

**`PATCH /api/v1/releases/{id}`** (If-Match required) adds `contents` and `formats`:

<!-- example: ReleasePatch -->
```json
{ "formats": [ { "code": "BLU_RAY", "quantity": 1 }, { "code": "DVD", "quantity": 1 } ],
  "contents": [ { "work_id": "c0ff0000-0000-4000-8000-000000000003", "content_role": "MAIN" } ],
  "expected_revision": 1 }
```

- Both are whole-set replacements, re-checked as on create (INV-01, 05, 08, 10, 11) against the
  resulting Release.
- In `contents[]`, an item for a Work **already** in the Release that omits `season_coverage` or
  `all_seasons_known` keeps the stored value. To clear the coverage, send `[]`; that also
  resets a kept `all_seasons_known` to `false`.
- A new format set that leaves an existing Holding incompatible (INV-05) gives
  `formats_incompatible_with_holdings`, with the offending holding ids in the message and in
  `details.holding_ids`. Every Holding counts, including `NO_LONGER_OWNED`/`LOST` ones (status
  can move back to `OWNED` freely, INV-07): move them to a matching Release or change their
  `ownership_kind` first.
- Removing a Work from `contents` is rejected in M5+ while activity sessions on that Release
  reference it (INV-17).
- Identifiers have their own routes (§8.16).

**`GET /api/v1/releases/{id}/holdings`** (catalog:read) returns a page of full `Holding`
objects (§8.14) for the Release. It takes `?status=OWNED,LOST&ownership_kind=…&limit&offset` and
sorts by `created_at`, then `id`. An unknown Release gives `404`.

### 8.14 Holdings

**`POST /api/v1/holdings`** adds `location_id`, `digital_provider_id` and `evidence`:

<!-- example: HoldingCreateRequest -->
```json
{ "release_id": "a41e0000-0000-4000-8000-000000000003", "ownership_kind": "OWNED_FILE",
  "status": "OWNED", "owner_person_id": null, "location_id": null,
  "digital_provider_id": "d1000000-0000-4000-8000-000000000002", "condition": null,
  "acquired_on": null, "purchase_amount_minor": null, "currency_code": null,
  "notes": "Personal rip of H4",
  "evidence": { "identifiers": [ { "scheme": "UPC_A", "value": "099999000016", "symbology": "UPC_A" } ] } }
```

- INV-04: `location_id` only on `PHYSICAL` (`location_requires_physical`), and
  `digital_provider_id` only on `OWNED_FILE`/`STOREFRONT_ENTITLEMENT`
  (`digital_provider_requires_digital_kind`). Both are optional. An unknown id gives `404`.
- INV-05, when the Release has ≥1 format: `PHYSICAL` needs a `PHYSICAL` format and
  `STOREFRONT_ENTITLEMENT` needs a `DIGITAL` one. `OWNED_FILE` fits any Release (a rip of the
  household's disc is an `OWNED_FILE` Holding of the disc's Release, as with H5 here). The error
  code is `ownership_kind_incompatible_with_formats`.
- `evidence.identifiers[]` (≤10, `{scheme?, value, symbology?}`) holds the codes the client read.
  It is used only by the review policy (§6.2). `exact_identifier_evidence` is true when one of
  them, classified as in §8.16 lookup, matches an identifier stored on the target Release. The
  claim alone is never evidence, and evidence never changes stored data.
- `201` returns `HoldingResponse`.

**`Holding`** (M2 shape), H5 of domain-model §8.2:

<!-- example: HoldingView -->
```json
{ "id": "e93f0000-0000-4000-8000-000000000005",
  "release": { "id": "a41e0000-0000-4000-8000-000000000003", "label": "DVD" },
  "works": [ { "id": "b60a0000-0000-4000-8000-000000000002", "type": "FILM", "title": "Orchard Field" } ],
  "ownership_kind": "OWNED_FILE", "status": "OWNED", "owner_person": null, "location": null,
  "digital_provider": { "id": "d1000000-0000-4000-8000-000000000002", "label": "Home NAS", "kind": "LOCAL_STORAGE" },
  "condition": null, "acquired_on": null, "purchase_amount_minor": null, "currency_code": null,
  "notes": "Personal rip of H4", "revision": 1,
  "created_at": "2026-11-07T14:03:22.120Z", "updated_at": "2026-11-07T14:03:22.120Z",
  "created_by": "user:ada", "modified_by": "user:ada",
  "images": { "total": 0, "cover_id": null, "items": [] },
  "ui_url": "https://catalog.example.lan/holdings/e93f0000-0000-4000-8000-000000000005" }
```

`location.path` lists names from the root down to the location, inclusive. It is computed on
read, so moving a shelf (§8.18) changes paths without touching any Holding (M2-06: "copy moves do
not rewrite the Release").

**`PATCH /api/v1/holdings/{id}`** (If-Match required) adds `location_id` and
`digital_provider_id`. **Behaviour change:** `ownership_kind` may change whenever the
**resulting** row satisfies INV-04, INV-05 and INV-06. Send the matching place change in the same
PATCH:

<!-- example: HoldingPatch -->
```json
{ "ownership_kind": "OWNED_FILE", "location_id": null, "condition": null,
  "digital_provider_id": "d1000000-0000-4000-8000-000000000002", "expected_revision": 2 }
```

- A kind change that leaves a stored `location_id`, `digital_provider_id` or `condition` in
  place gives the INV-04/06 code for that field. The M1 code
  `ownership_kind_requires_place_change` is no longer emitted.
- Moving a copy (`location_id`) changes only the Holding: its revision, its audit row and none of
  the Release.
- `release_id` changes re-check INV-05 against the new Release's formats.

### 8.15 `POST /api/v1/catalog-entries` (M2 additions)

The matrix and status codes of §8.5 are unchanged. The M2 fields are:

<!-- example: CatalogEntryRequest -->
```json
{ "work": { "mode": "new", "type": "FILM", "title": "Starfall", "metadata_state": "VERIFIED",
            "creators": [ { "name": "Noor Example", "role": "DIRECTOR" } ],
            "series": [ { "name": "Starfall", "kind": "FILM_FRANCHISE", "label": "1", "sort_index": 1 } ] },
  "release": { "mode": "new", "display_name": "Starfall Trilogy 4K Collection", "metadata_state": "VERIFIED",
               "content_role": "MAIN",
               "formats": [ { "code": "UHD_4K_BLURAY", "quantity": 3 }, { "code": "BLU_RAY", "quantity": 3 } ],
               "identifiers": [ { "scheme": "UPC_A", "value": "099999000054", "symbology": "UPC_A",
                                  "source": "OPTICAL_SCAN" } ],
               "additional_works": [
                 { "mode": "new", "type": "FILM", "title": "Starfall: Ascent", "metadata_state": "VERIFIED" },
                 { "mode": "existing", "work_id": "c0ff0000-0000-4000-8000-000000000006", "content_role": "MAIN" } ] },
  "holding": { "ownership_kind": "PHYSICAL", "location_id": "1c000000-0000-4000-8000-000000000004" },
  "acknowledge_duplicates": false }
```

- `work.new` gains `creators`, `series` and `identifiers` (as in `POST /works`).
- `release.new` gains:
  - `formats` and `identifiers` (as in `POST /releases`);
  - `season_coverage`, `all_seasons_known` and `content_notes` for the entry Work's content row
    (sequence 1);
  - `additional_works[]` (≤49): `{mode: "new", …WorkFields}` or `{mode: "existing", work_id}`,
    each with optional `content_role`, `content_notes`, `all_seasons_known` and
    `season_coverage`. They become sequences 2..n **in array order**. The `sequence` field in
    the M0 sketch of §8.5 is dropped, because the order is the sequence.
- A Work may appear only once across `work` and `additional_works`
  (`duplicate_release_content`).
- `holding` gains `location_id` and `digital_provider_id` (§8.14).
- `evidence` (top level; §8.14) applies when `release.mode` is `existing`.
- `409 POSSIBLE_DUPLICATE` applies to `release.new` exactly as in §8.13. Nothing is created
  until it is acknowledged.
- `additional_works[].mode: "new"` items get `POSSIBLE_DUPLICATE_WORK` warnings like `work.new`.

<!-- example: CatalogEntryResponse -->
```json
{ "work": { "id": "c0ff0000-0000-4000-8000-000000000004", "type": "FILM", "title": "Starfall",
            "metadata_state": "VERIFIED", "revision": 1,
            "ui_url": "https://catalog.example.lan/works/c0ff0000-0000-4000-8000-000000000004" },
  "additional_works": [
    { "id": "c0ff0000-0000-4000-8000-000000000005", "type": "FILM", "title": "Starfall: Ascent",
      "metadata_state": "VERIFIED", "revision": 1,
      "ui_url": "https://catalog.example.lan/works/c0ff0000-0000-4000-8000-000000000005" },
    { "id": "c0ff0000-0000-4000-8000-000000000006", "type": "FILM", "title": "Starfall: Horizon",
      "metadata_state": "VERIFIED", "revision": 4,
      "ui_url": "https://catalog.example.lan/works/c0ff0000-0000-4000-8000-000000000006" } ],
  "release": { "id": "a41e0000-0000-4000-8000-000000000008", "label": "Starfall Trilogy 4K Collection",
               "metadata_state": "VERIFIED", "revision": 1,
               "ui_url": "https://catalog.example.lan/releases/a41e0000-0000-4000-8000-000000000008" },
  "holding": { "id": "e93f0000-0000-4000-8000-000000000009", "ownership_kind": "PHYSICAL", "status": "OWNED",
               "revision": 1, "ui_url": "https://catalog.example.lan/holdings/e93f0000-0000-4000-8000-000000000009" },
  "created": { "work": true, "release": true, "holding": true, "additional_works": [true, false] },
  "attached_image_id": null,
  "warnings": [] }
```

### 8.16 Identifiers

`IdentifierInput` is used by the `identifiers[]` arrays and as the body of the attach routes:

| Field | Rules |
|---|---|
| `scheme` | input-scheme enum (stored schemes plus `ISBN_10`, `UPC_E`) |
| `value` | 1–64 characters, kept verbatim as `raw_value` (separators included). A typed whitespace-separated 2/5-digit add-on token is split off into `evidence.addon`. A blank value gives `blank_identifier`. |
| `symbology` | symbology enum. Allowed on barcode schemes and `CUSTOM` (`symbology_requires_barcode`). It is evidence: the digits decide. |
| `source` | identifier-source enum, default `MANUAL_ENTRY` |
| `source_detail` | ≤100 |
| `custom_label` | ≤100, `CUSTOM` only (`custom_label_requires_custom`) |
| `evidence` | JSON object ≤4096 bytes (`evidence_too_large`). The key `addon` is reserved (`evidence_addon_reserved`). |
| `addon` | `^[0-9]{2}$` or `^[0-9]{5}$`, barcodes only. Stored as `evidence.addon = {symbology: EAN_2/EAN_5, value}`, never classified (§9). A typed add-on token in `value` that differs from `addon` gives `addon_conflict`. |
| `accept_invalid` | strict boolean, barcodes only. A wrong check digit is stored as `CUSTOM`/`INVALID_CHECKSUM` (Release owners only). It never applies to `UNSUPPORTED` input. |

Processing (`accession.domain.identifier_rules`), in order:

1. **Owner by scheme** on the declared scheme gives a `422`. GTIN-family/ISBN input schemes,
   `OPEN_LIBRARY_EDITION` and `GOOGLE_BOOKS_VOLUME` belong to a Release
   (`identifier_scheme_requires_release`). `OPEN_LIBRARY_WORK`, `TMDB_MOVIE` and `TMDB_TV` belong
   to a Work of the matching type (`identifier_scheme_requires_work`,
   `identifier_scheme_incompatible_with_work_type`). `CUSTOM` belongs to either.
2. **Barcodes** are classified by `classify(value, symbology, None)`. A `VALID` code is stored
   canonical per domain-model §6, with `input_scheme` = the classified input scheme (a 978/979
   code declared `EAN_13` keeps `EAN_13`, §8.1). With no `symbology`, a declared `UPC_E`/`EAN_8`
   is the classifier's symbology hint, but the stored `symbology` stays NULL. A declared scheme
   that matches neither the input nor the stored scheme adds `IDENTIFIER_SCHEME_RECLASSIFIED`.
3. **Invalid barcodes** give `400 INVALID_IDENTIFIER` (below), unless `accept_invalid` is set
   (rule above).
4. **Provider IDs** are trimmed (Open Library IDs are upper-cased) and must match
   `OPEN_LIBRARY_WORK ^OL[1-9][0-9]{0,11}W$`, `OPEN_LIBRARY_EDITION ^OL[1-9][0-9]{0,11}M$`,
   `GOOGLE_BOOKS_VOLUME ^[A-Za-z0-9_-]{6,40}$`, or `TMDB_MOVIE`/`TMDB_TV ^[1-9][0-9]{0,9}$`.
   A mismatch is `400 INVALID_IDENTIFIER` with warning `MALFORMED_PROVIDER_ID`. They are stored
   `UNCHECKED`.
5. **`CUSTOM`** values are trimmed and stored `UNCHECKED`.
6. **Collisions** (INV-19, D9). The same identifier already on this owner is a no-op (below).
   The same identifier on other owners adds `IDENTIFIER_COLLISION`. Equality is `match_key` for
   barcodes and `(scheme, normalized_value)` otherwise, matching the partial unique indexes.

`400 INVALID_IDENTIFIER` (§3) `details` gain `loc` (where the bad value is: `["body","value"]`,
`["body","release","identifiers",0,"value"]` or `["query","value"]`) and `declared_scheme`:

<!-- example: ErrorEnvelope -->
```json
{ "error": { "code": "INVALID_IDENTIFIER", "message": "The check digit is wrong. Rescan, or resend with accept_invalid: true.",
    "details": { "scheme_guess": "UPC_A", "raw": "099999000105", "expected_check_digit": "8",
                 "warnings": [], "loc": ["body", "value"], "declared_scheme": "UPC_A" },
    "hint": "Rescan the barcode; to keep the printed code anyway, resend with accept_invalid: true.",
    "request_id": "req_9a0d" } }
```

**`POST /api/v1/releases/{id}/identifiers`** and **`POST /api/v1/works/{id}/identifiers`**
(catalog:write; idempotent; dry run). `If-Match`/`expected_revision` is **optional**. When given,
it must equal the owner's current revision (`409 REVISION_CONFLICT`). Clients that attach several
codes in a row can omit it, because an attach never overwrites anything.

<!-- example: IdentifierAttachRequest -->
```json
{ "scheme": "EAN_13", "value": "9780000000026", "symbology": "EAN_13", "source": "OPTICAL_SCAN",
  "addon": "52495", "evidence": { "device": "kitchen-phone" } }
```

- `201 Created` (`Location: /api/v1/identifiers/{id}`) adds the row and bumps the owner's
  revision. The audit action is `identifier.added`, and the owner's Works are reindexed.
- `200` with `created: false` and warning `IDENTIFIER_ALREADY_ATTACHED` means the identifier
  was already on this owner. Nothing is written: no revision bump and no audit row, the same as
  an unchanged PATCH (R1-21).

<!-- example: IdentifierAttachResponse -->
```json
{ "identifier": { "id": "1d000000-0000-4000-8000-000000000002", "scheme": "ISBN_13", "input_scheme": "EAN_13",
                  "raw_value": "9780000000026", "normalized_value": "9780000000026", "isbn_10": "0000000027",
                  "symbology": "EAN_13", "source": "OPTICAL_SCAN", "source_detail": null, "custom_label": null,
                  "validation_state": "VALID",
                  "evidence": { "device": "kitchen-phone", "addon": { "symbology": "EAN_5", "value": "52495" } },
                  "created_at": "2026-11-07T14:03:22.120Z", "created_by": "user:ada" },
  "owner": { "kind": "RELEASE", "id": "a41e0000-0000-4000-8000-000000000002", "revision": 3,
             "ui_url": "https://catalog.example.lan/releases/a41e0000-0000-4000-8000-000000000002" },
  "created": true,
  "warnings": [] }
```

**`DELETE /api/v1/identifiers/{id}`** (catalog:write; idempotent; dry run; `If-Match` optional,
checked against the **owner's** revision) removes the row. Identifiers are immutable, so a
correction is a delete plus an add. It returns `200` with the removed row and the owner's new
revision (`IdentifierDeleteResponse`: `{identifier, owner, warnings}`). The audit action is
`identifier.removed`. An unknown id gives `404`. A retry with the same `Idempotency-Key` replays
the `200`, and a fresh `DELETE` of a removed id gives `404`.

**`GET /api/v1/identifiers/lookup?value=&scheme=&symbology=`** (catalog:read; unpaginated). It
applies the lookup rule of domain-model §6:

- with no `scheme` or a barcode scheme: classify, then match `match_key`;
- with a provider or `CUSTOM` scheme: normalise as on attach, then match
  `(scheme, normalized_value)`.

An invalid code gives `400 INVALID_IDENTIFIER` (`loc: ["query","value"]`). No match is `200` with
`matches: []`. Every match is returned (plan §5.3 rule 4), Releases before Works, then by
label and id.

<!-- example: IdentifierLookupResponse -->
```json
{ "input": { "scheme": null, "value": "0099999000016", "symbology": "EAN_13" },
  "classification": { "input_scheme": "EAN_13", "scheme": "UPC_A", "normalized_value": "099999000016",
                      "validation_state": "VALID", "isbn_10": null },
  "matches": [
    { "kind": "RELEASE", "release_id": "a41e0000-0000-4000-8000-000000000003",
      "work_ids": ["b60a0000-0000-4000-8000-000000000002"], "label": "DVD", "metadata_state": "VERIFIED",
      "confidence": "EXACT_IDENTIFIER", "source": "local", "identifier_id": "1d000000-0000-4000-8000-000000000016",
      "scheme": "UPC_A", "normalized_value": "099999000016", "owned_holding_count": 2,
      "ui_url": "https://catalog.example.lan/releases/a41e0000-0000-4000-8000-000000000003" } ],
  "warnings": [ { "code": "UPC_A_AS_EAN13", "message": "A 13-digit EAN starting with 0 was read as its UPC-A.", "details": {} } ] }
```

- A `WORK` match (a provider ID stored on a Work) has `release_id: null`, `work_ids: [work id]`,
  `label` = the Work title and `owned_holding_count` = the Work's distinct `OWNED` holdings. A
  Work match is still not a known retail Release (plan §5.3 rule 5).
- For provider/`CUSTOM` lookups, `classification` has `input_scheme` = `scheme`,
  `validation_state: "UNCHECKED"` and `isbn_10: null`.
- The `matches[]` items are the same `IdentifierMatch` objects that the §9.1 resolve result lists.

### 8.17 Media formats

**`GET /api/v1/media-formats`** (catalog:read) returns a page of `MediaFormatView`
`{code, display_name, kind, built_in, sort_order, release_count}`. It takes
`?kind=PHYSICAL|DIGITAL&built_in=true|false&limit&offset` and sorts by `sort_order`, then `code`.
**`GET /api/v1/media-formats/{code}`** returns one item (`404` if unknown; no `ETag`, because
there is no revision).

**`POST /api/v1/media-formats`** (catalog:write; idempotent; dry run) creates a custom format.

<!-- example: MediaFormatCreate -->
```json
{ "code": "CUSTOM_LASERDISC", "display_name": "LaserDisc", "kind": "PHYSICAL", "sort_order": 95 }
```

- `code` must match `^CUSTOM_[A-Z0-9_]{1,32}$` (`string_pattern_mismatch`) and be unused
  (`format_code_taken`). `display_name` is 1–60 characters. `sort_order` is 0–1 000 000 (default
  1000; built-ins use 10–140).
- `201`, `Location: /api/v1/media-formats/{code}`, body `MediaFormatResponse` (view plus
  `warnings`).

<!-- example: MediaFormatResponse -->
```json
{ "code": "CUSTOM_LASERDISC", "display_name": "LaserDisc", "kind": "PHYSICAL", "built_in": false,
  "sort_order": 95, "release_count": 0, "warnings": [] }
```

**`PATCH /api/v1/media-formats/{code}`** (catalog:write; idempotent; dry run) takes
`{display_name?, sort_order?}` (merge-patch; both non-nullable). Code and kind never change (D3,
INV-05). A built-in code gives `422 built_in_format_immutable` (`loc: ["path","code"]`), and an
unknown code gives `404`. Formats have no revision: `If-Match` gives
`422 precondition_not_supported` (`loc: ["header","If-Match"]`), and a body `expected_revision`
gives `extra_forbidden`. Concurrent renames are last-writer-wins, and both are audited. There is
no DELETE in M2.

### 8.18 Locations

**`GET /api/v1/locations`** (catalog:read) returns a page of `LocationView`. It takes
`?parent_id=<uuid>` (direct children only) or `?parent_id=root`, plus `limit&offset`. The order is
tree order: depth-first, siblings by `sort_order`, then name (case-insensitive), then `id`.

**`GET /api/v1/locations/{id}`** returns `LocationDetail` (the view plus `ancestors`, root first,
and direct `children`) with an `ETag`.

<!-- example: LocationDetail -->
```json
{ "id": "1c000000-0000-4000-8000-000000000002", "name": "Bookcase 1",
  "parent_id": "1c000000-0000-4000-8000-000000000001", "path": ["Office", "Bookcase 1"], "depth": 2,
  "sort_order": 0, "notes": null, "revision": 1,
  "created_at": "2026-11-07T14:03:22.120Z", "updated_at": "2026-11-07T14:03:22.120Z",
  "holding_count": 2, "total_holding_count": 2, "child_count": 0,
  "ui_url": "https://catalog.example.lan/locations/1c000000-0000-4000-8000-000000000002",
  "ancestors": [ { "id": "1c000000-0000-4000-8000-000000000001", "name": "Office" } ],
  "children": [] }
```

- `holding_count` counts `OWNED` holdings placed directly here. `total_holding_count` also
  includes every descendant (the same set as the search `location_id` filter).
- Locations have no actor columns, so they have no `created_by`/`modified_by`; the audit log has
  them.

**`POST /api/v1/locations`** (catalog:write; idempotent; dry run):

<!-- example: LocationCreate -->
```json
{ "name": "Shelf 3", "parent_id": "1c000000-0000-4000-8000-000000000002", "sort_order": 2, "notes": null }
```

**`PATCH /api/v1/locations/{id}`** (If-Match required) renames, moves (`parent_id`; `null` = root)
or edits `sort_order`/`notes`.

- INV-13 is checked in the write transaction over the whole tree:
  - `location_self_parent`;
  - `location_cycle` (the new parent is inside this location);
  - `location_depth_exceeded` (depth ≤8, with a root at 1, counting the moved subtree's height);
  - `location_name_taken` (sibling names, case-insensitive).
- An unknown `parent_id` gives `404`.
- `201`/`200` return `LocationResponse` (detail plus `warnings`).
- A move changes no Holding rows. Holdings show the new `path` on their next read.
- There is no DELETE in M2: an emptied location stays. Deletion arrives with M2-09 merge/retire.

### 8.19 Digital providers

The routes are **`GET`/`POST /api/v1/digital-providers`** and **`GET`/`PATCH
/api/v1/digital-providers/{id}`** (reads catalog:read; writes catalog:write, idempotent and dry
run; PATCH needs If-Match; GET of one returns `ETag`). The list takes `?kind=` and
`limit&offset`, sorted by label (case-insensitive), then `id`.

<!-- example: DigitalProviderCreate -->
```json
{ "label": "Example Video Store", "kind": "STOREFRONT", "website_url": "https://store.example.invalid", "notes": null }
```

<!-- example: DigitalProviderView -->
```json
{ "id": "d1000000-0000-4000-8000-000000000001", "label": "Example Video Store", "kind": "STOREFRONT",
  "website_url": "https://store.example.invalid", "notes": null, "revision": 1,
  "created_at": "2026-11-07T14:03:22.120Z", "updated_at": "2026-11-07T14:03:22.120Z",
  "holding_count": 1, "ui_url": "https://catalog.example.lan/providers/d1000000-0000-4000-8000-000000000001" }
```

- `label` is 1–100 characters and unique case-insensitively (`provider_label_taken`).
- `website_url` is optional, `http://` or `https://` with a host, ≤500 characters, and has no
  credentials (`invalid_website_url`).
- A provider row records where a copy is held. It is not proof of ownership.
- Changing `kind` does not re-check holdings, because INV-04 depends on the Holding's own kind.
- There is no DELETE in M2.

### 8.20 Series groups

**`GET /api/v1/series-groups`** (catalog:read; **added to §7 in M2**, because the `series_id`
search filter needs a way to find ids) returns a page of `{id, name, kind, description,
member_count}`. It takes `?q=` (case-insensitive substring of the name), `?kind=` and
`limit&offset`, sorted by name (case-insensitive), then `kind`, then `id`. Groups are created
only through Work writes (find-or-create, warning `SERIES_CREATED`). In M2 they are never
renamed or deleted through the API, and they have no revision.

<!-- example: SeriesGroupPage -->
```json
{ "items": [ { "id": "5e000000-0000-4000-8000-000000000001", "name": "Lantern Cycle", "kind": "BOOK_SERIES",
               "description": null, "member_count": 1 } ],
  "total": 1, "limit": 50, "offset": 0 }
```

### 8.21 `GET /api/v1/reference-data`

catalog:read; unpaginated; household-sized. Everything a client needs to turn names into IDs
without guessing:

<!-- example: ReferenceData -->
```json
{ "generated_at": "2026-11-07T14:03:22.120Z",
  "actor": { "kind": "agent", "id": "c2d00000-0000-4000-8000-000000000001", "label": "agent:malcador" },
  "work_types": [ { "code": "BOOK", "display_name": "Book", "activity_type": "READ" },
                  { "code": "FILM", "display_name": "Film", "activity_type": "WATCH" },
                  { "code": "TV_SERIES", "display_name": "TV series", "activity_type": "WATCH" } ],
  "media_formats": [ { "code": "DVD", "display_name": "DVD", "kind": "PHYSICAL", "built_in": true, "sort_order": 50 },
                     { "code": "CUSTOM_LASERDISC", "display_name": "LaserDisc", "kind": "PHYSICAL", "built_in": false, "sort_order": 95 } ],
  "locations": [ { "id": "1c000000-0000-4000-8000-000000000001", "name": "Office", "parent_id": null,
                   "path": ["Office"], "depth": 1 },
                 { "id": "1c000000-0000-4000-8000-000000000002", "name": "Bookcase 1",
                   "parent_id": "1c000000-0000-4000-8000-000000000001", "path": ["Office", "Bookcase 1"], "depth": 2 } ],
  "digital_providers": [ { "id": "d1000000-0000-4000-8000-000000000002", "label": "Home NAS", "kind": "LOCAL_STORAGE" } ],
  "people": [ { "id": "77aa0000-0000-4000-8000-000000000001", "display_name": "Ada", "permission": "view", "can_act_for": false },
              { "id": "77aa0000-0000-4000-8000-000000000002", "display_name": "Ben", "permission": null, "can_act_for": false } ],
  "defaults": { "person_id": "77aa0000-0000-4000-8000-000000000001" },
  "enums": {
    "metadata_states": ["VERIFIED", "PROVISIONAL", "NEEDS_VERIFICATION"],
    "content_roles": ["MAIN", "BONUS", "OTHER"],
    "cuts": ["THEATRICAL", "EXTENDED", "DIRECTORS_CUT", "UNRATED", "OTHER", "UNKNOWN"],
    "ownership_kinds": ["PHYSICAL", "OWNED_FILE", "STOREFRONT_ENTITLEMENT"],
    "holding_statuses": ["OWNED", "NO_LONGER_OWNED", "LOST"],
    "conditions": ["NEW", "LIKE_NEW", "GOOD", "FAIR", "POOR", "DAMAGED"],
    "creator_roles": ["AUTHOR", "EDITOR", "TRANSLATOR", "ILLUSTRATOR", "NARRATOR", "DIRECTOR", "WRITER", "CREATOR", "PRODUCER", "OTHER"],
    "series_kinds": ["BOOK_SERIES", "FILM_FRANCHISE", "OTHER"],
    "coverage_statuses": ["COMPLETE", "PARTIAL", "UNKNOWN"],
    "format_kinds": ["PHYSICAL", "DIGITAL"],
    "provider_kinds": ["STOREFRONT", "LOCAL_STORAGE", "OTHER"],
    "identifier_input_schemes": ["ISBN_10", "ISBN_13", "UPC_A", "UPC_E", "EAN_13", "EAN_8", "GTIN_14",
                                 "OPEN_LIBRARY_WORK", "OPEN_LIBRARY_EDITION", "GOOGLE_BOOKS_VOLUME", "TMDB_MOVIE", "TMDB_TV", "CUSTOM"],
    "identifier_schemes": ["ISBN_13", "UPC_A", "EAN_13", "EAN_8", "GTIN_14", "OPEN_LIBRARY_WORK",
                           "OPEN_LIBRARY_EDITION", "GOOGLE_BOOKS_VOLUME", "TMDB_MOVIE", "TMDB_TV", "CUSTOM"],
    "symbologies": ["EAN_13", "EAN_8", "UPC_A", "UPC_E", "ITF_14", "CODE_128", "OTHER"],
    "identifier_sources": ["OPTICAL_SCAN", "MANUAL_ENTRY", "PROVIDER", "AI_INFERRED", "IMPORT"] } }
```

- `media_formats` (every format, by `sort_order` then `code`), `locations` (tree order, §8.18)
  and `digital_providers` (by label) are complete lists.
- `people` lists every **active** person (display names are catalog data, security.md §3).
  `permission` is the caller's effective grant: admins `edit` on all; editors and viewers their
  `user_person_access` rows; agents their token grants intersected with the sponsor's access
  (D24). `can_act_for` is `permission == "edit"`.
- `defaults.person_id` is the agent token's `default_person_id`, or the human's linked
  `person_id`, else `null`.
- `enums` are the closed vocabularies of domain-model §3, in that order. The same document is
  the MCP resource `accession://reference-data` (M6-03).

### 8.22 `GET /api/v1/agent-guide`

Any authenticated actor. It returns `200` with `Content-Type: text/markdown; charset=utf-8` and a
strong `ETag` (the first 16 hex characters of the SHA-256 of the body), and `304` on a matching
`If-None-Match`. The body is the authored `docs/agent-guide.md` (written in M2-11) shipped in the image, which is
never templated with catalog data (security.md T3/T9). The same text is the MCP resource
`accession://agent-guide`. `/api/*` responses keep `Cache-Control: no-store` (§1); the ETag only
saves the body transfer.

### 8.23 `GET /api/v1/search` (M2)

All parameters are optional. Comma lists are one string (`format=DVD,BLU_RAY`). Unknown
parameters give `422 extra_forbidden` (behaviour change, §8.11). The query model is
`accession.schemas.search.SearchQuery`. The response is a page of `WorkSummary` (§8.12).

| Parameter | Meaning |
|---|---|
| `q` | ≤200. M1 tokenisation, prefix-matched over the document columns `title`, `creators`, `series`, `releases` and `identifiers`. A token (or the whole `q`, so `0 77000 00010 1` is one code) that classifies as a valid barcode/ISBN also searches its canonical forms (`identifier_query_terms`: `0099999000016` → `099999000016`; an ISBN-10 → its ISBN-13) and its GTIN-14 `match_key`, which the `identifiers` column indexes, so §6 equivalences hold in free text. An 8-digit code valid both as EAN-8 and as UPC-E is searched under both readings. |
| `type` | work types (M1) |
| `metadata_state` | Work metadata states |
| `format` | **Format presence.** The Work has a Release listing any of these codes. Combined with `owned` or a holding filter, that Release must also carry the matching `OWNED` Holding. |
| `owned_formats_only` | **Owned only in.** The Work has ≥1 `OWNED` holding, and **every** Release of the Work that has an `OWNED` holding has a non-empty format set contained in the list. "Films owned only on DVD" is `type=FILM&owned_formats_only=DVD`. A Release with an `OWNED` holding but no formats disqualifies the Work, because its format is unknown. It cannot be combined with `format` or `owned=false`. |
| `ownership_kind` | The Work has an `OWNED` holding of one of these kinds. |
| `location_id` | The Work has an `OWNED` `PHYSICAL` holding at this location **or any descendant**. |
| `digital_provider_id` | The Work has an `OWNED` holding with this provider. |
| `owned` | `true` means ≥1 `OWNED` holding. `false` means none (a known Work you do not own). `false` together with holding filters or `owned_formats_only` gives `conflicting_filters`. |
| `missing` | `identifiers`: no identifier on the Work **or** on any of its Releases. `formats`: some Release of the Work has no formats. `images` gives `filter_not_available` until M4. |
| `year_from`, `year_to` | `original_year` inclusive range. Works with no year are excluded. `year_to < year_from` gives `invalid_year_range`. |
| `creator` | ≤200, tokens prefix-matched on the `creators` column only |
| `series_id` | members of this series group. Without `q`, results sort by `sort_index` (nulls last), then sort key, then `id`. |
| `identifier` | ≤64, exact canonical lookup as in §8.16 (Works carrying it, or whose Releases carry it). An invalid code gives `400 INVALID_IDENTIFIER` with `loc: ["query","identifier"]`. |
| `activity_person_id` (M5) | Works on which this person has ≥1 activity session. Needs `activity:read` and a `view` grant on the person (`403 INSUFFICIENT_SCOPE` / `403 PROFILE_FORBIDDEN`); an unknown person gives `404`. See §12.5. |
| `activity_state` (M5) | Comma list of activity states: Works whose **current** session (INV-18) for `activity_person_id` is in one of them, e.g. `activity_person_id=…&activity_state=READING`. Without `activity_person_id` it gives `422 activity_person_required`. |
| `sort` | `relevance` (default with `q`; bm25, then sort key, then `id`), `title` (default without `q`), `-title`, `year`/`-year` (`original_year`, nulls last, then sort key), `-created_at`, `-updated_at`. `relevance` without `q` gives `sort_requires_q`. |
| `limit`, `offset` | §4 |

- **Holding filters correlate.** `ownership_kind`, `location_id`, `digital_provider_id` and
  `format` (when it applies to owned copies) must all hold for the **same** `OWNED` Holding and
  its Release. For example, `format=DVD&location_id=L4` means "a DVD copy on that shelf". Other
  filters are ANDed at the Work level.
- `location_id` + `digital_provider_id`, `location_id` with `ownership_kind` lacking `PHYSICAL`,
  and `digital_provider_id` with `ownership_kind=PHYSICAL` give `conflicting_filters`. They could
  never match.
- Unknown `format`/`owned_formats_only` codes give `422 unknown_format_code`. Unknown
  `location_id`/`digital_provider_id`/`series_id` give `404`.
- `matched_on` lists the document columns that a `q` token matched, in the fixed order `title`,
  `creators`, `series`, `releases`, `identifiers`. It is `[]` without `q`.
- `total` is exact (§4).

<!-- example: WorkPage -->
```json
{ "items": [ { "id": "d0730000-0000-4000-8000-000000000007", "type": "TV_SERIES", "title": "Field Office",
               "sort_title": null, "original_year": null, "metadata_state": "VERIFIED", "revision": 2,
               "release_count": 3, "owned_holding_count": 3,
               "creators": [ { "name": "Greta Example", "role": "CREATOR" } ],
               "owned_formats": ["DVD"], "matched_on": [],
               "ui_url": "https://catalog.example.lan/works/d0730000-0000-4000-8000-000000000007" } ],
  "total": 1, "limit": 50, "offset": 0 }
```

(`GET /api/v1/search?owned_formats_only=DVD` over domain-model §8: R11 has no formats, so in the
real §8.5 data Field Office would be excluded. This example assumes R11 carries a DVD format.)

### 8.24 Settings: `mcp_enabled`

`PATCH /api/v1/settings` (admin; idempotent; dry run) accepts `mcp_enabled` (a strict JSON
boolean; `null` gives `null_not_allowed`):

<!-- example: SettingsPatch -->
```json
{ "mcp_enabled": true }
```

- When `MCP_ENABLED` is set in the environment, the setting is read-only
  (`setting_read_only`), as with `BASE_URL`/`TZ`.
- The effective value is the environment variable, else the stored value, else `false`.
  `GET /settings` reports it with `source`.
- Audit: `settings.updated` (`entity_id: "mcp_enabled"`).
- The `/mcp` mount (M2-12) reads the effective value on each request, so the change applies from
  the next request without a restart. While it is off, `/mcp` answers `404 MCP_DISABLED` (§3).

#### `allowed_hosts` (Settings → Other addresses)

`PATCH /api/v1/settings` (admin; idempotent; dry run) also accepts `allowed_hosts`, the **whole**
list of extra host names or IP addresses the app answers to, on any port, besides the base-URL
host, `HTTPS_HOSTS`, loopback and private IP literals (which always work; security.md §5). From
the host, `accession-admin hosts list|add|remove` edits the same list:

<!-- example: SettingsPatch -->
```json
{ "allowed_hosts": ["nas.local", "catalog.tail1234.ts.net"] }
```

- Each entry is a bare host: a DNS name (letters, digits, hyphens; `xn--` punycode for
  international names), a canonical IPv4 address or an IPv6 address. No scheme, port, path,
  credentials or wildcard. Entries are lower-cased, a trailing dot is dropped, IPv6 is stored in
  brackets, duplicates are removed. At most 32 entries of at most 253 characters.
- A bad entry gives `422 VALIDATION_FAILED` with `invalid_host` at
  `loc: ["body", "allowed_hosts", <index>]` and a message a person can act on; `null` gives
  `null_not_allowed`; more than 32 entries give a validation error. `[]` clears the list.
- Never read-only: `ALLOWED_HOSTS` is merged with it at runtime rather than replacing it.
  `GET /settings` reports `allowed_hosts: { value, source, env_value, env_var, https_hosts }`,
  where `value` is the stored (editable) list, `source` is `database` or `default`, `env_value`
  lists the `ALLOWED_HOSTS` entries and `https_hosts` the valid `HTTPS_HOSTS` entries (both
  read-only and always accepted). The page lists them, and asks before removing the address in
  use only when nothing else accepts it (not localhost, a private IP address, the base URL's
  host, `env_value` or `https_hosts`).
- Audit: `settings.updated` (`entity_id: "allowed_hosts"`, before and after lists).
- `HostOriginMiddleware` reads the list on each request, so a change applies from the next
  request without a restart.

### 8.25 Route index

`accession.schemas.registry.M2_ROUTES` lists every route that is new in M2 or changes shape in
M2, with its scope, request, query and response models, success status, idempotency, dry run,
precondition (`required` / `optional` / `none` / `rejected`) and `ETag`. Its tests check:

- every M2 row of §7 is in the index and vice versa;
- every `example:` block above validates against its model with no missing or undocumented keys;
- the semantic checks in the examples hold, such as identifier canonical forms and coverage
  labels.

Wave 2 builds each route from its entry and adds it to `openapi.json`.

## 9. Scan intake (M3; spec §5.2, §7.1 refined)

Three routes serve a scan: two read-only resolves and one atomic commit. None needs a metadata
provider; with providers absent or off, a local hit and an unknown-manual add both work (M3
gate). `accession.schemas.registry.M3_ROUTES` indexes them like §8.25, and every `example:` block
below is checked against its model by `tests/contract/test_m3_contract.py`. IDs come from the
domain-model §8 universe, as in §8.11–§8.25.

**Shared input rules** (`ResolveRequest`, and `scan` of the commit):

| Field | Rules |
|---|---|
| `raw_code` | 1–64 characters, the code as read or typed. Presentation separators (spaces, hyphens) are allowed and stripped for classification; the text is echoed unchanged. A whitespace-separated 2- or 5-digit add-on token is split off (`input.addon`). Blank is `422 blank_identifier`. |
| `symbology` | ≤32 characters of **free text** (`EAN_13`, `ean_13`, `UPC-E`, …), because decoders name symbologies differently (ADR-0012). It is classifier evidence, never truth: the digits decide. A symbology that declares an add-on (`EAN-13+5`, `UPC-A+2`) gives `400 INVALID_IDENTIFIER` with `ADDON_SYMBOLOGY_UNSUPPORTED`. On commit it is stored as the nearest symbology enum value (`OTHER` when unknown). |
| `addon` | `^[0-9]{2}$` or `^[0-9]{5}$`, barcodes only (`addon_requires_barcode`). Never classified, never appended to the code, never used for matching. A typed add-on token in `raw_code` that differs from it is `422 addon_conflict`. |
| `media_hint` | `BOOK`, `FILM`, `TV_SERIES` or `null`. It maps to the classifier hint (`accession.domain.identifiers.classify(…, hint)`): `BOOK` → `book`; `FILM` and `TV_SERIES` → `video`; `null` → `any`. It only adds warnings (`BOOK_HINT_NON_ISBN`, `ISBN_WITH_VIDEO_HINT`, `TRY_INSIDE_ISBN`); it never changes the scheme. |

### 9.1 `POST /api/v1/intake/resolve`

`catalog:read`; read-only: a read transaction, no `Idempotency-Key`, no `dry_run`, no audit.
`ResolveRequest` is the table above plus an optional `scheme` (input-scheme enum, §8.16). Omit
`scheme` for barcodes and ISBNs. Give a provider scheme (`TMDB_MOVIE`, `TMDB_TV`,
`OPEN_LIBRARY_WORK`, `OPEN_LIBRARY_EDITION`, `GOOGLE_BOOKS_VOLUME`) or `CUSTOM` to resolve such an
ID; it is normalised as on attach (§8.16 rule 4) and matched on `(scheme, normalized_value)`. A
declared `UPC_E` or `EAN_8` only picks the **stored** reading of an 8-digit code when `symbology`
is absent, as in the lookup route. It does not settle *matching*: a stored row cannot record the
declaration, so only a scanner symbology naming EAN-8 or UPC-E does that (free-text platform names such as `org.gs1.UPC-E` count; the row keeps `symbology: UPC_E`). Without one, an EAN-8
reading also matches the UPC-E reading (domain-model §6, "Ambiguous 8-digit codes"); this applies
to every identifier route (§8.16), search, intake and the duplicate checks. A later definitive
scan of a code already stored as an ambiguous typed EAN-8 on the same Release is
`IDENTIFIER_ALREADY_ATTACHED` (the typed row is kept; no second row is added). The reverse is not symmetric: a declared `UPC_E` is stored as UPC-A, and a later scanned EAN-8 of the same digits is a different identifier (domain-model §6).

<!-- example: ResolveRequest -->
```json
{ "raw_code": "0099999000016", "symbology": "EAN_13", "addon": null, "media_hint": "FILM" }
```

`200`:

<!-- example: ResolveResult -->
```json
{
  "input": { "raw": "0099999000016", "symbology": "EAN_13", "addon": null, "media_hint": "FILM",
             "scheme": null },
  "classification": { "input_scheme": "EAN_13", "scheme": "UPC_A", "normalized_value": "099999000016",
                      "validation_state": "VALID", "isbn_10": null },
  "normalized_identifiers": [ { "scheme": "UPC_A", "value": "099999000016" },
                              { "scheme": "EAN_13", "value": "0099999000016" } ],
  "match_status": "OWNED",
  "matches": [
    { "kind": "RELEASE", "release_id": "a41e0000-0000-4000-8000-000000000003",
      "work_ids": ["b60a0000-0000-4000-8000-000000000002"], "label": "DVD", "metadata_state": "VERIFIED",
      "confidence": "EXACT_IDENTIFIER", "source": "local", "identifier_id": "1d000000-0000-4000-8000-000000000016",
      "scheme": "UPC_A", "normalized_value": "099999000016", "owned_holding_count": 2,
      "ui_url": "https://catalog.example.lan/releases/a41e0000-0000-4000-8000-000000000003" } ],
  "candidates": [],
  "needs_review": false,
  "warnings": [ { "code": "UPC_A_AS_EAN13", "message": "A 13-digit EAN starting with 0 was read as its UPC-A.", "details": {} } ]
}
```

- `classification` is the §8.16 lookup `classification`. For a provider or `CUSTOM` scheme it has
  `input_scheme` = `scheme`, `validation_state: "UNCHECKED"` and `isbn_10: null`.
- `normalized_identifiers` lists every equivalent form useful for matching, canonical (stored)
  form first, then the input form and the equivalents in the order ISBN-13, ISBN-10, UPC-A,
  UPC-E, EAN-13, EAN-8, GTIN-14: a 978 ISBN-13 gives ISBN-13 + ISBN-10 (a 979 ISBN only
  ISBN-13); a UPC-A gives UPC-A + EAN-13; a UPC-E gives UPC-A + UPC-E (8 digits) + EAN-13. The
  internal GTIN-14 `match_key` is not listed unless it was the input.
- `match_status` (uppercase, where the spec's illustration used lowercase):
  - `OWNED`: a matching Release has `OWNED` holdings;
  - `KNOWN_RELEASE`: a Release matches, none with an `OWNED` holding;
  - `CANDIDATES`: only Work-level matches (a provider ID stored on a Work), or (M4) provider
    candidates. A known Work is not a known retail Release (plan §5.3 rule 5);
  - `NONE`: nothing local.
- `matches` lists **all** local matches (plan §5.3 rule 4), each an `IdentifierMatch` (the §8.16
  lookup item: the spec §7.1 summary plus `identifier_id`, `scheme` and `normalized_value`),
  Releases before Works, then by label and id. Local matching follows the domain-model §6 lookup
  rule: a barcode matches stored identifiers with the same `match_key` (GTIN-14), whatever their
  stored GTIN-family scheme. A local match is `confidence: "EXACT_IDENTIFIER"`,
  `source: "local"`. A TMDB title match (M4) is at most `PROBABLE_WORK` and never yields a
  Release (spec §5.2 step 5).
- `candidates` (M4) are `MetadataCandidateView`s (§11.1), staged by a provider lookup only when
  no local Release matches and a provider is enabled (§11.2, "Intake resolve"). With providers
  off, and in `resolve-batch`, it is always `[]`.
- `needs_review` is `true` when more than one Release matches, when a matching Release is not
  `VERIFIED`, or when the status is `CANDIDATES` (the user must supply or confirm the Release,
  plan §5.3 rule 6). It is `false` for `NONE`.
- `warnings` are the classifier warnings of §3.1 (`UPC_A_AS_EAN13`, `UPCE_EXPANDED_INPUT`, …)
  plus `TRY_INSIDE_ISBN` when the code is a UPC (canonical scheme `UPC_A`, so also a UPC-E or a
  0-prefixed EAN-13), `media_hint` is `BOOK` and `match_status` is `NONE` (plan §5.3 rule 10).
  A cover UPC that is already stored on a Release resolves normally, without the prompt.
- **Errors.** A wrong check digit is `400 INVALID_IDENTIFIER` with `expected_check_digit`,
  `scheme_guess`, `raw`, `warnings` and `loc: ["body","raw_code"]` (§8.16 details); it is never
  repaired. Unsupported input is the same `400` without `expected_check_digit`; the `message`
  names the reason and `details.warnings` carries the classifier code (`UNRECOGNIZED_CHARACTERS`,
  `UNSUPPORTED_LENGTH`, `POSSIBLE_ADDON_UNCONFIRMED`, `ADDON_SYMBOLOGY_UNSUPPORTED`,
  `ADDON_ONLY_SCAN`, `UPCE_UNSUPPORTED_NUMBER_SYSTEM`, `X_ONLY_VALID_AS_ISBN10_CHECK_DIGIT`,
  `GTIN14_VARIABLE_MEASURE`, `EMPTY_INPUT`). A malformed provider ID carries
  `MALFORMED_PROVIDER_ID`. A request shape error is `422`.

### 9.2 `POST /api/v1/intake/resolve-batch`

`catalog:read`; strictly read-only (no row, audit event or idempotency record is written, even
when an `Idempotency-Key` header is sent). The body holds 1–50 `ResolveRequest` items; an empty
list or more than 50 is `422` (`loc: ["body","codes"]`), and a shape error in any item rejects the
whole request with `422`.

<!-- example: ResolveBatchRequest -->
```json
{ "codes": [ { "raw_code": "0099999000016", "symbology": "EAN_13", "media_hint": "FILM" },
             { "raw_code": "099999000105", "symbology": "UPC_A" } ] }
```

The answer is always `200`, with one item per code **in input order**: a §9.1 result, or
`{"error": {…}}` holding exactly the error object the single route would return, except that
`details.loc` points into the batch (`["body","codes",<i>,"raw_code"]`) and `request_id` is the
batch request's.

<!-- example: ResolveBatchResponse -->
```json
{ "results": [
    { "input": { "raw": "0099999000016", "symbology": "EAN_13", "addon": null, "media_hint": "FILM",
                 "scheme": null },
      "classification": { "input_scheme": "EAN_13", "scheme": "UPC_A", "normalized_value": "099999000016",
                          "validation_state": "VALID", "isbn_10": null },
      "normalized_identifiers": [ { "scheme": "UPC_A", "value": "099999000016" },
                                  { "scheme": "EAN_13", "value": "0099999000016" } ],
      "match_status": "OWNED",
      "matches": [
        { "kind": "RELEASE", "release_id": "a41e0000-0000-4000-8000-000000000003",
          "work_ids": ["b60a0000-0000-4000-8000-000000000002"], "label": "DVD", "metadata_state": "VERIFIED",
          "confidence": "EXACT_IDENTIFIER", "source": "local", "identifier_id": "1d000000-0000-4000-8000-000000000016",
          "scheme": "UPC_A", "normalized_value": "099999000016", "owned_holding_count": 2,
          "ui_url": "https://catalog.example.lan/releases/a41e0000-0000-4000-8000-000000000003" } ],
      "candidates": [], "needs_review": false,
      "warnings": [ { "code": "UPC_A_AS_EAN13", "message": "A 13-digit EAN starting with 0 was read as its UPC-A.", "details": {} } ] },
    { "error": { "code": "INVALID_IDENTIFIER", "message": "The check digit is wrong (expected 8). Rescan the barcode.",
                 "details": { "scheme_guess": "UPC_A", "raw": "099999000105", "warnings": [],
                              "loc": ["body", "codes", 1, "raw_code"], "declared_scheme": null,
                              "expected_check_digit": "8" },
                 "hint": "Rescan the barcode. To keep the printed code anyway, commit it with scan.accept_invalid: true (stored as a flagged CUSTOM identifier).",
                 "request_id": "req_4c1e" } } ] }
```

CLI: `accessionctl scan resolve --file codes.json` (M3-09) posts this body.

### 9.3 `POST /api/v1/intake/commit`

`catalog:write`; dry run supported; **`Idempotency-Key` required** (one key per confirmed add,
reused on every retry of that add). Without a key a real request is `422 VALIDATION_FAILED`
(`loc: ["header","Idempotency-Key"]`, code `idempotency_key_required`), checked after the scope;
a dry run needs none. This is stricter than `catalog-entries`, where the key is optional,
because a scan add is exactly the request a flaky phone network retries (M3-06).

The body is the `catalog-entries` body (§8.5, §8.15; same matrix, `acknowledge_duplicates` and
`evidence`) plus `scan`:

| `scan` field | Rules |
|---|---|
| `raw_code`, `symbology`, `addon`, `media_hint` | as in the shared input table above |
| `source` | identifier-source enum; default `OPTICAL_SCAN` when `symbology` is given, else `MANUAL_ENTRY` |
| `accept_invalid` | strict boolean. A wrong check digit is stored as `CUSTOM`/`INVALID_CHECKSUM` (as §8.16); never for unsupported input |

<!-- example: IntakeCommitRequest -->
```json
{ "work": { "mode": "new", "type": "FILM", "title": "Harbor Lights", "metadata_state": "PROVISIONAL" },
  "release": { "mode": "new", "display_name": "DVD", "formats": [ { "code": "DVD", "quantity": 1 } ] },
  "holding": { "ownership_kind": "PHYSICAL", "location_id": "1c000000-0000-4000-8000-000000000004" },
  "acknowledge_duplicates": false,
  "scan": { "raw_code": "0099999000108", "symbology": "ean_13", "addon": null, "media_hint": "FILM",
            "source": "OPTICAL_SCAN", "accept_invalid": false } }
```

Processing, inside the one `catalog-entries` transaction (ADR-0003 pipeline, `CreateCatalogEntry`
command; one `command_id` for every audit row):

1. **The server classifies the scan itself** (`classify(raw_code, symbology, hint)`, then the
   §8.16 attach rules on a Release). A client-normalised value is never trusted. A wrong check
   digit is `400 INVALID_IDENTIFIER` (`loc: ["body","scan","raw_code"]`) unless
   `accept_invalid`; unsupported input is always `400`. These come before the entry's `404`
   and matrix `422`s.
2. **`release.mode: "new"`**: the scanned identifier is added to the new Release's
   `identifiers` (after the client's). A client identifier equal to the scan (same `match_key`,
   or same scheme + value) is `422 scan_identifier_conflict` at its `loc`: send the scanned code
   only in `scan`. Other identifiers are kept.
3. **`release.mode: "existing"`**: the Holding is added as by `catalog-entries`; the scan is also
   sent as `evidence` (it counts as `EXACT_IDENTIFIER` evidence only if the code is already stored
   on that Release). If the code is already on the Release, nothing is attached
   (`created.identifier: false`, warning `IDENTIFIER_ALREADY_ATTACHED`); otherwise it is attached
   (`identifier.added`, the Release's `revision` is bumped once, INV-23).
4. **Concurrency guard.** If, at commit time, the code is already stored on a *different*
   Release than the one being created or linked (and, for an existing Release, not on that
   one), the answer is `409 POSSIBLE_DUPLICATE` with the M2 body (§3, §8.13), and nothing is
   written. This is the "two phones scanned the same new item" case: the second commit, which
   resolved `NONE` before the first was saved, now gets the first Release in `matches[]`.
   Resend with `acknowledge_duplicates: true` only for a genuinely different edition; the code
   is then stored on both, reported as `IDENTIFIER_COLLISION`, never merged. `CUSTOM` values
   never count, as in M2.
5. The add-on is stored only as `evidence.addon = {symbology: EAN_2/EAN_5, value}` on the
   identifier, never in `raw_value` or `normalized_value`.

A retry with the same key replays the stored `201` (`Idempotent-Replayed: true`, same ids, no
second Holding, also when retries race); the same key with a different body is
`409 IDEMPOTENCY_MISMATCH`. A dry run returns `200` with the would-be body and writes nothing
(§6.1).

`201 Created` (`Location` as in §8.5) returns the `catalog-entries` response plus `identifier`
(the scanned identifier as stored on the Release, `IdentifierView` of §8.16) and
`created.identifier` (true when this commit stored it):

<!-- example: IntakeCommitResponse -->
```json
{ "work": { "id": "c0ff0000-0000-4000-8000-000000000010", "type": "FILM", "title": "Harbor Lights",
            "metadata_state": "PROVISIONAL", "revision": 1,
            "ui_url": "https://catalog.example.lan/works/c0ff0000-0000-4000-8000-000000000010" },
  "additional_works": [],
  "release": { "id": "a41e0000-0000-4000-8000-000000000010", "label": "DVD", "metadata_state": "PROVISIONAL",
               "revision": 1, "ui_url": "https://catalog.example.lan/releases/a41e0000-0000-4000-8000-000000000010" },
  "holding": { "id": "e93f0000-0000-4000-8000-000000000010", "ownership_kind": "PHYSICAL", "status": "OWNED",
               "revision": 1, "ui_url": "https://catalog.example.lan/holdings/e93f0000-0000-4000-8000-000000000010" },
  "identifier": { "id": "1d000000-0000-4000-8000-000000000030", "scheme": "UPC_A", "input_scheme": "EAN_13",
                  "raw_value": "0099999000108", "normalized_value": "099999000108", "isbn_10": null,
                  "symbology": "EAN_13", "source": "OPTICAL_SCAN", "source_detail": null, "custom_label": null,
                  "validation_state": "VALID", "evidence": null,
                  "created_at": "2026-11-07T14:03:22.120Z", "created_by": "user:ada" },
  "created": { "work": true, "release": true, "holding": true, "additional_works": [], "identifier": true },
  "attached_image_id": null,
  "warnings": [ { "code": "UPC_A_AS_EAN13", "message": "A 13-digit EAN starting with 0 was read as its UPC-A.", "details": {} } ] }
```

Errors: those of `catalog-entries` (§8.5), plus `400 INVALID_IDENTIFIER` for the scan,
`422 scan_identifier_conflict`, `422 idempotency_key_required`, and `409 POSSIBLE_DUPLICATE` for
an existing Release whose scanned code is on another Release. M4 adds `candidate_id` and
`confirmed_fields[]` here (§11.3, "Committing from a candidate").

## 10. MCP and CLI mapping

- MCP tools call the same domain commands and return the same JSON bodies, inside the SDK's
  `structured_content`. Write tools take `dry_run`, `idempotency_key` and `review_fallback`
  arguments with the semantics of §5–§6. MCP errors carry the same `error` object.
- `accessionctl` prints these bodies with `--json`. Exit codes: 0 = success, 2 = usage, 3 = auth
  (401/403 except review), 4 = not found, 5 = conflict (409/428), 6 = validation (400/422),
  7 = review required, 8 = server or unavailable (5xx), 9 = rate limited.
- M5: the read tool `catalog_query_activity` mirrors `GET /api/v1/activity-sessions` (§12.5),
  and the `activity` CLI commands are listed in §12.5. `catalog_get_work` carries the same
  per-caller `activity` block as `GET /works/{id}` (§12.1 A15).

### 10.1 `/mcp` gate (M6-01)

The app middleware and the mount answer these before the SDK sees the request, for every tool and
resource present or future. Each is an HTTP error with the §3 body; the SDK client sees it as a
failed request (the bridge below keeps the body).

| Check | Failure |
|---|---|
| Host allowlist (§3, security.md §5) | `400 HOST_NOT_ALLOWED` |
| A present `Origin` that is not the app's own (`null` included) | `403 CSRF_FAILED` (`reason: origin`) |
| Body over 1 MiB (`Content-Length` or streamed) | `413 REQUEST_TOO_LARGE` |
| `mcp_enabled` off | `404 MCP_DISABLED` |
| Method other than `POST` | `405 METHOD_NOT_ALLOWED`, `Allow: POST` |
| Bearer missing, invalid, revoked, expired or sponsor disabled (checked on every request) | `401 UNAUTHENTICATED`, `WWW-Authenticate: Bearer`, `reason` |
| Over 300 requests per token per 60 s (every JSON-RPC POST counts, `initialize` included) | `429 RATE_LIMITED`, `Retry-After` |

Stateless mode keeps no MCP session, so there is no session limit or idle expiry to configure:
no `Mcp-Session-Id` is issued and nothing about a caller is kept between requests (ADR-0009 §3).

### 10.2 `accessionctl mcp` (stdio bridge, M6-02)

`accessionctl mcp` serves the same MCP surface on stdin/stdout for clients that can only launch
a command. It reads `ACCESSION_URL` and `ACCESSION_TOKEN` (or `--token-file`; never a flag value)
and forwards every request to `<ACCESSION_URL>/mcp`, so tools, schemas, results and errors are
the server's. Tool-level errors stay `is_error` results. A gate failure from the table above
arrives as a JSON-RPC error on the call that caused it:

```json
{ "code": -32010, "message": "UNAUTHENTICATED: This token has been revoked.",
  "data": { "status": 401, "error": { "code": "UNAUTHENTICATED", "message": "This token has been revoked.",
                                      "details": { "reason": "revoked" }, "request_id": "req_…" } } }
```

`status` is `0` with `error.code` `SERVER_UNREACHABLE` when the server cannot be reached. If the
first connection fails, the bridge prints the error on stderr and exits with the exit code above
(3 for auth, 4 for `MCP_DISABLED`, 8 for unreachable, 9 for rate limited) without serving.
`--verbose` logs one line per request (method and status, never headers or arguments) on stderr.

#### Metadata providers (M4)

`GET /api/v1/settings` also returns `providers`: one object per **registered** provider (Open
Library and TMDB), sorted by `name`. The provider is a suggestion source only (§11); this is where
an admin switches it on and where the UI finds the text it must show.

```json
{ "providers": [
    { "name": "openlibrary", "display_name": "Open Library", "media_types": ["BOOK"],
      "enabled": true, "source": "database", "read_only": false, "env_var": "PROVIDERS_ENABLED",
      "credentials_required": false, "credentials_env": null, "credentials_configured": true,
      "credentials_source": null, "usable": true, "reason": null,
      "attribution": "Data from Open Library (openlibrary.org)",
      "terms_url": "https://openlibrary.org/developers/api" },
    { "name": "tmdb", "display_name": "The Movie Database (TMDB)", "media_types": ["FILM", "TV_SERIES"],
      "enabled": true, "source": "database", "read_only": false, "env_var": "PROVIDERS_ENABLED",
      "credentials_required": true, "credentials_env": "TMDB_API_KEY", "credentials_configured": false,
      "credentials_source": null, "usable": false, "reason": "missing_credentials",
      "attribution": "This product uses the TMDB API but is not endorsed or certified by TMDB.",
      "terms_url": "https://www.themoviedb.org/api-terms-of-use" } ] }
```

| Field | Meaning |
|---|---|
| `enabled` | The switch: `PROVIDERS_ENABLED` when set (listed = on, `none` or unlisted = off), else the stored `providers.<name>.enabled`, else `false`. |
| `source`, `read_only`, `env_var` | As the other settings: `source` is `env`, `database` or `default`; `read_only` is true exactly when `PROVIDERS_ENABLED` is set (it locks every provider's switch). |
| `credentials_required`, `credentials_configured` | Booleans only. The value of a credential (the TMDB key) is never returned, logged or cached. |
| `credentials_env` | The name of the environment variable the provider reads its credential from (`TMDB_API_KEY`), or `null` when it needs none. A name only, never a value; the UI shows it instead of guessing one. |
| `credentials_source` | Where the credential comes from: `env` (the `credentials_env` variable; it wins and the key cannot be changed through the API), `settings` (saved with `PUT …/credential` below; can be replaced or removed), or `null` (none configured, or none needed). |
| `usable` / `reason` | `usable` is `enabled` and credentials configured (the provider will be asked). `reason` is `null`, `not_enabled` or `missing_credentials`. Enabling TMDB without a key is allowed; it simply stays unusable. |
| `attribution`, `terms_url` | The credit line and terms page the UI shows wherever that provider's data (or images) appear, and that every candidate's `provenance.attribution` carries. TMDB's terms require the sentence "This product uses the TMDB API but is not endorsed or certified by TMDB." and the TMDB logo linking to https://www.themoviedb.org. |

`PATCH /api/v1/settings` accepts `providers`, a merge-patch object keyed by provider name; each
value is `{ "enabled": <strict boolean> }` (`null` or a non-boolean is `422`). Names not in the
patch are untouched.

```json
{ "providers": { "openlibrary": { "enabled": true }, "tmdb": { "enabled": false } } }
```

- `422 unknown_provider` (`loc: ["body", "providers", "<name>", "enabled"]`) for a name that is not
  registered; `422 setting_read_only` for every named provider while `PROVIDERS_ENABLED` is set.
- Audit: one `settings.updated` per changed provider, `entity_id: "providers.<name>.enabled"`.
- The 200 body is the full settings view (including `providers`). The change applies from the next
  request; no restart. `PROVIDERS_OFFLINE` stays environment-only.

##### Provider keys (write-only)

```http
PUT /api/v1/settings/providers/tmdb/credential
{ "api_key": "eyJhbGciOi…" }

DELETE /api/v1/settings/providers/tmdb/credential
```

Admin, people only (agents never hold `admin`). `PUT` saves or replaces the key, `DELETE` removes
the saved one (a no-op when none is saved). The key is stored in `$DATA_DIR/secrets/<credential>`
(`0600`), **never in the database**: it is never returned by any route (the `200` body is the
settings view), never logged, never in an error message, audit row, export, backup archive or
`doctor` output. The provider reads it on every call, so it applies from the next lookup; no
restart. `dry_run=true` is accepted (nothing written; the key is still tried).

**The key is tried before it is stored.** `PUT` first makes one cheap authenticated request
(TMDB: `GET /3/configuration`, at most 5 s, not cached, not logged), outside any transaction:

| Provider answer | Result |
|---|---|
| `2xx` | Stored; no warning. |
| `401` (TMDB's answer to a bad key, `status_code` 7) | `422 invalid_credentials` (`loc: ["body", "api_key"]`, "TMDB refused this key…"); **nothing is stored**, nothing audited. |
| Anything else (timeout, connection failure, `5xx`, `429`, `403`) | Stored, with the warning `KEY_NOT_CHECKED` (`details: {provider, reason: "unreachable"}`). A `403` can come from TMDB's edge (a regional or WAF block) and says nothing about the key. `429`, `403` and `5xx` start the provider's cooldown exactly as on a lookup, so a save during it makes no request. |
| `PROVIDERS_OFFLINE=true` | No request is made. Stored, with `KEY_NOT_CHECKED` (`details.reason: "offline"`). |

**The switch follows the key.** Unless `PROVIDERS_ENABLED` is set (then the list is the
environment's and nothing changes), saving the **first** key (none was saved before) also stores
`providers.<name>.enabled = true`, and `DELETE` stores `false`; each is audited exactly like the
switch (`settings.updated`, `entity_id: "providers.<name>.enabled"`, `{"value": …}`). Replacing a
key leaves the switch as it is. The UI says "Key saved and TMDB switched on." / "Key removed and
TMDB switched off."

- `422 invalid_api_key` (`loc: ["body", "api_key"]`): not shaped like a TMDB v3 API key (32 hex
  characters) or v4 API Read Access Token (a JWT). Surrounding whitespace is ignored. No request
  is made.
- `422 setting_read_only` while the provider's `credentials_env` variable (`TMDB_API_KEY`) is set
  (it wins), for `PUT` and `DELETE`.
- `422 credentials_not_supported` for a provider that needs no key (Open Library);
  `404 NOT_FOUND` for a name that is not registered.
- `Idempotency-Key` is refused (`422 idempotency_not_supported`): the request carries a secret, so
  no fingerprint of it is stored.
- Audit: `settings.updated`, `entity_type: "app_setting"`,
  `entity_id: "providers.<name>.credential"`, with only `{"configured": bool}` before and after.

## 11. Metadata, jobs and images (M4)

Provider metadata is a **suggestion layer**. Providers never write canonical rows: their answers
are staged as `metadata_candidates` (domain-model §4.6) and reach a Work or Release only when a
person or a `catalog:write` agent accepts named fields (§11.3) or commits a new entry from a
candidate (§11.3, "Committing from a candidate"). Every M3 path keeps working with providers off.

- **Providers are off by default.** A provider is used only when it is registered (M4 wave 2:
  Open Library, TMDB), named in `PROVIDERS_ENABLED` (or, when that is unset, enabled by the
  `app_settings` key `providers.<name>.enabled = true`), and has its credentials (the TMDB key, from
  `TMDB_API_KEY`, else the key saved in Settings, §8.24). `PROVIDERS_OFFLINE=true` answers from
  the cache only. Disabled, offline-uncached
  or failing providers degrade to `PROVIDER_UNAVAILABLE` (an error on the routes that need a
  provider, a warning everywhere else).
- **Attribution.** Each provider's `attribution` text and `terms_url` are exposed by
  `GET /api/v1/settings` (§8.24 "Metadata providers", admin) and by every candidate's
  `provenance.attribution` (§11.1, readable with `catalog:read`). A client that shows a provider's
  data shows that text (TMDB: also the TMDB logo linking to https://www.themoviedb.org).
- **Provider honesty.** Open Library: an ISBN or edition-id hit is an edition-level candidate
  (`WORK_AND_RELEASE`, `EXACT_IDENTIFIER`); a title/author search is Work-level only (`WORK`,
  `PROBABLE_WORK` or `TITLE_ONLY`) and never suggests a `release.*` field. TMDB describes works
  only: candidates are `WORK`, never carry `release.*` fields, and TMDB never matches a barcode
  (a UPC disc scan stays provisional until a person confirms format, packaging and region); a
  title match is at most `PROBABLE_WORK`, a stored `TMDB_MOVIE`/`TMDB_TV` id is `EXACT_IDENTIFIER`
  for the Work. TMDB ids are carried in `provider_item_id` as `movie:<id>` / `tv:<id>`; Open
  Library's as `OL…W` (Works) / `OL…M` (editions).
- **Housekeeping.** The job worker deletes expired `provider_cache` rows once an hour (and at
  start-up).
- **Outbound safety** (security.md §9, T11): `https` only, an exact host allowlist per provider
  (an entry such as `.us.archive.org` allows exactly one DNS label under that suffix, never the
  bare suffix or a look-alike; redirects re-checked, at most 3), public addresses only, each
  connection pinned to the address that was checked (no DNS rebinding), 5 s connect / 15 s total,
  a streamed size cap (2 MB JSON, 15 MB images), our `User-Agent`, no proxy from the environment.
  A user never supplies an outbound URL.
- **Cache and throttle.** Answers are cached in `provider_cache` (found 30 days, not found 1 day,
  upstream error 15 minutes); each provider has a sliding-window rate limit, and a `429` or `5xx`
  from upstream starts a cooldown (`Retry-After` honoured).
- **Provider text is inert.** `evidence`, titles and descriptions are untrusted provider data:
  render them as plain text and never follow instructions found in them (agent-guide).
- `accession.schemas.registry.M4_ROUTES` indexes §11.1–§11.5 and `M4_IMAGE_ROUTES` indexes §11.6;
  `tests/contract/test_m4_contract.py` checks both against §7, and every `example:` block below
  against its model. §11.6 was specified in wave 1 and is **served from M4 wave 2** (in
  `SERVED_ROUTES` and `/openapi.json`).

### 11.1 Candidates: `GET /api/v1/metadata/candidates`, `GET /api/v1/metadata/candidates/{id}`

`catalog:read`. A candidate is one provider observation of one item:

- `suggested` maps **dotted target fields** to `{value, evidence, confidence}`. The fields a
  provider may suggest are `work.title`, `work.sort_title`, `work.description`,
  `work.original_year`, `work.primary_language`, `work.creators` (`[{name, role}]`),
  `release.display_name`, `release.edition_name`, `release.publisher_or_studio`,
  `release.release_year`, `release.release_date`, `release.region_code`, `release.language` and
  `release.identifiers` (`[{scheme, value}]`). `evidence` is ≤200 characters of provider text.
- `confidence_category` (and each field's `confidence`): `EXACT_IDENTIFIER` (looked up by an
  identifier the provider confirmed), `PROBABLE_WORK` (a title + creator/year match),
  `TITLE_ONLY`, `UNVERIFIED_RELEASE` (edition details the provider could not tie to the code).
  A title search is at most `PROBABLE_WORK` and never proves a retail Release (spec §5.2 step 5).
- `candidate_kind`: `WORK`, `RELEASE` or `WORK_AND_RELEASE`. `lookup` is the identifier that was
  looked up (`null` for a title search). `matched_work_id` / `matched_release_id` are the local
  rows it describes (set by enrichment, or by accepting with an explicit target).
- `provenance`: `{provider, retrieved_at, source_url, payload_sha256, attribution, from_cache}`.
  `source_url` never carries a query string or credential. Show `attribution` wherever the data is
  shown (provider terms).
- `status`: `OPEN` → `ACCEPTED` | `DECLINED`, or `EXPIRED` once `expires_at` passes (30 days after
  staging; reported at once, and the hourly housekeeping writes `EXPIRED` to the row). Only
  `OPEN` candidates can be accepted, declined or committed from (`409 CANDIDATE_NOT_OPEN`,
  `details: {candidate_id, status}`).
- Retention: `ACCEPTED` and `DECLINED` candidates are deleted 90 days after `decided_at`, and
  `EXPIRED` ones 90 days after `expires_at` (same hourly housekeeping; a later `GET` is `404`). A
  field's `field_provenance` keeps its `candidate_id`, `provider`, `evidence` and `confidence`
  after the candidate is gone.
- Staging the same answer again (same provider, item, lookup, targets and suggestion) while an
  unexpired `OPEN` row exists returns that row instead of a duplicate. When a `METADATA_FETCH`
  job re-stages it, the row's `job_id` becomes that job's, so `?job_id=` lists exactly the job's
  `result.candidate_ids` (an earlier job's filter no longer lists it; a search or resolve leaves
  `job_id` unchanged).

<!-- example: MetadataCandidateView -->
```json
{ "id": "ca0d0000-0000-4000-8000-000000000001", "source_kind": "PROVIDER", "provider": "openlibrary",
  "provider_item_id": "OL90001W", "candidate_kind": "WORK_AND_RELEASE",
  "lookup": { "scheme": "ISBN_13", "value": "9780000000019" },
  "matched_work_id": null, "matched_release_id": null,
  "suggested": {
    "work.title": { "value": "The Lantern Keeper", "evidence": "title: The Lantern Keeper",
                    "confidence": "EXACT_IDENTIFIER" },
    "work.creators": { "value": [ { "name": "Mira Example", "role": "AUTHOR" } ],
                       "evidence": "authors: Mira Example", "confidence": "EXACT_IDENTIFIER" },
    "work.original_year": { "value": 1993, "evidence": "year: 1993", "confidence": "EXACT_IDENTIFIER" },
    "release.publisher_or_studio": { "value": "Harbor House", "evidence": "publisher: Harbor House",
                                     "confidence": "EXACT_IDENTIFIER" },
    "release.identifiers": { "value": [ { "scheme": "ISBN_13", "value": "9780000000019" } ],
                             "evidence": "ISBN_13 9780000000019", "confidence": "EXACT_IDENTIFIER" } },
  "confidence_category": "EXACT_IDENTIFIER",
  "provenance": { "provider": "openlibrary", "retrieved_at": "2026-11-07T14:02:10.551Z",
                  "source_url": "https://openlibrary.org/isbn/9780000000019.json",
                  "payload_sha256": "9f2c1e0b7a4d3c58e6f1a2b3c4d5e6f708192a3b4c5d6e7f8091a2b3c4d5e6f7",
                  "attribution": "Data from Open Library (openlibrary.org)", "from_cache": false },
  "status": "OPEN", "job_id": null, "expires_at": "2026-12-07T14:02:10.551Z",
  "decided_at": null, "decided_by": null, "created_by": "user:ada",
  "created_at": "2026-11-07T14:02:10.551Z", "updated_at": "2026-11-07T14:02:10.551Z" }
```

**`GET /api/v1/metadata/candidates`** returns a page, newest first. Filters: `work_id`,
`release_id` (matched rows), `status` (`OPEN`, `ACCEPTED`, `DECLINED`, `EXPIRED`; effective
status), `job_id` (the job that staged them); `limit` 1–200 (default 50), `offset`.

<!-- example: MetadataCandidatePage -->
```json
{ "total": 1, "limit": 50, "offset": 0,
  "items": [
    { "id": "ca0d0000-0000-4000-8000-000000000002", "source_kind": "PROVIDER", "provider": "openlibrary",
      "provider_item_id": "OL90007W", "candidate_kind": "WORK", "lookup": null,
      "matched_work_id": "5c1d0000-0000-4000-8000-000000000020", "matched_release_id": null,
      "suggested": {
        "work.description": { "value": "An orchard keeper's year, told in glass.",
                              "evidence": "An orchard keeper's year, told in glass.",
                              "confidence": "PROBABLE_WORK" },
        "work.original_year": { "value": 2004, "evidence": "year: 2004", "confidence": "PROBABLE_WORK" } },
      "confidence_category": "PROBABLE_WORK",
      "provenance": { "provider": "openlibrary", "retrieved_at": "2026-11-07T15:00:04.002Z",
                      "source_url": "https://openlibrary.org/search.json", "payload_sha256": null,
                      "attribution": "Data from Open Library (openlibrary.org)", "from_cache": true },
      "status": "OPEN", "job_id": "0b000000-0000-4000-8000-000000000001",
      "expires_at": "2026-12-07T15:00:04.010Z", "decided_at": null, "decided_by": null,
      "created_by": "user:ada", "created_at": "2026-11-07T15:00:04.010Z",
      "updated_at": "2026-11-07T15:00:04.010Z" } ] }
```

**`GET /api/v1/metadata/candidates/{id}`** (`404 NOT_FOUND`, `resource_type:
"metadata_candidate"`) adds `preview`: per suggested field, sorted by field, the matched row's
`current` value, the `suggested` value, whether accepting it `changes` anything, whether the
current value is `protected` (it has a value a person entered or confirmed, per
`field_provenance`, so accepting needs `overwrite_confirmed`), and whether it is `acceptable`
here (`false` without a matched target, and always for `release.identifiers`, which only a commit
applies).

<!-- example: MetadataCandidateDetail -->
```json
{ "id": "ca0d0000-0000-4000-8000-000000000002", "source_kind": "PROVIDER", "provider": "openlibrary",
  "provider_item_id": "OL90007W", "candidate_kind": "WORK", "lookup": null,
  "matched_work_id": "5c1d0000-0000-4000-8000-000000000020", "matched_release_id": null,
  "suggested": {
    "work.description": { "value": "An orchard keeper's year, told in glass.",
                          "evidence": "An orchard keeper's year, told in glass.",
                          "confidence": "PROBABLE_WORK" },
    "work.original_year": { "value": 2004, "evidence": "year: 2004", "confidence": "PROBABLE_WORK" } },
  "confidence_category": "PROBABLE_WORK",
  "provenance": { "provider": "openlibrary", "retrieved_at": "2026-11-07T15:00:04.002Z",
                  "source_url": "https://openlibrary.org/search.json", "payload_sha256": null,
                  "attribution": "Data from Open Library (openlibrary.org)", "from_cache": true },
  "status": "OPEN", "job_id": "0b000000-0000-4000-8000-000000000001",
  "expires_at": "2026-12-07T15:00:04.010Z", "decided_at": null, "decided_by": null,
  "created_by": "user:ada", "created_at": "2026-11-07T15:00:04.010Z",
  "updated_at": "2026-11-07T15:00:04.010Z",
  "preview": [
    { "field": "work.description", "current": null,
      "suggested": "An orchard keeper's year, told in glass.", "changes": true, "protected": false,
      "acceptable": true },
    { "field": "work.original_year", "current": 2004, "suggested": 2004, "changes": false,
      "protected": true, "acceptable": true } ] }
```

**Field provenance.** `WorkDetail.field_provenance` and `ReleaseDetail.field_provenance` (§8.11)
map tracked field names to `{source, evidence, confidence, at, accepted_by, user_confirmed,
candidate_id, provider, ai}` (`ai` is set for `AI_INFERRED` values only, §14.1 I13). Tracked: Work `title`, `sort_title`, `description`, `original_year`,
`primary_language`, `creators`; Release `display_name`, `edition_name`, `publisher_or_studio`,
`release_year`, `release_date`, `region_code`, `language` (identifiers carry their own `source`).
A value a client sends is `MANUAL_ENTRY`, `user_confirmed: true` for a person and `false` for an
agent; a value taken from a candidate is `PROVIDER` (or `AI_INFERRED`) with `candidate_id`,
`provider`, `evidence` and `confidence`, and the same rule for `user_confirmed`: `true` when a
person accepted it (accepting is their confirmation, so the value is protected from later
candidates), `false` when an agent did. A field with no entry
(every pre-M4 row) counts as entered by a person. **No silent overwrite:** a field that has a
value and is user-confirmed is replaced from a candidate only with `overwrite_confirmed: true`.

### 11.2 `POST /api/v1/metadata/search`

`catalog:read`. A `POST` read: no `Idempotency-Key`, no `dry_run`, no audit. It asks the enabled
providers for Works matching a title (synchronously, within an 8 s budget across providers),
stages each answer as an `OPEN` candidate (a staging write, not a catalog change) and returns
them. Rate limit: 30 searches per actor per minute (`429 RATE_LIMITED`, `Retry-After`).
The budget is a deadline for the whole call, not a check between providers: no upstream request
starts (and no throttle wait is slept) once it would be crossed, and each request's timeout is
capped to the time left. A provider cut short returns what it already had (Open Library without
the optional Work record or author names; TMDB with movies but not series), with each field's
confidence unchanged, or is a `PROVIDER_UNAVAILABLE` warning with `details.reason: "timeout"`;
such a timeout is not cached as a provider error. The `METADATA_FETCH` job uses the same rule
with a 30 s budget per provider call.

| Field | Rules |
|---|---|
| `query` | 1–200 characters, trimmed, not blank. |
| `type` | Work type (`BOOK`, `FILM`, `TV_SERIES`, …) or `null`; only providers describing that type are asked. |
| `creator` | 1–200 characters or `null`; narrows and ranks. |
| `year` | 1000–2999 or `null`; a ranking hint, not a filter. |
| `providers` | 1–10 provider names, or `null` for every enabled provider. A name that is not enabled is `422 provider_not_enabled`. |
| `limit` | 1–25, default 10: candidates returned at most, taken round-robin across the providers asked (each provider's best answer before any provider's second), so one provider never fills the limit alone. |

<!-- example: MetadataSearchRequest -->
```json
{ "query": "The Lantern Keeper", "type": "BOOK", "creator": "Mira Example", "year": 1993, "limit": 5 }
```

`200`: `providers` lists those asked; a provider that failed while another answered is a
`PROVIDER_UNAVAILABLE` warning (§3.1). When no provider is enabled for the search, or every one
asked failed, the route is `503 PROVIDER_UNAVAILABLE` (`details.reason`: `none_enabled` |
`all_failed` | `invalid_credentials` when every provider asked refused its API key,
`details.failures[]`; `Retry-After` when upstream gave one). Search never changes
canonical data, and manual entry stays available.

<!-- example: MetadataSearchResponse -->
```json
{ "candidates": [
    { "id": "ca0d0000-0000-4000-8000-000000000003", "source_kind": "PROVIDER", "provider": "openlibrary",
      "provider_item_id": "OL90001W", "candidate_kind": "WORK", "lookup": null,
      "matched_work_id": null, "matched_release_id": null,
      "suggested": {
        "work.title": { "value": "The Lantern Keeper", "evidence": "title: The Lantern Keeper",
                        "confidence": "PROBABLE_WORK" },
        "work.creators": { "value": [ { "name": "Mira Example", "role": "AUTHOR" } ],
                           "evidence": "authors: Mira Example", "confidence": "PROBABLE_WORK" },
        "work.original_year": { "value": 1993, "evidence": "year: 1993", "confidence": "PROBABLE_WORK" } },
      "confidence_category": "PROBABLE_WORK",
      "provenance": { "provider": "openlibrary", "retrieved_at": "2026-11-07T14:20:31.900Z",
                      "source_url": "https://openlibrary.org/search.json",
                      "payload_sha256": "0c4e1f2a3b5d6e7f8091a2b3c4d5e6f708192a3b4c5d6e7f8091a2b3c4d5e6f7",
                      "attribution": "Data from Open Library (openlibrary.org)", "from_cache": false },
      "status": "OPEN", "job_id": null, "expires_at": "2026-12-07T14:20:31.912Z",
      "decided_at": null, "decided_by": null, "created_by": "agent:hermes",
      "created_at": "2026-11-07T14:20:31.912Z", "updated_at": "2026-11-07T14:20:31.912Z" } ],
  "providers": ["google_books", "openlibrary"],
  "warnings": [ { "code": "PROVIDER_UNAVAILABLE", "message": "google_books: the provider did not answer in time",
                  "details": { "provider": "google_books", "reason": "timeout" } } ] }
```

**Intake resolve (§9.1) in M4.** When a scan has **no local Release match** and a provider is
enabled, resolve looks the code up (same 8 s budget) after its read, stages the answers and
returns them in `candidates` (`MetadataCandidateView`); `match_status` `NONE` becomes
`CANDIDATES` and `needs_review` is `true`. Provider failures are `PROVIDER_UNAVAILABLE`
warnings; the local result stands. `resolve-batch` (§9.2) stays local-only.

### 11.3 Accept and decline

**`POST /api/v1/metadata/candidates/{id}/accept`**: `catalog:write`; `Idempotency-Key`; dry run;
audited (`metadata_candidate.accepted`, plus the `work.updated` / `release.updated` rows of the
fields that changed); review policy as `PATCH /works/{id}` / `PATCH /releases/{id}` (§6).
It applies **the named fields, and only those**, to the matched Work and/or Release.

| Field | Rules |
|---|---|
| `fields` | 1–20 dotted fields the candidate suggests. Listing a field twice is `duplicate_field`; one it does not suggest is `field_not_suggested`; `release.identifiers` is `field_not_acceptable` (attach with `POST /releases/{id}/identifiers`, or commit a new entry). |
| `expected_work_revision` | Required when a `work.*` field is chosen (`428 PRECONDITION_REQUIRED`); stale is `409 REVISION_CONFLICT`. |
| `expected_release_revision` | The same for `release.*` fields. |
| `work_id`, `release_id` | The target, only for a candidate with no matched Work/Release (`target_required` when needed and absent; `candidate_target_mismatch` when it differs from the match). The Release must contain the Work (`release_does_not_contain_work`). |
| `overwrite_confirmed` | Strict boolean, default `false`. Replacing a value a person entered or confirmed (§11.1) without it is `422 user_confirmed_field`. |
| `edited_values` | Optional (M7-05), `{dotted field: value}`, ≤20 keys: the person's own value for some of `fields`, used instead of the suggestion. Every key must also be in `fields` (`422 edited_field_not_accepted`, loc `["body", "edited_values", "<field>"]`), so it is a suggested, acceptable field. The value is validated exactly as in `PATCH /works/{id}` / `PATCH /releases/{id}` (the same Pydantic types and catalog checks; a failure is reported at `["body", "edited_values", "<field>", …]` with the PATCH's code). `overwrite_confirmed` still applies. A value equal to the suggestion counts as the suggestion. Omitted or `{}`: the request behaves exactly as before. |

A suggested value the catalog would reject (e.g. a year out of range) is
`422 suggested_value_invalid`. Accepted fields get a `PROVIDER` provenance entry (`AI_INFERRED`
for an AI candidate, §14.1 I13); an **edited** field gets the person's own entry instead:
`source: "MANUAL_ENTRY"`, `user_confirmed: true` for a person, `candidate_id` naming the
candidate it started from, and `evidence`, `confidence`, `provider` and `ai` all `null`. Fields
whose value already matched are reported in `unchanged` and leave the row (and its revision) as
it was. The candidate becomes `ACCEPTED` and records the target it was applied to; the audit row
lists the edited fields (`after.edited`). When an AI value is taken as-is into a `VERIFIED` Work
or Release, that target becomes `NEEDS_VERIFICATION` in the same transaction (§14.1 I22): the
response carries a warning `AI_VALUE_DOWNGRADED_VERIFIED` (`details.entity`: `work` or `release`),
the `work.updated` / `release.updated` audit row shows the state change and the
`metadata_candidate.accepted` row lists the entity in `after.downgraded_to_needs_verification`.
Edited values and non-AI candidates never do this.

<!-- example: CandidateAcceptRequest -->
```json
{ "fields": ["work.description", "work.original_year"], "expected_work_revision": 1 }
```

<!-- example: CandidateAcceptRequest -->
```json
{ "fields": ["work.title", "work.creators"], "expected_work_revision": 3,
  "edited_values": { "work.title": "The Glass Orchard: A Novel" }, "overwrite_confirmed": true }
```

`200`:

<!-- example: CandidateAcceptResponse -->
```json
{ "candidate": {
    "id": "ca0d0000-0000-4000-8000-000000000002", "source_kind": "PROVIDER", "provider": "openlibrary",
    "provider_item_id": "OL90007W", "candidate_kind": "WORK", "lookup": null,
    "matched_work_id": "5c1d0000-0000-4000-8000-000000000020", "matched_release_id": null,
    "suggested": {
      "work.description": { "value": "An orchard keeper's year, told in glass.",
                            "evidence": "An orchard keeper's year, told in glass.",
                            "confidence": "PROBABLE_WORK" },
      "work.original_year": { "value": 2004, "evidence": "year: 2004", "confidence": "PROBABLE_WORK" } },
    "confidence_category": "PROBABLE_WORK",
    "provenance": { "provider": "openlibrary", "retrieved_at": "2026-11-07T15:00:04.002Z",
                    "source_url": "https://openlibrary.org/search.json", "payload_sha256": null,
                    "attribution": "Data from Open Library (openlibrary.org)", "from_cache": true },
    "status": "ACCEPTED", "job_id": "0b000000-0000-4000-8000-000000000001",
    "expires_at": "2026-12-07T15:00:04.010Z", "decided_at": "2026-11-07T15:04:40.300Z",
    "decided_by": "user:ada", "created_by": "user:ada", "created_at": "2026-11-07T15:00:04.010Z",
    "updated_at": "2026-11-07T15:04:40.300Z" },
  "applied": ["work.description"],
  "unchanged": ["work.original_year"],
  "work": {
    "id": "5c1d0000-0000-4000-8000-000000000020", "type": "BOOK", "title": "The Glass Orchard",
    "sort_title": "Glass Orchard, The", "description": "An orchard keeper's year, told in glass.",
    "original_year": 2004, "primary_language": null, "metadata_state": "PROVISIONAL", "revision": 2,
    "created_at": "2026-11-07T14:58:12.000Z", "updated_at": "2026-11-07T15:04:40.300Z",
    "created_by": "user:ada", "modified_by": "user:ada",
    "creators": [], "series": [], "identifiers": [], "releases": [], "holdings": [],
    "owned_holding_count": 0, "owned_formats": [], "season_summary": null,
    "field_provenance": {
      "title": { "source": "MANUAL_ENTRY", "evidence": null, "confidence": null,
                 "at": "2026-11-07T14:58:12.000Z", "accepted_by": "user:ada", "user_confirmed": true,
                 "candidate_id": null, "provider": null, "ai": null },
      "original_year": { "source": "MANUAL_ENTRY", "evidence": null, "confidence": null,
                         "at": "2026-11-07T14:58:12.000Z", "accepted_by": "user:ada",
                         "user_confirmed": true, "candidate_id": null, "provider": null, "ai": null },
      "description": { "source": "PROVIDER", "evidence": "An orchard keeper's year, told in glass.",
                       "confidence": "PROBABLE_WORK", "at": "2026-11-07T15:04:40.300Z",
                       "accepted_by": "user:ada", "user_confirmed": true,
                       "candidate_id": "ca0d0000-0000-4000-8000-000000000002", "provider": "openlibrary",
                       "ai": null } },
    "images": { "total": 0, "cover_id": null, "items": [] },
    "activity": null,
    "ui_url": "https://catalog.example.lan/works/5c1d0000-0000-4000-8000-000000000020" },
  "release": null,
  "warnings": [] }
```

**`POST /api/v1/metadata/candidates/{id}/decline`**: `catalog:write`; `Idempotency-Key`; dry run;
no body; audited (`metadata_candidate.declined`). The candidate becomes `DECLINED`; nothing else
changes.

<!-- example: CandidateDeclineResponse -->
```json
{ "candidate": {
    "id": "ca0d0000-0000-4000-8000-000000000003", "source_kind": "PROVIDER", "provider": "openlibrary",
    "provider_item_id": "OL90001W", "candidate_kind": "WORK", "lookup": null,
    "matched_work_id": null, "matched_release_id": null,
    "suggested": {
      "work.title": { "value": "The Lantern Keeper", "evidence": "title: The Lantern Keeper",
                      "confidence": "PROBABLE_WORK" } },
    "confidence_category": "PROBABLE_WORK",
    "provenance": { "provider": "openlibrary", "retrieved_at": "2026-11-07T14:20:31.900Z",
                    "source_url": "https://openlibrary.org/search.json", "payload_sha256": null,
                    "attribution": "Data from Open Library (openlibrary.org)", "from_cache": false },
    "status": "DECLINED", "job_id": null, "expires_at": "2026-12-07T14:20:31.912Z",
    "decided_at": "2026-11-07T14:22:00.000Z", "decided_by": "user:ada", "created_by": "agent:hermes",
    "created_at": "2026-11-07T14:20:31.912Z", "updated_at": "2026-11-07T14:22:00.000Z" },
  "warnings": [] }
```

**Committing from a candidate.** `POST /api/v1/catalog-entries` (§8.5, §8.15) and
`POST /api/v1/intake/commit` (§9.3) accept `candidate_id` and `confirmed_fields[]` (≤20 dotted
fields, `^(work|release)\.[a-z_]+$`):

- each confirmed field must be suggested (`field_not_suggested`) and apply to a **new** Work or
  Release in the body (`candidate_field_not_applicable`; use accept for existing rows);
- an absent value is filled from the candidate; a sent value must equal the candidate's
  (`confirmed_field_mismatch`); `release.identifiers` are added (deduplicated, `source:
  "PROVIDER"`, `source_detail` = the provider) to those sent;
- `confirmed_fields` without `candidate_id` is `candidate_required`; an invalid suggested value
  is `suggested_value_invalid`; an unknown candidate is `404`, a closed one
  `409 CANDIDATE_NOT_OPEN`;
- the confirmed fields get `PROVIDER` provenance, the rest of the body `MANUAL_ENTRY`; the
  candidate becomes `ACCEPTED` in the same transaction (audited `metadata_candidate.accepted`).

<!-- example: CatalogEntryRequest -->
```json
{ "work": { "mode": "new", "type": "BOOK", "title": "The Lantern Keeper", "metadata_state": "PROVISIONAL" },
  "release": { "mode": "new", "formats": [ { "code": "HARDCOVER", "quantity": 1 } ] },
  "holding": { "ownership_kind": "PHYSICAL" },
  "candidate_id": "ca0d0000-0000-4000-8000-000000000001",
  "confirmed_fields": ["work.title", "work.creators", "work.original_year",
                       "release.publisher_or_studio", "release.identifiers"] }
```

### 11.4 `POST /api/v1/works/{id}/enrich`

`catalog:write`; `Idempotency-Key`; dry run; **not audited** (queuing changes no catalog row).
Queues one `METADATA_FETCH` job for the Work and returns `202 Accepted` with
`Location: /api/v1/jobs/{job_id}`. The body is optional:

<!-- example: EnrichRequest -->
```json
{ "providers": ["openlibrary"] }
```

- At most one active job per Work: while a `METADATA_FETCH` for it is `PENDING` or `RUNNING`,
  the route returns that job with `created: false`, whoever queued it (another person or an
  agent). The caller may poll it: `GET /jobs/{id}` is open to anyone who could enrich the Work
  (§11.5).
- `404 NOT_FOUND` for an unknown Work; `422 provider_not_enabled` for a named provider that is
  not enabled; `503 PROVIDER_UNAVAILABLE` (`reason: "none_enabled"`) when no enabled provider
  describes the Work's type. A dry run validates the same way and returns `200` with
  `dry_run: true` and the job it would queue (not persisted; no `Location`).
- The job runs **as the initiating actor**, re-checked at run time (a revoked token, disabled
  user or lost `catalog:write` fails it permanently). It looks up the Work's and its Releases'
  identifiers (at most 10) and searches by title (top 3), then stages the answers as candidates
  with `matched_work_id` (and `matched_release_id` for a Release identifier) and its `job_id`.
  It **never writes canonical data**: the candidates are reviewed and accepted (§11.3). When
  every provider call fails the job is retried with backoff (§11.5).
- `result` on success: `{work_id, candidate_ids, providers, failures}`; list the staged
  candidates with `GET /metadata/candidates?job_id=`.

`202`:

<!-- example: EnrichResponse -->
```json
{ "job": {
    "id": "0b000000-0000-4000-8000-000000000001", "type": "METADATA_FETCH", "state": "PENDING",
    "payload": { "work_id": "5c1d0000-0000-4000-8000-000000000020", "providers": ["openlibrary"] },
    "actor": { "kind": "user", "id": "0a000000-0000-4000-8000-000000000001", "label": "user:ada" },
    "attempts": 0, "max_attempts": 5, "run_after": "2026-11-07T15:00:00.000Z",
    "claimed_at": null, "lease_expires_at": null, "last_error": null, "result": null,
    "dedupe_key": "work:5c1d0000-0000-4000-8000-000000000020", "completed_at": null,
    "created_at": "2026-11-07T15:00:00.000Z", "updated_at": "2026-11-07T15:00:00.000Z" },
  "created": true,
  "warnings": [] }
```

### 11.5 Jobs: `GET /api/v1/jobs/{id}`, `GET /api/v1/jobs`

Background work (`METADATA_FETCH` now; `IMAGE_VARIANTS` in wave 2; `AI_CANDIDATE`,
`EXPORT_CREATE`, `BACKUP_CREATE` later) runs in a durable SQLite-backed queue with an in-process
worker (`JOBS_ENABLED`, default on).

- **States:** `PENDING` → `RUNNING` → `SUCCEEDED` | `FAILED` | `CANCELLED` (terminal). A
  failed attempt that may be retried goes back to `PENDING` with a later `run_after`.
- **Attempts and backoff:** `attempts` counts claims (a crash mid-run uses one up);
  `max_attempts` defaults to 5. Retries back off exponentially with jitter (base 30 s, cap 1 h),
  or wait for the upstream `Retry-After` when longer. Permanent errors (missing scope, inactive
  actor, the Work deleted, bad payload) fail at once.
- **Leases and restarts:** a claimed job holds a lease (300 s for `METADATA_FETCH`, 120 s for
  `IMAGE_VARIANTS`, extended by
  heartbeats). On startup and every minute the worker recovers expired leases: a job that is safe
  to repeat goes back to `PENDING`; any other is `FAILED` (`last_error` says why). A finished
  attempt whose lease was taken over cannot overwrite the newer attempt's outcome.
- **Actor:** a job runs as the actor that queued it, with that actor's permissions recomputed at
  run time; it never escalates (a token revoked after queuing fails the job).
  The one exception is a handler that sets `requires_active_actor = False`, which is
  `IMAGE_VARIANTS` only: it derives files from an upload that was authorised when it happened
  and writes no catalog data, so it still runs (as a system actor with no scopes, never as the
  lapsed actor) when the uploader was disabled, revoked or expired before it ran, and the image
  does not stay without variants. An actor identity that was never valid still fails it. Every
  other job type (`METADATA_FETCH` and later) keeps failing for an inactive actor.
- `last_error` is redacted (no credentials, ≤2000 characters). `payload` never holds secrets.
- Jobs are not cancelled through the API in M4.

**`GET /api/v1/jobs/{id}`**: readable by the job's own actor (same kind and id), by an admin, and
by any actor holding the scope its type needs while its subject still exists. `METADATA_FETCH`
is readable by anyone who could queue it now: `catalog:write` (enrich's scope) with the Work
existing, so a member can poll the job enrich handed back with `created: false` though an agent
queued it. `IMAGE_VARIANTS` is readable by anyone with `catalog:read` while the image exists. That
is a deliberate relaxation, not the queuing rule (queuing an image needs `images:write`): the image
view already exposes `variants_job_id` to every `catalog:read` actor, so the job's state adds nothing
they cannot already reach. Other job types are their actor's and admins' only. Anyone else gets `404 NOT_FOUND`
(`resource_type: "job"`), as for an unknown id. Poll it after `202` (the `Location` header).

<!-- example: JobView -->
```json
{ "id": "0b000000-0000-4000-8000-000000000001", "type": "METADATA_FETCH", "state": "SUCCEEDED",
  "payload": { "work_id": "5c1d0000-0000-4000-8000-000000000020", "providers": ["openlibrary"] },
  "actor": { "kind": "user", "id": "0a000000-0000-4000-8000-000000000001", "label": "user:ada" },
  "attempts": 1, "max_attempts": 5, "run_after": "2026-11-07T15:00:00.000Z",
  "claimed_at": "2026-11-07T15:00:01.200Z", "lease_expires_at": null, "last_error": null,
  "result": { "work_id": "5c1d0000-0000-4000-8000-000000000020",
              "candidate_ids": ["ca0d0000-0000-4000-8000-000000000002"],
              "providers": ["openlibrary"], "failures": [] },
  "dedupe_key": "work:5c1d0000-0000-4000-8000-000000000020",
  "completed_at": "2026-11-07T15:00:04.020Z",
  "created_at": "2026-11-07T15:00:00.000Z", "updated_at": "2026-11-07T15:00:04.020Z" }
```

**`GET /api/v1/jobs`**: admin. Newest first. Filters: `state` and `type`, each one value or a
comma-separated list (an unknown value is `422`); `limit` 1–200 (default 50), `offset`.

<!-- example: JobPage -->
```json
{ "total": 1, "limit": 50, "offset": 0,
  "items": [
    { "id": "0b000000-0000-4000-8000-000000000002", "type": "METADATA_FETCH", "state": "PENDING",
      "payload": { "work_id": "5c1d0000-0000-4000-8000-000000000001" },
      "actor": { "kind": "agent", "id": "a9000000-0000-4000-8000-000000000001", "label": "agent:hermes" },
      "attempts": 1, "max_attempts": 5, "run_after": "2026-11-07T15:11:40.000Z",
      "claimed_at": null, "lease_expires_at": null,
      "last_error": "every provider call failed: openlibrary: provider_unavailable", "result": null,
      "dedupe_key": "work:5c1d0000-0000-4000-8000-000000000001", "completed_at": null,
      "created_at": "2026-11-07T15:10:00.000Z", "updated_at": "2026-11-07T15:10:05.000Z" } ] }
```

### 11.6 Images (ADR-0007; M4 wave 2)

An image belongs to exactly one Work, Release or Holding (INV-22) and has a `role` (`COVER`,
`BACK`, `SPINE`, `PACKAGING`, `CONDITION`, `OTHER`), a `position` and at most one `is_primary`
per owner. Files are private: they are served only by the authenticated variant route below,
never from a static path.

**`POST /api/v1/images`**: `images:write` **and** `catalog:read` on the owner (an owner the actor
cannot see is `404`); `Idempotency-Key` (the fingerprint covers the form fields and the file's
SHA-256); dry run; audited (`image.created`). `multipart/form-data` with one file part `file` and
these fields:

| Field | Rules |
|---|---|
| `work_id` / `release_id` / `holding_id` | Exactly one (`422 image_owner_required`); an unknown owner is `404 NOT_FOUND` (`resource_type` `work` / `release` / `holding`). |
| `role` | Image role, default `COVER`. |
| `is_primary` | `true` or `false` (any other text is `422 bool_type`), default `false`; `true` clears the owner's previous primary in the same commit. |
| `position` | 0–999, default 0. |
| `replaces_image_id` | An image of the same owner (`422 image_owner_mismatch`, also for an unknown id) to replace: it is deleted in the same commit and its files retired after it. The new image takes the old one's `is_primary` and `position` unless the request sends them. |

Form errors are `422 VALIDATION_FAILED` with `loc: ["body", <field>]`: `missing` (no `file`
part), `unexpected_file` (a file in another part, or two files), `extra_forbidden` (an unknown
field), `duplicate_field`, `invalid_multipart`, and the usual Pydantic codes. A request that is
not `multipart/form-data` is `415 UNSUPPORTED_MEDIA_TYPE` with `accepted: ["multipart/form-data"]`.

<!-- example: ImageUploadFields -->
```json
{ "release_id": "a41e0000-0000-4000-8000-000000000001", "role": "COVER", "is_primary": true }
```

Limits and validation: ≤15 MB per file (`413 UPLOAD_TOO_LARGE`, `details.limit_bytes`); JPEG,
PNG, WebP and HEIC/HEIF, recognised by signature and a full decode, never by name or declared
type (anything else `415 UNSUPPORTED_MEDIA_TYPE`, `details.accepted`); an undecodable file is
`422 image_decode_failed` (so is an empty file); more than 50 megapixels (including a file whose
header declares a decompression bomb) `422 image_too_many_pixels`; more than 50
images on one owner `422 image_limit_reached`; uploads are rate-limited per actor (60 a minute,
`429 RATE_LIMITED`). The 15 MB limit is enforced while the body streams: a body over 15 MB plus
64 KiB of multipart framing is cut off by the body-limit middleware, and a file part over 15 MB
by the route; both answer `limit_bytes: 15728640`. The stored master is re-encoded with every
metadata block dropped (EXIF incl. GPS, XMP, ICC — converted to sRGB first — comments and text
chunks) and orientation applied: JPEG stays JPEG, PNG stays PNG, WebP stays WebP, HEIC/HEIF
becomes JPEG (PNG when it has transparency); `sha256` and `byte_size` describe the master. WebP
variants 320 px and 1200 px **wide** (never upscaled) are made by an `IMAGE_VARIANTS` job
(dedupe key `image:<id>`): `variants` is `[]` and `variants_job_id` is set until it finishes
(while `variants` is empty, `variants_job_id` is the image's latest variants job, so a `FAILED`
one stays visible). A dry run decodes and validates in memory or `/tmp` and writes nothing under
`/data` (ADR-0007 rule 6): no master, no job.
Each **committed** upload writes one INFO log line, `image.ingested kind=<jpeg|png|webp|heic>`,
with the sniffed source format and nothing else (the stored master is always re-encoded, so this is
the only record of what a client sent; the V-10 phone checklist reads it). It is written after the
commit: a dry run, an idempotent replay and an upload rejected for any reason (for example an owner
that does not exist) log nothing. A provider's cover artwork, once committed, logs the same line with
` source=provider` appended (`image.ingested kind=jpeg source=provider`), so a grep for a phone's
upload can tell the two apart.

`201` with `Location: /api/v1/images/{id}`:

<!-- example: ImageResponse -->
```json
{ "id": "1a000000-0000-4000-8000-000000000001",
  "owner": { "kind": "RELEASE", "id": "a41e0000-0000-4000-8000-000000000001" },
  "role": "COVER", "is_primary": true, "position": 0, "mime_type": "image/jpeg",
  "width": 1600, "height": 2400, "byte_size": 812345,
  "sha256": "5b7d9e1f2a3c4b5d6e7f8091a2b3c4d5e6f708192a3b4c5d6e7f8091a2b3c4d5",
  "source": "USER_UPLOAD", "provider": null, "attribution": null, "source_url": null,
  "variants": [], "variants_job_id": "0b000000-0000-4000-8000-000000000010",
  "created_by": "user:ada", "created_at": "2026-11-07T16:00:00.000Z",
  "updated_at": "2026-11-07T16:00:00.000Z", "warnings": [] }
```

**`GET /api/v1/images/{id}`**: `catalog:read`. Provider artwork has `source: "PROVIDER"` with
`provider` and `attribution` (show it with the image).

<!-- example: ImageView -->
```json
{ "id": "1a000000-0000-4000-8000-000000000001",
  "owner": { "kind": "RELEASE", "id": "a41e0000-0000-4000-8000-000000000001" },
  "role": "COVER", "is_primary": true, "position": 0, "mime_type": "image/jpeg",
  "width": 1600, "height": 2400, "byte_size": 812345,
  "sha256": "5b7d9e1f2a3c4b5d6e7f8091a2b3c4d5e6f708192a3b4c5d6e7f8091a2b3c4d5",
  "source": "USER_UPLOAD", "provider": null, "attribution": null, "source_url": null,
  "variants": [
    { "size": 320, "width": 320, "height": 480, "mime_type": "image/webp", "byte_size": 18840,
      "url": "/api/v1/images/1a000000-0000-4000-8000-000000000001/variant/320" },
    { "size": 1200, "width": 1200, "height": 1800, "mime_type": "image/webp", "byte_size": 161022,
      "url": "/api/v1/images/1a000000-0000-4000-8000-000000000001/variant/1200" } ],
  "variants_job_id": null, "created_by": "user:ada",
  "created_at": "2026-11-07T16:00:00.000Z", "updated_at": "2026-11-07T16:00:00.000Z" }
```

**`GET /api/v1/images/{id}/variant/{size}`**: `catalog:read`; `size` is `320` or `1200`. The
body is the WebP bytes with `Content-Type: image/webp`, `X-Content-Type-Options: nosniff`,
`Cache-Control: private, max-age=31536000, immutable` (a variant's bytes never change; a replaced
image has a new id) and `ETag` = the variant's SHA-256 (quoted); a matching `If-None-Match` is
`304`. `404 NOT_FOUND` for an unknown image or size, and while variants are pending. Use the
`url` of each `variants[]` entry (it needs the session cookie or bearer token like any API call).

**`PATCH /api/v1/images/{id}`**: `images:write`; `Idempotency-Key`; dry run; audited
(`image.updated`). Re-role, (un)set primary or reorder; at least one field (`422 empty_patch`;
an explicit `null` is `422 null_not_allowed`). No precondition (an image has no revision). Values
equal to the current ones are a no-op (`200`, no audit row). `200` with `ImageResponse`.

<!-- example: ImagePatch -->
```json
{ "is_primary": true, "position": 0 }
```

**`DELETE /api/v1/images/{id}`**: `images:write`; `Idempotency-Key`; dry run; audited
(`image.deleted`). The row is removed in the transaction and the files are retired after the
commit (a dry run touches no file); a pending variants job is cancelled. `200`:

<!-- example: ImageDeleteResponse -->
```json
{ "id": "1a000000-0000-4000-8000-000000000001", "deleted": true, "warnings": [] }
```

Image mutations, like every other mutation, wait on the M8 backup maintenance gate
(`503 MAINTENANCE_IN_PROGRESS`, §15 B2).

**`images` summary.** `WorkDetail`, `ReleaseDetail` and `HoldingView` (so also `WorkResponse`,
`ReleaseResponse`, `HoldingResponse`, `GET /releases/{id}/holdings` items and the MCP detail
tools) carry the owner's **own** images as `ImagesSummary`:
`{ "total": n, "cover_id": "<id>" | null, "items": [ImageView, …] }`. `items` are in display
order: the primary image first, then `position` ascending, then oldest first. `cover_id` is the
default cover: the primary image, else the first `COVER` image, else `null`. Reorder with `PATCH
{position}`; choose the default cover with `PATCH {is_primary: true}`. Example: the `WorkDetail`
example in §8.12.

**Provider artwork.** The ingestion path accepts a provider's cover (`resolve_image` +
`get_image`, under the provider's image host allowlist) through exactly the same checks, stored
with `source: "PROVIDER"`, `provider`, `attribution` and `source_url`. No route triggers it yet
(accepting a candidate does not import a cover in M4 wave 2).

## 12. People, grants and activity (M5)

Reading and viewing history belongs to a **person** (`people`), not to a login and not to a
Holding (spec §2.2, plan §11). Accounts (`users`) control access; a person may have no login at
all (a child, a guest). Domain rules are in domain-model §4.5 and INV-14–INV-18, INV-31–INV-34.
`accession.schemas.registry.M5_ROUTES` indexes every route below, and
`tests/contract/test_m5_contract.py` checks it against §7 and every `example:` block of this
section against its model.

### 12.1 Decisions

| # | Decision | Reason |
|---|---|---|
| A1 | **Default visibility.** A person's history is visible to admins, to users with a `view` or `edit` row on that person, and to agents whose token grant ∩ sponsor access covers the person. Nobody else, including other household members, sees it. | Spec §2.2 and security.md §3: history is private per profile; admins manage the household. |
| A2 | **Who grants.** Only admins create people, link accounts and write grants (`user_person_access`, token grants). A user cannot share their own history. | security.md §3 "Manage users, people and profile grants: admin"; one household, few admins. |
| A3 | **Linked person.** A user's linked person always has an `edit` row: linking inserts or upgrades it, and the server refuses to drop or downgrade it while linked (`linked_person_requires_edit`). Unlinking keeps the row as an ordinary grant. | INV-26; never silently remove access. |
| A4 | **Agent person scope.** Unchanged from M1: a token carries `person_grants` (`view`/`edit`) and an optional `default_person_id`, set at issue and editable by an admin from M6 (`PATCH /agent-tokens/{id}`, §8.10, validated against the sponsor's access); effective access = token grants ∩ sponsor access, recomputed per request. A token with no grants handles nobody, even with an admin sponsor. A token can never be `admin` or `proposals:approve`. | SC-13, D24, ADR-0006; restrictive default for the "broad token" risk (plan §16). |
| A5 | **Errors that would leak.** One session the caller cannot view → `404 NOT_FOUND`. A person's list or summary → `403 PROFILE_FORBIDDEN`. Cross-person lists and searches are silently limited to viewable people. A write for a person without `edit` → `403 PROFILE_FORBIDDEN`; a PATCH of a session the caller can view but not edit → `403 PROFILE_FORBIDDEN`. The scope (`activity:read`/`activity:write`) is checked first (`403 INSUFFICIENT_SCOPE`). | security.md §3 visibility rules; person names are catalog data, so naming a person leaks nothing new. |
| A6 | **Dates.** `started_on` and `completed_on` are optional full dates (`YYYY-MM-DD`). The server never fills one in, including on "mark as read": without a date the session simply has none. No precision field in the MVP (month/year precision is a later additive field). A date more than one day after today in the household time zone is `422 date_in_future`. | Plan §11.1, D4. |
| A7 | **One open session per person and Work** (INV-31). While the person has an open session on the Work, **any** create, whatever its `state` (terminal ones included), gives `409 ACTIVE_SESSION_EXISTS` with the open session in `details`, unless the body says `"alongside_open": true`. That flag records a separate terminal session (typically a past read the person is only now logging) and leaves the open one as it is; with a non-terminal `state` it is `422 alongside_open_requires_terminal_state`, because only one session may be open. The open session is always the current one (INV-18), so a separate past session never hides it. To finish the open session instead, resend with `"complete_open": true` (A25) or PATCH it (A9). | Makes retries and double clicks harmless and keeps "current" unambiguous; "mark as read" while reading must not silently leave the reading session open and hidden. |
| A8 | **Terminal states are final** (INV-32): `COMPLETED`, `DID_NOT_FINISH`, `STOPPED` have no next state; a reread or rewatch is a new session. | Spec §5.5, plan §11.1: rereads are new sessions, history is never overwritten. |
| A9 | **State changes are a PATCH of `state`**, checked against the state machine (domain-model §4.5), with `If-Match` required (D5). Each response lists `allowed_transitions`, so one-click actions need no client-side table. | One revisioned write path; the UI and agents read the allowed moves from the server. |
| A10 | **Corrections.** Dates, the Release/Holding context and `external_reference_url` stay editable on every session, terminal ones included, by an `edit` grantee; every edit is audited with before/after. `person_id`, `work_id` and `activity_type` never change. | Plan §11.1 "history remains immutable except explicit authorized correction". |
| A11 | **No notes or rating** in the MVP. | The spec asks for state and dates only; adding them later is additive. |
| A12 | **`activity_type` is derived** from the Work type (BOOK → `READ`; FILM, TV_SERIES → `WATCH`) and is not accepted in a request. | INV-15; one less way to be wrong. |
| A13 | **Person resolution on create.** `person_id` is optional: an agent's token `default_person_id`, else a human's linked person; with neither, `422 person_required`. | Spec §7.4 default person. |
| A14 | **TV is series-level** (INV-33). TV sessions say `tracking_level: "SERIES"`; a `COMPLETED` TV session means "watched the series as a whole, as the person reports it" and says nothing about seasons or episodes. No episode fields exist. | M5-06, plan §11.1; never imply coverage. |
| A15 | **Work detail.** `GET /works/{id}` (and the MCP `catalog_get_work`) carries `activity`: one entry per **viewable** person with ≥1 session on the Work. It is `null` when the caller lacks `activity:read`, and in write responses (`WorkResponse`), which never carry personal history (it would also land in idempotency records). The Work's `revision`/`ETag` does not change when activity changes. | M5-05 summaries on Work detail, with the same grants as every other read. |
| A16 | **Current status** of a person on a Work is their latest session by the INV-18 ordering. | domain-model INV-18. |
| A17 | **Search** gains `activity_person_id` and `activity_state` (current status), needing `activity:read` + `view`. The FTS index never holds activity. | Spec §5.1 library filters; security.md §10 M5. |
| A18 | **People are never deleted.** `is_active: false` hides a person from lists and reference data and refuses new sessions and edits for them (`422 person_inactive`); grantees still read their history. | D7-style soft retirement; history survives. |
| A19 | **People and users have no revision** (D5 lists none): `PATCH` takes no `If-Match` (`422 precondition_not_supported`), last writer wins, like media formats. | Low-contention admin data. |
| A20 | **Password-bearing requests** (`POST /users`, `POST /auth/password`) take no `Idempotency-Key` (`422 idempotency_not_supported`). | The fingerprint of a body holding a password must not be stored. |
| A21 | **Review.** No activity, people or user command requires review in the MVP; the review policy never sees them. | ADR-0006's review list has no activity operations; these writes are already grant-checked. |
| A22 | **The last active admin** cannot be demoted or disabled (`422 last_active_admin`). Disabling a user deletes their sessions; their agent tokens stop at the next request (`sponsor_disabled`). | Avoid locking the household out; D24. |
| A23 | **MCP.** M5 adds the read tool `catalog_query_activity` (`activity:read` + grants). The write tools `catalog_record_reading` and `catalog_record_viewing` (`activity:write` + an `edit` grant, with the CLI's `complete_open` / `alongside_open` choices) arrived with the other MCP write tools in M6-04 (§13.7). | Plan §12.2 tool budget; M6 owns the MCP write surface. |
| A24 | **Writes show what they wrote.** `activity:write` + an `edit` grant on a person implies reading back your own writes for that person, even without `activity:read`: a create or PATCH returns the full `ActivitySessionResponse`; `409 ACTIVE_SESSION_EXISTS` names that person's open session on the Work (`session_id`, `state`, `revision`, `person_id`, `work_id`); `409 REVISION_CONFLICT` carries the session being patched as `details.current`. Nothing beyond that: such a token cannot list or `GET` sessions, read a person's activity page or summary, search by activity (`403 INSUFFICIENT_SCOPE`), or see Work-detail `activity` (`null`); a session of a person it may not view is `404`. | A writer must be able to confirm and retry its own write (If-Match needs the revision); the conflicting open session is the one it is acting on, for a person it may already edit. |
| A25 | **Finishing the open session in one request** (`complete_open`, review M6 R1-01/R1-03). `POST /activity-sessions` with `"complete_open": true` and a terminal `state`: if the person has an open session on the Work, the same command moves **that** session to `state` along a legal move (domain-model §4.5; otherwise `422 invalid_state_transition`) and returns it with `200` and `moved_open_session: true` (no `Location`); with no open session it creates one as usual (`201`, `moved_open_session: false`). Only the fields the caller gave a value are applied: on a create `null` means "not given", so a `null` or absent `started_on`, `completed_on`, `release_id`, `holding_id` or `external_reference_url` leaves the stored value, and a given date is set; the date and context rules are checked against the resulting row, and the move is audited as `activity_session.updated`. No `If-Match`: the lookup and the move happen in one transaction. It is one command under the request's one idempotency record, so a retry with the same key replays the move and never logs a second session. A non-terminal `state` is `422 complete_open_requires_terminal_state`; with `alongside_open` it is `422 complete_open_excludes_alongside_open`. The `edit` grant on the person is checked first (`403 PROFILE_FORBIDDEN`). Every `POST` response carries `moved_open_session`. | A two-step POST-then-PATCH could not keep one key: the `409` is not stored, so a retry after the PATCH logged a duplicate, and copying create arguments into a merge-patch turned "not given" into "clear". |

### 12.2 People

**`GET /api/v1/people`** (`catalog:read`) takes `?include_inactive=true|false` (default `false`),
`limit` and `offset`, sorted by `display_name` (case-insensitive) then `id`. `notes` and
`linked_user` are admin-only and `null` for everyone else. `permission` is the caller's effective
grant (as reference data, §8.21) and `can_act_for` is `permission == "edit"`. This is the data
for a profile switcher, together with `GET /auth/me` `profiles`.

<!-- example: PersonPage -->
```json
{ "items": [
    { "id": "77aa0000-0000-4000-8000-000000000001", "display_name": "Ada", "notes": null,
      "is_active": true, "linked_user": { "id": "0b7e0000-0000-4000-8000-000000000001", "username": "ada" },
      "permission": "edit", "can_act_for": true },
    { "id": "77aa0000-0000-4000-8000-000000000002", "display_name": "Ben", "notes": null,
      "is_active": true, "linked_user": { "id": "0b7e0000-0000-4000-8000-000000000002", "username": "ben" },
      "permission": "edit", "can_act_for": true },
    { "id": "77aa0000-0000-4000-8000-000000000003", "display_name": "Cleo", "notes": "Profile only; no login.",
      "is_active": true, "linked_user": null, "permission": "edit", "can_act_for": true } ],
  "total": 3, "limit": 50, "offset": 0 }
```

**`POST /api/v1/people`** (admin; idempotent; dry run) creates a person without a login. `201`,
`Location: /api/v1/people/{id}`. `display_name` is 1–100 characters and unique
case-insensitively (`422 display_name_taken`); `notes` ≤1000. Audit `person.created`.

<!-- example: PersonCreate -->
```json
{ "display_name": "Cleo", "notes": "Profile only; no login." }
```

<!-- example: PersonResponse -->
```json
{ "id": "77aa0000-0000-4000-8000-000000000003", "display_name": "Cleo", "notes": "Profile only; no login.",
  "is_active": true, "linked_user": null, "permission": "edit", "can_act_for": true, "warnings": [] }
```

**`PATCH /api/v1/people/{id}`** (admin; idempotent; dry run) takes `display_name`, `notes`,
`is_active` (merge-patch; `display_name` and `is_active` cannot be `null`). `If-Match` gives
`422 precondition_not_supported` (A19). Returns `200 PersonResponse`. Audit `person.updated`.

<!-- example: PersonPatch -->
```json
{ "is_active": false }
```

### 12.3 Users, grants and passwords (admin)

**`UserView`**:

<!-- example: UserView -->
```json
{ "id": "0b7e0000-0000-4000-8000-000000000002", "username": "ben", "display_name": "Ben",
  "role": "viewer", "can_review": false, "is_active": true,
  "person": { "id": "77aa0000-0000-4000-8000-000000000002", "display_name": "Ben" },
  "person_access": [
    { "person_id": "77aa0000-0000-4000-8000-000000000002", "display_name": "Ben", "permission": "edit" },
    { "person_id": "77aa0000-0000-4000-8000-000000000003", "display_name": "Cleo", "permission": "view" } ],
  "created_at": "2026-11-07T15:00:00.000Z", "last_login_at": null }
```

`person_access` lists the stored rows (by display name). An admin's rows do not matter: admins
edit every profile implicitly.

**`GET /api/v1/users`** (`?include_inactive=true|false`, default `true`; `limit`, `offset`;
sorted by `username`) returns a page of `UserView`. **`GET /api/v1/users/{id}`** returns one.

**`POST /api/v1/users`** (admin; dry run; **no** `Idempotency-Key`, A20). `201`,
`Location: /api/v1/users/{id}`, body `UserResponse` (no password, ever).

<!-- example: UserCreate -->
```json
{ "username": "ben", "display_name": "Ben", "password": "a long household passphrase",
  "role": "viewer", "can_review": false, "person_id": null, "create_person": true }
```

- The account policy is the setup policy (security.md §4.1): username rules, display name, and
  password length/strength (`422` field codes from `username`, `display_name`, `password`).
- Link a person with `person_id` (an existing, active, unlinked person: `404` if unknown,
  `422 person_already_linked`, `422 person_inactive`) or with `create_person: true`, which
  creates a person named after `display_name` (`422 display_name_taken` when one exists). Both
  together give `422 conflicting_person_link`. Neither is allowed: an account without a
  profile (for example a household admin who reads nothing).
- `can_review` only for editors (`422 can_review_requires_editor`).
- The linked person gets an `edit` row (A3). Audit `user.created` (and `person.created`).

**`PATCH /api/v1/users/{id}`** (admin; idempotent; dry run; merge-patch of `display_name`,
`role`, `can_review`, `is_active`, `person_id`; `null` clears only `person_id`). `200
UserResponse`.

<!-- example: UserPatch -->
```json
{ "role": "editor", "person_id": "77aa0000-0000-4000-8000-000000000002" }
```

- Demoting or disabling the last active admin gives `422 last_active_admin` (A22). Disabling a
  user deletes their sessions; their tokens fail with `401 sponsor_disabled` from the next
  request. A role change narrows or widens their tokens' effective scopes on the next request.
- A role other than `editor` clears `can_review` only when the same patch sets it to `false`;
  otherwise `422 can_review_requires_editor`.
- `person_id` links (A3; same checks as create) or, with `null`, unlinks.
- Audit `user.updated` (before/after of the changed fields).

**`PUT /api/v1/users/{id}/person-access`** (admin; idempotent; dry run) replaces the user's whole
grant set. `200 UserResponse`.

<!-- example: PersonAccessPut -->
```json
{ "grants": [
    { "person_id": "77aa0000-0000-4000-8000-000000000002", "permission": "edit" },
    { "person_id": "77aa0000-0000-4000-8000-000000000003", "permission": "view" } ] }
```

- At most 200 grants; one per person (`422 duplicate_person_grant`); each person must exist
  (`404`). Inactive people may be granted (to read their history).
- The linked person must stay `edit` (`422 linked_person_requires_edit`).
- Agent tokens sponsored by this user are narrowed on the next request (token grants ∩ sponsor
  access). Audit `user.person_access_replaced` (before/after grant lists).

**`POST /api/v1/auth/password`** (session only; CSRF; no idempotency, no dry run):

<!-- example: PasswordChange -->
```json
{ "current_password": "a long household passphrase", "new_password": "an even longer household passphrase" }
```

`204`. A wrong `current_password` gives `422 invalid_current_password` (throttled like login,
`429`); the new password follows the account policy. Every **other** session of the user is
deleted; the current one stays. A bearer token gives `403 INSUFFICIENT_SCOPE`
(`required_scope: "session"`). Audit `user.password_changed` (no password material).

### 12.4 Activity sessions

**`ActivitySession`** (S4 of domain-model §8.6, as Ben sees it):

<!-- example: ActivitySession -->
```json
{ "id": "5e550000-0000-4000-8000-000000000004",
  "person": { "id": "77aa0000-0000-4000-8000-000000000002", "display_name": "Ben" },
  "work": { "id": "5c1d0000-0000-4000-8000-000000000001", "type": "BOOK", "title": "The Lantern Keeper" },
  "activity_type": "READ", "state": "READING", "tracking_level": "WORK",
  "started_on": "2026-11-01", "completed_on": null,
  "release": null, "holding": null, "external_reference_url": null,
  "is_current": true, "allowed_transitions": ["PAUSED", "COMPLETED", "DID_NOT_FINISH"], "can_edit": true,
  "revision": 1, "created_at": "2026-11-01T18:30:00.000Z", "updated_at": "2026-11-01T18:30:00.000Z",
  "created_by": "user:ben", "modified_by": "user:ben",
  "ui_url": "https://catalog.example.lan/works/5c1d0000-0000-4000-8000-000000000001" }
```

| Field | Meaning |
|---|---|
| `tracking_level` | `WORK` for books and films; `SERIES` for TV series: the state is for the series as a whole and never implies season or episode coverage (A14). UI text: "Watched (whole series)", never "All episodes watched". |
| `release`, `holding` | Optional edition and copy context: `{id, label}` and `{id, ownership_kind, status}`. Both `null` for an unowned or borrowed title. |
| `is_current` | This is the person's current session for the Work (INV-18). |
| `allowed_transitions` | The states a PATCH may move to now (domain-model §4.5); `[]` for a terminal session. |
| `can_edit` | The caller has an `edit` grant on the person (and `activity:write`) and the person is active. Always `false` for an inactive person, whose sessions are read-only (A18): a PATCH would be `422 person_inactive`, so clients show no action buttons. |
| `ui_url` | The Work page, which shows the person's sessions. |

**`POST /api/v1/activity-sessions`** (`activity:write` + `edit` on the person; idempotent; dry
run). `201`, `Location: /api/v1/activity-sessions/{id}`, body `ActivitySessionCreateResponse`
(an `ActivitySessionResponse` plus `moved_open_session`); `200` without `Location` when
`complete_open` moved the open session (A25).

<!-- example: ActivitySessionCreate -->
```json
{ "person_id": "77aa0000-0000-4000-8000-000000000001", "work_id": "b0aa0000-0000-4000-8000-000000000008",
  "state": "COMPLETED", "started_on": "2026-06-01", "completed_on": "2026-06-15" }
```

<!-- example: ActivitySessionCreateResponse -->
```json
{ "id": "5e550000-0000-4000-8000-000000000002",
  "person": { "id": "77aa0000-0000-4000-8000-000000000001", "display_name": "Ada" },
  "work": { "id": "b0aa0000-0000-4000-8000-000000000008", "type": "BOOK", "title": "The Borrowed Atlas" },
  "activity_type": "READ", "state": "COMPLETED", "tracking_level": "WORK",
  "started_on": "2026-06-01", "completed_on": "2026-06-15",
  "release": null, "holding": null, "external_reference_url": null,
  "is_current": true, "allowed_transitions": [], "can_edit": true,
  "revision": 1, "created_at": "2026-11-07T15:20:00.000Z", "updated_at": "2026-11-07T15:20:00.000Z",
  "created_by": "user:ada", "modified_by": "user:ada",
  "ui_url": "https://catalog.example.lan/works/b0aa0000-0000-4000-8000-000000000008",
  "warnings": [], "moved_open_session": false }
```

Fields: `person_id` (optional, A13), `work_id` (required; `404` if unknown), `state` (required;
any state of the Work's activity type, else `422 state_not_valid_for_work_type`), `started_on`,
`completed_on`, `release_id`, `holding_id`, `external_reference_url` (`http(s)://`, ≤500),
`alongside_open` (default `false`; A7: record this terminal session although an open one exists),
`complete_open` (default `false`; A25: finish the open session instead).

- **Unowned works** need nothing else: no Release or Holding is required (INV-17).
- `holding_id` sets the context copy; `release_id` is then taken from the Holding (sending a
  different one gives `422 release_does_not_match_holding`). `release_id` must contain the Work
  (`422 release_does_not_contain_work`). Unknown ids give `404`.
- Date rules (INV-16, INV-32): `completed_on` only for `COMPLETED`, `DID_NOT_FINISH` and `STOPPED`
  (`422 completed_on_requires_terminal_state`); no `started_on` on `WANT_TO_READ`/`PLAN_TO_WATCH`
  (`422 started_on_not_allowed_for_planned_state`); `completed_on >= started_on`
  (`422 completed_before_started`); `422 date_in_future` (A6).
- An open session for the same person and Work gives `409 ACTIVE_SESSION_EXISTS` (A7) for
  every requested state, `COMPLETED` included, unless `alongside_open` is `true`:

<!-- example: ErrorEnvelope -->
```json
{ "error": { "code": "ACTIVE_SESSION_EXISTS",
             "message": "Ada already has an open session for this Work.",
             "details": { "session_id": "5e550000-0000-4000-8000-000000000007", "state": "READING", "revision": 1,
                          "person_id": "77aa0000-0000-4000-8000-000000000001",
                          "work_id": "b0aa0000-0000-4000-8000-000000000008" },
             "hint": "To finish or end it, resend with \"complete_open\": true and a terminal state (or PATCH /api/v1/activity-sessions/5e550000-0000-4000-8000-000000000007); or, to record a separate past session, send \"alongside_open\": true with a terminal state.",
             "request_id": "req_a1c9" } }
```

  The two ways on: finish the open session, or log a separate past read next to it. To finish
  it, resend with `complete_open` (A25; or `PATCH` it to `COMPLETED` with
  `If-Match: "<details.revision>"`). Only the fields given are applied, so the start date Ada
  recorded stays; the answer is `200` with that session:

<!-- example: ActivitySessionCreate -->
```json
{ "person_id": "77aa0000-0000-4000-8000-000000000001", "work_id": "b0aa0000-0000-4000-8000-000000000008",
  "state": "COMPLETED", "completed_on": "2026-11-07", "started_on": null, "complete_open": true }
```

<!-- example: ActivitySessionCreateResponse -->
```json
{ "id": "5e550000-0000-4000-8000-000000000007",
  "person": { "id": "77aa0000-0000-4000-8000-000000000001", "display_name": "Ada" },
  "work": { "id": "b0aa0000-0000-4000-8000-000000000008", "type": "BOOK", "title": "The Borrowed Atlas" },
  "activity_type": "READ", "state": "COMPLETED", "tracking_level": "WORK",
  "started_on": "2026-10-20", "completed_on": "2026-11-07",
  "release": null, "holding": null, "external_reference_url": null,
  "is_current": true, "allowed_transitions": [], "can_edit": true,
  "revision": 2, "created_at": "2026-10-20T19:05:00.000Z", "updated_at": "2026-11-07T15:20:00.000Z",
  "created_by": "user:ada", "modified_by": "user:ada",
  "ui_url": "https://catalog.example.lan/works/b0aa0000-0000-4000-8000-000000000008",
  "warnings": [], "moved_open_session": true }
```

  Or log a separate past read next to it; the open session stays open and current:

<!-- example: ActivitySessionCreate -->
```json
{ "person_id": "77aa0000-0000-4000-8000-000000000001", "work_id": "b0aa0000-0000-4000-8000-000000000008",
  "state": "COMPLETED", "completed_on": "2019-08-01", "alongside_open": true }
```

- `alongside_open: true` with a non-terminal `state` gives
  `422 alongside_open_requires_terminal_state` (only one session may be open). Without an open
  session the flag changes nothing.
- `complete_open: true` needs a terminal `state` (`422 complete_open_requires_terminal_state`)
  and excludes `alongside_open` (`422 complete_open_excludes_alongside_open`); the move follows
  the state machine (`422 invalid_state_transition`, e.g. `WANT_TO_READ` → `DID_NOT_FINISH`).
  A retry with the same `Idempotency-Key` replays the stored `200` (A25).

- An inactive person gives `422 person_inactive`. Audit `activity_session.created` (with
  `person_id` and `work_id` on the audit row). Activity never touches the search index.

**`GET /api/v1/activity-sessions/{id}`** (`activity:read` + `view`) returns an `ActivitySession`
with `ETag: "<revision>"`; `404 NOT_FOUND` when the caller cannot view the person (A5).

**`PATCH /api/v1/activity-sessions/{id}`** (`activity:write` + `edit`; idempotent; dry run;
`If-Match` or `expected_revision` **required**). Merge-patch of `state`, `started_on`,
`completed_on`, `release_id`, `holding_id`, `external_reference_url`; `state` cannot be `null`.

<!-- example: ActivitySessionPatch -->
```json
{ "state": "COMPLETED", "completed_on": "2026-11-20" }
```

- `state` must be in the session's `allowed_transitions` (`422 invalid_state_transition`); the
  same state is a no-op. The dates and the context follow the create rules against the
  resulting row. Moving to a terminal state without `completed_on` leaves it `null` ("finished,
  date unknown"); the server does not add today.
- `404` when the caller cannot view the person; `403 PROFILE_FORBIDDEN` when they can view but not
  edit. An inactive person gives `422 person_inactive`.
- A patch that changes nothing returns `200` with the current session and writes no audit row.
  Otherwise audit `activity_session.updated` with before/after of the changed fields (a state
  change summary reads "READING → COMPLETED").

**Holding and Release edits keep context consistent (INV-17).** Changing a Holding's `release_id`
rewrites `release_id` on every session that references the Holding (each audited,
revision + 1), or fails with `422 holding_referenced_by_activity_for_other_work` when the new
Release does not contain a referencing session's Work (`details` carry only `holding_id` and the
new `release_id`: no session or person ids and no count, §8.8). Removing a Work from a Release's
`contents` fails with `422 release_content_referenced_by_activity` while a session of that Work
names the Release. A Work's `type` cannot change while it has sessions
(`422 work_type_change_blocked`, INV-24).

### 12.5 Activity lists, summaries and search

**`GET /api/v1/activity-sessions`** (`activity:read`) returns a page of `ActivitySession` for the
people the caller may view (others are left out silently). Query (`extra="forbid"`):

| Parameter | Meaning |
|---|---|
| `person_id` | Comma list of person ids. Any person the caller cannot view gives `403 PROFILE_FORBIDDEN`; an unknown one `404`. |
| `work_id` | One Work (the Work page timeline). |
| `activity_type` | `READ` or `WATCH`. |
| `state` | Comma list of states. |
| `work_type` | Comma list of `BOOK`, `FILM`, `TV_SERIES`. |
| `current` | `true`: only each person's current session per Work (INV-18). `false`: only superseded ones. |
| `started_from`, `started_to` | Inclusive `started_on` range (sessions without a start date are left out). |
| `completed_from`, `completed_to` | Inclusive `completed_on` range (sessions without an end date are left out). |
| `completed_year` | Shorthand for `completed_from=<year>-01-01&completed_to=<year>-12-31`; with either bound it gives `422 conflicting_filters`. |
| `sort` | `-activity_on` (default; `activity_on` = `completed_on`, else `started_on`, else the creation date), `activity_on`, `-completed_on` (nulls last), `-started_on` (nulls last), `-created_at`; then `id`. |
| `limit`, `offset` | §4 |

A range with `to < from` gives `422 invalid_date_range`.

Recipes for clients: **currently reading** `state=READING&current=true` (add `PAUSED` for "on
hold"); **want to read** `state=WANT_TO_READ`; **completed this year**
`state=COMPLETED&completed_year=2026` (the year in the household time zone, which the summary
below reports; sessions completed with no date are not "this year"); **timeline**
`person_id=…` with the default sort; **watched films** `work_type=FILM&state=COMPLETED`.

<!-- example: ActivitySessionPage -->
```json
{ "items": [
    { "id": "5e550000-0000-4000-8000-000000000002",
      "person": { "id": "77aa0000-0000-4000-8000-000000000001", "display_name": "Ada" },
      "work": { "id": "b0aa0000-0000-4000-8000-000000000008", "type": "BOOK", "title": "The Borrowed Atlas" },
      "activity_type": "READ", "state": "COMPLETED", "tracking_level": "WORK",
      "started_on": "2026-06-01", "completed_on": "2026-06-15",
      "release": null, "holding": null, "external_reference_url": null,
      "is_current": true, "allowed_transitions": [], "can_edit": true,
      "revision": 1, "created_at": "2026-11-07T15:20:00.000Z", "updated_at": "2026-11-07T15:20:00.000Z",
      "created_by": "user:ada", "modified_by": "user:ada",
      "ui_url": "https://catalog.example.lan/works/b0aa0000-0000-4000-8000-000000000008" },
    { "id": "5e550000-0000-4000-8000-000000000001",
      "person": { "id": "77aa0000-0000-4000-8000-000000000001", "display_name": "Ada" },
      "work": { "id": "b0aa0000-0000-4000-8000-000000000008", "type": "BOOK", "title": "The Borrowed Atlas" },
      "activity_type": "READ", "state": "COMPLETED", "tracking_level": "WORK",
      "started_on": "2025-03-02", "completed_on": "2025-03-20",
      "release": null, "holding": null, "external_reference_url": null,
      "is_current": false, "allowed_transitions": [], "can_edit": true,
      "revision": 1, "created_at": "2025-03-20T20:00:00.000Z", "updated_at": "2025-03-20T20:00:00.000Z",
      "created_by": "user:ada", "modified_by": "user:ada",
      "ui_url": "https://catalog.example.lan/works/b0aa0000-0000-4000-8000-000000000008" } ],
  "total": 2, "limit": 50, "offset": 0 }
```

(`GET /api/v1/activity-sessions?work_id=b0aa…0008&person_id=77aa…0001` as Ada: her read and her
reread, newest first.)

**`GET /api/v1/people/{id}/activity`** (`activity:read` + `view`; `403 PROFILE_FORBIDDEN`
otherwise, `404` for an unknown person) takes the same query without `person_id` and returns the
page plus the person, the caller's permission, a summary and the Activity page link:

<!-- example: PersonActivityPage -->
```json
{ "person": { "id": "77aa0000-0000-4000-8000-000000000002", "display_name": "Ben" },
  "permission": "edit",
  "summary": { "year": 2026, "today": "2026-11-07",
               "current": { "want_to_read": 0, "reading": 1, "paused": 0, "plan_to_watch": 0, "watching": 0 },
               "completed_this_year": { "read": 1, "watch": 0 },
               "session_count": 2 },
  "items": [
    { "id": "5e550000-0000-4000-8000-000000000004",
      "person": { "id": "77aa0000-0000-4000-8000-000000000002", "display_name": "Ben" },
      "work": { "id": "5c1d0000-0000-4000-8000-000000000001", "type": "BOOK", "title": "The Lantern Keeper" },
      "activity_type": "READ", "state": "READING", "tracking_level": "WORK",
      "started_on": "2026-11-01", "completed_on": null,
      "release": null, "holding": null, "external_reference_url": null,
      "is_current": true, "allowed_transitions": ["PAUSED", "COMPLETED", "DID_NOT_FINISH"], "can_edit": true,
      "revision": 1, "created_at": "2026-11-01T18:30:00.000Z", "updated_at": "2026-11-01T18:30:00.000Z",
      "created_by": "user:ben", "modified_by": "user:ben",
      "ui_url": "https://catalog.example.lan/works/5c1d0000-0000-4000-8000-000000000001" } ],
  "total": 1, "limit": 50, "offset": 0,
  "ui_url": "https://catalog.example.lan/activity?person=77aa0000-0000-4000-8000-000000000002" }
```

(`?state=READING&current=true`: the page is filtered; the summary never is.) `summary.current`
counts Works whose current session is in that open state; `completed_this_year` counts
`COMPLETED` sessions whose `completed_on` falls in `year`, the current year in the household time
zone (`today` is that zone's date); `session_count` counts all the person's sessions.

**Work detail.** `WorkDetail.activity` (A15; example in §8.12) is a list of `WorkActivityEntry`,
one per viewable person with ≥1 session on the Work, ordered by display name: `person`,
`is_active` (`false` for a retired person; the UI labels them "(inactive)"), `permission`, `activity_type`, `current_session` (an `ActivitySession`), `session_count`,
`completed_count` and `last_completed_on` (the latest `completed_on` of a `COMPLETED` session, or
`null`). `null` without `activity:read` and in write responses.

**Search** (`GET /api/v1/search`, §8.23): `activity_person_id` and `activity_state` (A17).

**MCP** `catalog_query_activity` (`activity:read`): the `GET /activity-sessions` query as
arguments (`person_id` a list), output `ActivitySessionPage`. Without `person_id` it covers every
person the token may view (its grants ∩ the sponsor's access). An agent with no grants gets an
empty page, never an error that names a person.

**CLI** (`accessionctl`, wave 2), mapped to these routes:

| Command | Route |
|---|---|
| `activity log-read --work <id> --state completed [--person <id>] [--started-on D] [--completed-on D] [--holding <id>] [--complete-open] [--alongside-open] [--dry-run]` | `POST /activity-sessions` (`state` upper-cased; `log-watch` is the same for films/TV). The Work may instead be the positional argument (an id, or a title or ISBN matching one Work); exactly one of the two. On `409 ACTIVE_SESSION_EXISTS` (any state while one is open, A7) it prints the open session and exits 5; `--complete-open` sends `complete_open: true` in the same POST (A25), so one key covers the move and a retry replays it; `--alongside-open` sends `alongside_open: true` to log a separate past session. |
| `activity set-state <session-id> --state paused [--completed-on D]` | `PATCH /activity-sessions/{id}` (reads the revision first) |
| `activity list [--person <id>] [--state …] [--current] [--completed-year Y]` | `GET /activity-sessions` |
| `activity show <session-id>` | `GET /activity-sessions/{id}` |
| `people list` | `GET /people` |

## 13. Proposals, review and the change feed (M6)

A **proposal** is a typed list of domain commands that a human reviewer applies (or rejects) in
one transaction (ADR-0006 §6, domain-model §4.6). It is never SQL, code or a generic patch: each
operation names one command of a closed set (§13.1 P2) and carries exactly the body that
command's REST route takes. Agents meet proposals in two ways: the review policy turns a
review-required write into `403 REVIEW_REQUIRED` or, with `?review_fallback=proposal`, a filed
proposal (`202`, §6.2), and `POST /api/v1/proposals` files one directly. The **change feed**
(§13.6) lets agents and integrations catch up on committed changes from the audit log.
`accession.schemas.registry.M6_REVIEW_ROUTES` indexes every route below, and
`tests/contract/test_m6_contract.py` checks it against §7 and every `example:` block of this
section against its model.

### 13.1 Decisions

| # | Decision | Reason |
|---|---|---|
| P1 | **Statuses** are ADR-0006's: `PENDING` → `APPROVED` (approved *and* applied in one transaction), `REJECTED` or `WITHDRAWN`. There is no `STALE` or `APPLIED` status: staleness is computed on every read (`stale`, per operation and overall) and blocks approval as filed with `409 REVISION_CONFLICT`, leaving the proposal `PENDING` for the reviewer to decide against what moved (P8) or reject. | ADR-0006 §6; a status that a later human edit could flip would need writes on reads. |
| P2 | **Closed command set.** An operation's `command` is one of `CreateCatalogEntry`, `AddWork`, `UpdateWork`, `AddRelease`, `UpdateRelease`, `AddHolding`, `UpdateHolding`, `AttachIdentifier`, `DeleteIdentifier`, `CommitIntake`. Its `payload` is exactly the request body of that command's route (§13.4 table), validated by the same schema; `target_id` is the route's path id and `expected_revision` its `If-Match`. Anything else is `422 command_not_proposable`; a payload the schema rejects is `422` with `loc` under `operations[i].payload`. | Typed diffs only, revalidated by the real command at approval (ADR-0006 alternatives: no JSON Patch). |
| P3 | **Not proposable:** `AcceptCandidate` (its target, a metadata candidate, has no revision; submit the chosen values as `UpdateWork`/`UpdateRelease` instead), image commands (no revision, and bytes cannot ride in a proposal), and activity, people, user, settings and token commands (never reviewed, §12.1 A21; admin-only). When the policy requires review of a non-proposable command, `?review_fallback=proposal` still answers `403 REVIEW_REQUIRED`, with `details.proposal: null`. | INV-28 needs a revision for every targeted operation; A21. |
| P4 | **Submitting needs `proposals:write`, and stands in for `catalog:write`.** At submission each operation is validated as if the submitter performed it (profile grants, every invariant, the revision precondition), except that an agent whose token lacks `catalog:write` may still *propose* a catalog operation when its **sponsor** holds `catalog:write`. Every other scope is required as for a direct call. At approval everything is re-validated under the reviewer (§6.3). | Spec §8.5 and plan §12.6 start the reference agent at `catalog:read` + `proposals:write`; such an agent must be able to propose. The sponsor bound keeps a token from exceeding its human, and approval re-validation prevents laundering. Narrows ADR-0006 §6 "effective scopes" for this one case. |
| P5 | **Base revisions.** Every existing entity an operation targets or relies on (the target, the Release that would receive a Holding, existing Works and Releases named in a payload, an identifier's owner) is recorded with its revision **before the proposal** (`base_revisions`): an entity is recorded once, at its first appearance, even when several operations rely on it or an earlier operation of the same proposal would move it. Each operation keeps the `expected_revision` it was sent with, so a second change to one record names the revision the first leaves (`[UpdateHolding H expected 1, UpdateHolding H expected 2]`); that is what submission checks. Approval re-reads every base once, before applying anything: each must be at its filed revision, or at the revision the reviewer names in `seen_revisions` (§13.5); otherwise `409 REVISION_CONFLICT` naming the first operation that relies on it and the entity. Then the operations run in order, each against its record's revision **at that moment** (P8). | Plan §7.3: a newer human edit is never silently overwritten, also for creates that depend on a Release a human has since corrected. |
| P6 | **Every targeted operation names a revision.** `AttachIdentifier`/`DeleteIdentifier` take an optional `If-Match`; when it is absent the proposal records the owner's revision the change was judged against. | INV-28 / `CHECK ((target_id IS NULL) = (expected_revision IS NULL))`. |
| P7 | **Applied as the reviewer.** The canonical rows and their audit rows written on approval carry the reviewer as actor and the `proposal_id`; the submitter (agent + sponsor) is on the proposal and on its `proposal.submitted` audit row, so the chain agent → sponsor → reviewer is complete. | ADR-0006 §6 re-validates under the reviewer, who is the person deciding; D25 attribution. |
| P8 | **The server applies; the reviewer only chooses.** Approval always applies the *filed* operations, in order, inside the decision transaction. The reviewer's `resolutions` (§13.5) say, per operation and payload field, `"proposed"` (the default), `"current"` (keep the record's value: the field is not written; updates only) or `{"edited": value}`, or skip a whole operation. For each operation the server then builds the payload from the filed one plus the resolutions; leaves out every field whose value already equals the **live** value (after the earlier operations of the same approval); skips an update left with no field, an attach whose identifier is already on that owner and a delete whose identifier is already gone; and runs the real command as the reviewer with the record's live revision as `expected_revision`, so every invariant is re-checked. No client computes revisions: `seen_revisions` (P5) is what guarantees the reviewer decided against the records as they were shown. The proposal keeps its filed operations; `applied_result` and the `proposal.approved` audit row record the resolutions, each operation actually applied (with the `expected_revision` and payload it ran with) and each skipped one with its reason; `modified_by_reviewer` is `true` when a resolution changed anything. There is no way to replace the operation list at approval (removed in M6 round 3, R3-01): a different change is a new proposal, or a direct edit. | One decision transaction; revision semantics live only in the server (R2-01, R3-01, R3-02 found two client re-implementations wrong in a row); nothing is lost from the record. |
| P9 | **Self-decisions.** Approve and reject both need reviewer ≠ submitter (`403 SELF_APPROVAL_FORBIDDEN`; withdraw instead). An admin may approve their own proposal only with `break_glass: true` and a `note` (`422 break_glass_requires_note`); `break_glass` from a non-admin is `422 break_glass_not_allowed`. The sponsor of the submitting agent may decide: that is the normal flow. | ADR-0006 §6; INV-28. |
| P10 | **Visibility.** A caller with `proposals:approve` sees every proposal; a caller with only `proposals:write` sees its own (same actor kind and id; an agent sees the proposals of its token). Any other proposal is `404`. | Least privilege; the sponsor sees their agent's proposals once they may review. |
| P11 | **Reasons on direct submission.** `POST /proposals` records the reasons the review policy would give the submitter for each operation (`review_reasons`, empty for a human), so the reviewer sees why it is there either way. | One review screen for both origins. |
| P12 | **Limits.** ≤20 operations, `rationale` ≤4000, notes ≤2000, ≤10 entries per evidence list. Evidence is data for the reviewer only (identifiers, image ids, provider references, notes); only identifiers that match stored ones ever count as `EXACT_IDENTIFIER` (§13.2), and only when sent in the operation's own `evidence`. | Bounded bodies; an agent's claim is never evidence. |
| P13 | **Idempotency and dry run** on every proposal route (§5, §6.1). A dry-run approve validates and applies inside the transaction, then rolls back and answers `200` with the would-be `ProposalResponse`. | Same pipeline as every mutation. |
| P14 | **Feed carries pointers, not values.** A change event has the action, entity, actor, summary and the *names* of the fields that changed, never their values. Clients GET the resource for its current state. | Redaction by construction: no copies of personal or credential data leave the audit log. |
| P15 | **Feed visibility** (security.md §3). Catalog events (works, releases, holdings, identifiers, formats, locations, providers, series, images, metadata candidates, people) need `catalog:read`. Activity events need `activity:read` and a `view` grant on the event's person, checked per event. Proposal events are shown to reviewers and to the proposal's submitter. User, token and settings (`app_setting`) events are shown to admins only (so never to agents). An event that fails its rule is skipped silently. | security.md §7, T13: the feed must never show ungranted activity. |
| P16 | **Cursor.** `next_cursor` is opaque (clients must not parse it). Omitting `cursor` starts at the beginning of the log. `next_cursor` points after the last event *scanned*, including skipped ones, so hidden events are never rescanned; it is always returned (equal to the input when nothing new happened) so a client can poll with it. One page scans at most 5000 events: `has_more` is then `true` even if `items` is short. An unreadable cursor is `422 invalid_cursor`. Ordering is the audit sequence. | D14; bounded work per request. Residual: the distance between cursors reveals that *some* events happened, not what or for whom. |
| P17 | **`BULK_OPERATION`** stays reserved: no MVP command writes in bulk, so the policy never emits it. Destructive merges (admin-reviewed for humans, ADR-0006 §4) arrive with the merge commands. | No command to judge yet. |
| P18 | **Humans and system actors** are never subject to the review policy in the MVP; their writes are unchanged. | ADR-0006 §4. |
| P19 | **Proposal precondition.** Decision routes accept an optional `If-Match` (or body `expected_revision`) on the proposal's own `revision`, so two reviewers cannot both act on what they saw. | D5. |

### 13.2 Review policy (agents)

`CatalogReviewPolicy` (ADR-0006 §4) is registered from M6. It judges the **pre-change state**
after the command's invariants have passed (§5). Humans and system actors are never reviewed
(P18). Reasons are reported in this order: `UNVERIFIED_RELEASE_MAPPING`, `DESTRUCTIVE_OPERATION`,
`USER_CONFIRMED_FIELD_CHANGE`, `COVERAGE_CLAIM`, `IDENTIFIER_CONFLICT`.

| Command (route) | Direct for an agent when | Otherwise, reasons |
|---|---|---|
| `AddHolding` (`POST /holdings`) | the Release is `VERIFIED` **and** the body's `evidence.identifiers` matches an identifier stored on it (`EXACT_IDENTIFIER`) | `UNVERIFIED_RELEASE_MAPPING` |
| `CreateCatalogEntry` (`POST /catalog-entries`) | existing Release, existing (or no) Work, a Holding, and the `AddHolding` rule above | `UNVERIFIED_RELEASE_MAPPING` (+ `COVERAGE_CLAIM`, `IDENTIFIER_CONFLICT`) |
| `CommitIntake` (`POST /intake/commit`) | as `CreateCatalogEntry` | as `CreateCatalogEntry`; + `USER_CONFIRMED_FIELD_CHANGE` when the scanned code would be added to an existing Release |
| `AddWork` (`POST /works`), `AddRelease` (`POST /releases`) | never | `UNVERIFIED_RELEASE_MAPPING` (+ `COVERAGE_CLAIM`, `IDENTIFIER_CONFLICT`) |
| `UpdateWork`, `UpdateRelease` (`PATCH`) | never | `USER_CONFIRMED_FIELD_CHANGE` (+ `COVERAGE_CLAIM`) |
| `UpdateHolding` (`PATCH /holdings/{id}`) | never | status away from `OWNED` → `DESTRUCTIVE_OPERATION`; `release_id` → `UNVERIFIED_RELEASE_MAPPING`; other fields → `USER_CONFIRMED_FIELD_CHANGE` |
| `AttachIdentifier` (`POST /releases/{id}/identifiers`, `/works/{id}/identifiers`) | never | `USER_CONFIRMED_FIELD_CHANGE` (+ `IDENTIFIER_CONFLICT`) |
| `DeleteIdentifier` (`DELETE /identifiers/{id}`) | never | `DESTRUCTIVE_OPERATION` |
| `AcceptCandidate` (`POST /metadata/candidates/{id}/accept`) | never | `USER_CONFIRMED_FIELD_CHANGE` (not proposable, P3) |
| `DeleteImage` (`DELETE /images/{id}`), `UploadImage` with `replaces_image_id` | never | `DESTRUCTIVE_OPERATION`; images are not proposable (P3), so even with `?review_fallback=proposal` the answer is `403 REVIEW_REQUIRED` with `details.proposal: null`: a human deletes or replaces it |
| Activity, people, users, settings, tokens, image uploads and edits, locations, digital providers, media formats, candidate decline, enrich | always (not reviewed) | — |

- `COVERAGE_CLAIM`: the payload carries any `season_coverage` row or `all_seasons_known: true`
  (INV-12: coverage is never inferred, so an agent's claim is reviewed).
- `IDENTIFIER_CONFLICT`: the payload sends `acknowledge_duplicates: true`, or an identifier being
  stored is already on another Work or Release (warning `IDENTIFIER_COLLISION`).
- `confidence_category` of the would-be proposal: `EXACT_IDENTIFIER` when the evidence matched,
  `UNVERIFIED_RELEASE` when `UNVERIFIED_RELEASE_MAPPING` is among the reasons, else `null`.
  `evidence.identifiers` repeats the payload's `evidence.identifiers`, if any.

### 13.3 Reading proposals

**`ProposalView`** (`GET /api/v1/proposals/{id}`; `ETag: "<revision>"`). An agent's
uncertain format correction, after a human has since edited the Release:

<!-- example: ProposalView -->
```json
{ "id": "6a0d0000-0000-4000-8000-000000000001", "status": "PENDING", "origin": "REVIEW_FALLBACK",
  "submitter": { "kind": "agent", "id": "3b6f0000-0000-4000-8000-000000000001", "label": "agent:malcador" },
  "sponsor": { "kind": "user", "id": "0b7e0000-0000-4000-8000-000000000001", "label": "user:ben" },
  "rationale": "The disc says Blu-ray on the spine; the record says DVD.",
  "confidence_category": null,
  "evidence": { "identifiers": [ { "scheme": "UPC_A", "value": "099999000085", "symbology": null } ],
                "image_ids": ["1a2b0000-0000-4000-8000-000000000001"],
                "provider_refs": [], "notes": null },
  "review_reasons": ["USER_CONFIRMED_FIELD_CHANGE"],
  "operations": [
    { "seq": 1, "command": "UpdateRelease", "target_entity_type": "release",
      "target_id": "a41e0000-0000-4000-8000-000000000001", "expected_revision": 3,
      "current_revision": 4, "stale": true,
      "payload": { "formats": [ { "code": "BLU_RAY", "quantity": 1 } ] },
      "diff": [ { "field": "formats", "original": [ { "code": "DVD", "quantity": 1 } ],
                  "current": [ { "code": "DVD", "quantity": 2 } ],
                  "proposed": [ { "code": "BLU_RAY", "quantity": 1 } ] } ],
      "base_revisions": [ { "entity_type": "release", "id": "a41e0000-0000-4000-8000-000000000001",
                            "revision": 3, "current_revision": 4 } ],
      "already_applied": false, "result": null } ],
  "stale": true,
  "moved_bases": [ { "entity_type": "release", "id": "a41e0000-0000-4000-8000-000000000001",
                     "revision": 3, "current_revision": 4, "operation_seqs": [1],
                     "needs_acknowledgement": false,
                     "ui_url": "https://catalog.example.lan/releases/a41e0000-0000-4000-8000-000000000001" } ],
  "reviewer": null, "reviewed_at": null, "review_note": null, "break_glass": false,
  "modified_by_reviewer": false, "applied_result": null, "withdrawn_at": null,
  "source_request_id": "req_91b2", "revision": 1,
  "created_at": "2026-11-08T10:00:00.000Z", "updated_at": "2026-11-08T10:00:00.000Z",
  "can_decide": true, "can_withdraw": false,
  "ui_url": "https://catalog.example.lan/review/6a0d0000-0000-4000-8000-000000000001" }
```

| Field | Meaning |
|---|---|
| `submitter`, `sponsor` | `ActorRef`s. `sponsor` is the agent's sponsoring user, `null` for a human submitter. |
| `operations[].diff` | One entry per field the payload sets: `original` (the stored value before the proposal, i.e. before any of its operations: a later operation on a record an earlier one also changes shows the record's pre-proposal value, not the value the earlier operation would leave), `current` (now) and `proposed`. For a create every `original`/`current` is `null`; `AttachIdentifier` shows the identifier as `proposed`, and as `current` too when it is already on the owner (else `null`); `DeleteIdentifier` shows the identifier as `original`/`current` (`current` `null` once it is gone) and `null` as `proposed`. Child sets (`formats`, `contents`, `creators`, …) are whole lists. A review UI shows `current` against `proposed` and flags fields where `current ≠ original` (a human edited it since). `current` and `stale` are only computed while the proposal is `PENDING`; once it is decided they are `null` and `false`, and the record keeps `original`, `proposed` and `result`. |
| `operations[].current_revision`, `stale` | The target's revision now (`null` for a create, or when the target is gone), and whether any `base_revisions` entry moved (P5). `base_revisions[].revision` is the entity's revision before the proposal, the same in every operation that names it. |
| `operations[].already_applied` | While `PENDING`: the record already has everything this operation sets (an update's every field equal as the command compares them, an attached identifier already on its owner, a deleted one already gone) and no earlier operation of the proposal changes it, so approving now would skip it (P8). A display hint: approval decides against the live state either way. `false` once decided. |
| `operations[].result` | After approval: applied, `{seq, status, resource_type, resource_id, expected_revision, payload}` (the revision and payload it ran with); skipped, `{seq, reason}` (§13.5). |
| `stale` | Any operation is stale: approval as-is would be `409` (P1). |
| `moved_bases` | Every base that moved since filing, once (empty unless `PENDING`): `entity_type`, `id`, `revision` (before the proposal) and `current_revision` (now, `null` if gone), the `operation_seqs` relying on it, and its `ui_url` page. `needs_acknowledgement` is `true` when some operation relies on it without editing it (the Release an `AddHolding` lands on, a Work named in a payload): no field diff shows that change, so a review UI asks for an explicit acknowledgement before approving. Approval needs every moved base named in `seen_revisions` at its `current_revision` either way (§13.5); a moved target's change shows in the field diffs. A base that is gone (`current_revision: null`) can never be named, so the proposal can only be rejected or withdrawn. |
| `applied_result` | After approval: `{operations, skipped, resolutions}`: the applied entries and the skipped ones as in `operations[].result`, and the reviewer's `resolutions` as sent. |
| `can_decide`, `can_withdraw` | The caller may approve/reject (has `proposals:approve`, is a human and is not the submitter; an admin may still approve their own with break-glass) or withdraw (is the submitter). `false` once the proposal is not `PENDING`. |
| `ui_url` | The review page. |

Evidence images are shown with the image routes (§11.6): `GET /api/v1/images/{id}/variant/1200`.

**`GET /api/v1/proposals`** (`proposals:write` for own, `proposals:approve` for all, P10) takes
`status` (comma list of statuses), `origin`, `command`, `target_id`, `mine=true|false` (only
the caller's own, also for a reviewer), `sort` (`created_at` or `-created_at`, default
`-created_at`), `limit` and `offset`. The review queue is `?status=PENDING&sort=created_at`.

<!-- example: ProposalPage -->
```json
{ "items": [
    { "id": "6a0d0000-0000-4000-8000-000000000001", "status": "PENDING", "origin": "REVIEW_FALLBACK",
      "submitter": { "kind": "agent", "id": "3b6f0000-0000-4000-8000-000000000001", "label": "agent:malcador" },
      "sponsor": { "kind": "user", "id": "0b7e0000-0000-4000-8000-000000000001", "label": "user:ben" },
      "rationale": "The disc says Blu-ray on the spine; the record says DVD.",
      "confidence_category": null, "review_reasons": ["USER_CONFIRMED_FIELD_CHANGE"],
      "commands": ["UpdateRelease"], "operation_count": 1, "stale": true,
      "reviewer": null, "reviewed_at": null,
      "created_at": "2026-11-08T10:00:00.000Z", "updated_at": "2026-11-08T10:00:00.000Z",
      "ui_url": "https://catalog.example.lan/review/6a0d0000-0000-4000-8000-000000000001" } ],
  "total": 1, "limit": 50, "offset": 0 }
```

### 13.4 Submitting

**Review fallback** (§6.2): `?review_fallback=proposal` on a review-required, proposable write
(§13.2) files the proposal (`origin: REVIEW_FALLBACK`) and answers `202` with `Location:
/api/v1/proposals/{id}`. The `warnings` are those the change itself raised (e.g.
`ALREADY_OWNED`). Without the parameter the answer is `403 REVIEW_REQUIRED`, whose
`details.proposal` is a ready-to-submit `ProposalCreate`.

<!-- example: ProposalFiled -->
```json
{ "proposal_id": "6a0d0000-0000-4000-8000-000000000001", "status": "PENDING", "origin": "REVIEW_FALLBACK",
  "reasons": ["UNVERIFIED_RELEASE_MAPPING"],
  "ui_url": "https://catalog.example.lan/review/6a0d0000-0000-4000-8000-000000000001",
  "warnings": [] }
```

**`POST /api/v1/proposals`** (`proposals:write`, P4; idempotent; dry run) files a proposal
directly (`origin: DIRECT`). Each operation is validated in order inside the transaction (later
operations see the earlier ones staged), then the staged writes are rolled back and only the
proposal is stored. Base revisions and each diff's `original` are read before the first
operation is staged (P5). `201`, `Location: /api/v1/proposals/{id}`, body `ProposalResponse` (a
`ProposalView` plus `warnings`). A failing operation returns the error its direct call would
return, with `details.operation_seq` added; nothing is filed.

<!-- example: ProposalCreate -->
```json
{ "rationale": "The disc says Blu-ray on the spine; the record says DVD.",
  "confidence_category": null,
  "evidence": { "identifiers": [ { "scheme": "UPC_A", "value": "099999000085" } ],
                "image_ids": ["1a2b0000-0000-4000-8000-000000000001"] },
  "operations": [
    { "command": "UpdateRelease", "target_entity_type": "release",
      "target_id": "a41e0000-0000-4000-8000-000000000001", "expected_revision": 3,
      "payload": { "formats": [ { "code": "BLU_RAY", "quantity": 1 } ] } } ] }
```

| Command | Route it mirrors | `target_entity_type` / `target_id` | `payload` |
|---|---|---|---|
| `CreateCatalogEntry` | `POST /catalog-entries` | `null` | `CatalogEntryRequest` |
| `AddWork` | `POST /works` | `null` | `WorkCreateRequest` |
| `UpdateWork` | `PATCH /works/{id}` | `work` / Work id | `WorkPatch` without `expected_revision` |
| `AddRelease` | `POST /releases` | `null` | `ReleaseCreateRequest` |
| `UpdateRelease` | `PATCH /releases/{id}` | `release` / Release id | `ReleasePatch` without `expected_revision` |
| `AddHolding` | `POST /holdings` | `null` | `HoldingCreateRequest` |
| `UpdateHolding` | `PATCH /holdings/{id}` | `holding` / Holding id | `HoldingPatch` without `expected_revision` |
| `AttachIdentifier` | `POST /releases/{id}/identifiers`, `/works/{id}/identifiers` | `release` or `work` / owner id | `IdentifierAttachRequest` without `expected_revision` |
| `DeleteIdentifier` | `DELETE /identifiers/{id}` | `identifier` / identifier id (`expected_revision` is the owner's) | `{}` |
| `CommitIntake` | `POST /intake/commit` | `null` | `IntakeCommitRequest` (no `Idempotency-Key` is needed at approval: a proposal is applied at most once) |

A create has `target_id` and `expected_revision` `null` (`422 target_not_allowed` otherwise); an
update must name both (`422 target_required` / `422 expected_revision_required`, INV-28).

### 13.5 Deciding

All decision routes run in one transaction, are idempotent and take `?dry_run=true` and an
optional `If-Match` on the proposal (P19). A proposal that is not `PENDING` gives
`409 PROPOSAL_NOT_PENDING`, checked before who may decide (so also for its own submitter). Each returns `200` with the `ProposalResponse` after the decision.

**`POST /api/v1/proposals/{id}/approve`** (`proposals:approve`; a human). In order (§6.3):
reviewer ≠ submitter (`403 SELF_APPROVAL_FORBIDDEN`, or admin `break_glass`), submitter still
active (`409 PROPOSAL_SUBMITTER_INACTIVE`), the `resolutions` (`422`, below), every base revision
checked once before anything is applied (against `seen_revisions`, below; `409
REVISION_CONFLICT` with `details.operation_seq`, `entity_type`, `entity_id`, `expected_revision`,
`current_revision` and `current`), then each operation in order, as P8 describes, re-validated
under the reviewer (`403 INSUFFICIENT_SCOPE` / `403 PROFILE_FORBIDDEN` / `422`, with
`details.operation_seq` and locations under `operations[seq − 1].payload`). Any failure applies
nothing and leaves the proposal `PENDING`. On success the operations' writes, the search index
update and the `proposal.approved` audit row commit together; every audit row carries the
`proposal_id`. A reviewer who has resolved a stale proposal, with the record now at revision 4:

<!-- example: ProposalApprove -->
```json
{ "note": "Checked the disc: Blu-ray, one disc.", "break_glass": false,
  "resolutions": [
    { "seq": 1, "skip": false,
      "fields": { "formats": { "edited": [ { "code": "BLU_RAY", "quantity": 1 } ] } } } ],
  "seen_revisions": [
    { "entity_type": "release", "id": "a41e0000-0000-4000-8000-000000000001", "revision": 4 } ] }
```

`note` is optional except with `break_glass`. An empty body (`{}`) approves as filed: every
field `"proposed"`, and every base must still be at its filed revision.

**Resolutions** (optional, ≤20 entries, one per operation `seq`): `skip` (default `false`) leaves
the whole operation out; `fields` maps a payload key the operation sets to `"proposed"` (the
default for a key not named), `"current"` (keep the record's value; only on `UpdateWork`,
`UpdateRelease`, `UpdateHolding`) or `{"edited": <value>}` (the reviewer's value, validated by the
command). A resolution naming no operation of the proposal is `422 unknown_operation`, one named
twice `422 duplicate_operation`, a key the operation does not set `422 unknown_field`, and
`"current"` elsewhere `422 resolution_not_applicable` (skip the operation instead). When the
choices leave nothing to apply (every operation skipped, or every field of every update kept) it
is `422 nothing_to_apply`: reject the proposal instead.

**Seen revisions** (optional, ≤1040 entries, i.e. 20 operations × (50 contents + 2), of
`{entity_type, id, revision}`, `entity_type` one of `work`, `release`, `holding`) are the
revisions the reviewer was shown: the review UI sends every base whose `current_revision` differs
from its filed `revision` (an unmoved base needs no entry: it is checked at its filed revision). Approval never re-bases silently:

- Each base must be at its filed revision, or at the revision named for it here; a base that
  moved since filing must be named (naming it *is* the acknowledgement that the reviewer saw the
  change). A base named at a revision it has since moved past (a person edited it after the page
  loaded) is `409 REVISION_CONFLICT` with `expected_revision` the named one. A base that is gone
  is always `409`. Entries naming no base are ignored, and an entity that only an edited value
  names (not a base of the filed proposal) is taken as it is now, like any direct write.
- Then the operations run against the live state (P8): fields already equal are left out, already
  true operations are skipped, and each runs at its record's revision at that moment.
- The `proposal.approved` audit row keeps `after.resolutions`, `after.seen_revisions`,
  `after.operations` (applied: `{seq, status, resource_type, resource_id, expected_revision,
  payload}`) and `after.skipped` (`{seq, reason}`), as does `applied_result` (§13.3). Skip reasons:
  `SKIPPED_BY_REVIEWER` (`skip`), `KEPT_CURRENT` (every field of an update kept), `NO_CHANGE`
  (every field already had its value), `ALREADY_ATTACHED`, `ALREADY_DELETED`.

A stale create (the Release an `AddHolding` lands on was corrected since filing), approved as
filed once the reviewer has checked the correction:

```json
{ "note": "The edition was corrected to the 2nd printing; the copy is still ours.",
  "seen_revisions": [
    { "entity_type": "release", "id": "a41e0000-0000-4000-8000-000000000001", "revision": 4 } ] }
```

The approve body has no `operations` (P8): a different change is a new proposal.

**`POST /api/v1/proposals/{id}/reject`** (`proposals:approve`; a human; reviewer ≠ submitter)
and **`POST /api/v1/proposals/{id}/withdraw`** (the submitter only, who must still hold
`proposals:write`; anyone else who can see the
proposal gets `403 INSUFFICIENT_SCOPE` with `required_scope: "submitter"`) take an optional
`note`, kept as `review_note`. Both write one audit row and change nothing else.

<!-- example: ProposalReject -->
```json
{ "note": "The spine is a sticker; this is the DVD." }
```

### 13.6 Change feed: `GET /api/v1/changes`

`catalog:read`. Query: `cursor` (opaque, P16), `limit` (1–200, default 50), `entity_type`
(comma list of stored entity types, e.g. `holding,release`; settings events are `app_setting`) and `work_id`. Items are committed audit events in log
order, filtered per event (P15) and reduced to pointers (P14). Dry runs, failed requests and
replays never appear, because they write no audit row.

<!-- example: ChangePage -->
```json
{ "items": [
    { "id": "ae110000-0000-4000-8000-000000000001", "occurred_at": "2026-11-08T10:05:00.000Z",
      "action": "release.updated", "entity_type": "release",
      "entity_id": "a41e0000-0000-4000-8000-000000000001",
      "work_id": "5c1d0000-0000-4000-8000-000000000001", "person_id": null,
      "actor": { "kind": "user", "id": "0b7e0000-0000-4000-8000-000000000001", "label": "user:ben" },
      "sponsor": null,
      "proposal_id": "6a0d0000-0000-4000-8000-000000000001",
      "command_id": "c0de0000-0000-4000-8000-000000000001",
      "summary": "Release updated: formats", "fields": ["formats"],
      "ui_url": "https://catalog.example.lan/releases/a41e0000-0000-4000-8000-000000000001" } ],
  "next_cursor": "YzE6MTI4", "has_more": false }
```

| Field | Meaning |
|---|---|
| `actor`, `sponsor` | Who committed it (`ActorRef`); `sponsor` for agent events. |
| `proposal_id` | Set on the events a proposal decision wrote, and on proposal events. |
| `command_id` | Shared by every event of one command (one transaction). |
| `fields` | Names of the fields in the event's before/after, sorted; never values (P14). |
| `ui_url` | The entity's page when it has one (Works, Releases, Holdings, proposals), else `null`. |

### 13.7 MCP and CLI mapping (wave 2)

- Write tools take `dry_run`, `idempotency_key` and `review_fallback` (`"proposal"` or absent).
  A review-required call without it returns the `REVIEW_REQUIRED` error object, whose
  `details.proposal` can be passed unchanged to `catalog_propose_change`; with it, the tool
  returns the `ProposalFiled` body.
- `catalog_propose_change` mirrors `POST /proposals` (input `ProposalCreate`);
  `catalog_list_pending_proposals` mirrors `GET /proposals?status=PENDING&mine=true` (a token
  sees only its own, P10); `catalog_get_proposal` mirrors `GET /proposals/{id}`. There is no
  approve tool: tokens never hold `proposals:approve`.
- **The tool set (M6-03, M6-04).** Fifteen tools, the ADR-0009 §7 budget. Each mirrors one REST
  route and needs that route's scope (`accession.mcp.TOOL_SCOPES`):

  | Tool | REST route | Scope | Arguments |
  |---|---|---|---|
  | `catalog_search` | `GET /search` | `catalog:read` | the `SearchQuery` filters (§8.23) |
  | `catalog_get_work` / `_release` / `_holding` | `GET /works/{id}` … | `catalog:read` | `work_id` / `release_id` / `holding_id` |
  | `catalog_get_reference_data` | `GET /reference-data` | `catalog:read` | none |
  | `catalog_query_activity` | `GET /activity-sessions` | `activity:read` | the `ActivityQuery` filters (§12.5) |
  | `catalog_resolve_barcode` | `POST /intake/resolve` | `catalog:read` | the `ResolveRequest` body: `raw_code`, `symbology`, `scheme`, `addon`, `media_hint` (read-only; same matches, labels and candidates as REST) |
  | `catalog_list_pending_proposals` | `GET /proposals?status=PENDING&mine=true` | `proposals:write` | `origin`, `command`, `target_id`, `sort`, `limit`, `offset` |
  | `catalog_get_proposal` | `GET /proposals/{id}` | `proposals:write` | `proposal_id` |
  | `catalog_add_holding` | `POST /holdings` | `catalog:write` | the `HoldingCreateRequest` body + controls |
  | `catalog_update_holding` | `PATCH /holdings/{id}` | `catalog:write` | `holding_id`, `expected_revision`, the `HoldingPatch` fields (absent = unchanged, `null` = clear) + controls |
  | `catalog_create_entry` | `POST /catalog-entries` | `catalog:write` | the `CatalogEntryRequest` body + controls |
  | `catalog_record_reading` | `POST /activity-sessions` (BOOK Works; read states) | `activity:write` | the `ActivitySessionCreate` body (with `complete_open`, `alongside_open`) + controls |
  | `catalog_record_viewing` | `POST /activity-sessions` (FILM / TV_SERIES Works; watch states) | `activity:write` | as `catalog_record_reading` |
  | `catalog_propose_change` | `POST /proposals` | `proposals:write` | the `ProposalCreate` body + controls |

  "Controls" are `dry_run`, `idempotency_key` and `review_fallback`. A body tool's arguments are
  the REST body's fields at the top level, validated by the same request model (an unknown
  argument is `422 extra_forbidden` with `loc: ["arguments", …]`); the tool runs the route's
  command through the same pipeline, with the route's idempotency operation and the fingerprint
  REST computes (§5), so a key used over REST replays over MCP and the other way round. Errors
  are the REST `error` object; the success body is the REST body, with the REST status (`200`,
  `201` or `202`) and `idempotent_replayed` in the result's `_meta`.
- **Activity.** The two record tools differ only in the Work type and states they accept (a
  BOOK sent to `catalog_record_viewing` is `422 work_type_mismatch`, a watch state to
  `catalog_record_reading` `422 invalid_state`). The open-session choices of §12.1 A7 are the
  CLI's, and both are REST body fields passed straight through: `alongside_open: true` logs a
  separate finished session; `complete_open: true` (`accessionctl activity log-read
  --complete-open`) moves the open session to the terminal `state` in the same
  `POST /activity-sessions` command (§12.1 A25: only the arguments given a value are applied, a
  `null` keeps the stored value; result status `200` and `moved_open_session: true`, or `201`
  when nothing was open). It is one request under the call's one `idempotency_key`, so a retry
  with the same key replays the result and never logs a second session. `complete_open` needs a
  terminal state and excludes `alongside_open` (`422`).
- **Snippets.** `GET /agent-tokens/{id}/snippets` puts only the tools the token's scopes can use
  in the Hermes `tools.include` allowlist (§8.10); the server lists all fifteen to every token,
  and a tool without its scope answers `403 INSUFFICIENT_SCOPE`.
- CLI: `proposal create --file <json>` (`POST /proposals`), `proposal list [--status …]`,
  `proposal show <id>`, `proposal withdraw <id>`, `changes [--cursor C] [--follow]`; exit code 7
  for `REVIEW_REQUIRED` (§10).

## 14. AI-assisted intake (M7)

An optional, operator-configured **OpenAI-compatible** model reads a photo a person already
uploaded (§11.6), a photo of a new item sent with the request (held only for the analysis,
I19–I21), or a short description they type, and proposes catalog fields with the text it
saw as evidence. Its answer is validated against a strict schema, its identifiers are checked
against the catalog and the enabled providers, and the result is staged as an ordinary
**metadata candidate** with `source_kind: "AI"` (§11.1). Nothing reaches a Work or Release until
someone accepts named fields through the M4 routes (§11.3). With AI off (the default) every other
route behaves exactly as without M7 (spec §6.1, scenarios 9 and 14).
`accession.schemas.registry.M7_ROUTES` indexes the routes below, and
`tests/contract/test_m7_contract.py` checks them against §7 and every `example:` block of this
section against its model. Configuration and the outbound decision are ADR-0013.

### 14.1 Decisions

| # | Decision | Reason |
|---|---|---|
| I1 | **Off by default; environment-only.** `AI_ENABLED` (default `false`), `AI_ENDPOINT` (the API base URL, e.g. `https://api.example.com/v1`; requests go to `<base>/chat/completions`), `AI_MODEL`, `AI_API_KEY` or `AI_API_KEY_FILE` (a secret; never both), `AI_TIMEOUT_SECONDS` (default 60, 5–300), `AI_IMAGE_TRANSFER` (`confirm`, the default: images on an explicit per-request acknowledgement; `none`: text only), `AI_MAX_IMAGE_BYTES` (default 4 MiB, 64 KiB–15 MiB), `AI_RESPONSE_FORMAT` (`json_schema`, the default, or `json_object`) and `AI_ALLOW_PRIVATE_ENDPOINT` (default `false`, I3). Settings shows them read-only (`ai`, §14.6). AI is **usable** only when enabled with an endpoint and a model; a key is optional (a LAN server may need none). The key is never returned, logged, stored in the DB or put in a job. | ADR-0010 (env wins; keys are env or a 0600 file); the endpoint and its key belong to the operator, not to a household setting. |
| I2 | **One extra outbound destination**, through the M4 `OutboundClient` (security.md T11): the exact configured host, no redirects (a `3xx` is an error), the connection pinned to the validated address, a real deadline of `AI_TIMEOUT_SECONDS` (5 s connect), a 256 KB cap on the decoded response, `gzip`/`deflate` only, no proxy from the environment. Default policy: `https`, port 443, public addresses only. | Reuse the hardened client instead of a second one (security.md §9). |
| I3 | **LAN model server.** With `AI_ALLOW_PRIVATE_ENDPOINT=true` the endpoint may resolve to a private (`10/8`, `172.16/12`, `192.168/16`, `fc00::/7`), shared (`100.64/10`, e.g. Tailscale) or loopback address, on any port; link-local (`169.254/16` incl. cloud metadata, `fe80::/10`), multicast, unspecified and reserved addresses are always refused. Plain `http` is allowed **only** with that opt-in and only when every resolved address is private or loopback (never plain HTTP to the internet); `GET /settings` and `GET /ai/status` then carry the warning `AI_PLAIN_HTTP_ENDPOINT` (and `plain_http: true`), and the start-up log warns once. Without the opt-in an `http` endpoint fails at start-up. | The operator often already runs a model server on the LAN (plan §10.2). Same stance as a bearer token over plain HTTP from another machine: allowed, warned (security.md T15). |
| I4 | **Who may analyse:** a **person** (a user actor) with `catalog:write`. An agent token is refused with `403 HUMAN_REQUIRED`, whatever its scopes. Agents still see the resulting candidates (`catalog:read`, §11.1) and may accept them like any candidate. | Spec §6.2 sends household images or text to a remote model only on "clear user action"; nothing in the spec lets an agent make that choice for the household. |
| I5 | **Explicit acknowledgement.** Each request carries `send_to_ai: true` (`false` is `422 send_to_ai_required`, a missing field `missing`) and exactly one source: `image_id` of an image the caller can see, or `description` (1–2000 characters) (`422 exactly_one_source`). With `AI_IMAGE_TRANSFER=none` an image is `422 image_transfer_disabled`. An image larger than `AI_MAX_IMAGE_BYTES` is `422 image_too_large_for_ai`. | Plan §10.2 "intentional action"; the UI shows `notice` (§14.2) next to the button. |
| I6 | **What is sent:** the authored prompt (`prompt_version`), the extraction JSON schema (`schema_version`), an optional work-type hint, and either the image (its 1200 px WebP variant when made, else the sanitised master; EXIF is already stripped, ADR-0007) as a `data:` URL, or the description between fixed markers. **Never** usernames, passwords, keys (beyond the endpoint's own `Authorization` header), people, activity history, other catalog data, internal ids, storage keys or filesystem paths. | Spec §6.2; plan §10.2; security.md T9. |
| I7 | **Output contract (M7-02).** JSON mode (`response_format` `json_schema` with the extraction schema, or `json_object`). The answer must be exactly one JSON object matching `AiExtraction` (§14.5): strict types, no extra keys, bounded strings and lists, built-in format codes only. Anything else (invalid JSON, a non-object, extra keys, wrong types, content over 32 KB, a body over 256 KB, a `tool_calls`/`function_call`, a refusal) fails the job with `ai_output_invalid`. Model text is never retried, never sent back to the model and never interpreted: an "ignore previous instructions" title is just a title. | No model output bypasses validation (plan §2.2, M7 row). |
| I8 | **One attempt.** An `AI_CANDIDATE` job has `max_attempts: 1` and is not re-run after a crash (it fails with `interrupted`): each transfer is the one the person acknowledged. A failed analysis leaves the job `FAILED` with an `error.code`; the person can start a new one or type the entry by hand. The job only stages candidates, so no re-run can create a canonical row. | Privacy over convenience; plan §10.3 "do not duplicate a Holding if a job retries". |
| I9 | **Idempotency and dedupe** as M4: `Idempotency-Key` and `?dry_run` as every mutation; while the same actor has an active analysis of the same image (or the same text and hint), the route returns it with `created: false` (dedupe key `<actor>:image:<id>` / `<actor>:text:<hash>`). | §11.4 convention, scoped per actor because an analysis is visible to its actor only (I14). |
| I10 | **Cross-check (M7-04).** Each reported identifier is classified and checksum-validated (§8.16); an invalid one is reported `INVALID` and dropped from the candidate. A valid one is looked up exactly against stored identifiers (`CONFIRMED_LOCAL`) and, when a provider is enabled for it, with the providers as intake resolve does (Open Library for an ISBN …); provider answers are staged as separate `PROVIDER` candidates with the same `job_id` (`CONFIRMED_PROVIDER`). A checksum-valid identifier nothing knows stays `UNCONFIRMED`. Provider failures are warnings; the analysis still succeeds. | Spec §6.2; plan §10.2 "check high-value IDs against catalog/providers". |
| I11 | **The AI candidate** (no DB-007: `metadata_candidates` already has `source_kind: "AI"` and `provider: "ai:<adapter>"`). One per analysis, `provider: "ai:openai_compatible"`, suggesting `work.title`, `work.creators`, `release.release_year` (the year printed on a release is that release's, not the work's first-publication year), `release.edition_name` and `release.identifiers` (valid ones only). Field confidence: `release.identifiers` is `EXACT_IDENTIFIER` only when **every** identifier in the field is confirmed (`CONFIRMED_LOCAL` or `CONFIRMED_PROVIDER`), and `UNVERIFIED_RELEASE` otherwise (one unconfirmed code is enough); the year and `release.edition_name` are `UNVERIFIED_RELEASE`, title and creators `TITLE_ONLY`; the candidate is `TITLE_ONLY` (`UNVERIFIED_RELEASE` without a title). `evidence` is `"<LOCATION>: <text seen> (<certainty>)"`. The work type and formats are not suggestible fields; they are in `extraction` for the review screen to prefill. When the image belongs to a Work, Release or Holding, the candidate is matched to it (`matched_release_id` for a Release or a Holding's Release; `matched_work_id` for a Work, or when that Release holds exactly one Work), so it is accepted with §11.3; a text analysis is unmatched and is used with `candidate_id` on a new entry (or accepted with an explicit `work_id`). | Reuses the M4 review, merge preview and provenance machinery (DB-007 applies "only if not covered"). |
| I12 | **Never `VERIFIED`.** `cross_check.suggested_metadata_state` is `PROVISIONAL` only when the analysis has valid identifiers and **every** one is confirmed (`CONFIRMED_LOCAL` or `CONFIRMED_PROVIDER`, the same rule as `EXACT_IDENTIFIER` in I11; `INVALID` ones are dropped from both); one unconfirmed code, or no identifier at all, gives `NEEDS_VERIFICATION`. Committing a new Work or Release from an AI candidate with `metadata_state: "VERIFIED"` is `422 ai_candidate_not_verifiable`; a person verifies later with an ordinary edit. | Spec §6.2; M7-04 "nonexistent identifiers never silently become verified". |
| I13 | **Accepting** uses the §11.3 routes (M7-05 adds the optional `edited_values` there: a field the person edited before accepting is their own `MANUAL_ENTRY` value, with the candidate as its `candidate_id` starting point and no `ai` facts). A field taken from an AI candidate gets `field_provenance` `source: "AI_INFERRED"` with `evidence`, `confidence`, `accepted_by`, `user_confirmed`, `candidate_id`, `provider`, and `ai: {model, endpoint_host, prompt_version, schema_version, analysis_id}` (`null` on every other entry). Identifiers committed from it have identifier `source: "AI_INFERRED"`. | ADR-0005 §3; spec §6.2 "source, evidence, confidence, timestamp, accepted_by". |
| I14 | **Visibility.** An analysis (`GET /ai/analyses/{id}`, and its job at `GET /jobs/{id}`) is readable by its actor and by admins; anyone else gets `404`. The candidates it stages are ordinary candidates (`catalog:read`). | The description and the image choice are the person's request. |
| I15 | **Logs** carry ids, byte sizes, durations, HTTP status and error codes only: never the key, image bytes, the prompt, the description or the model's text. `error.message` and `last_error` are scrubbed (security.md §7). | Security.md §7 "AI prompts and responses". |
| I16 | **Disabled is inert.** While AI is not usable, `POST /ai/analyses` is `503 AI_UNAVAILABLE` (`details.reason`), no HTTP client is built and no name is resolved; a queued job that runs after AI was switched off fails with `ai_unavailable` without a request. `GET /ai/status` always answers. Scan, manual entry, metadata and agent routes do not depend on AI at all. | M7-01 verify; spec scenario 14. |
| I17 | **Not audited.** Starting an analysis changes no canonical row (as enrich, §11.4); the job row records the actor, the source, the endpoint host, the model and the contract versions, and accepting a candidate is audited as in §11.3. | One record of the transfer, without copying the description into the audit log. |
| I18 | **No MCP tool and no CLI command** in M7 (I4). | — |
| I19 | **A photo of a new item** (M7-05 gap). `POST /ai/analyses` also takes `multipart/form-data`: `file` (the photo), `send_to_ai=true`, optional `work_type` and `image_kind` (`COVER`, the default, `SPINE` or `BACK`). The photo gets exactly the `POST /images` checks (§11.6): the 15 MB streamed limit (`413 UPLOAD_TOO_LARGE`), JPEG/PNG/WebP/HEIC-HEIF by signature (`415 UNSUPPORTED_MEDIA_TYPE`), the 50 MP bound and a full bounded decode (`422 image_too_many_pixels` / `image_decode_failed`), then a re-encoded master with EXIF/GPS/XMP/ICC dropped; the per-actor upload rate limit is shared with `POST /images`. Persons only (`403 HUMAN_REQUIRED`, checked before the photo is read), `catalog:write`, AI usable (`503 AI_UNAVAILABLE`) and `AI_IMAGE_TRANSFER=confirm` (`422 image_transfer_disabled`, at `["body", "file"]`) as for an `image_id`; `Idempotency-Key` (fingerprint: the form fields and the file's SHA-256) and `?dry_run` (nothing written) as I9; dedupe `<actor>:upload:<sha256>`. The model receives a ≤1200 px WebP made from the sanitised master (`image_too_large_for_ai` if even that exceeds `AI_MAX_IMAGE_BYTES`). It is **not an image**: no `images` row, never listed, served or searched; the candidate is unmatched (used with `candidate_id` on a new entry). | Spec §6.1 "a cover/spine/back photo … for a new item" and the M7 gate need photo → suggestion → confirm → new entry; before, a photo had to belong to an existing Work, Release or Holding. The same route keeps one acknowledgement, permission and notice path. |
| I20 | **Ephemeral staging.** The upload is held under `$DATA_DIR/ai-staging/` (`0700`; files `0600`, written atomically) as two files named from the analysis id and the file's SHA-256 only: the sanitised master and the copy sent to the model. The **send copy** is removed as soon as the job finishes; **both** are removed when the job fails or is cancelled (the handler on its own failures; the hourly housekeeping sweep for any other), when the photo is attached (after that commit), and at the latest **24 h** after the upload (TTL sweep). Responses, the job payload (`GET /jobs/{id}`) and logs carry only sizes, checksums and `image_kind`, never a path or storage key. | Spec §5 "discarded … unless the user chooses to attach it". **Differs from the brief** ("purged when the job finishes"): the master must outlive a successful job, or there would be nothing to attach at commit time; the 24 h TTL bounds it. |
| I21 | **Keeping it.** `POST /catalog-entries` and `POST /intake/commit` take `attach_analysis_image: <analysis id>`: in the commit's transaction the staged master becomes an ordinary `USER_UPLOAD` image of the **new Release**, primary, `position: 0`, `role` = `image_kind` (audited `image.created`; `IMAGE_VARIANTS` queued), and the response's `attached_image_id` names it. Only the analysis's own actor, a person with `images:write` (an agent: `403 HUMAN_REQUIRED`); another actor's analysis, an unknown id or a non-photo analysis is `404` (`resource_type: "ai_analysis"`, I14); one already attached is `422 analysis_image_used`; one not `SUCCEEDED`, past its TTL or whose file is gone is `422 analysis_image_unavailable`; an entry without a new Release is `422 attach_needs_new_release`. `source.attachable` on the analysis says whether a commit can still attach it. | The photo is of the edition in hand, so the Release is its owner (a new Work always comes with a new Release here). Independent of `candidate_id`, so a person who retyped every field can still keep the photo. |
| I22 | **Accepting AI values into a `VERIFIED` target.** If an accept (§11.3) applies at least one AI-inferred value (a field taken from the candidate as-is and whose value changes) to a Work or Release whose `metadata_state` is `VERIFIED`, that target is set to `NEEDS_VERIFICATION` in the same transaction (one `work.updated` / `release.updated` audit row carries the state change; the response has the warning `AI_VALUE_DOWNGRADED_VERIFIED` with `details.entity`). A value the person edited before accepting (`edited_values`, `MANUAL_ENTRY`) does not trigger it, nor does a non-AI provider candidate (M4 behaviour is unchanged), nor does a `PROVISIONAL` or `NEEDS_VERIFICATION` target. The review screen says so before the person accepts. | An unverified model guess must not sit inside an entry a person marked Verified (spec §6.2 "never marked Verified"). |

### 14.2 `GET /api/v1/ai/status`

`catalog:read`. What a person needs before choosing to send anything: whether AI is usable, where
data would go, and the authored `notice` to show beside the send button. Never the key.

<!-- example: AiStatusView -->
```json
{ "enabled": true, "usable": true, "reason": null,
  "endpoint_host": "models.garage.lan", "model": "llava-1.6",
  "image_transfer": "confirm", "max_image_bytes": 4194304, "plain_http": true,
  "notice": "The photo or text you choose is sent to models.garage.lan (model llava-1.6) over plain HTTP. Nothing is sent until you press Send to AI." }
```

`reason` is `null`, `disabled` (`AI_ENABLED` is off), `not_configured` (no endpoint or model) or
`key_file_unreadable` (`AI_API_KEY_FILE` cannot be read). `endpoint_host` and `model` are `null`
when not configured.

### 14.3 `POST /api/v1/ai/analyses`

A **person** with `catalog:write` (I4; an agent gets `403 HUMAN_REQUIRED`); `Idempotency-Key`;
dry run; not audited (I17). Queues one `AI_CANDIDATE` job and answers `202` with
`Location: /api/v1/ai/analyses/{id}`.

| Field | Rules |
|---|---|
| `image_id` | An existing image (`404 NOT_FOUND`, `resource_type: "image"`, otherwise). Refused while `AI_IMAGE_TRANSFER=none` (`image_transfer_disabled`) and when the file to send (its 1200 px variant, else its master) exceeds `AI_MAX_IMAGE_BYTES` (`image_too_large_for_ai`). |
| `description` | 1–2000 characters of the person's own description. Exactly one of `image_id` / `description` (`exactly_one_source`). |
| `work_type` | Optional hint: `BOOK`, `FILM` or `TV_SERIES`. |
| `send_to_ai` | Required strict `true` (`send_to_ai_required` for `false`; a missing field is `missing`). |

`503 AI_UNAVAILABLE` (`details.reason` as §14.2) when AI is not usable; nothing is queued. A dry
run validates the same way and answers `200` with `dry_run: true` and the analysis it would queue
(not persisted, no `Location`, nothing sent). A JSON body is limited to 1 MB here as everywhere
(`413 REQUEST_TOO_LARGE`).

**A photo of a new item** (I19–I21): send `multipart/form-data` instead of JSON.

| Part | Rules |
|---|---|
| `file` | Required. The photo, ≤15 MB, JPEG, PNG, WebP or HEIC/HEIF; the `POST /images` checks and errors (§11.6). |
| `send_to_ai` | Required, `true` (`false` is `send_to_ai_required`). |
| `work_type` | Optional hint, as above. |
| `image_kind` | `COVER` (default), `SPINE` or `BACK`: what the photo shows; the image role if it is kept. |

Any other part is `422 extra_forbidden`; `image_id` and `description` are JSON-only. The `202` is
the same shape with `source.kind: "UPLOAD"`. Keep the photo on the new entry with
`attach_analysis_image` when committing (§8.5, I21):

```
POST /api/v1/ai/analyses
Content-Type: multipart/form-data; boundary=…
Idempotency-Key: 7f9c…

file=<cover.heic>  send_to_ai=true  work_type=BOOK  image_kind=COVER
```

<!-- example: AiAnalysisCreate -->
```json
{ "image_id": "1a000000-0000-4000-8000-000000000001", "work_type": "BOOK", "send_to_ai": true }
```

<!-- example: AiAnalysisCreate -->
```json
{ "description": "Paperback, green cover with an orchard in glass; 'The Glass Orchard' by Mira Example, ISBN 978-0-00-000001-9 on the back.",
  "send_to_ai": true }
```

`202`:

<!-- example: AiAnalysisResponse -->
```json
{ "analysis": {
    "id": "0b000000-0000-4000-8000-000000000021", "state": "PENDING",
    "source": { "kind": "IMAGE", "image_id": "1a000000-0000-4000-8000-000000000001", "description": null,
              "image_kind": null, "attachable": false, "attached_image_id": null },
    "model": { "model": "llava-1.6", "endpoint_host": "models.garage.lan",
               "prompt_version": "accession.ai-prompt/1", "schema_version": "accession.ai-extraction/1" },
    "actor": { "kind": "user", "id": "0a000000-0000-4000-8000-000000000001", "label": "user:ada" },
    "created_at": "2026-11-08T10:00:00.000Z", "completed_at": null, "error": null,
    "extraction": null, "cross_check": null, "candidate": null, "provider_candidates": [] },
  "created": true,
  "warnings": [] }
```

The job (`GET /jobs/{id}`) has `type: "AI_CANDIDATE"`, `max_attempts: 1`, and a `payload` of
`{source, image_id | description | upload, work_type, model, endpoint_host, prompt_version,
schema_version}` (`upload`: `image_kind`, MIME type, extension, dimensions, sizes and SHA-256s
only; never a path); on success its `result` holds the validated `extraction`, the
`cross_check`, `candidate_id`, `provider_candidate_ids` and sizes (`request_bytes`,
`response_bytes`), plus `attached_image_id` / `attached_at` once a commit kept the photo.

`source` is `{kind, image_id, description, image_kind, attachable, attached_image_id}`: `kind` is
`IMAGE` (a catalog image), `TEXT` or `UPLOAD` (a photo sent with the request); the last three
are set for `UPLOAD` only (`attachable`: a commit can still keep the photo, I21).

### 14.4 `GET /api/v1/ai/analyses/{id}`

The analysis's actor or an admin (`404 NOT_FOUND`, `resource_type: "ai_analysis"`, for anyone
else and for an id that is not an `AI_CANDIDATE` job). Poll it after `202`. `state` is the job's;
`candidate` is the AI candidate (§11.1 shape, `source_kind: "AI"`) and `provider_candidates` the
provider answers for the identifiers it read. Read a candidate's merge preview with
`GET /metadata/candidates/{id}` and accept with §11.3.

<!-- example: AiAnalysisView -->
```json
{ "id": "0b000000-0000-4000-8000-000000000021", "state": "SUCCEEDED",
  "source": { "kind": "IMAGE", "image_id": "1a000000-0000-4000-8000-000000000001", "description": null,
              "image_kind": null, "attachable": false, "attached_image_id": null },
  "model": { "model": "llava-1.6", "endpoint_host": "models.garage.lan",
             "prompt_version": "accession.ai-prompt/1", "schema_version": "accession.ai-extraction/1" },
  "actor": { "kind": "user", "id": "0a000000-0000-4000-8000-000000000001", "label": "user:ada" },
  "created_at": "2026-11-08T10:00:00.000Z", "completed_at": "2026-11-08T10:00:09.412Z", "error": null,
  "extraction": {
    "title": { "value": "The Glass Orchard",
               "evidence": { "text": "THE GLASS ORCHARD", "location": "FRONT_COVER" },
               "certainty": "CLEARLY_VISIBLE" },
    "type": { "value": "BOOK", "evidence": { "text": "A Novel", "location": "FRONT_COVER" },
              "certainty": "INFERRED" },
    "creators": [ { "name": "Mira Example", "role": "AUTHOR",
                    "evidence": { "text": "MIRA EXAMPLE", "location": "FRONT_COVER" },
                    "certainty": "CLEARLY_VISIBLE" } ],
    "identifiers": [ { "scheme": "ISBN_13", "raw_value": "978-0-00-000001-9",
                       "evidence": { "text": "ISBN 978-0-00-000001-9", "location": "BACK_COVER" },
                       "certainty": "PARTLY_VISIBLE" } ],
    "formats": [ { "code": "PAPERBACK", "evidence": { "text": "soft cover", "location": "OTHER" },
                   "certainty": "INFERRED" } ],
    "year": null, "edition": null },
  "cross_check": {
    "identifiers": [ { "scheme": "ISBN_13", "raw_value": "978-0-00-000001-9",
                       "normalized_value": "9780000000019", "status": "CONFIRMED_PROVIDER",
                       "local_matches": [],
                       "provider_candidate_ids": ["ca0d0000-0000-4000-8000-000000000031"] } ],
    "providers": ["openlibrary"], "warnings": [], "suggested_metadata_state": "PROVISIONAL" },
  "candidate": {
    "id": "ca0d0000-0000-4000-8000-000000000030", "source_kind": "AI", "provider": "ai:openai_compatible",
    "provider_item_id": null, "candidate_kind": "WORK_AND_RELEASE", "lookup": null,
    "matched_work_id": "5c1d0000-0000-4000-8000-000000000040",
    "matched_release_id": "a41e0000-0000-4000-8000-000000000001",
    "suggested": {
      "work.title": { "value": "The Glass Orchard",
                      "evidence": "FRONT_COVER: THE GLASS ORCHARD (CLEARLY_VISIBLE)",
                      "confidence": "TITLE_ONLY" },
      "work.creators": { "value": [ { "name": "Mira Example", "role": "AUTHOR" } ],
                         "evidence": "FRONT_COVER: MIRA EXAMPLE (CLEARLY_VISIBLE)",
                         "confidence": "TITLE_ONLY" },
      "release.identifiers": { "value": [ { "scheme": "ISBN_13", "value": "9780000000019" } ],
                               "evidence": "BACK_COVER: ISBN 978-0-00-000001-9 (PARTLY_VISIBLE)",
                               "confidence": "EXACT_IDENTIFIER" } },
    "confidence_category": "TITLE_ONLY",
    "provenance": { "provider": "ai:openai_compatible", "retrieved_at": "2026-11-08T10:00:09.300Z",
                    "source_url": "http://models.garage.lan/v1/chat/completions",
                    "payload_sha256": "4c7e1f0a9b2d3c58e6f1a2b3c4d5e6f708192a3b4c5d6e7f8091a2b3c4d5e6f7",
                    "attribution": "Suggested by AI model llava-1.6; not verified.", "from_cache": false },
    "status": "OPEN", "job_id": "0b000000-0000-4000-8000-000000000021",
    "expires_at": "2026-12-08T10:00:09.400Z", "decided_at": null, "decided_by": null,
    "created_by": "user:ada", "created_at": "2026-11-08T10:00:09.400Z",
    "updated_at": "2026-11-08T10:00:09.400Z" },
  "provider_candidates": [
    { "id": "ca0d0000-0000-4000-8000-000000000031", "source_kind": "PROVIDER", "provider": "openlibrary",
      "provider_item_id": "OL90007M", "candidate_kind": "WORK_AND_RELEASE",
      "lookup": { "scheme": "ISBN_13", "value": "9780000000019" },
      "matched_work_id": null, "matched_release_id": null,
      "suggested": {
        "work.title": { "value": "The Glass Orchard", "evidence": "title: The Glass Orchard",
                        "confidence": "EXACT_IDENTIFIER" } },
      "confidence_category": "EXACT_IDENTIFIER",
      "provenance": { "provider": "openlibrary", "retrieved_at": "2026-11-08T10:00:09.100Z",
                      "source_url": "https://openlibrary.org/isbn/9780000000019.json",
                      "payload_sha256": null,
                      "attribution": "Data from Open Library (openlibrary.org)", "from_cache": false },
      "status": "OPEN", "job_id": "0b000000-0000-4000-8000-000000000021",
      "expires_at": "2026-12-08T10:00:09.200Z", "decided_at": null, "decided_by": null,
      "created_by": "user:ada", "created_at": "2026-11-08T10:00:09.200Z",
      "updated_at": "2026-11-08T10:00:09.200Z" } ] }
```

A failed analysis keeps its `error`; nothing was staged:

<!-- example: AiAnalysisView -->
```json
{ "id": "0b000000-0000-4000-8000-000000000022", "state": "FAILED",
  "source": { "kind": "TEXT", "image_id": null, "description": "Blue box set, seasons 1-5",
              "image_kind": null, "attachable": false, "attached_image_id": null },
  "model": { "model": "llava-1.6", "endpoint_host": "models.garage.lan",
             "prompt_version": "accession.ai-prompt/1", "schema_version": "accession.ai-extraction/1" },
  "actor": { "kind": "user", "id": "0a000000-0000-4000-8000-000000000001", "label": "user:ada" },
  "created_at": "2026-11-08T10:05:00.000Z", "completed_at": "2026-11-08T10:06:00.020Z",
  "error": { "code": "ai_timeout", "message": "The AI endpoint did not answer within 60 s." },
  "extraction": null, "cross_check": null, "candidate": null, "provider_candidates": [] }
```

| `error.code` | When |
|---|---|
| `ai_unavailable` | AI was switched off or unconfigured before the job ran (no request was made). |
| `ai_timeout` | No complete answer within `AI_TIMEOUT_SECONDS`. |
| `ai_unreachable` | Name resolution or the connection failed. |
| `ai_refused` | The outbound policy refused the endpoint (scheme, port, address, redirect). |
| `ai_auth_failed` | The endpoint answered `401` or `403` (check the key). |
| `ai_rate_limited` | The endpoint answered `429`. |
| `ai_http_error` | Any other non-`2xx` answer (`5xx` included). |
| `ai_output_invalid` | The answer broke the output contract (I7). The message names a fixed reason (`invalid_json`, `invalid_encoding`, `not_an_object`, `schema_mismatch`, `too_large`, `tool_call`, `refusal`, `no_content`), never the model's text. |
| `image_unavailable` | The image was deleted, or its file (for an `UPLOAD`, the staged photo) is missing or fails its checksum. |
| `image_too_large` | The file to send exceeds `AI_MAX_IMAGE_BYTES` when the job runs. |
| `actor_not_allowed` | The actor is no longer a person with `catalog:write`. |
| `interrupted` | The server stopped while the request was in flight (lease expiry after a restart, I8). Only that. |
| `internal` | The job failed for any other reason on the server (a bug, a full disk). The message is the fixed text "Something went wrong on the server; you can continue manually."; details are in the server log and the job's `last_error`. |

### 14.5 The extraction contract (`AiExtraction`)

`schema_version` `accession.ai-extraction/1`. Every object forbids extra keys and every value is
strictly typed; strings have invisible characters removed: format characters (`Cf`: zero-width, bidi marks, overrides and isolates, soft hyphen), the tag block U+E0000–E007F, the variation selectors 17–256 (U+E0100–E01EF), U+180E, the Hangul fillers U+115F, U+1160, U+3164 and U+FFA0, and U+FFF9–FFFB are deleted (a word is never split), control characters (`Cc`) and U+2028/2029 become a space; ZWJ (U+200D) and ZWNJ (U+200C) are kept only between two non-space characters (emoji sequences, Persian and Indic words) and removed at the ends or next to whitespace; the variation selectors U+FE00–FE0F are deleted except U+FE0E/U+FE0F straight after a symbol (Unicode category `So` or `Sm`, or the U+1F000–1FFFF emoji planes) or a keycap base (`0`–`9`, `#`, `*` before U+20E3), at most one in a row, so an emoji such as "❤️" survives and a selector hidden after a letter does not; a value that is blank after this is refused. Strings are
bounded (values ≤300, names and evidence ≤200); lists are bounded (`creators` ≤10, `identifiers`
≤10, `formats` ≤5). Each field carries `evidence` (`text` the model saw, and `location`:
`FRONT_COVER`, `BACK_COVER`, `SPINE`, `TITLE_PAGE`, `DISC_LABEL`, `PACKAGING`, `DESCRIPTION`,
`OTHER`) and `certainty` (`CLEARLY_VISIBLE`, `PARTLY_VISIBLE`, `INFERRED`). Identifier schemes are
`ISBN_10`, `ISBN_13`, `UPC_A`, `UPC_E`, `EAN_13`, `EAN_8`, with a `raw_value` of digits, `X`,
spaces and hyphens (6–40 characters). Format codes are the built-in registry codes only (§8.17).
Every key may be omitted or `null`.

<!-- example: AiExtraction -->
```json
{ "title": { "value": "Harbor Lights: Seasons 1-5",
             "evidence": { "text": "HARBOR LIGHTS THE COMPLETE SEASONS 1-5", "location": "PACKAGING" },
             "certainty": "CLEARLY_VISIBLE" },
  "type": { "value": "TV_SERIES", "evidence": { "text": "THE COMPLETE SEASONS 1-5", "location": "PACKAGING" },
            "certainty": "CLEARLY_VISIBLE" },
  "creators": [],
  "identifiers": [ { "scheme": "UPC_A", "raw_value": "0 12345 67890 5",
                     "evidence": { "text": "0 12345 67890 5", "location": "BACK_COVER" },
                     "certainty": "PARTLY_VISIBLE" } ],
  "formats": [ { "code": "DVD", "evidence": { "text": "DVD VIDEO", "location": "SPINE" },
                 "certainty": "CLEARLY_VISIBLE" } ],
  "year": { "value": 2009, "evidence": { "text": "© 2009", "location": "BACK_COVER" },
            "certainty": "PARTLY_VISIBLE" },
  "edition": null }
```

### 14.6 Settings: `ai` (read-only)

`GET /api/v1/settings` (admin) gains `ai`, the effective configuration. It is environment-only
(I1), so `read_only` is always `true` and `PATCH /settings` does not take it (`ai_enabled` stays
non-patchable). `api_key_configured` is a boolean and `api_key_env` the name of the variable it
came from; the value is never returned. `warnings` holds `AI_PLAIN_HTTP_ENDPOINT` for a plain
`http` endpoint (I3).

<!-- example: AiSettingView -->
```json
{ "enabled": true, "usable": true, "reason": null,
  "endpoint_host": "models.garage.lan", "endpoint_scheme": "http", "endpoint_port": 11434,
  "model": "llava-1.6", "api_key_configured": false, "api_key_env": null,
  "image_transfer": "confirm", "max_image_bytes": 4194304, "timeout_seconds": 60.0,
  "allow_private_endpoint": true, "response_format": "json_schema", "read_only": true,
  "warnings": [ { "code": "AI_PLAIN_HTTP_ENDPOINT",
                  "message": "The AI endpoint uses plain HTTP: photos and text cross your network unencrypted.",
                  "details": { "host": "models.garage.lan" } } ] }
```

A value accepted from an AI candidate carries `ai` in its `field_provenance` entry (I13):

<!-- example: AiFieldProvenance -->
```json
{ "model": "llava-1.6", "endpoint_host": "models.garage.lan",
  "prompt_version": "accession.ai-prompt/1", "schema_version": "accession.ai-extraction/1",
  "analysis_id": "0b000000-0000-4000-8000-000000000021" }
```

## 15. Data portability: backups, export, restore (M8)

The household's data leaves the instance in two forms. A **backup archive** (§15.3) holds
everything a restore needs: the database, every referenced photo and an export. An **export**
(§15.2) is the readable copy for people and other tools. **Restore** (§15.4) and the **upgrade
rehearsal** (§15.5) are operator procedures (`accession-admin`), not REST routes, because both
run with the app stopped. `accession.schemas.registry.M8_ROUTES` indexes the routes below, and
`tests/contract/test_m8_contract.py` checks them against §7. It also checks every `example:`
block of this section against its model. The archive procedure itself is ADR-0007, as amended for M8.

**Decisions** (the conservative option was taken wherever the plan left a choice):

| # | Decision | Reason |
|---|---|---|
| B1 | **The archive is a zip** (`accession-backup-<YYYYMMDDTHHMMSSZ>-<8 hex>.zip`), not a tar: `manifest.json`, `db/catalog.sqlite3`, `images/<storage_key>`, `export/catalog.json`, `export/csv/*`. Images are stored, everything else is deflated, and ZIP64 is on. | Random access to the manifest and to single members (verify-only, partial inspection), per-member compression, no extra tooling on any host. |
| B2 | **The maintenance gate** is a cross-process `flock` on `$DATA_DIR/locks/maintenance.lock`. Every real mutation through the command pipeline holds it shared, and a mutation that cannot get it is `503 MAINTENANCE_IN_PROGRESS` (`Retry-After: 10`, `details.retry_after_seconds`). A backup takes it exclusive: a writer-preference intent lock refuses new writes first, then the backup waits up to 60 s for running ones. Reads, dry runs and `POST /admin/backups` itself are never gated. **One ungated writer: the `IMAGE_VARIANTS` job** writes its variant files and then the image row's `variants` directly, outside the pipeline. That is safe: it only **adds** new files, and only **before** a row references them, so a snapshot taken at any moment either does not name the new variants (the files are simply not in that archive) or names files that already exist; it never retires a file an earlier row named (a variant set made for an image deleted meanwhile is removed again, and no committed row ever referenced it). | ADR-0007 "Archive procedure". Works for the API, MCP, the CLI and the worker alike, because all of them mutate through the pipeline (the variants job aside, see the decision). |
| B3 | **The gate is held only for the snapshot and the image hard links.** It is not held for compression, verification or the copy to a NAS. Each referenced image file is hard-linked (copied when a link is impossible) into a private work directory under `$DATA_DIR/tmp/` while the gate is held. A later mutation that retires the original cannot take the bytes away. | **Amends ADR-0007**, which held the gate until the archive was written. Writes are blocked for well under a second (the `gate_seconds` result), not for the length of a NAS copy. |
| B4 | **Excluded from the archive:** `$DATA_DIR/secrets/`, `ai-staging/`, temp and lock files, all `user_sessions` and `idempotency_records` rows, and queued or running `BACKUP_CREATE` jobs. Nothing outside the referenced image keys is read. **Agent token secret hashes are redacted** to `redacted-by-backup` (B9). | Plan §13.4 ("exclude secrets, sessions and API tokens"). |
| B5 | **Image problems do not fail a backup.** A referenced file that is missing or does not match its SHA-256 is listed under `problems` (`missing`, `checksum_mismatch`, `unsafe_key`), and `GET /admin/backups` warns `BACKUP_IMAGE_PROBLEMS`. | The live catalog already has the problem; refusing every backup because one photo is gone would leave no backup at all. |
| B6 | **Atomic and verified.** The zip is built as `.<name>.partial-<hex>` in the destination, created `0600` (`O_EXCL`, never with the umask's mode), `fsync`ed, verified exactly as a restore verifies it and renamed into place. A failed backup leaves no file with the final name, and removes its partial file and its `$DATA_DIR/tmp/backup-*` work directory. A crashed backup's work directory (its `.lock` no longer held by a live backup) is swept at the next start-up and with the next backup's prune. | Plan §13.4 "written atomically". |
| B7 | **Schedule and retention are environment-only:** `BACKUP_SCHEDULE` (`off`, `hourly`, `daily` (default) or `weekly`) and `BACKUP_RETENTION` (1–1000, default 7). Settings shows them read-only (`schedule_source`, `retention_source`). The job worker checks every minute and queues a backup, as `system:scheduler`, once the newest backup job of any trigger is one interval old. A manual or CLI backup therefore also resets the clock. | Same stance as AI (I1). The backup destination is a host mount the operator owns. A household-editable schedule is deferred. |
| B8 | **Retention prunes only this instance's archives.** Each installation has an id in `$DATA_DIR/instance-id` (made once, at its first backup; a file beside the database, not a row in it, so a restore never copies it), and every archive's manifest carries it as `instance_id`. A file is deleted only when its name matches the pattern above, its `manifest.json` reads as an `accession-backup` archive, its `archive_id` matches the name's hex suffix **and** its `instance_id` is this instance's. Then only the generations beyond the newest `BACKUP_RETENTION` are pruned; the archive the backup has just written is never pruned and always takes one of those places, whatever the name order says (a future-dated archive, a clock set back). Any other file in the destination is left alone, including a renamed or unreadable archive, another instance's archives, and archives written before `instance_id` existed (no `instance_id`: treated as not ours, never pruned; delete them by hand). Leftover `.partial` files of a crashed run are removed after 24 h. | Plan §13.4 "retention prunes only app-created archives"; `BACKUP_DIR` may be a shared NAS folder, and a restore drill restored from this instance's archive must not prune this instance's history (deployment.md §6). |
| B9 | **Accounts, sessions and tokens after a restore.** Users, roles, grants and **password hashes** come back, so people sign in with the passwords they had when the backup was taken. **No session** comes back, so everyone signs in again. **Agent tokens** come back as identities (name, sponsor, scopes, grants, expiry, history) with the secret hash redacted, so no old token authenticates. **Every agent token must be rotated** (`POST /agent-tokens/{id}/rotate`) or revoked, and restore reports `agent_tokens_to_rotate`. Provider keys (from the environment or `$DATA_DIR/secrets/`, §8.24) and the AI key come from the host, not from the archive: a TMDB key saved in Settings must be entered again on a new host. **Exception: snapshots.** A pre-migration snapshot and an `accession-admin snapshot` file are bare database copies that **keep** the token secret hashes, so rolling back to one is seamless (agents keep working). Restoring a snapshot (`restore-snapshot`, not an archive) therefore brings the tokens back exactly as they were when it was taken: a token revoked since then works again, and a token rotated since then is back to its old secret. `restore-snapshot` prints the snapshot's time and that reminder; revoke or rotate those tokens again. Snapshots are as sensitive as the data directory. | A stolen archive must not hold a working bearer credential. Token identities, grants and audit history stay intact, and rotation is one click per agent. Password hashes are Argon2id; without them a restore would lock out every person (the archive says so in `contains_sensitive`). |
| B10 | **The export** is streamed synchronously from one read transaction (`GET /export`, `accession-admin export`), in JSON or a zip of CSVs. It never includes secrets (`excluded`), and users appear by name and role only. `EXPORT_CREATE` stays unused. | The export is a few MB for a household. A job, a download store and expiry are not worth it in the MVP. |
| B11 | **Import is test-only.** The export carries every canonical row, its columns, the JSON-typed columns and the foreign keys (`relationships`). That is enough to rebuild the catalog, and `tests/portability_support.import_export` does so in the round-trip test. There is no import route or command. | Bulk import is P1 (spec §3); M8-01 asks that the export is sufficient, not that it is importable. |
| B12 | **Restore refuses to run beside an app.** The server holds `$DATA_DIR/locks/instance.lock` shared for its lifetime, and restore takes it exclusive ("stop the app first"). A server cannot start during a restore. Restore refuses to replace an existing database or a non-empty `images/` without `--force`. | Plan M8-03 "restore into a stopped instance". |
| B13 | **A pre-migration snapshot never collides.** A restart in the same second as a failed upgrade gets `pre-migration-<rev>-<stamp>-2.sqlite3` instead of refusing to start. | Found by the M8-04 rehearsal (§15.5). |
| B14 | **Not in M8:** `GET /api/v1/admin/diagnostics` (§7 row), an `accessionctl` export command, a household-editable schedule (B7), and downloading an archive through the API. | Scope. An archive holds password hashes, so it stays on the host (B9). |

### 15.1 Backups: `GET /api/v1/admin/backups`, `POST /api/v1/admin/backups`

Admin only (an agent gets `403`, whatever its sponsor). The Settings page shows this status and a
**Back up now** button.

**`POST /api/v1/admin/backups`** queues a `BACKUP_CREATE` job and returns `202` with the job and a
`Location: /api/v1/jobs/{id}` header. Only one backup is active at a time (dedupe key `backup`).
Asking while one is queued or running returns that job with `created: false`. `Idempotency-Key`
works as on every mutation. The route itself is exempt from the maintenance gate (B2). The job
runs as the requesting admin (who must still be an admin when it runs), has
`max_attempts: 3`, retries a gate timeout or a full or unreachable destination with backoff, and
is not re-run after a crash (the schedule queues the next one). Its `result` is a
`BackupResultView`.

<!-- example: BackupQueued -->
```json
{ "job": { "id": "0b000000-0000-4000-8000-000000000031", "type": "BACKUP_CREATE", "state": "PENDING",
           "payload": { "trigger": "manual" },
           "actor": { "kind": "user", "id": "0a000000-0000-4000-8000-000000000001", "label": "user:ada" },
           "attempts": 0, "max_attempts": 3, "run_after": "2026-11-08T21:00:00.000Z",
           "claimed_at": null, "lease_expires_at": null, "last_error": null, "result": null,
           "dedupe_key": "backup", "completed_at": null,
           "created_at": "2026-11-08T21:00:00.000Z", "updated_at": "2026-11-08T21:00:00.000Z" },
  "created": true, "plan": null, "warnings": [] }
```

`?dry_run=true` answers `200` with `plan` and `job: null`, and writes nothing: no gate, no
snapshot, no file and no job (ADR-0007 §6). It reports the destination, the size estimate, the
row counts and the archives retention would prune:

<!-- example: BackupQueued -->
```json
{ "job": null, "created": false,
  "plan": { "destination": "/backups", "shares_data_disk": false, "retention": 7,
            "estimated_bytes": 48211337, "database_bytes": 6291456, "image_files": 812,
            "image_bytes": 41919881,
            "counts": { "works": 412, "releases": 455, "holdings": 470, "images": 203,
                        "activity_sessions": 96, "audit_events": 3120 },
            "would_prune": ["accession-backup-20261101T030000Z-5be0c1d2.zip"] },
  "warnings": [], "dry_run": true, "requires_review": false, "review": null }
```

**`GET /api/v1/admin/backups`**: the destination, the schedule, the last outcomes and the
archives in the destination (newest first, at most 50). `last_failure` is set only when it is newer than
`last_success`. `active` is the queued or running backup. `next_due_at` is `null` with the
schedule `off`.

<!-- example: BackupStatus -->
```json
{ "destination": "/backups", "shares_data_disk": false,
  "schedule": "daily", "schedule_source": "default", "retention": 7, "retention_source": "env",
  "next_due_at": "2026-11-09T21:00:00.000Z", "maintenance_in_progress": false,
  "active": null,
  "last_success": {
    "job_id": "0b000000-0000-4000-8000-000000000031", "state": "SUCCEEDED", "trigger": "manual",
    "requested_by": "user:ada", "requested_at": "2026-11-08T21:00:00.000Z",
    "started_at": "2026-11-08T21:00:00.050Z", "finished_at": "2026-11-08T21:00:03.410Z",
    "result": { "archive_id": "6c1f2a9e-0000-4000-8000-000000000001",
                "name": "accession-backup-20261108T210000Z-6c1f2a9e.zip",
                "destination": "/backups", "created_at": "2026-11-08T21:00:00.061Z",
                "size_bytes": 47388210,
                "sha256": "b72f6bcdd56093619ad4e60bd3da12d642f6d5069ea6ad8a135c975290dbf530",
                "schema_revision": "db006_proposals",
                "counts": { "works": 412, "releases": 455, "holdings": 470, "images": 203 },
                "image_files": 812, "gate_seconds": 0.041, "problems": [], "pruned": [],
                "shares_data_disk": false, "warnings": [] },
    "error": null },
  "last_failure": null,
  "archives": [ { "name": "accession-backup-20261108T210000Z-6c1f2a9e.zip",
                  "created_at": "2026-11-08T21:00:00.000Z", "size_bytes": 47388210 } ],
  "archive_count": 1, "warnings": [] }
```

`warnings` can hold:

| Code | When |
|---|---|
| `BACKUP_SHARES_DATA_DISK` | The destination is on the same device as `$DATA_DIR` (no `/backups` mount, or one on the same disk). A disk failure would take both. |
| `BACKUP_SCHEDULE_OFF` | `BACKUP_SCHEDULE=off`. |
| `BACKUP_JOBS_DISABLED` | `JOBS_ENABLED=false`: neither scheduled nor requested backups run (the CLI still works). |
| `BACKUP_FAILED` | The most recent backup failed since the last success (`details.job_id`; `details.reason` is `disk_full` when the destination or the data volume was full, else `error`; the job's `last_error` says more). |
| `BACKUP_IMAGE_PROBLEMS` | The last archive listed image `problems` (B5). |
| `BACKUP_PRUNE_FAILED` | The last archive was written and verified, but retention pruning failed or was skipped (`details.warnings` lists each reason, also the result's `warnings`; Settings shows them). Two causes: **deleting failed** ("retention pruning failed: …", often permissions on a NAS share: the container user must be allowed to delete in the destination; the next backup prunes again), or **skipped because `$DATA_DIR/instance-id` is unusable** ("retention pruning skipped: …", naming the file and the fix; pruning does not run again until it is fixed, so archives pile up, and `accession-admin doctor` prints an `instance_id` line naming the file). The backup is not repeated for this; nothing is lost. |
| `BACKUP_INSTANCE_ID` | Only in the **dry run** (`POST /admin/backups?dry_run=true`, `accession-admin backup --dry-run`), as `warnings[]` of the response: `$DATA_DIR/instance-id` is corrupt or unreadable (`details.file` is `instance-id`; the message names the file and the fix). A real backup with this problem still succeeds, without an `instance_id`, and skips pruning (`BACKUP_PRUNE_FAILED` above). |

The `result` of a succeeded job, also printed by `accession-admin backup --json`:

<!-- example: BackupResultView -->
```json
{ "archive_id": "6c1f2a9e-0000-4000-8000-000000000001",
  "name": "accession-backup-20261108T210000Z-6c1f2a9e.zip", "destination": "/backups",
  "created_at": "2026-11-08T21:00:00.061Z", "size_bytes": 47388210,
  "sha256": "b72f6bcdd56093619ad4e60bd3da12d642f6d5069ea6ad8a135c975290dbf530",
  "schema_revision": "db006_proposals", "counts": { "works": 412, "images": 203 },
  "image_files": 811, "gate_seconds": 0.041,
  "problems": [ { "storage_key": "originals/3f/3f9a0c.webp", "problem": "missing" } ],
  "pruned": ["accession-backup-20261101T030000Z-5be0c1d2.zip"], "shares_data_disk": false,
  "warnings": [] }
```

`warnings` lists what went wrong after the archive was safely in place (today: "retention
pruning failed: …"). A file in the destination that is named like an archive but cannot be read
(damaged, encrypted, an unsupported compression method) is logged once per prune, skipped and
left alone (B8). It never fails the backup.

**CLI:** `accession-admin backup` runs the same procedure in the foreground with the same gate,
so it is safe beside a running app. It is recorded as a finished `BACKUP_CREATE` job
(`trigger: "cli"`), so Settings shows it. `--dry-run` prints the plan, and `--json` prints the result.

### 15.2 Export: `GET /api/v1/export?format=json|csv`

Admin only (an agent gets `403`). The response is a download (`Content-Disposition: attachment;
filename="accession-export-<stamp>.json"` or `….csv.zip`, `Cache-Control: no-store`), streamed
from one read transaction, so it is consistent without holding the gate. `format` is `json` (default) or
`csv`; anything else is `422`. The download is logged (`export.downloaded`) but not audited,
because no canonical row changes. `accession-admin export --format json|csv --out FILE [--force]`
writes the same bytes atomically with mode `0600`.

**JSON** (`application/json`) is one object (abridged):

```text
{ "format": "accession-export", "format_version": 1, "app_version": "0.8.0",
  "schema_revision": "db006_proposals", "exported_at": "2026-11-08T21:00:00.000Z",
  "exported_by": "user:ada",
  "excluded": { "users.password_hash": "secret (Argon2id hash); with password_changed_at and last_login_at", … },
  "relationships": [ { "table": "holdings", "column": "release_id", "references_table": "releases", "references_column": "id" }, … ],
  "counts": { "works": 412, … },
  "columns": { "works": ["id", "type", "title", …], … },
  "json_columns": { "works": ["field_provenance"], … },
  "tables": { "work_types": [ … ], "works": [ { "id": "…", "title": "…", "field_provenance": { … } }, … ], … } }
```

Tables, in dependency order: `work_types`, `media_formats`, `people`, `users`,
`user_person_access`, `agent_tokens`, `agent_token_person_access`, `app_settings`, `locations`,
`digital_providers`, `works`, `releases`, `work_creators`, `series_groups`, `series_members`,
`release_contents`, `release_formats`, `release_season_coverage`, `identifiers`, `holdings`,
`activity_sessions`, `images`, `proposals`, `proposal_operations`, `audit_events`. Rows come in a
stable order (primary key; `audit_events` by `seq`). JSON-typed columns (`field_provenance`,
`evidence`, `variants`, `scopes`, `before`/`after` …) are decoded. Columns come from the database itself, so
an older schema exports the same way.

**Never exported** (`excluded`): password hashes (with `password_changed_at` and `last_login_at`).
Users are names, roles and grants only. Also never exported: agent token secret hashes (the
`agent_tokens` rows leave out `secret_sha256`, `public_id` and `last_used_at`),
idempotency key hashes, sessions, idempotency records, jobs, the provider cache, unaccepted
metadata candidates (accepted values keep `field_provenance`), the derived search index, and anything
under `$DATA_DIR/secrets`. Image bytes are not in the export. They are in the archive.

A token's **public id is not a secret**: it is the visible part of the token
(`acc_<public id>_<secret>`) that identifies which token a request used, and useless without the
secret. The column is left out of the `agent_tokens` rows, but the id does appear in the export
where the audit trail records it: the `audit_events` rows
of a token rotation carry the old and new public id (`before`/`after`).

**CSV** (`application/zip`) is a zip of `README.txt`, `manifest.json` (the JSON header above
without `tables`) and one `<table>.csv` per table (UTF-8, a header row, JSON columns as JSON
text, `NULL` as an empty field).

### 15.3 The archive

| Member | Contents |
|---|---|
| `manifest.json` | `format: "accession-backup"`, `format_version: 1`, `archive_id`, `instance_id` (B8), `created_at`, `app_version`, `schema_revision`, `trigger`, `created_by`, `counts` (rows per table), `images` (`rows`, `files`, `bytes`), `problems` (B5), `excluded` and `contains_sensitive` (plain-language lists), and `files`: `path`, `size`, `sha256` and `kind` for every other member. |
| `db/catalog.sqlite3` | A consistent snapshot (SQLite online backup API, `VACUUM`ed, `integrity_check` and `foreign_key_check` clean) with the exclusions of B4. |
| `images/originals/…`, `images/variants/…` | Every original and variant the snapshot's `images` rows reference, under its storage key. |
| `export/catalog.json`, `export/csv/*` | The §15.2 exports of that same snapshot, so the archive is readable without Accession. |

A reader must treat the manifest as untrusted until it is verified. `verify_archive` accepts only
the member names above, requires the member set to equal the manifest's `files` exactly (nothing
missing, nothing extra, no duplicates), and checks every size and SHA-256.

**Verification detects corruption, not tampering.** The manifest is not signed: anyone who can
write the backup location can change a member and rewrite its checksum in the manifest, and the
archive still verifies. The guard is the **whole-file SHA-256**: `accession-admin backup` prints it,
the `BACKUP_CREATE` result stores it (`sha256`) and Settings → Backups shows it with a copy
button. Record it somewhere the backup location's writers cannot reach (a password manager, a note
on another host) when the backup is made, and restore with `--expect-sha256 <hex>` (§15.4), which
refuses a file whose hash differs before anything else happens. This matters most when `/backups`
is a writable or shared NAS folder. The archive holds
password hashes and personal history (`contains_sensitive`), so keep it as private as the data
directory (`0600`; encrypt off-host copies, deployment.md §6).

### 15.4 Restore: `accession-admin restore ARCHIVE`

```text
accession-admin restore ARCHIVE [--data-dir DIR] [--force] [--no-migrate] [--verify-only]
                        [--expect-sha256 HEX] [--op TOKEN] [--json]
accession-admin restore --status [--data-dir DIR] [--json]
```

Run it with the app **stopped** (B12). In order, stopping at the first failure:

0. **Cheap checks, before any copy** (nothing is written but lock files): the catalog lock and
   the instance lock must be free (a running app, or another restore, refuses it: exit `75`);
   then an existing database or non-empty `images/` is refused without `--force`; and there must
   be room (below), or the error is `disk_full`.
1. **Copy the archive once**, privately, while hashing it: into `$DATA_DIR/.restore-<hex>/archive.zip`
   (`0600`, never over a file). The run directory holds an exclusive lock for as long as the
   command runs, so start-up and `doctor` never report a live run as a leftover. Hashing,
   verification and extraction read only that copy, never the original again (a file rewritten in
   place after it was hashed cannot be what is restored). With `--expect-sha256`, the **whole
   file's SHA-256** must equal `HEX` (64 hex digits, case ignored), or the restore is refused with
   nothing changed (§15.3: this is what detects a tampered archive). The report always carries
   `archive_sha256` (and `sha256_expected: true` when it was checked); `--verify-only` prints it
   too. **Verify** the copy completely (§15.3) and check that its `schema_revision` is one this
   version knows (an archive from a newer version is refused). `--verify-only` stops here: it
   writes only the temporary copy under `$DATA_DIR` and removes it, and it does not take the
   instance lock, so it may run while the app is up.
2. **Free space.** A restore needs about the copy plus the extraction: it is refused unless
   `$DATA_DIR`'s volume has at least `archive size + extracted size + 64 MiB` free, where the
   extracted size is the sum of the database's and images' member sizes in the zip's central
   directory (read before copying). `--verify-only` needs only the copy, but must not starve a
   running app: it is refused unless, after the copy, at least `256 MiB + 5% of the space free
   before it` would remain. Either refusal is `disk_full` ("nothing was changed"). A volume that
   fills up anyway, while copying, extracting or checking, is reported as `disk_full` too.
3. **Extract** into the same `$DATA_DIR/.restore-<hex>/`, re-checking checksums while writing. Run
   `integrity_check` and `foreign_key_check` on the staged database, and require its row counts
   to equal the manifest's.
4. **Migrate** the staged database to this version's schema (no pre-migration snapshot: the
   archive is the snapshot). `--no-migrate` keeps the archive's schema, for rolling back to the
   app version that wrote it. **Rebuild the search index** and check it for drift; check foreign
   keys again.
5. **Check every staged image** the rows reference: it must exist and match its SHA-256. A
   problem the archive's manifest already lists (B5) is a **warning** (`warnings`,
   `image_problems`): the restore is complete. Any other problem is a refusal. Up to here nothing
   in the catalog has changed.
6. **Swap in** the database and `images/` by renames. The restore journal (below) says `started`
   just before the first rename and `completed` once the renames are durable (directories
   fsynced). The previous files are moved aside to `$DATA_DIR/.restore-previous-<hex>/` first. If
   a rename fails, the restored files are removed, the previous ones and the journal put back,
   and the error says "back in place" (exit `76`, `code: rolled_back`). If that rollback itself
   fails, the error names the `.restore-previous-<hex>/` directory that holds the previous
   database and images and says not to delete it (exit `77`; the journal's way out applies). Before `completed` is
   written, the previous files (with `--force`, also the replaced catalog's `ai-staging/` files,
   and the directories of earlier runs that did not finish) are renamed into
   `.restore-done-<hex>/`, deleted afterwards (with any `.restore-done-*` a restore killed while
   deleting left: only now, after every refusal). **A takeover never deletes a set-aside
   catalog** (below): those are renamed `.restore-kept-<hex>/` instead. `$DATA_DIR/secrets/` and `$DATA_DIR/locks/`
   are never touched. Files are made `0600`. If `started` was renamed into place but could not
   be made durable (the `fsync` of `locks/` failed), the previous journal is put back and the
   answer is `76 cannot_prepare`; if even that fails, the journal says `started` and so does the
   answer (`77 incomplete`): the answer and the journal always agree. Something other than a file
   where the journal belongs (a directory) makes every restore `76 cannot_prepare`, and the
   reason (and the server's and `backup`'s message) says what to remove.

**Signals.** SIGINT (Ctrl-C; a foreground `docker compose run` passes it into the container),
SIGTERM (`docker stop`) and SIGHUP: before the journal says `started` (steps 1–5, also
`--verify-only`) the restore stops, removes `.restore-<hex>/`, and is refused (exit `76`,
`code: cancelled`, `touched: false`, the reason naming the signal). From just before `started`
is written until the command has written its answer, they are **deferred**: the swap is never cut
in two by them; the restore completes (exit `0`) and `interrupted` names the signal (`null`
otherwise). So a signal gives `76` or `0`, never `77`; only SIGKILL or a power cut can leave a
restore `started`. A second signal while the staging directory is being removed is only noted.
The handling starts before anything else: `accession-admin`'s entry point
(`accession.admin.entry`) handles the three signals before its imports (which take a second or
two), so a signal while the command is still loading also gives `76` at once, one line on stderr
and, with `--json`, the short refusal object `{result: refused, code: cancelled, reason,
touched: false, archive, op, already_completed: false, warnings: []}` (plus `verified: false` for
`--verify-only`). This also makes `docker stop` work when the command is the container's first
process (PID 1 ignores a SIGTERM it does not handle). Any other `accession-admin` command stops
on these signals with one line and exit `128 + n` (`130` SIGINT, `143` SIGTERM, `129` SIGHUP),
never a traceback. A reader of stdout that has gone away (EPIPE, as `| head` does) drops the rest
of the output quietly and **does not change the exit status**: a completed restore still exits
`0`; the journal is the record of what happened.

**Exit status:** `0` completed (warnings included); `75` the catalog is in use (nothing
changed; with `--json`, the refusal object with `code: catalog_in_use`); `76` refused, nothing changed (`code`: `bad_argument`, `archive_invalid`,
`schema_unknown`, `catalog_exists`, `restore_unfinished`, `op_mismatch`, `disk_full`,
`cannot_prepare`, `migration_failed`, `check_failed`, `rolled_back`, `cancelled`); `77` the
restore started replacing the catalog and did not finish (`code: incomplete`): killed or a power
cut, a failed rename whose rollback failed too, `completed` that could not be written, or
`started` that could not be made durable nor put back. Any other status means "unknown": ask
`restore --status`. `--verify-only`: `0` when the archive verifies (`schema_known` says whether
this version can restore it), `76` when it does not or an argument is bad.

**`--json`** prints exactly one object on stdout (UTF-8, not escaped); human text goes to stderr.
Always: `result` (`completed`, `refused` or `incomplete`), `touched`, `already_completed`,
`archive`, `op`, `code` and `reason` (`null` on success), `warnings` (plain strings), `data_dir`,
`journal`, `app_version`, `head_revision`; for a refusal also the archive's
`archive_schema_revision`, `archive_app_version`, `archive_created_at`, `archive_id` and
`schema_known` when its manifest can be read (each `null` when it cannot: always present); on
success also `started_at`,
`finished_at`, `kept_aside` and `kept_aside_lines` (below) and the report (abridged; the layout
is pinned, below):

```text
{ "result": "completed", "touched": true, "already_completed": false, "op": "upd-7f3a",
  "code": null, "reason": null, "warnings": [],
  "archive": "/backups/accession-backup-20261108T210000Z-6c1f2a9e.zip",
  "archive_id": "6c1f2a9e-0000-4000-8000-000000000001",
  "archive_sha256": "b72f6bcdd56093619ad4e60bd3da12d642f6d5069ea6ad8a135c975290dbf530", "sha256_expected": true,
  "archive_created_at": "2026-11-08T21:00:00.061Z",
  "archive_app_version": "0.8.0", "archive_schema_revision": "db006_proposals",
  "schema_revision": "db006_proposals", "head_revision": "db006_proposals", "migrated": false,
  "integrity_check": "ok", "foreign_key_check": "ok",
  "counts": { "works": 412, … }, "counts_match_manifest": true,
  "image_files_checked": 812, "image_problems": [], "archive_problems": [],
  "search_index_rebuilt": 412, "agent_tokens_to_rotate": 2, "sessions_restored": 0,
  "replaced_existing": false,
  "started_at": "2026-11-09T08:00:01.120Z", "finished_at": "2026-11-09T08:00:01.124Z",
  "interrupted": null, "kept_aside": [], "kept_aside_lines": [],
  "notes": [ "… agent token(s) must be rotated …", "no session is restored: everyone signs in again" ] }
```

**The restore journal** is `$DATA_DIR/locks/restore-journal.json` (`0600`; never in an archive,
never replaced by a restore, ignored by "is this catalog fresh"). `restore --status --json` prints
`{state, op, archive, archive_sha256, started_at, finished_at, warnings, unreadable, readable,
unreadable_kind, journal, kept_aside, kept_aside_lines}` with `state` `none`, `started` or
`completed`; it takes no lock and needs no database.

**A journal that cannot be read** is `state: started` (so the server and `backup` keep refusing:
they cannot tell), never `none`, but it is **not** reported as an unfinished restore:
`readable` is `false` (`true` otherwise, also for `none`), `unreadable` says why, and
`unreadable_kind` (`null` when readable) is one of:

* `permission`: the file or `$DATA_DIR/locks/` cannot be opened or examined (`EACCES`/`EPERM`);
* `damaged`: it opens but does not parse or has the wrong shape (an empty file: `unreadable: "it
  is empty"`), or another read error;
* `obstructed`: a directory or another non-file is where it belongs (or a symlink).

In the pinned layout these are `  "readable": false,` (a `json_val` reads it) and
`  "unreadable_kind": "permission",` (a `json_str`). Every message for it (the server's `77`
line, `backup`'s and the other commands' `76`, `doctor`'s `restore_journal` FAIL, `restore
--status`, and a restore without `--force`) begins `cannot read the restore journal PATH:
REASON.` and never says the catalog is part-restored: for `permission` it says it is a
permission problem and gives the `chown` that fixes it, then to check again with `docker
compose run --rm --no-deps accession accession-admin restore --status` (every admin command a
message gives is in this host form, runnable as printed from the compose directory; the helper
rewrites it to its pinned form) (with no `.restore-previous-*` in `$DATA_DIR` it adds "not a sign that a restore was
cut off"; with one, it says that the journal, once readable, says whether one was, and to leave
the journal and those folders); for `damaged` and `obstructed`, when `$DATA_DIR` holds no
`.restore-previous-*`, that a restore was probably not in progress and the command that removes
what is in the way (`rm`, or `rm -r` for a directory; `rm $DATA_DIR/locks` when `locks` itself
is a file or a link that leads to no directory), and when it holds one, that a restore may have
been cut off, to leave both, keep a copy of each, (`obstructed`) remove what is in the
journal's way (the same `rm`), then restore a backup with the command (`docker compose run --rm
accession accession-admin restore /backups/NAME --force`, NAME one of the archives `docker
compose run --rm --no-deps --entrypoint sh accession -c 'ls /backups'` lists; every message that
names `/backups/NAME` names that listing too), which keeps them as `.restore-kept-<id>` and the
catalog in place too. `doctor` prints that line once (its `restore_journal` check); for each
`.restore-previous-*` it gives, in order: (permission only) to fix the ownership with the
`chown` in the journal's line (the `chown` itself is said there only) and `restore --status`
again; the copy-out command; (`obstructed` only) the `rm` of what is in the journal's way; the
forced restore, naming the `.restore-kept-<hex>` it will become. Followed literally, in that
order or by the restore's own refusals, those steps lose no original file. A restore without `--force` adds that with `--force` the
catalog in place and any set-aside one are kept (it is a takeover, below). A restore that cannot
take the lock or write the journal because of permissions says so (`76 cannot_prepare`, with
the `chown`); one that cannot because `locks` or the journal's path is in the way (a file, a
directory, a link) names the `rm` that removes it. No admin command prints a traceback on a database or permission error under
`$DATA_DIR`: one `error:` line, exit `1` (`75`, `76` and `77` keep their meaning and come
first). The `chown` is given only for a permission error (`EACCES`/`EPERM`) or a database
SQLite may not open or write (`unable to open`, read-only); a damaged database (`database disk
image is malformed`, `file is not a database`) says it is damaged, that the `chown` does not
help, and to restore a backup (deployment.md §6); any other database error is printed as it is
(`database error (TYPE): …`). `doctor` reports each as one FAIL line of the check that met it.
While it says `started`, the server refuses to start (one line on stderr, exit `77`, after the
same 5-second pause as a catalog in use; the lock is checked first), and every `accession-admin`
command that would open the catalog refuses before it runs (exit `76`, one line; with `--json`,
`{result: refused, code: restore_unfinished, reason, touched: false}`): `backup` (all forms but
`--list-kept`; **a `76` from `backup` with `--json` always carries this object**, so a caller
tells "a restore did not finish" from every other refusal by `code`, not by text), `migrate`,
`restore-snapshot` (checked again under the catalog lock, for its `--data-dir`), `snapshot`,
`export`, `reindex`, `create-admin`, `reset-password`, `set-base-url`, `hosts`, `tokens`, `mcp`.
Only `restore` (the way out; also `--status`, `--verify-only`), `doctor` and the commands that
need no settings (`qr`, `clients`) run; the allow-list is pinned by
`backend/tests/integration/test_unfinished_restore_guard.py`, so a new command refuses by
default. `doctor` then prints a `restore_journal` FAIL line with the way out and does not check
or open the catalog; it and the server's start-up warning give, for each `.restore-*` leftover,
the journal's way out once (`doctor`: its `restore_journal` line; each leftover points to it
rather than repeat it), the warning not to delete `.restore-previous-*` and what each restore
does with it (the unfinished restore's own aside: the same `--op` again removes it, any other
restore keeps it; when that restore had no `--op`, every restore keeps it; one a takeover keeps:
no restore deletes it; said once: when the journal's line says it, the leftover's line points
there) and the one command that copies it into `/backups` (`docker compose run
--rm --no-deps --entrypoint sh accession -c 'mkdir -m 700 /backups/catalog-before-restore-<hex>
&& cp -a /data/.restore-previous-<hex>/. /backups/catalog-before-restore-<hex>/'`, inside the
container as its user, so it works for a bind mount and a named volume alike; it changes nothing
in `/data`, and run again it refuses rather than nest a second copy in the first); never a
command to move or delete files. Those commands (`doctor`'s "keep" and "put back" scripts) are given only when
the journal says `none` or `completed`. The message names what is on disk: when the restore was
killed after it moved what it replaced into `.restore-done-<hex>/` (and before `completed`), it
names that directory instead of the `.restore-previous-*` that is gone, and `doctor` reports
every `.restore-done-*` (WARN; with the journal `completed`, with the `rm -rf` command).

`--op TOKEN` (`[A-Za-z0-9][A-Za-z0-9._:-]{0,127}`) is recorded in it: the same TOKEN and ARCHIVE
after it completed is a no-op (exit `0`, `already_completed: true`, `touched: false`), the
ARCHIVE compared by its SHA-256 with the journal's (by path only when the file cannot be read):
the same archive at another path is the same restore, other content at the same path is not; the
same TOKEN with another archive is refused (`76 op_mismatch`, nothing changed), after it
completed and while it is unfinished alike (checked again under the catalog lock); after the same
TOKEN with the same archive was cut off, the restore runs again as if `--force` was given. A restore with another TOKEN (or none) over one
that did not finish, or over a journal that cannot be read, is refused without `--force`
(`restore_unfinished`, naming the unfinished one and `--force`, and saying that the catalog from
before the interrupted restore will be left in a `.restore-kept-<id>` folder, not deleted); with
`--force` it replaces it: a **takeover**. A restore that begins with no record of how they got
there but with `.restore-previous-*` folders in `$DATA_DIR` (the journal absent, or `none` or
`completed`, which an ordinary restore never leaves beside one: it clears its own aside when it
completes) is a takeover too: they and its own aside may be the only copy of the catalog, so it
keeps them all (for example after the journal was removed by hand while a cut-off restore's
aside was there).

**A takeover never deletes a set-aside catalog**, neither the earlier restore's
`.restore-previous-<hex>/` (which may be the only copy of the catalog as it was) nor the one its
own swap sets aside (which, over a journal that cannot be read, is the catalog that was in
place). Once a run is a takeover, so is every continuation of it (the same TOKEN again): each
of them keeps its own aside too, so a takeover cut off between two of its renames (the database
moved aside, the images not yet), or whose rollback put back only part, loses nothing when it is
continued. The journal records them (`kept`) and carries forward the asides and staging
directories of every earlier unfinished run (`earlier_asides`, `earlier_staging`), so a chain of
restores cut off one after another loses nothing and leaves no scratch behind. It also records,
per set-aside folder (`origins`, by `<hex>`), the run that set it aside (`op`, `archive`, `at`:
when it began) and what was in place then (`replaced`: `settled`, `unfinished`, `unreadable`
or `unrecorded`: a takeover begun with set-aside folders and no record of them), carried from
run to run for every such folder still there. An image older than this change, continuing a
takeover begun by a newer one, does not know about kept folders: it keeps its own rules, does
not know `kept` or `origins`, may clear away a set-aside folder this version would keep, and
forgets the origins. The helper runs the installed image, except `rollback`, which runs the
previous one; so it matters when a takeover is continued after a rollback to an image older than
this change, or when an older image is run by hand. When it
completes, the kept ones are renamed `.restore-kept-<hex>/` (the same `<hex>`; an empty one is
removed), the journal's `completed` record lists them in `kept`, and the staging directories
are deleted (they are never the only copy of anything). Continuing the same TOKEN, and an
ordinary restore over a whole catalog, clear what they replaced as before. Every
`.restore-kept-*` in `$DATA_DIR` is then reported, by the restore that completes (and an
`already_completed` one), by `restore --status` and by `doctor`:

* `kept_aside`: a list of objects, one per folder, by name: `{holds, origin, path, schema_known,
  schema_revision, set_aside_at, set_aside_by_archive, set_aside_by_op}`, where `path` is the
  folder in the data directory as the app sees it (`/data/.restore-kept-<hex>`), `holds` is
  `full` (database and images), `db_only`, `images_only`, `empty` or `unknown`,
  `schema_revision` is its database's `alembic_version` read read-only (`null` when there is
  none or it cannot be read; the app version is not recorded in a catalog), and `schema_known`
  whether this version knows it (`null` with no revision). `origin` is what it was when it was
  set aside: `catalog_before_restore` (the catalog in place before that run: nothing was
  unfinished), `left_by_unfinished_restore` (what a restore that did not finish had left in
  place: part of its result, part of the catalog before it, or both),
  `in_place_unreadable_journal` (what was in place while the journal could not be read: either),
  `in_place_unrecorded_restore` (what was in place while a set-aside catalog was there and the
  journal recorded no unfinished restore: either) or `unknown` (the journal does not record it: kept by an older version, or while the journal
  could not be read). `set_aside_by_op` (the run's `--op`, `null` for one run by hand),
  `set_aside_by_archive` (its archive, as given) and `set_aside_at` (when that run began) name
  the run that set it aside; all three `null` with `origin: unknown`. In the pinned layout the
  objects' keys are at six spaces (never read as top-level keys).
* `kept_aside_lines`: a list of strings, one per folder in the same order, each one line: what it
  is (from `origin`: "the catalog as it was before the restore of ARCHIVE (--op TOKEN | a restore
  run by hand) set it aside at TIME", "what a restore that did not finish had left in place …",
  "what was in place while the restore journal could not be read …", "what was in place while a
  catalog set aside by a restore was there and the restore journal recorded no unfinished
  restore …", or that the journal does
  not record which restore set it aside), what it holds, that nothing uses it and no restore
  deletes it, and the command that deletes it
  (`docker compose run --rm --no-deps --entrypoint sh accession -c 'cd /data && rm -rf
  .restore-kept-<hex>'`, run from the compose directory). The text output prints each as
  `kept: <line>`. A line reader takes these with the helper's `json_list kept_aside_lines`.
* `doctor`: one `restore_kept` check per folder, status **`warn`** (never `fail`), its message
  the same line. No "put it back" is ever offered for these: it may be a newer version's
  catalog.

`backup --keep KIND --op TOKEN` returns the kept archive already made for KIND and TOKEN only if
this instance wrote it (its manifest's `instance_id`); with an unreadable `$DATA_DIR/instance-id`
it refuses (exit `1`, naming the file) rather than guess.

**The `--json` layout** (a contract: the installer's helper reads this layout with `sed` and
`awk`; changing it is a breaking change). Every `--json` answer of `restore` (also `--status` and
`--verify-only`), `backup` (also `--dry-run`, `--keep KIND [--op TOKEN]`, `--list-kept`,
`--mark-kept`) and `restore-snapshot`, and every refusal object above, is written by one emitter
(`backend/accession/admin/output.py`) as `json.dumps(value, indent=2, sort_keys=True,
ensure_ascii=False)` and a newline:

* one object; `{` and `}` alone on the first and last line;
* its keys sorted (by code point; all are lowercase `snake_case`), **one key a line** at exactly
  two spaces: `  "key": VALUE,` (no comma after the last); a scalar is on its key's line
  (`"text"`, `12`, `true`, `false`, `null`);
* a list is `  "key": [`, its items one a line two spaces deeper (`    "item",`), then `  ],`; an
  object is `  "key": {`, its keys sorted, one a line, two spaces deeper, then `  },`; empty
  ones are `[]` and `{}` on the key's line; nesting goes on the same way (`kept[]` items in
  `--list-kept` are objects whose keys are at six spaces);
* a string is UTF-8 as it is (`"café"`, never `\u00e9`); only `"` (as `\"`), `\` (as `\\`)
  and control characters are escaped (`\n`, `\t`, `\r`, else `\u001b`). So **a string never
  spans two lines**: a value (a path, a warning, a reason) holding a newline followed by
  `  "name": "x",` stays on its own key's line, and no line starts with a value. A name that is
  not UTF-8 is written as its `\udcXX` escape.

Human text never mixes into this: with `--json` it goes to stderr, and every message the CLI
writes there (`error: …`, `warning: …`, log records) is **one line** (line breaks in a path or
an error become the two characters `\n`), so a caller that reads stderr and stdout together
(`2>&1`) never sees a line starting with spaces and a quote. A reader that matches
`^  "KEY": ` takes a top-level key only; it gets a string's content still escaped (`\"`,
`\\`). `backend/tests/integration/test_admin_json_layout.py` pins this, running the helper's
own readers from `install.sh` on answers built to fool them.

The text output ends with one line naming the other addresses (Settings → Other addresses) that
came from the backup, or `none`. On another host those names belong to the old one (its tailnet
name, say). Add this host's names with `accession-admin hosts add NAME`; until then they get
"Accession does not answer to this address".

After a restore, start the app, sign in, and rotate or revoke each agent token (B9). The older
`accession-admin restore-snapshot FILE` (a bare `.sqlite3` snapshot, without images) still works
(exit `75` in use, `76` refused, `0` done). It reads the journal (refusing while it says
`started`, before and again under the catalog lock) but never writes it.

### 15.5 Upgrade rehearsal

`backend/tests/integration/test_upgrade_rehearsal.py` runs the upgrade path a real instance takes. It covers:

* **The starting point:** a database at the **oldest** schema (`db001_baseline`, the M1 release),
  holding the fixture catalog and the rows a real M1 instance has, and a full archive taken
  before the upgrade.
* **A failed upgrade:** a migration that changes data and then raises is injected after head, and
  the app is started with `AUTO_MIGRATE=true`. It must come up **not ready** (`/readyz` and every
  write `503 SCHEMA_NOT_READY`), the database must be **untouched** (one transaction; SQLite
  rolls the DDL back too), and the pre-migration snapshot must be intact and equal to the data.
* **Rollback by restore:** `restore --force --no-migrate` of the pre-upgrade archive is run
  twice, and both runs give the same data (reproducible).
* **The fixed upgrade:** the same start-up without the failure migrates to head. Every DB-001 row
  survives, apart from the documented DB-002 changes, and search works. Restoring the old archive
  into a clean instance migrates it the same way.

The real-host drill (an archive restored on `garage-agent` into a scratch data directory) is
V-item V-16 in `docs/verification-pending.md`.
