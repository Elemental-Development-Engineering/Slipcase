# ADR-0010: Distribution, configuration and first run

Status: Accepted, 2026-11-07. The host allowlist in Decision 4 below is superseded in part
(2026-12-05): any private IP literal (LAN, Tailscale `100.x`, IPv6 ULA and link-local) is always
accepted, and admins add names under Settings → Other addresses beside `ALLOWED_HOSTS`
(security.md §5, "Host allowlist"). The reference `compose.yaml` in Decision 2 now publishes on
`${ACCESSION_BIND:-0.0.0.0}`, not loopback only (deployment.md §3). **Amended 2026-12-05
(first-run exemption):** the first-run Host exemption in Decision 5 now ends when the first
account exists (the claim), whether or not a base URL was stored. Base URL derivation at login
therefore happens only on a `Host` that is already allowed. The passages that said otherwise
keep their original text below, each followed by an amendment note; those notes are the
normative text.

## Context

A homelab operator should go from the README to a first cataloged item in about 15 minutes (spec
§11), using a published image. The operator should be able to:

- match host directory ownership with any `user: UID:GID`;
- run with a read-only root;
- claim the instance without a default password, and without anyone else on the LAN claiming it
  first.

Spike M0-10 established the following:

- `python:3.12-slim` + `uv sync --frozen --no-dev` built for `linux/arm64` (native) and
  `linux/amd64` (QEMU).
- Both architectures ran as `--user 4321:4321 --read-only --tmpfs /tmp --cap-drop ALL
  --security-opt no-new-privileges:true` with a writable mounted `/data` — **PASS**.
- The image is ≈ 606 MB uncompressed. Size work is scheduled for M8.

## Decision

1. **Image.** `ghcr.io/elemental-development-engineering/accession` (maintainer decision; the repo
   stays private until v1.0).
   - Tags are semver: `0.1.0`, `0.1` and `0`. Documentation never uses `latest`.
   - The image is multi-arch (amd64/arm64), with SBOM and provenance where the registry supports
     them.
   - The build is multi-stage: Node build, then the Python runtime. There is no Node at runtime.
2. **Process user.** The image works under an arbitrary `user:` UID/GID. There is no root
   entrypoint, no privilege drop and no dependency on a named user.
   - Writable paths: `/data`, `/backups` (optional) and a `/tmp` tmpfs.
   - The root filesystem is read-only.
   - The reference `compose.yaml` follows plan §13.1: loopback-published `127.0.0.1:8080:8080`,
     `cap_drop: ALL`, `no-new-privileges`, and a Python healthcheck module.
3. **Volume layout** (`$DATA_DIR`, default `/data`):

   | Path | Contents |
   |---|---|
   | `db/catalog.sqlite3` | Catalog database (D11) |
   | `images/originals/`, `images/variants/` | Images (ADR-0007) |
   | `cache/` | Provider cache |
   | `jobs/` | Job working files |
   | `backups/` | Fallback backup location, used only when `/backups` is not mounted |
   | `secrets/` | Mode 0600 (D27): generated keys and provider API keys entered in Settings. Never in the DB, exports or backups. |

   `doctor` warns when the data directory permissions are wider than 0700, when `/data` is on a
   network or FUSE filesystem, and when backups share the data disk.
