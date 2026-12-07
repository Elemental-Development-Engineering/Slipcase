# M1 review record — "A complete human + agent vertical slice"

Branch `m1-vertical-slice`; reviewed as `git diff mvp...HEAD`. Severities: P0 data loss /
security bypass / broken gate; P1 spec/plan/contract violation; P2 real bug or missing required
test; P3 nit.

## Integration findings (before review, found by the integrator)

| ID | Finding | Disposition |
|---|---|---|
| I-01 | WP-A3 registered the M6 agent ReviewPolicy in M1, blocking every agent write and the M1 gate; ADR-0006 §4 says M1 ships the hook with nothing requiring review | Fixed (f5ef861): `NeverRequireReview` in M1; `CatalogReviewPolicy` kept and tested for M6 |
| I-02 | Docker Desktop (macOS) bind mounts (virtiofs) are not coherent for SQLite WAL shared memory across processes: a write by the server was invisible to `docker exec accession-admin` and vice versa. Linux local-disk hosts unaffected; named volumes fine | Gate demo uses a named volume (a416547+); `doctor` + one-time startup warning classify Docker Desktop/VM/network filesystems (a81f71f); docs/deployment.md named-volume note (8aabda0) |
| I-03 | `/api/v1/version` re-reads the migration state on every request (alembic log lines per call) | Fixed 26ce407: DB revision read with one SELECT; alembic logger held at WARNING outside migrations (script head was already cached) |

## Round 1 (base `mvp`, head `291f829`): 0 P0, 6 P1, 12 P2, 6 P3

| ID | Sev | Finding | Disposition |
|---|---|---|---|
| R1-01 | P1 | CI unpinned Python (3.14) → OpenAPI 422 phrase drift, backend + drift jobs red | Fixed db9aa78 (`.python-version` + setup-uv `python-version`); CI run 42422365259 green |
| R1-02 | P1 | Install smoke checks DB from host; fails on Linux (0700, other UID) | Fixed db9aa78 (`docker exec test -f`) |
| R1-03 | P1 | `release.yml` gates on nonexistent `origin/main`; rc tag vs pinned `0.1.0` mismatch | Fixed d0d0dcc: default-branch ancestry for stable tags + compose pin check; rc tags publish only exact tag (may be cut from any remote branch, so V-05 can use an rc before merge); `verify` job (build, smoke, uid, Trivy) gates publish |
| R1-04 | P1 | `crypto.randomUUID` undefined over plain HTTP → every UI write throws silently | Fixed 14b60c8: `newUuid()` falls back to `getRandomValues` v4; tested without `randomUUID` |
| R1-05 | P1 | `accessionctl` token never validated; malformed token file leaks secret via h11 error repr | Fixed a29a95d: token validated against server format (exit 3, value never shown); one-line token files; scrubbing covers repr/escaped/secret-only forms; transport errors re-raised unchained |
| R1-06 | P1 | `--api-url` (plan §12.1) missing | Fixed a29a95d: `--api-url` (with `--url` alias) |
| R1-07 | P2 | Body limit skipped for any `multipart/*` content type → unauthenticated memory DoS | Fixed 7d366ba: limit enforced for every content type, declared length and streamed; `register_upload_route` seam for M4; byte-count tests |
| R1-08 | P2 | Frontend network errors silent; new idempotency key per click → duplicate entries on retry | Fixed 14b60c8: `NetworkError` surfaced on all forms; `SubmissionKey` reuses key per payload |
| R1-09 | P2 | Non-numeric year sent as `null`, clearing stored year | Fixed 14b60c8: `parseYear` (1–9999) with field errors; invalid input never sent |
| R1-10 | P2 | `.env.example` sets TZ/MCP_ENABLED/AI_ENABLED → UI settings frozen read-only | Fixed 8aabda0: optional `.env.example` lines commented out |
| R1-11 | P2 | Unwritable data dir: container "healthy", no setup code, misleading readyz hint; docs wrong | Fixed a81f71f (fail fast, exit 1, one critical log line; runtime `STORAGE_UNAVAILABLE`) + 8aabda0 docs; verified in the image (root-owned volume → exit 1) |
| R1-12 | P2 | Quick start `cp`/`curl` fail as non-root after `sudo mkdir` | Fixed 8aabda0: `install -d -o $USER`, 0700 data dir, download at tag |
| R1-13 | P2 | Docs point token issuance to a nonexistent Settings → Agents UI; no accessionctl install path | Fixed 8aabda0 + 155f506: `accession-admin tokens create`; `uv tool install git+…#subdirectory=clients/accessionctl` |
| R1-14 | P2 | Documented `restore-snapshot` always refuses (needs `--force`) | Fixed 8aabda0: stop → pre-restore snapshot → `restore-snapshot --force` → start, with warning |
| R1-15 | P2 | License gate passes `Other/Proprietary`, BUSL, CC-BY-NC, Elastic | Fixed da30d27: SPDX allowlist + expression parser + overrides; CLI lockfile covered; `THIRD_PARTY_NOTICES.md` committed and in image |
| R1-16 | P2 | No dependency/image vulnerability scan (security T19, plan §4.2) | Fixed d0d0dcc: pip-audit (backend, CLI), pnpm audit, Trivy in CI and release; real zlib HIGH (2 CVEs) fixed via apt upgrade in runtime stage, not suppressed |
| R1-17 | P2 | Image defaults to root without `user:` (plan §13.1: unprivileged user) | Fixed 1ea8a39: `USER 65532:65532`; arbitrary `user:` still works |
| R1-18 | P2 | security §10 "no third-party URLs in built assets" untested | Fixed 04381c7 (`pnpm check:assets`) + CI step d0d0dcc |
| R1-19 | P3 | Origin middleware cookie parser differs from auth (CSRF still blocks) | Fixed 0a580b1: Starlette cookie parser |
| R1-20 | P3 | Setup-code banner suppressed at LOG_LEVEL ≥ error | Fixed 0d0e26e: `log_always` for the banner |
| R1-21 | P3 | No-op PATCH bumps revision and writes before==after audit | Fixed 66bb225: value-identical PATCH → 200, no revision bump, no audit, no FTS; idempotency still stored |
| R1-22 | P3 | Frontend/CLI small items (stale CSRF after re-login, notice.base_url, non-ASCII token traceback, relative ui_url) | Fixed 14b60c8 (CSRF refresh + retry once; notice.base_url) and a29a95d (CLI ui_url, non-ASCII token) |
| R1-23 | P3 | CI/packaging hardening (action SHAs, base digests, release tests, start_period, notices) | Partly 1ea8a39: start_period, sysconfig site-packages; action SHAs/base digests deferred to M8 hardening |
| R1-24 | P3 | Docs/housekeeping (README chmod, CHANGELOG, labels, gate-script nits) | Fixed 8aabda0: README chmod, CHANGELOG, label, gate-script nits, security §10 rows ticked where tests exist |