4. **Environment variables** (D28, unprefixed):

   | Variable | Default |
   |---|---|
   | `BASE_URL` | unset; the wizard asks |
   | `PORT` | `8080` |
   | `TZ` | `UTC` |
   | `DATA_DIR` | `/data` |
   | `BACKUP_DIR` | `/backups` |
   | `TLS_CERT_FILE` / `TLS_KEY_FILE` | unset (D29) |
   | `TRUSTED_PROXIES` | unset; set it for every reverse-proxy profile (see below) |
   | `ALLOWED_HOSTS` | unset (extra hosts added to the runtime allowlist below) |
   | `MCP_ENABLED` | `false` |
   | `AI_ENABLED` | `false` (M7; env only, read-only in Settings, ADR-0013) |
   | `AI_ENDPOINT` / `AI_MODEL` | unset (M7) |
   | `AI_API_KEY` / `AI_API_KEY_FILE` | unset (M7; one or neither) |
   | `AI_TIMEOUT_SECONDS` | `60` (M7; 5–300) |
   | `AI_IMAGE_TRANSFER` | `confirm` (M7; or `none`) |
   | `AI_MAX_IMAGE_BYTES` | `4194304` (M7) |
   | `AI_RESPONSE_FORMAT` | `json_schema` (M7; or `json_object`) |
   | `AI_ALLOW_PRIVATE_ENDPOINT` | `false` (M7; LAN/loopback model server, ADR-0013) |
   | `TMDB_API_KEY` | unset |
   | `PROVIDERS_ENABLED` | unset (per-provider UI setting, all off); comma list or `none` (M4) |
   | `PROVIDERS_OFFLINE` | `false` (M4; cache only, no outbound provider calls) |
   | `JOBS_ENABLED` | `true` (M4; in-process job worker) |
   | `IMAGE_DECODE_CONCURRENCY` | `2` (M4; image decodes at once, 1–16) |
   | `OPENLIBRARY_CONTACT` | unset |
   | `BACKUP_SCHEDULE` | daily |
   | `BACKUP_RETENTION` | `7` |
   | `LOG_LEVEL` | `info` |
   | `AUTO_MIGRATE` | `true` |

   Settings changed in the UI are stored in the DB `app_settings` table. An env var that is set
   wins, and the UI shows that setting as read-only. Unknown or invalid values fail at startup with
   a clear message.

   **Host allowlist.** Our `HostOriginMiddleware` enforces `Host`/`Origin` on every route,
   including `/mcp` (ADR-0009 §5). The allowlist is computed at **runtime** as `ALLOWED_HOSTS`
   (if set) ∪ the host of the effective base URL (`BASE_URL` env, else `app_settings.base_url`) ∪
   loopback (`localhost`, `127.0.0.1`, `[::1]`, any port). A `base_url` change in Settings takes
   effect on the next request; no restart is needed. A foreign `Host` gets
   `400 HOST_NOT_ALLOWED`. `/healthz` and `/readyz` are always exempt from the Host allowlist.
   The first-run exemption is in §5.

   Setting or changing `base_url` (setup body or Settings) to an origin (scheme, host, effective port)
   other than the request's reference origin (see Base URL derivation step 2) is rejected with `422 VALIDATION_FAILED` (`base_url_origin_mismatch`) unless
   the body carries `confirm_origin_change: true`, so an admin cannot lock themselves out by
   accident. Recovery: `accession-admin set-base-url URL`, or the `BASE_URL` env var (env wins;
   restart). A `base_url` is never derived from a loopback Origin; if none is configured, the
   first successful admin browser login from a non-loopback Origin stores it (bounding the
   exemption window; security §5/T12). Reverse proxies must preserve the browser's `Host`
   header, or the app honours `X-Forwarded-Host` only from `TRUSTED_PROXIES`.

   > **Amendment 2026-12-05.** The login derivation no longer bounds the exemption window: the
   > claim does (Decision 5). A login reaches derivation only after its `Host` passed the
   > allowlist. Allowed hosts are loopback, a private IP literal, `ALLOWED_HOSTS`, Settings →
   > Other addresses, or a valid `HTTPS_HOSTS` entry. A rebinding name is never one of them.

   **Reverse proxies.** For every proxy profile (plan §13.1), set `TRUSTED_PROXIES` to the
   proxy's address. Only then are `X-Forwarded-For` and `X-Forwarded-Proto` honoured, which gives
   correct client IPs for throttling and logs, and HTTPS detection (the `Secure` cookie flag)
   when the effective base URL is not `https`.
5. **First run** (D26).
   - While `users` is empty, each boot generates a one-time setup code `XXXX-XXXX-XXXX` (Crockford
     base32, 60 bits). Only its hash is kept, in memory, and the code is printed to the log.
   - `GET /api/v1/setup` reports whether setup is required.
   - `POST /api/v1/setup {setup_code, username, password, display_name, base_url?,
     confirm_origin_change?}` creates the admin and a linked person. The emptiness check and the insert happen in one `BEGIN IMMEDIATE`
     transaction. The code is compared in constant time and throttled per client IP.
   - On success the endpoint logs the admin in. After that it returns
     `409 SETUP_ALREADY_COMPLETE`.
   - **First-run Host exemption.** The exemption lasts **until a base URL is configured**
     (`BASE_URL` env or `app_settings.base_url`), not merely until the first user exists. While
     it lasts, the Host check (§4) is not enforced, so the operator can open the wizard (and,
     after `create-admin`, the UI) through a reverse-proxy hostname or a LAN IP before any base
     URL is known. `/healthz` and `/readyz` are always exempt regardless. The unauthenticated
     routes reachable this way stay read-only and non-sensitive (SPA shell/static assets,
     `/api/v1/version`, `GET /api/v1/setup`, health). `POST /setup` is guarded by the setup
     code, and login by credentials and throttling. A DNS-rebinding page could reach the
     wizard, but it cannot read the container log, so it cannot know the code, and 60 bits
     behind a per-IP throttle cannot be guessed. It also never holds the household's cookies,
     which are bound to the real hostname. During the exemption, Origin checks compare the
     Origin's host with the `Host` header's host only (docs/security.md §4.3).

     > **Amendment 2026-12-05 (normative).** The exemption lasts only while the instance is
     > **unclaimed and** no base URL is configured. It ends with the first account (setup,
     > `create-admin` or a restore), even when no base URL was stored, for example after a
     > setup on `localhost`. Users are counted on every request, so an account created by
     > another process ends it at once. From then on, a name that is not allowed gets
     > `400 HOST_NOT_ALLOWED`. The UI and login are therefore never reachable through an
     > unlisted name, and the sentence above about opening "the UI" after `create-admin`
     > through any name no longer holds. That operator uses a private IP address or
     > `localhost`, or adds the name with `accession-admin hosts add` (security.md §5, T12).
   - **Setup behind a TLS-terminating proxy.** While no base URL is configured, setup's Origin
     check compares only the Origin's **host** with the request's `Host` header. Scheme and port
     are not compared, because the proxy may terminate TLS. Otherwise an Origin exactly equal
     to the base URL's origin is accepted.
   - On successful setup, `base_url` is stored per **Base URL derivation** below (validated
     Origin, never a loopback Origin; explicit body value overrides, subject to
     `base_url_origin_mismatch`). Storing it ends the
     exemption. Without an `Origin` or a body `base_url` (scripted setup), nothing is stored and
     the exemption continues.
   - `accession-admin create-admin [--base-url URL]` is the alternative. Without `--base-url`,
     the first non-loopback admin browser login derives the base URL (Base URL derivation step 3); only if the admin logs in via loopback does the exemption continue and the UI show a Settings banner prompting them to save
     the base URL, pre-filled with the current origin. `accession-admin doctor` warns while no
     base URL is configured.

     > **Amendment 2026-12-05 (normative).** "The exemption continues" in the two items above
     > is superseded. Creating the account ends the exemption, whether or not a base URL is
     > stored. A setup without an `Origin`, or from a loopback one, stores no base URL, and the
     > instance is still claimed. `create-admin` claims it the same way. A login via loopback
     > leaves the base URL unset but does not reopen the exemption. Derivation at login (step
     > 3) still applies, on an allowed `Host` only.
   - After setup the wizard confirms the base URL, collects timezone and optional providers,
     and offers "Connect an agent".
   - Response shapes are in docs/api-contract.md.
6. **Migrations at start-up.** With `AUTO_MIGRATE=true`, the app takes a pre-migration snapshot and
   then migrates. Otherwise `/readyz` stays at 503 until an operator migrates (D12).