Commands (reviewer): `make lint` PASS; `make test` PASS (816 / 15 / 57+4 skipped); openapi `--check`
PASS on 3.12; `docker build` PASS; `scripts/m1_gate_demo.sh` PASS (12/12).

Additional fix found during round-1 work: the setup-code scrub pattern masked the middle groups of
UUIDs in logs (3b43645, tested).

Round-1 fix verification (integrator): `make lint` PASS; `make test` PASS (883 / 42 / 86+4 skipped);
image build PASS, `id -u` 65532; install smoke PASS; `scripts/m1_gate_demo.sh` PASS; unwritable
data dir → exit 1 with the documented log line.

## Round 2 (fix diff `bde257a..7210d28` + whole milestone): 0 P0, 0 P1, 0 P2, 7 P3 — **mergeable**

All 27 round-1/integration items verified against the code and by live probes (body limit under
uvicorn with a 200 MiB stream, fail-fast and `STORAGE_UNAVAILABLE`, restore `--force` flow,
named-volume procedure, token validation, CSRF retry cannot loop or duplicate). CI run 42424908862
green (10 jobs).

| ID | Sev | Finding | Disposition |
|---|---|---|---|
| R2-01 | P3 | CLI secret-only scrub used `rsplit("_")`; base64url secrets contain `_` | Fixed: secret = third `_`-field; test with underscores |
| R2-02 | P3 | Body-limit docstring claims uvicorn closes the connection after 413; it drains instead | Docstring corrected; `Connection: close` on 413 → M8-05 |
| R2-03 | P3 | `make licenses`/`notices` ran a `--prod` pnpm install in the dev tree, removing devDependencies | Fixed: normal frozen install, then `pnpm licenses list --prod` |
| R2-04 | P3 | `release.yml` verifies a single-arch local build, then pushes a fresh multi-arch build (arm64 never smoke-tested/scanned) | → M8-11 (scan/smoke the pushed per-platform digests) |
| R2-05 | P3 | Alembic INFO lines shown during migrations even at `LOG_LEVEL=error` | Fixed: only when the configured level shows INFO |
| R2-06 | P3 | Runtime `/readyz` storage probe skipped `DATA_DIR/db` | Fixed: probes both |
| R2-07 | P3 | Stale security §10 rows; deployment troubleshooting "healthy between restarts"; fail-fast hint for named volumes | Fixed: rows ticked with test names; row corrected; hint points to deployment §2 step 1a |

Post-round-2 verification (integrator): `make lint` PASS; `make test` PASS (883 / 42 / 87+4 skipped);
OpenAPI snapshot up to date.

**Review closed: no open P0–P2.**