## Alternatives considered

| Alternative | Why rejected |
|---|---|
| Default admin password / open first-visit wizard | A LAN attacker could claim the instance first (docs/security.md). |
| Root entrypoint + `gosu` drop | Breaks read-only and arbitrary-UID operation, and adds attack surface. |
| `ACCESSION_`-prefixed env vars | Brief D28 keeps the unprefixed names from plan §13.1. Client vars stay `ACCESSION_URL` / `ACCESSION_TOKEN`. |
| Config file instead of env | Env is the compose norm. The UI covers runtime toggles. |
| Persist setup code to disk | Anyone with data-dir read access could reuse it. A per-boot in-memory code is enough. |


#### Base URL derivation (normative; other documents refer here)

When no base URL is configured (no `BASE_URL` env and no `app_settings.base_url`):

1. **Setup** stores it from the validated `Origin` header (scheme + host + port as the browser
   sees it), in the setup transaction — **unless that Origin is loopback** (host `localhost` or
   `*.localhost`, any address in `127.0.0.0/8`, `::1`, or `0.0.0.0`; compared case-insensitively
   with a trailing dot removed), in which case nothing is derived (an SSH-tunnel setup must not pin
   `localhost`) and the exemption continues.

   > **Amendment 2026-12-05 (normative).** "And the exemption continues" is superseded: the
   > setup creates the first account, which ends the exemption (Decision 5). Nothing is
   > derived, and other names stay refused until they are allowed or a base URL is set.
2. An **explicit `base_url`** (setup body or Settings PATCH) overrides derivation. Guard: its
   origin (scheme, host, effective port) must equal the request's *reference origin* — the
   validated `Origin`, else the `Referer` origin, else (no browser origin: CLI, curl, bearer
   client) the guard is skipped, because an explicit value from a non-browser client is intent and
   loopback stays allowlisted for recovery. Mismatch → `422 VALIDATION_FAILED`
   (`base_url_origin_mismatch`) unless `confirm_origin_change: true`.
3. Otherwise the **first successful admin browser login** (`POST /api/v1/auth/login`) from a
   non-loopback validated Origin, on a `Host` the allowlist accepts (amended 2026-12-05: after
   the claim there is no exemption, so a login on any other name is refused before this step),
   stores it in the login transaction, audited as
   `settings.base_url_derived` (with the source origin), written only if `base_url` is still unset
   when re-checked inside the `BEGIN IMMEDIATE` login transaction. The UI shows that admin a one-time notice
   naming the stored origin with a link to change it.
4. Every derivation or change is audited (`settings.base_url_derived` / `settings.updated`).
   Recovery from a wrong value: `accession-admin set-base-url URL` or the `BASE_URL` env var.

Residual (security T12): an admin who logs in on a DNS-rebinding origin during the exemption pins
that origin; the precondition (typing credentials into an attacker's page) already discloses the
account, so derivation adds persistence and a recoverable lock-out only.

> **Amendment 2026-12-05.** This residual is closed. A login needs an account, and the first
> account ends the exemption, so no login happens during it. After the claim, a rebinding name
> is refused by the Host check before login, so derivation never stores it.

## Consequences

- An operator who loses the log line simply restarts to get a new code.
- Install CI (M1-01) runs: an empty volume, an arbitrary UID, the setup code read from the log, a
  setup POST and a `/readyz` check.
- An image upgrade can auto-migrate. A rollback means restoring the pre-migration snapshot and
  running the previous image (plan §13.3).

## Tests/evidence that would cause reconsideration

- The README dry run (M1-12) or the third-party install test (M8-11) shows operators failing at
  UID/ownership or setup-code steps.
- A target platform such as Unraid, TrueNAS or a rootless runtime cannot provide arbitrary-UID or
  read-only-root semantics.
- Compressed image size blocks arm64 SBC operators. That would revisit the base image or optional
  extras.
