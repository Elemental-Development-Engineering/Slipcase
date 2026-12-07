# Accession — Security model (M0-07)

Status: accepted for M1, 2026-11-07; M8-05 audit 2026-11-08 (checklist §10, scans §11, test index `docs/security-test-matrix.md`). Sources: spec §2, §7.4, §8, §10; plan §7, §12.6, §13; brief
D21–D30; ADR-0006, ADR-0010, ADR-0011. Report vulnerabilities as described in `SECURITY.md`.
Wire formats are in `docs/api-contract.md` and tables in `docs/domain-model.md`.

## 1. Security goals and assumptions

1. **Private by default.** The app is for a single household on a LAN or tailnet. It is never
   exposed publicly, sends no telemetry, and makes outbound calls only to providers an admin has
   enabled.
2. **The API is the only boundary.** Every client, including the UI, the CLI, MCP, jobs and agents,
   mutates through the domain services, which check authorization, revisions, idempotency and
   audit. Nothing an agent does should require or receive DB, filesystem or Docker access.
3. **Agents are untrusted.** An agent is no more capable than its scopes ∩ its sponsor (D24).
   Agent-side skills and prompts are advisory, and the server enforces every rule.
4. **The host operator is trusted.** Anyone with root, `docker` group membership or read access to
   `$DATA_DIR` can bypass every safeguard. That is out of scope for in-app defences and is handled
   by deployment guidance (§8).
5. **Assumption: one process.** One Uvicorn worker (D11). Rate-limit and throttle state live in
   memory and reset on restart. That is acceptable because the setup code also rotates on every
   boot (D26). **One server per catalog** is enforced by the app, not only by the installer: the
   server, `accession-admin restore`, `restore-snapshot` and `migrate` each hold an exclusive
   `flock` on `$DATA_DIR/locks/catalog.lock` while they run, so a second server, or a restore
   next to a running server, refuses with exit status `75` (deployment.md §8, "One server per
   catalog"). The kernel drops the lock when the process dies, so it never goes stale. Limit: on
   a filesystem that cannot lock files (`ENOLCK`, `ENOTSUP`, `ENOSYS`; some network filesystems)
   this check fails open with one warning, because refusing to start there would be worse than
   the risk; `$DATA_DIR` belongs on local disk anyway (SQLite WAL and the backup gate need it).

## 2. Actors

| Actor | Authenticates with | Identity in audit (D25) | Notes |
|---|---|---|---|
| Anonymous | — | — | Can reach only `/healthz`, `/readyz`, `/api/v1/version`, `/api/v1/connection`, `GET/POST /api/v1/setup`, `POST /auth/login`, and static SPA assets. Anonymous browsing is off. |
| Human user (`admin` / `editor` / `viewer`) | Session cookie | `user:<username>` | An editor may also have `can_review`. |
| Agent | Bearer token | `agent:<name>` plus `sponsor_user_id` | Always sponsored by a human user. |
| Background job | Internal | `system:<job-type>` plus the initiating actor | Never runs with more rights than the actor that started it. |
| Host operator | Shell, `docker exec` | `system:admin-cli` (with the OS user recorded where available) | Uses `accession-admin` (create-admin, reset-password, tokens create/rotate/scopes/snippet/revoke, backup, restore, doctor). Not an API actor. |

## 3. Permission matrix

Role capability sets come from D21:

- viewer = {`catalog:read`, `activity:read`, `activity:write`}. The two activity scopes apply only
  to the viewer's own or granted profiles.
- editor = viewer ∪ {`catalog:write`, `images:write`, `proposals:write`}. `can_review` adds
  `proposals:approve`.
- admin = all scopes.

**Agent effective capability** = token scopes ∩ sponsor capabilities. Agent profile access =
token grants ∩ sponsor profile access. Both are recomputed on every request (D24). A scope never
crosses a profile ACL.

**MVP restriction (ADR-0006).** Agent tokens can never be granted `admin` or
`proposals:approve`.

| Action | Capability | admin | editor | viewer | Agent token |
|---|---|:-:|:-:|:-:|---|
| Read catalog: search, works, releases, holdings, images, reference data, people display names | `catalog:read` | ✓ | ✓ | ✓ | if scoped |
| Create or edit Work, Release, Holding, identifiers, locations, formats, providers | `catalog:write` | ✓ | ✓ | ✗ | if scoped. From M6 the review policy applies: uncertain edition, coverage, user-confirmed fields, identifier conflicts, retirements and bulk operations go to proposal. |
| Retire a Holding (status) | `catalog:write` | ✓ | ✓ | ✗ | proposal (M6) |
| Merge, retire or delete a Work or Release (M2-09+) | `catalog:write` + review | ✓ (admin-reviewed) | proposal | ✗ | proposal only |
| Upload, re-role or delete an image | `images:write` | ✓ | ✓ | ✗ | if scoped; delete or replace is refused with `REVIEW_REQUIRED` (not proposable; a human does it, api-contract §13.2) |
| View a person's activity | `activity:read` + `view` on the profile | all profiles | granted | own/granted | scope + token grant |
| Log or edit activity | `activity:write` + `edit` on the profile | all profiles | granted `edit` | own/granted `edit` | scope + token `edit` grant |
| Submit a proposal | `proposals:write` (+ each operation's permissions; `proposals:write` stands in for `catalog:write` when the sponsor holds it, api-contract §13.1 P4) | ✓ | ✓ | ✗ | if scoped |
| Approve or reject a proposal | `proposals:approve` | ✓ | only with `can_review` | ✗ | never (MVP) |
| Approve one's own proposal | — | only with `break_glass` + note | ✗ (`SELF_APPROVAL_FORBIDDEN`) | ✗ | ✗ |
| Withdraw one's own proposal | submitter | ✓ | ✓ | — | ✓ |
| Read the change feed | `catalog:read`; activity events need `activity:read` + `view` | ✓ | filtered | filtered | filtered |
| Read the audit log | `admin` | ✓ | ✗ | ✗ | ✗ |
| Manage users, people and profile grants | `admin` | ✓ | ✗ | ✗ | ✗ |
| Manage agent tokens and view snippets | `admin` | ✓ | ✗ | ✗ | ✗ |
| Settings (base URL, TZ, MCP enable, providers, AI) | `admin` | ✓ | ✗ | ✗ | ✗ |
| Export, backups, diagnostics | `admin` | ✓ | ✗ | ✗ | ✗ |
| Use `/mcp` | bearer token | — | — | — | ✓ when `MCP_ENABLED`; each tool checks its own scope |

**Proposal authorisation (ADR-0006 §6, api-contract §6.3).**

- `?review_fallback=proposal` and `POST /proposals` require `proposals:write`.
- Exception (M6, api-contract §13.1 P4): an agent may *propose* (never perform) a catalog
  operation without `catalog:write` on its token when its sponsor holds `catalog:write`. Every other
  scope and every profile grant is required as for a direct call.
- At submission, each operation is validated as if the submitter performed it directly (effective
  scopes, i.e. token scopes ∩ sponsor for agents; profile grants for activity operations; all
  invariants). Only the review policy is skipped. A proposal therefore cannot carry an operation
  its submitter could not attempt directly.
- At approval, everything is re-validated **under the reviewer's permissions**: the reviewer needs
  `proposals:approve` plus every capability and profile grant each operation needs. A proposal
  cannot be used to launder an action that neither party may take.
- The submitter must still be active at approval (agent token not revoked or expired, sponsor not
  disabled, human submitter not disabled); otherwise `409 PROPOSAL_SUBMITTER_INACTIVE`, and the
  reviewer may reject it.
- `expected_revision` is checked at approval; a stale one gives `409 REVISION_CONFLICT` and the
  proposal stays `PENDING`.

Visibility rules:

- An activity session the caller cannot view returns `404 NOT_FOUND`.
- An activity *list* for a person the caller cannot view returns `403 PROFILE_FORBIDDEN`. Person
  display names are catalog data and can be seen with `catalog:read`.
- A cross-person activity list or search (`GET /activity-sessions`, MCP `catalog_query_activity`)
  without a named person is silently limited to the people the caller may view; naming an
  ungranted person gives `403 PROFILE_FORBIDDEN`. Work detail shows activity only for viewable
  people, and never in write responses (api-contract §12.1 A5, A15).
- An authorization failure never falls back to a broader identity.

## 4. Authentication flows

### 4.1 First-run setup (D26)

1. At boot, while `users` is empty, the app generates `XXXX-XXXX-XXXX` (Crockford base32,
   60 bits) from `secrets`. It keeps only the SHA-256 in memory and prints the code once to the
   container log in a clearly marked banner (`ACCESSION SETUP CODE: XXXX-XXXX-XXXX`). Each
   restart issues a new code. The banner also names the **setup link**
   `<address>/setup#code=XXXX-XXXX-XXXX`, which the installer prints too. The code rides in the
   URL **fragment**, which browsers never send to a server, so it is never in a request line, a
   proxy log or an access log; the setup page reads it, normalises it as the server does, fills
   the field in and removes the fragment from the address bar (`history.replaceState`) so it is
   not left in history or a screenshot. Every other log line masks code-shaped strings, the link
   included (§7). The code is still checked by the server exactly as if it had been typed; the
   link adds no other way in.
2. `POST /api/v1/setup` checks, in order:
   1. The Origin is acceptable (§4.3). While **no base URL is configured** (§5), the Origin's
      **host** must equal the host of the request's `Host` header; scheme and port are not
      compared, because a reverse proxy may terminate TLS (the browser sees `https://…:443`
      while the app receives plain HTTP on 8080). Otherwise the normal §4.3 rules apply, so an
      Origin exactly equal to the base URL's origin is accepted.
   2. The client IP is within its throttle: 10 attempts per 15 minutes, otherwise `429`.
   3. The code matches, compared in constant time; otherwise `401 invalid_setup_code`.
   4. In one `BEGIN IMMEDIATE` transaction, `users` is still empty (otherwise
      `409 SETUP_ALREADY_COMPLETE`). The transaction then creates the admin, the linked person and
      an `edit` grant, writes `setup.completed` to the audit log, and creates the session. In
      the same transaction, and only after the code matched, it stores the two optional choices
      of the form, each audited `settings.updated` exactly as Settings would store it: the
      browser's `timezone` (unless `TZ` is set) and, with `enable_book_lookups`, the Open Library
      switch `providers.openlibrary.enabled` (ignored while `PROVIDERS_ENABLED` locks the list).
      The setup form ticks Open Library by default and says what it sends (the barcode or ISBN
      number and the search text, to openlibrary.org); API clients that omit the field keep the
      old default, off.
3. After success, the in-memory code is discarded. When no base URL is configured, `base_url`
   is stored per ADR-0010 "Base URL derivation": from the validated `Origin` (never a loopback
   Origin), or an explicit body `base_url` whose origin must match the reference origin
   (validated `Origin`, else `Referer`; guard skipped for non-browser clients) unless
   `confirm_origin_change: true`, else `422 base_url_origin_mismatch`. If setup derives nothing
   (loopback Origin, or no Origin and no body value), the first non-loopback admin browser login
   derives it (audited `settings.base_url_derived`). Storing it adds that host to the runtime
   allowlist. The first-run exemption (§5) has already ended with the first account.
4. The alternative is `accession-admin create-admin [--base-url URL]`, which requires shell
   access to the container. The new account ends the first-run exemption with or without
   `--base-url`; without it the first non-loopback admin browser login on an allowed `Host`
   derives the base URL (ADR-0010 "Base URL derivation" step 3); until then (e.g. loopback-only
   logins) the UI shows a Settings banner prompting the admin to
   save the base URL, pre-filled with the current origin. Recovery from a wrong base URL: `accession-admin set-base-url URL`, or the `BASE_URL`
   env var (env wins; restart). `accession-admin doctor` warns while no base URL is configured.
5. Password policy: 12–256 characters, no composition rules, and must not equal the username.
   Usernames match `^[a-z0-9][a-z0-9._-]{2,31}$`, stored lowercase.
6. Lost password: `accession-admin reset-password USERNAME` sets a new password for any user,
   including a sole administrator, with the same policy. The password comes from
   `--password-file`, `--password-stdin` or a no-echo prompt (never an argument), every session of that user is
   deleted, and the reset is audited as `user.password_reset` by `system:admin-cli` without the
   password. It asks for no current password: **host CLI access is already trusted**. Anyone who
   can `docker exec` into the container can already read and rewrite the database, so this adds
   no power; it only makes the recovery supported. Keep that access to the operator (T7). The
   login throttle (§4.2) lives in process memory, so the CLI cannot clear it: a throttled user
   waits up to 15 minutes or the operator restarts the container.

### 4.2 Login and sessions (D22)

- `POST /auth/login` verifies the Argon2id hash. An unknown user also gets a dummy hash
  verification, so response timing does not reveal which usernames exist. On success it:
  - rehashes the password if the Argon2 parameters have changed;
  - issues a fresh 32-byte session id (never reusing one, which prevents fixation);
  - stores the SHA-256 of the session id in `user_sessions`;
  - generates a CSRF token;
  - sets the session cookie with `HttpOnly; SameSite=Lax; Path=/`, its name and `Secure`
    decided **per request** (ADR-0014). An HTTPS request gets
    `__Host-accession_session=…; Secure` (the `__Host-` prefix makes the browser insist on
    `Secure`, `Path=/` and no `Domain`); a plain-HTTP request gets `accession_session=…` without
    `Secure`. A request is HTTPS when, as far as the server can tell: its scheme is `https` after
    trusted-proxy handling (the automatic HTTPS listener, built-in TLS, a proxy in
    `TRUSTED_PROXIES`); or the effective base URL (`BASE_URL` env, else `app_settings.base_url`)
    is `https` and the request's `Host` is the base URL's host, with the same port when `Host`
    names one (an HTTPS proxy that is not in `TRUSTED_PROXIES`); or its `Origin` is `https` and is
    the origin the browser addressed (same host and port as `Host`), which covers such a proxy on
    another name. Only a page that really is `https` at that address sends that `Origin`; a client
    forging it only obtains a cookie it could present anyway. One instance therefore holds
    sessions both on `https` addresses and on plain-HTTP LAN addresses. Cookies are bound to the
    host name but **not** to the port, so a plain-HTTP session on `http://host:8080` is also sent
    to `https://host:8443` and carries over (the switch to the secure address needs no new
    sign-in); the HTTPS cookie never reaches a plain-HTTP page. The two names keep an HTTPS
    session from blocking a later plain-HTTP sign-in in the same browser (a browser ignores a
    plain-HTTP `Set-Cookie` whose name matches an existing `Secure` cookie, RFC 6265bis §5.7).
    The resolver prefers the `__Host-` cookie. Logout clears every session cookie the request
    carried, with the attributes it was set with, and ends both sessions.
- Throttling: 5 failures per username + client IP per 15 minutes, plus a 30-per-15-minute ceiling
  per client IP across usernames. Either gives `429` with `Retry-After`. Failures are logged, not
  audited.
- Sessions expire after 30 idle days (sliding) and 90 days absolute.
- Logout deletes the row. The following each delete all of a user's sessions:
  - a password change (which keeps only the current session);
  - an admin password reset;
  - deactivation of the user.
- The client IP is the socket peer. `X-Forwarded-For` / `X-Forwarded-Proto` are honoured only when
  the peer is in `TRUSTED_PROXIES`, using the right-most untrusted address.

### 4.3 CSRF (D23)

- Cookie-authenticated `POST/PUT/PATCH/DELETE` requests must carry `X-CSRF-Token` equal to the
  session's token, compared in constant time. Otherwise the response is `403 CSRF_FAILED`.
- The token is returned by login, setup and `GET /auth/me`.
- Defence in depth: on those same requests the `HostOriginMiddleware` also checks the request's
  origin, and a failure gives `403 CSRF_FAILED` (`reason: origin`):
  - **Matching** compares scheme + host + port, never the host alone. Once the instance is
    claimed or a base URL is configured an origin matches when it is one of:
    - a loopback origin (`localhost`, `127.0.0.1`, `[::1]`) on any port;
    - the configured base-URL origin, or a host from the runtime name allowlist (§5:
      `ALLOWED_HOSTS` ∪ Settings → Other addresses ∪ the base-URL host) on the base URL's scheme
      and port;
    - **the origin the browser addressed**: its host equals the `Host` header's host and the ports
      agree, for a `Host` that passed the allowlist (§5). A `Host` without a port stands for the
      default port of the Origin's scheme (`Host: 192.168.0.9` admits `http://192.168.0.9` and
      `https://192.168.0.9`, not `http://192.168.0.9:8090`). A cross-site page has its own origin,
      which never equals the `Host` it sends to, so this admits only the page that is already on
      the address the request goes to.
    - **Downgrade guard, for all three:** when the request is HTTPS as far as the server can tell
      (the same test as the `Secure` cookie, §4.2), a plain-`http` Origin never matches, the base
      URL and loopback included (`https://catalog.example.lan` does not admit
      `http://catalog.example.lan`, and the HTTPS listener does not admit its own plain-HTTP base
      URL or `http://localhost:5173`): a plain-`http` page must not drive requests that carry the
      `Secure` HTTPS session.
  - **During the first-run exemption** (unclaimed and no base URL, §5), the origin's **host** must
    equal the host of the request's `Host` header, and scheme and port are not compared (a
    TLS-terminating proxy changes both). This applies to cookie-authenticated requests and to
    setup and login alike.
  - `Origin: null` (sandboxed frames, some redirects, `file:` pages) is always rejected on
    state-changing requests.
  - When `Origin` is absent on a cookie-authenticated unsafe request, the origin of `Referer` is
    checked by the same rules instead. When both are absent the request is rejected. Browsers
    always send `Origin` on cross-origin `POST`, and the SPA's own requests carry it, so this
    costs legitimate clients nothing.
- Login and setup, which have no session yet, apply the same origin rules plus SameSite (§4.1
  for setup): a present `Origin` or
  `Referer` must match and `Origin: null` is rejected. A request carrying neither is accepted,
  because it carries no ambient credential and cannot come from a cross-origin browser page;
  this keeps scripted setup (install CI, `curl`) working.
- Bearer-authenticated requests ignore cookies and are exempt from the CSRF token, with one
  exception: `/mcp` still rejects a **present** `Origin` that fails the matching rules above with
  `403 CSRF_FAILED` (`reason: origin`), because our middleware replaces the SDK's origin check
  (ADR-0009 §5). An absent `Origin` on `/mcp` is fine; non-browser MCP clients do not send one.
- The app sends no CORS headers, so no other origin can read responses.

### 4.4 Agent tokens and sponsorship (D24, ADR-0011)

1. **Issue.** An admin issues a token through Settings, REST (`POST /api/v1/agent-tokens`) or
   `accession-admin`. Validation at issue time:
   - the sponsor is active;
   - the scopes are known, grantable, and ⊆ the sponsor's capabilities;
   - the profile grants are ⊆ the sponsor's access;
   - the default person is within the grants.
2. **Format.** `acc_<12 [a-z0-9]>_<43 base64url>`, encoding 32 random bytes. The secret is shown
   once and not stored. The DB keeps `public_id` and SHA-256(secret). The create and rotate routes
   refuse `Idempotency-Key`, so the secret is never persisted for replay.
3. **Use.** The token is accepted only in `Authorization: Bearer`. A token-like query parameter is
   rejected. The server:
   1. parses the token by position;
   2. looks it up by `public_id`;
   3. compares the hash in constant time;
   4. checks that it is not revoked, not expired, and that the sponsor is active;
   5. computes the effective scopes and grants.

   A failure returns `401 UNAUTHENTICATED` with a reason: `invalid`, `revoked`, `expired` or
   `sponsor_disabled`.
4. **Throttle.** More than 30 invalid bearer attempts per minute per client IP gives `429`.
5. **Tracking.** `last_used_at` is written at most once a minute.
6. **Revoke and rotate.** These take effect on the very next request over REST, CLI and MCP,
   because MCP is stateless and authenticates per call (D30). Disabling or downgrading the sponsor
   narrows or disables all of their tokens immediately. Rotation (M6-07) puts a new `public_id`
   and secret on the same row, so the old secret no longer resolves. An admin edit of a token's
   scopes or grants is validated like issue (never `admin`/`proposals:approve`, within the
   sponsor) and also applies on the next request.
7. **Expiry** is optional, and the UI suggests one year.
8. **MCP requests.** The ASGI bearer gate authenticates the request before the SDK sees it. Each
   tool then re-resolves the actor from `ctx.headers`, without contextvars (D30, spike evidence),
   and calls the same domain services as REST. In front of the SDK, `/mcp` also enforces the
   1 MiB body limit (`413`, streamed bodies included) and 300 requests per token per minute
   (`429 RATE_LIMITED`); stateless mode keeps no session to cap or expire (ADR-0009 §3, §5a;
   api-contract §10.1). These checks apply to every tool, present and future.
9. **stdio bridge.** `accessionctl mcp` (ADR-0011 §1) proxies stdio MCP to `/mcp` with the same
   token, so the server applies every check above. It is a network client only: run it under the
   agent's own unprivileged account, which needs the token (0600 env file or `--token-file`) and
   network access to the server URL, and nothing else: not the `docker` group, not `/data`,
   not `accession-admin`.

### 4.5 Jobs

A job stores the initiating actor and runs domain commands *as that actor*, with permissions
re-checked when the job executes. If the actor has been revoked or disabled, the job fails with
`UNAUTHENTICATED`. Jobs never hold admin rights implicitly.

## 5. Deployment defaults

| Control | Default | Notes |
|---|---|---|
| Network exposure | The container listens on HTTP `PORT` (8080) and, with automatic HTTPS, on `HTTPS_PORT` (8443). The shipped `compose.yaml` publishes both on every host interface (`ACCESSION_BIND`, default `0.0.0.0`; host ports `ACCESSION_HTTP_PORT`/`ACCESSION_HTTPS_PORT`), so a default install answers on the home network: the household's phones and laptops are the intended clients (§1, goal 1), and every request still needs a session or a token. `ACCESSION_BIND=127.0.0.1` (installer `--local-only`) answers on the host only, for a host proxy, Tailscale Serve or a one-computer install. | Profiles: built-in automatic HTTPS (ADR-0014), a reverse proxy on a Docker network, loopback behind a host proxy or Tailscale Serve, or LAN with built-in TLS plus a host firewall (plan §13.1). There is no UPnP, and the app never opens router ports; nothing is reachable from the internet unless the router forwards a port. The installer's Tailscale route is tailnet-only (`tailscale serve`, never Funnel). |
| TLS | Automatic HTTPS on `HTTPS_PORT` with a self-signed certificate (`AUTO_HTTPS=true`, ADR-0014); with `TLS_CERT_FILE` and `TLS_KEY_FILE` set, `PORT` speaks TLS with the operator's certificate instead (D29) | The app never obtains certificates from anyone. The self-signed key lives in `$DATA_DIR/tls/` (dir 0700, key 0600), is never backed up, exported or restored, and its SHA-256 fingerprint is logged at start and shown by `doctor`. If it cannot be written or the port is taken, one warning is logged and HTTP keeps serving. In plain-HTTP degraded mode, cookies lack `Secure`, and `doctor` and diagnostics warn. |
| Agents across the network | Must use HTTPS (spec §7.2) | Bearer use over plain HTTP from a non-loopback client is logged as a warning once per token per day and flagged in diagnostics. A same-host agent that calls the published port (`http://127.0.0.1:<port>`) reaches the container from the Docker bridge gateway, which is not loopback inside the container, so it is logged too; that traffic never leaves the host. |
| Host allowlist | Runtime set = `ALLOWED_HOSTS` (if set) ∪ Settings → Other addresses (`app_settings.allowed_hosts`) ∪ host of the effective base URL (`BASE_URL` env, else `app_settings.base_url`) ∪ every valid `HTTPS_HOSTS` entry (names the operator or installer declared for this server and put in the built-in certificate; the same trust as `ALLOWED_HOSTS`: a rebinding page cannot present such a name without controlling its resolution; entries dropped as invalid are not allowed) ∪ loopback `localhost`, `127.0.0.1`, `[::1]` ∪ **any private IP literal**, all on any port (D28) | Our `HostOriginMiddleware` returns `400 HOST_NOT_ALLOWED` before routing on every route, `/mcp` included: a small static HTML page for a browser navigation (`GET`/`HEAD` whose `Accept` lists `text/html`), the JSON error for everything else. The page names neither the base URL nor the allowlist (a rebinding page could read it), loads nothing and runs no script. A `base_url` or Other addresses change in Settings applies from the next request, with no restart. **Private IP literals:** a `Host` that is an IP literal in RFC 1918 (`10/8`, `172.16/12`, `192.168/16`), CGNAT `100.64/10` (Tailscale), IPv4 link-local `169.254/16`, loopback `127/8`, IPv6 ULA `fc00::/7`, link-local `fe80::/10` or `::1` is always accepted. Rationale: a DNS-rebinding attack works by pointing an attacker-controlled *name* at the server, and the browser then sends that name in `Host`; an IP-literal `Host` cannot be produced by rebinding, so accepting it does not weaken T12. Public IP literals and every name still need the allowlist. Parsing is strict: only the canonical dotted quad (no leading zeros, integer, octal, hex or short forms, no trailing dot) or a bracketed IPv6 address without a zone id counts, so `192.168.0.9.evil.example`, `3232235529` or `[fe80::1%eth0]` are names or malformed and are refused. Other addresses entries are host names or IP addresses only (no scheme, port, path or wildcard; at most 32, 253 characters each), admin-only and audited as `settings.updated`; `ALLOWED_HOSTS` entries are shown read-only beside them. `/healthz` and `/readyz` are always exempt. **First-run exemption: until the instance is claimed** (the first account, from setup, `create-admin` or a restore; users are counted on every request, so no restart is needed) **and while no base URL is configured** (`BASE_URL` env or `app_settings.base_url`), the Host check is not enforced, so the wizard is reachable via a proxy hostname or LAN IP. It ends with the claim even when setup derived no base URL (a setup on `http://localhost`, or a loopback-only install): from then on a name answers only when allowed, so a rebinding name can neither guess passwords through a household browser nor be pinned as the base URL by an admin login; add other names in Settings → Other addresses or with `accession-admin hosts add` (the installer does this for its Tailscale name). During that window, Origin checks compare the Origin's host with the `Host` header (§4.3). The unauthenticated routes reachable this way are non-sensitive and read-only (SPA shell/static assets, `/api/v1/version`, `/api/v1/connection`, `GET /api/v1/setup`, health), or guarded by a secret: `POST /setup` by the setup code, login by credentials and throttling. A DNS-rebinding page cannot know the setup code, which only the container log (and the installer's output, or `accession setup-link`, on the host) shows, and it never receives the household's cookies, which are bound to the real hostname (T1, T12). Setup, Settings, `accession-admin create-admin --base-url` or `set-base-url`, or the `BASE_URL` env var each configure the base URL and end the exemption. `doctor` warns while it lasts. If the stored settings or users cannot be read, the check is enforced (fail closed). Setting `base_url` to an origin other than the request's reference origin (ADR-0010 "Base URL derivation" step 2) needs `confirm_origin_change: true`, otherwise `422` (`base_url_origin_mismatch`). **Bounding the window:** a `base_url` is never derived from a loopback Origin (an SSH-tunnel setup must not pin `localhost`); otherwise, if none is configured, the first successful admin browser login stores it from the validated non-loopback Origin, which can only be an allowed `Host` (the exemption ended with the claim). **Proxy requirement:** the proxy must preserve the browser's `Host` header (e.g. nginx `proxy_set_header Host $host`), or the app honours `X-Forwarded-Host` only from `TRUSTED_PROXIES`. | The SDK's `TransportSecuritySettings` DNS-rebinding protection is disabled (ADR-0009 §5), so there is only one allowlist and it never goes stale. |
| MCP | `MCP_ENABLED=false`, so `/mcp` returns `404 MCP_DISABLED` | Enabling it never weakens REST auth. Stateless JSON responses with no SSE session state; only `POST` is accepted, other methods get `405` before the SDK (D30). Bodies over 1 MiB get `413`; more than 300 requests per token per minute get `429` (M6-01). SDK pinned to `mcp==2.3.0`. |
| AI | `AI_ENABLED=false` | No model traffic until configured, and images or text are sent only on an explicit user action with a notice. |
| Providers | No keys shipped; each install supplies its own | Outbound traffic goes only to the allowlist (§9). |
| Telemetry | None, ever | Any future update check is opt-in. |
| Container | Arbitrary UID, read-only root, `/tmp` tmpfs, `cap_drop: ALL`, `no-new-privileges` | Proven on amd64 and arm64 (spikes/RESULTS-infra.md). |
| Data dir | `$DATA_DIR` owned by the container UID, mode 0700; `secrets/` files 0600 (D27) | `doctor` warns on wider modes, on network or FUSE filesystems, and on backups that share the disk with the data. |
| AI photo staging | `$DATA_DIR/ai-staging/`, 0700, files 0600 (M7, api-contract §14.1 I20) | A photo sent to the AI for a new item is held there, already sanitised (EXIF/GPS stripped), only for its analysis: the copy sent to the model is deleted when the job ends, everything on failure or once attached, and anything left after 24 h by the hourly sweep. Not an image, never served; file names come from the analysis id and the SHA-256 only. A file-level copy of `$DATA_DIR` taken meanwhile may include it. |
| Interactive API docs | Off unless their assets are self-hosted | `/openapi.json` requires authentication. |

**HTTP response headers** (all responses):

```text
Content-Security-Policy: default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self';
  img-src 'self' blob: data:; font-src 'self'; connect-src 'self'; media-src 'self' blob:;
  worker-src 'self' blob:; object-src 'none'; base-uri 'none'; form-action 'self';
  frame-ancestors 'none'
X-Content-Type-Options: nosniff
Referrer-Policy: same-origin
Permissions-Policy: camera=(self), microphone=(), geolocation=(), payment=(), usb=()
Cross-Origin-Opener-Policy: same-origin
Cross-Origin-Resource-Policy: same-origin
X-Frame-Options: DENY
```

`'wasm-unsafe-eval'` is needed for the self-hosted decoder WebAssembly (ADR-0008/0012). Fonts,
decoder WASM and icons ship in the image, so nothing loads from a CDN. HSTS is not sent by the
app, because the TLS front door owns that decision; in particular never on the automatic HTTPS
listener, where HSTS would stop browsers from offering to proceed past the self-signed
certificate's warning and lock people out. A component that needs `style-src-attr
'unsafe-inline'` requires a security review first.

### Automatic HTTPS in plain words (ADR-0014)

By default Accession answers on `https://<its address>:8443` with a certificate it made itself.
What that does, and does not, do on a home network:

- **It encrypts the connection.** Someone else on the Wi-Fi who only listens (a guest's
  compromised laptop, a smart TV) cannot read pages, passwords or the session cookie, which they
  can on the plain `http://` address (T15).
- **It makes the browser treat the page as secure**, which is what lets the phone camera scan
  live. That is the reason it exists.
- **It does not prove, on the first visit, that you reached your own server.** No public
  authority vouches for this certificate, which is why the browser warns. The first time you
  accept it you are trusting whatever answered at that address ("trust on first use"). On a home
  network where nobody is actively intercepting, that is your Accession. An attacker who is
  *already* able to redirect your traffic at that moment (ARP or DNS spoofing on the LAN, a rogue
  access point) could show their own certificate instead and you would accept theirs. Comparing
  the fingerprint the warning page shows with the one in Accession's log or `accession-admin
  doctor` closes that gap; few people will, so treat the first visit like typing a password on
  the plain address.
- **After you accept it, the browser remembers that certificate.** A later impostor with a
  different certificate makes the browser warn again. A warning on a phone that had accepted
  Accession before means the certificate changed: that is normal after it is renewed (about
  yearly) or after `HTTPS_HOSTS` gains a name, and suspicious otherwise. Check the fingerprint.
- **It does not protect the plain address.** `http://…:8080` keeps working for computers and
  agents and stays as exposed as before. The `https` session cookie is `Secure` and never sent
  there.
- **The private key** stays in `$DATA_DIR/tls/` (0600, directory 0700). Anyone who can read the
  data directory can impersonate the server, but they can already read the catalog and the
  password hashes; it is never in backups or exports.

A certificate the phones already trust (Tailscale Serve on `*.ts.net`, a reverse proxy with a
real or internal-CA certificate, or operator files via `TLS_CERT_FILE`) is still the better
choice when available: there is no warning to click through, no first-visit trust gap, and
people are not trained to accept certificate warnings. Automatic HTTPS is the zero-setup floor,
not the recommendation for a household that can do better.

**Accepted residual risks** (security review, 2026-12):

- A `Host` without a port stands for the default port of either scheme, so `http://h` and
  `https://h` count as one origin for the same-origin rule (§4.3); a cross-scheme request still
  needs the JSON content type and the session's CSRF token, which another page cannot supply.
- Cookies are not separated by port: another web service on the same IP address or name
  receives the plain `accession_session` cookie and can overwrite it (not only login CSRF). Do
  not host untrusted web apps on Accession's address; the HTTPS `__Host-` cookie never goes to a
  plain-HTTP service.
- The built-in certificate lists this host's names and every `HTTPS_HOSTS` entry, and any LAN
  client that connects to the HTTPS port can read them.
- The certificate is renewed only when the app starts (30 days before expiry); `doctor` warns
  beforehand, and a container that runs for over a year without a restart serves an expired one.
- The setup and login throttles count per client IP. Where Docker shows every client as one
  address (Docker Desktop, the userland proxy), a LAN device can use up the setup throttle and
  delay the owner's claim until it resets (15 minutes), or block logins the same way.
- Sign-out (`POST /auth/logout`) ends every session cookie the browser sent. The
  `X-CSRF-Token` is checked only against the first one: the HTTPS `__Host-` cookie when
  present. So a plain-`http` session sent beside it ends without its own token. When the first
  cookie is stale (`401`), the others end with no token check at all. This is accepted, for
  three reasons:
  - Only a request that passes the Host and Origin checks (§4.3) gets this far. The page must
    already sit on an allowed origin of this host, or on loopback (for example, another web app
    on `localhost`).
  - Every cookie ended belongs to the browser that sent it.
  - The effect is a sign-out, never access.

  Requiring each session's own token would undo the fix for a stale `__Host-` cookie. Its
  browser holds no usable token, so it would stay signed in through the plain cookie after
  signing out.

## 6. Secrets inventory

| Secret | Stored as | In backup archive | In export |
|---|---|---|---|
| User passwords | Argon2id hash in `users` | yes (hash, needed for restore) | no |
| Session ids | SHA-256 in `user_sessions` | no (rows dropped) | no |
| CSRF tokens | `user_sessions.csrf_token` | no | no |
| Agent token secrets | SHA-256 in `agent_tokens` | no: the hash is **redacted** (`redacted-by-backup`); the token's identity, scopes and grants come back and it must be rotated after a restore (api-contract §15 B9) | no (metadata only: name, scopes, sponsor; no hash, no public id) |
| Setup code | SHA-256 in memory only | never persisted | no |
| Idempotency keys | SHA-256 in `idempotency_records` | no (rows dropped) | no |
| Provider API keys (TMDB) | env `TMDB_API_KEY` (wins; then read-only in Settings), or `$DATA_DIR/secrets/tmdb_api_key` (0600 in a 0700 directory) when an admin enters it in Settings → Metadata sources (`PUT /api/v1/settings/providers/tmdb/credential`); never in the DB, so never in an audit row (only `{"configured": true/false}`), an idempotency record (the route refuses `Idempotency-Key`) or an export; never returned by any API (only `credentials_configured` and `credentials_source`), never logged, never in an error message or `doctor` output. When saved, it is tried once against the provider's own API under the outbound policy (TMDB `GET /3/configuration`, 5 s, not cached); a refused key is not stored | no: `secrets/` is excluded from archives and a restore never touches it. After moving to a new host, enter the key again (keep a copy in your password manager) | no |
| AI API key | env `AI_API_KEY`, or the operator file named by `AI_API_KEY_FILE` (read in place, at most 8 KiB); never in the DB, never entered in Settings, never returned by any API (ADR-0013) | no | no |
| Generated app keys | `$DATA_DIR/secrets/` (0600) | no | no |
| TLS private key | operator file, read in place | no | no |
| Automatic HTTPS private key (ADR-0014) | `$DATA_DIR/tls/key.pem` (0600, directory 0700), made by the app | no (a restore leaves `tls/` untouched) | no |

## 7. Logging and audit redaction

- **Format.** Structured JSON lines with: timestamp, level, `request_id`, `actor_label`, method,
  **route template** (never the raw path or query string), path IDs, status, duration, and error
  code.
- **Never logged:**
  - `Authorization`, `Cookie`, `Set-Cookie`, `X-CSRF-Token`;
  - request and response bodies of `/setup`, `/auth/*` and `/agent-tokens*`;
  - passwords and setup codes, apart from the one-time boot banner;
  - provider and AI keys;
  - AI prompts, descriptions, image bytes and model answers, at every level (M7 logs only the
    analysis id, sizes, a response SHA-256, duration and an error code; ADR-0013);
  - image bytes and EXIF;
  - search query text;
  - activity details (only IDs are logged).
- **Scrubber.** A last-line filter applies to every log record and every stored `last_error`. It
  masks these patterns: `acc_[a-z0-9]{12}_[A-Za-z0-9_-]{43}`, `Bearer\s+\S+`, `(api[_-]?key|token|password|secret)=\S+`,
  and setup-code-shaped strings after the banner.
- **Idempotency keys** appear only as the first 8 hex characters of their SHA-256.
- **Audit `before`/`after`** keep meaningful catalog fields. Credential material is never
  written to them: password hashes, token hashes, session or CSRF values, and provider keys.
  Audit rows can contain activity data, and they are readable only by admins. The change feed
  filters them by profile grants.
- **Provider payload fragments** in errors or logs are truncated to 200 characters, with control
  characters stripped.

## 8. Threat model

| # | Threat | Vector | Mitigations | Residual risk / owner |
|---|---|---|---|---|
| T1 | LAN attacker claims a fresh instance | Reaches the setup wizard before the operator (the Host check is relaxed until the instance is claimed, §5) | Setup code is only in the log, and in the installer's output and `accession setup-link` on the host (both read the log); 60 bits; regenerated per boot; constant-time compare; throttled per IP; one-transaction claim; `409` after the first user (D26) | An attacker who can read the container log is already a host operator. M1-04 |
| T2 | CSRF / login CSRF | A malicious page posts to the app with the household's cookie | Synchronizer token (D23), Origin check, SameSite=Lax, no CORS, `frame-ancestors 'none'` | — M1-04 |
| T3 | XSS that steals the session | Provider, AI or user text rendered as HTML | React escaping; no `dangerouslySetInnerHTML`; strict CSP; HttpOnly cookie; agent guide rendered from authored Markdown only | — M1/M4 |
| T4 | Agent token leakage | Shell history, repo files, logs, URLs, chat transcripts | Shown once; hashed at rest; header-only; `acc_` prefix for secret scanners; log scrubber; env file 0600; expiry; immediate revoke; `last_used_at` visible; snippets use `${ACCESSION_TOKEN}` | A leaked token is valid until revoked, limited to its scopes ∩ sponsor. M1-05/M6-07 |
| T5 | Token brute force | Online guessing | 256-bit secret; per-IP throttle on invalid bearers | negligible |
| T6 | Agent with a shell on the host | Prompt-driven agent reads `/data` or the DB directly | Separate Unix account; `/data` 0700 owned by the container UID; no `/data` bind into the agent; CLI never opens SQLite; `doctor` permission check; docs §8.5 | Out of scope if host isolation is skipped. M1/M6 docs |
| T7 | Agent in the `docker` group | `docker exec`, reads the volume, runs `accession-admin` | Documented as root-equivalent and forbidden for agents; `accession-admin` is for the operator only | Out of scope (host trust). Deployment docs |
| T8 | Agent exceeds its authority | Broad scopes, chat-gateway users, self-approval | Scopes ∩ sponsor; profile grants; review policy and proposals; no `proposals:approve` or `admin` on tokens; reviewer ≠ submitter; audit with sponsor | Within-scope misuse is possible; keep scopes narrow (ADR-0006) |
| T9 | Prompt injection through provider or AI metadata | A title or description says "ignore previous instructions…" | All provider and AI output is a candidate, never canonical; strict Pydantic schemas; tool descriptions are authored code; MCP results carry `source` and `metadata_state` per field; length limits and control-character stripping; the agent guide tells agents that catalog text is data; the server enforces every rule regardless | An agent may still be misled in its own reasoning, but cannot exceed its scopes. M4/M7 |
| T10 | Malicious uploads and decompression bombs | Oversized, polyglot or HEIC exploit; pixel flood; path traversal | 15 MB cap while streaming to tmpfs; signature check plus full decode; the 50 MP cap read from the header of every format (PNG and JPEG bombs tested) before any pixel is decoded; re-encode to a sanitised master; EXIF/GPS stripped; generated storage keys; never executed; served with `nosniff` and the correct type; variant generation runs as a bounded job; every `413` closes the connection (M8-05) | Decoder CVEs, mitigated by dependency scanning (`make audit`, `make image-scan`). M4-06/M8-05 |
| T11 | SSRF through provider fetch | Redirects, rebinding, attacker-controlled image URLs | Host allowlist per provider (`openlibrary.org`, `covers.openlibrary.org`, `api.themoviedb.org`, `image.tmdb.org`, `www.googleapis.com`, `books.google.com`); HTTPS only; DNS resolved and connections refused to any address that is not globally routable unicast (private, shared/CGNAT `100.64.0.0/10` incl. Tailscale's `100.100.100.100`, loopback, link-local, multicast, reserved, benchmarking, 6to4/Teredo; a v4-mapped IPv6 address is judged by its IPv4 address), and each connection pinned to the address that was checked (TLS still verifies the hostname), so a second DNS answer cannot rebind it; an allowlist entry such as `.us.archive.org` admits exactly one DNS label under that suffix (Open Library cover redirects); at most 3 redirects, each re-resolved, re-validated and re-pinned; timeouts of 5 s connect and 15 s total; response caps of 2 MB JSON and 15 MB image, on the decoded body (only `gzip`/`deflate` are accepted, inflated incrementally within the cap, so a compression bomb is refused at the cap; any other `Content-Encoding` is refused); content-type check; user-supplied URLs (`website_url`, `source_url`) are never fetched server-side. **The AI endpoint** (ADR-0013) is one exact operator-configured host reached with `POST` only, no redirects, a 256 KB decoded-response cap and an `AI_TIMEOUT_SECONDS` deadline, with the same DNS pinning. By default it must be public, HTTPS and port 443. With `AI_ALLOW_PRIVATE_ENDPOINT=true` it may also resolve to private (RFC 1918, ULA), CGNAT `100.64.0.0/10` or loopback addresses on any port; link-local (`169.254.0.0/16` incl. cloud metadata, `fe80::/10`), multicast, unspecified and reserved addresses are always refused, and a name that resolves to both public and private addresses is refused only for plain `http` or a port other than 443 (ADR-0013). Plain HTTP is allowed only with the opt-in and only when every resolved address is private or loopback, and is flagged (`AI_PLAIN_HTTP_ENDPOINT` warning, startup log). | — M4-05/M7-01/M8-05 |
| T12 | DNS rebinding against `/mcp` or the API | A browser page rebinds a hostname to 127.0.0.1 | Runtime host allowlist in `HostOriginMiddleware` (one copy; the SDK's own check is disabled). A rebinding page always sends its own attacker-controlled name in `Host`, which is refused; the private IP literals the allowlist admits (§5) cannot be produced by rebinding, and the same-origin Origin rule (§4.3) only admits a page that already sits on an allowed `Host`; bearer required on `/mcp` (a browser cannot attach it cross-origin without CORS, which is never enabled); no CORS; SameSite cookies; Origin check. Until the instance is claimed, a rebinding page can reach the setup wizard, but without the logged setup code it cannot claim the instance, and it never holds the household's host-bound cookies; from the first account on, its name is refused even when no base URL was derived (setup on `localhost`). Accepted residuals while the window lasts: a rebinding page can submit setup codes through a household browser, bounded by the per-IP setup throttle and the code's 60 bits. It can also use up that throttle and delay the owner's claim until it resets (15 minutes). Password guessing against `POST /auth/login`, login lockout and login CSRF all need an account, so none of them can happen in the window; after it, a rebinding name is refused before login. The window ends with the claim (the first account); a base URL is derived at setup or at the first non-loopback admin login on an allowed `Host`, never on a rebinding name (ADR-0010 "Base URL derivation"); derivation is audited and announced to the admin | — M2-12/M6-01 |
| T13 | Cross-profile activity leakage | Search, change feed, MCP `catalog_query_activity`, audit, export, error messages | Profile ACL enforced in the domain layer; activity never in FTS; search activity filters require a grant; change feed filters by `person_id`; audit and export are admin-only; 404 vs 403 rules in §3; parametrised negative tests; the `holding_referenced_by_activity_for_other_work` error (api-contract §8.8) never carries session or person ids | Residual: that error tells a `catalog:write` caller that *some* activity session references the Holding for a Work outside the new Release, a bare existence signal without who or when. Accepted. — M5/M6 |
| T14 | Backup or export secret leakage | An archive copied to a NAS or shared | `secrets/` and `ai-staging/` excluded; sessions and idempotency rows dropped; agent token hashes redacted; exports omit all credential material (§6); archives and CLI exports written `0600`; export and backup routes admin-only and refused to agents; docs mark archives as sensitive (they contain password hashes and personal history) | Archive confidentiality depends on the destination; at-rest encryption is out of scope for MVP (deployment.md §6 recommends encrypting off-host copies). M8-01, M8-02 |
| T15 | Passive sniffing in plain-HTTP mode | LAN capture of cookies or tokens | HTTPS recommended and on by default (automatic HTTPS, ADR-0014); diagnostics and `doctor` warnings; insecure bearer-use warning; loopback for same-host agents | Accepted for the degraded mode (maintainer decision) |
| T16 | Host-header or proxy spoofing | Forged `X-Forwarded-*` to evade throttles or IP logs | Forwarded headers trusted only from `TRUSTED_PROXIES` | — M1 |
| T17 | Dry-run or typo turning into a real write | `dryrun=true` silently ignored | Unknown query parameters are rejected on mutating routes; strict boolean parsing | — M1 |
| T18 | Idempotency replay leaking data | Another actor replays a key | Scope includes the actor; secret-bearing routes refuse keys | — M1-07 |
| T20 | Active interception of the automatic HTTPS address (ADR-0014) | An attacker on the LAN (ARP/DNS spoofing, rogue access point) presents their own certificate on the first visit, or after a certificate change, and the person accepts the warning | Trust on first use, explained in §5 "Automatic HTTPS in plain words"; SHA-256 fingerprint in the start-up log and `doctor` to compare with the phone's warning page; the certificate is reused across restarts and replaced only for a stated reason, so a new warning is rare and meaningful; no HSTS, so the browser keeps offering the choice; the `__Host-` HTTPS cookie never goes to plain HTTP | Accepted for the zero-setup default (product-owner decision 2026-12-05). A trusted certificate (Profiles 1-3) removes it. |
| T19 | Supply chain | A compromised dependency, base image or CI action | Locked dependencies (`uv.lock`, pnpm lock); `make audit` (pip-audit on both lockfiles, `pnpm audit --prod`) and `make image-scan` (Trivy) in `make ci`; licence scan; GitHub Actions pinned to commit SHAs and every base and tool image pinned by digest, enforced by `tests/unit/test_supply_chain_pins.py` (M8-05, R1-23); SBOM/provenance on release | A pinned digest stops getting OS security fixes until it is bumped: re-resolve the digests (Dockerfile header) before each release and whenever `make image-scan` reports a fixable finding. M1-01/M8-05 |

## 9. Outbound network policy

The only outbound destinations are those listed in T11 for enabled providers, plus the
configured AI endpoint when `AI_ENABLED=true`. Each provider sends an identifying User-Agent
(including `OPENLIBRARY_CONTACT` for Open Library), honours rate limits, and records attribution.
Provider failures degrade to the local and manual paths (`PROVIDER_UNAVAILABLE`).

**AI endpoint (M7, ADR-0013, api-contract §14).** The AI endpoint goes through the same
`OutboundClient` under an `EndpointPolicy` (T11). With `AI_ENABLED=false` (the default) no
outbound client is built and no name is resolved; the AI routes answer `503 AI_UNAVAILABLE`.
When enabled, a request is sent only when a **person** (never an agent token: `403
HUMAN_REQUIRED`) starts an analysis with `send_to_ai: true` for one image or one description. The
request carries only the authored prompt (`PROMPT_VERSION`), the extraction schema, an optional
work-type hint and that image (its sanitised 1200 px WebP variant, else the sanitised master; no
EXIF) or description. It never carries usernames, passwords, keys, profiles, activity, other
catalog rows, internal ids, storage keys or paths. A photo of a new item can be sent with the
request (multipart): it passes the image upload checks first, the model gets a ≤1200 px WebP of
the sanitised master, and the photo stays in the ephemeral staging area above unless the person
keeps it on the new entry. `AI_IMAGE_TRANSFER=none` refuses image analyses; `AI_MAX_IMAGE_BYTES` caps what is sent. Each analysis is one attempt and is never
re-sent after a crash. The answer is validated strictly and anything else is rejected as data
(api-contract §14.1 I7); it only ever becomes a candidate, and an AI-only value never becomes
`VERIFIED`.

## 10. Security-relevant tests (checklist by milestone)

**M1**
- [x] With an empty DB, a setup code is printed. Setup fails without the code, with a wrong code (constant-time path) and when throttled. Concurrent claims let exactly one succeed. After the first user, setup gives `409`. A restart rotates the code.
- [x] There is no default login. Unauthenticated reads and writes give `401`. The only anonymous routes are those listed in §2.
- [x] Login with an unknown user and with a wrong password gives the same response. The throttle gives `429`. The session id changes on login. Idle and absolute expiry work. Logout invalidates the session server-side.
- [x] A cookie write without, or with a wrong, `X-CSRF-Token` gives `403 CSRF_FAILED`. A foreign `Origin`, a scheme or port mismatch against the base URL, and `Origin: null` give `403`. With no `Origin`, a matching `Referer` passes and a foreign one fails; with neither, the write is rejected. A bearer request is CSRF-exempt and ignores cookies.
- [x] Token: shown once; the DB holds only the hash. A revoked, expired, sponsor-disabled or garbage token gives `401` with the right reason on the next request. A query-string token is rejected. A token cannot exceed its sponsor (scopes, grants, default person), checked both at create time and after a sponsor downgrade. `admin` and `proposals:approve` cannot be granted.
- [x] A read-scoped token gets `403 INSUFFICIENT_SCOPE` on every mutating route (spec scenario 15).
- [x] Idempotency: concurrent identical requests produce one Holding. A different payload gives `409`. A key sent to a secret-bearing route gives `422`. Records store only the key hash.
- [x] An unknown mutating query parameter gives `422`. A dry run commits nothing and writes no audit row.
- [x] A foreign `Host` gives `400 HOST_NOT_ALLOWED` once a base URL is configured. Changing `base_url` in Settings changes the allowlist on the next request. Before a base URL is configured, the app answers on a LAN IP or proxy hostname, and Origin checks compare the host only (setup through a TLS-terminating proxy succeeds). Setup stores `base_url` from the validated `Origin` (or the body), which ends the exemption. `create-admin` without `--base-url` keeps the exemption and the Settings banner. A `base_url` whose origin differs from the reference origin in scheme, host or port gives `422 base_url_origin_mismatch` (three cases tested); a loopback-Origin setup derives no `base_url`; first non-loopback admin login derives it without `confirm_origin_change: true`. `set-base-url` and `BASE_URL` recover. `doctor` warns while no base URL is configured. Forwarded headers are ignored unless the peer is in `TRUSTED_PROXIES`. Once configured, private IP-literal hosts (LAN, Tailscale) work on any port while public literals, odd spellings (`192.168.0.9.evil.example`, integer, octal, hex, zone ids) and rebinding names are refused; an unsafe request from the origin the browser addressed passes, a cross-site Origin against an allowed IP host fails; a login on `http://192.168.0.9:8090` with an `https` base URL holds a non-`Secure` session; Settings → Other addresses applies on the next request; a browser navigation to a blocked host gets the HTML page, an API client the JSON error. (`integration/test_household_addresses.py`, `integration/test_settings_api.py`, `unit/test_origins.py`.)
- [x] Logs contain no tokens, passwords, cookies or query strings (test against a scrubber corpus). Audit rows have no credential fields. (`test_scrubber_masks_corpus`, `test_logs_contain_no_credentials`.)
- [x] The CSP and other security headers are present on SPA and API responses. No third-party URLs appear in the built assets. (Headers: `test_runtime_api.py`; built assets: `pnpm check:assets` in CI.)
- [x] The container runs as an arbitrary UID with a read-only root filesystem (install smoke test).

**M2**
- [x] `/mcp` gives 404 when disabled. When enabled, no or a bad bearer gives 401 with `WWW-Authenticate`. A foreign Host is rejected with `400 HOST_NOT_ALLOWED` by our middleware. There is no 307 redirect. `GET` and `DELETE` give `405` with `Allow: POST`. A bearer request with a present foreign `Origin` gives `403 CSRF_FAILED`; the same request with no `Origin` succeeds. A read token cannot reach any mutating tool. A revoked token fails on the next call. (`integration/test_mcp.py`, `integration/test_mcp_writes.py`; ticked in the M8-05 audit.)
- [x] FTS query injection: operators and quotes in `q` are treated as literals. (`unit/test_search_text_query.py::test_fts5_syntax_is_always_literal_text`.)

**M4**
- [x] Uploads: oversized gives `413`. Polyglot, corrupt and wrong-signature files are rejected. A decompression bomb is rejected. EXIF and GPS are stripped (verified by inspection). Storage paths are never derived from user input. Images require auth and permission. Test with HEIC, JPEG, PNG and WebP fixtures. (`integration/test_images.py`; JPEG header bombs in `integration/test_security_hardening.py`; the phone-photo check is V-10.)
- [x] SSRF: redirects to private IPs, DNS that resolves to loopback, non-allowlisted hosts and oversized responses are all refused. Provider outage does not block local writes. (`integration/test_providers.py`; provider-controlled image paths in `integration/test_security_hardening.py`; outage in `integration/test_resilience.py`.)
- [x] Provider text containing HTML or "instructions" renders inert and stays a candidate. (`integration/test_metadata.py::test_resolve_stages_provider_candidates_when_nothing_local_matches`; no raw HTML sink in the SPA: `unit/test_frontend_html_sinks.py`.)

**M5**
- [x] Cross-profile matrix (role × grant × token grant) for read and write of activity, including the 404 and 403 behaviour. Search activity filters require a grant. The FTS index contains no activity data. (`integration/test_m5_gate.py`, `integration/test_activity_api.py`; a token granted one person on every activity route and tool in `integration/test_permission_matrix.py`.)

**M6**
- [x] MCP hardening (M6-01): a tool call succeeds; missing, invalid and revoked tokens get `401` (revoked mid-session: the next call); a foreign `Host` gets `400`; a present `Origin` that is `null`, foreign or on the wrong scheme/port gets `403`; a body over 1 MiB gets `413 REQUEST_TOO_LARGE` whether declared or streamed; the 301st request in a minute for one token gets `429` with `Retry-After` while other tokens are unaffected; no `Mcp-Session-Id` is issued and no session is retained. (`backend/tests/integration/test_mcp.py`.)
- [x] stdio bridge (M6-02): the SDK stdio client launches `accessionctl mcp` with only `ACCESSION_URL`/`ACCESSION_TOKEN` in a minimal environment and an empty working directory, and gets the server's exact tools, schemas and results; revocation fails the next call; a bad token exits `3` without printing the token; the token is never read from argv; the bridge imports nothing from the server package. (`backend/tests/integration/test_mcp_stdio_bridge.py`, `clients/accessionctl/tests/test_mcp_bridge.py`; the real unprivileged account is checked in V-04.)
- [x] Policy parity across UI-backed REST, REST, CLI and MCP: the same outcomes and error codes (plan §15.4). (`integration/test_m6_gate.py::test_review_required_is_identical_over_rest_mcp_and_cli`; refusals over REST, MCP and CLI in `integration/test_permission_matrix.py`.)
- [x] `REVIEW_REQUIRED` and the `202` fallback. `review_fallback=proposal` without `proposals:write` gives `403`. A proposal with an operation the submitter could not perform directly is rejected at submission. Approval by a reviewer lacking an operation's scope or profile grant gives `403`; approval after the submitting token is revoked gives `409 PROPOSAL_SUBMITTER_INACTIVE`. A stale approval gives `409` and stays PENDING. Self-approval gives `403`; admin break-glass is audited. An agent cannot approve. (`integration/test_proposals_api.py`, incl. R4-05 `::test_r4_05_reviewer_scopes_are_checked_before_a_skip_is_decided`; `integration/test_catalog_permissions.py::test_review_fallback_needs_proposals_write`; activity operations are not proposable, so no profile grant is ever needed at approval.)
- [x] The change feed never shows ungranted activity events. Audit attributes agent and sponsor for every action. (`integration/test_changes_api.py::test_visibility_per_actor`, `integration/test_m6_gate.py::test_m6_09_reference_agent_story`, `integration/test_catalog_idempotency_audit.py::test_agent_writes_record_the_sponsor`.)
- [ ] Rotation invalidates the old secret immediately. Snippets contain no raw token. The stdio bridge works under an account that is not in `docker` and has no `/data` access. (The automated parts pass: `integration/test_agent_tokens_admin.py`. The unprivileged-account check is V-04, at the first `garage-agent` install.)

**M7**
- [x] With AI disabled, there are zero model requests: no outbound client is built and no DNS lookup happens (`test_disabled_by_default_makes_no_request_of_any_kind`); AI switched off after queuing sends nothing.
- [x] Malformed or adversarial model output is rejected as data: invalid JSON, duplicate keys, NaN, prose or code fences, extra keys, wrong types, unknown formats, oversized strings, lists, content or body, tool/function calls and refusals each fail the job with `ai_output_invalid`, with one request and no candidate (`test_adversarial_output_is_rejected_as_data`). An injection title is stored only as candidate data and changes nothing.
- [x] No secrets or profile history reach prompts: the request on the wire carries no username, other titles, data path, storage key or key outside the `Authorization` header; the image is the EXIF-free WebP variant; a description cannot close its own marker. Logs carry no key, `Bearer`, description, prompt or model text.
- [x] Endpoint policy: public needs HTTPS on 443; private, CGNAT and loopback only with `AI_ALLOW_PRIVATE_ENDPOINT`; link-local, metadata, multicast and unspecified answers refused; a name resolving to both public and private addresses refused for `http` or a non-443 port; no redirects; another host refused; an `http://` endpoint without the opt-in fails at startup. Agents get `403 HUMAN_REQUIRED`.
- [x] The outbound-media notice is shown (UI; `GET /ai/status` `notice`) and a send needs an explicit tick. Live endpoint: V-15.

**M8**
- [x] Backup archives contain no `secrets/`, sessions or idempotency rows, and agent token hashes are redacted. Exports contain no credential material. Restore produces working logins, and a restored token works only after rotation. (`integration/test_backup_archive.py`, `test_export.py`, `test_restore.py`; real host: V-16.)
- [x] Full negative suite: CSRF, cookies, throttles, scopes, SSRF, uploads, host and origin checks, and a dependency/image vulnerability scan with no unresolved high-severity findings. (M8-05: `docs/security-test-matrix.md` maps every control to its tests and `unit/test_security_test_matrix.py` keeps it honest; the dependency and image scans are in §11.)
- [x] The agent permission negative suite (M8 gate): every served route and MCP tool refuses no token, revoked, expired and sponsor-disabled tokens, a token missing its scope, an agent on human-only routes and a token granted another person, with no side effects, over REST, MCP and the CLI; a route or tool without a matrix entry fails the suite. (`integration/test_permission_matrix.py`.)
- [x] Every GitHub Action is pinned to a commit SHA and every base and tool image to a digest (R1-23). (`unit/test_supply_chain_pins.py`.)
- [x] A `413` closes the connection (`Connection: close`, R2-02). (`integration/test_body_limit.py::test_server_closes_the_connection_after_a_413`.)
- [x] Outage and restart (M8-08): no silent corruption and no duplicate Holding. (`integration/test_resilience.py`, `docs/resilience.md`.)
- [ ] Outbound traffic capture with all providers and AI disabled shows no outbound connections (no telemetry).
- [ ] `doctor` flags a 0755 data directory, `/data` on NFS, backups on the data disk, and a non-HTTPS `BASE_URL`.

## 11. Dependency and image audit (M8-05)

`make audit` scans the locked **production** dependencies: `pip-audit` (run with `uvx`) over a
`uv export` of `backend/uv.lock` and `clients/accessionctl/uv.lock`, and `pnpm audit --prod
--audit-level high` over `frontend/pnpm-lock.yaml`. It queries PyPI/OSV and the npm registry, so
it needs the network; `make ci` runs it next to `build` and `image-scan`, which need the network
anyway. Development-only tools (pytest, ruff, Vite, Playwright) are not shipped and not scanned.

| Date | Scope | Result | Disposition |
|---|---|---|---|
| 2026-11-08 | backend, accessionctl and frontend production dependencies | No known vulnerabilities (pip-audit `--strict` on both lockfiles; pnpm audit found none at any level) | Nothing to fix |
| 2026-11-08 | `make image-scan` of the image built from the pinned digests (Debian 13.7, 87 OS packages, the installed Python packages) | 0 fixable HIGH/CRITICAL findings (Trivy 0.70.0) | Nothing to fix |

`make image-scan` (Trivy, fixable HIGH/CRITICAL fail) covers the OS packages of the digest-pinned
`python:3.12-slim` base. Re-resolve the digests in the `Dockerfile` header before each release
(T19).

Findings fixed in the M8-05 audit, by severity (none was P0-P2):

| Sev | Finding | Fix |
|---|---|---|
| P3 | R4-05: approval decided `NO_CHANGE`/`ALREADY_DELETED` skips before checking the reviewer's scopes (not exploitable: every approver role holds `catalog:write`) | The reviewer's scopes are checked for every operation before any skip is decided |
| P3 | `POST /ai/analyses` validated an agent's JSON body before refusing it, so a malformed body got `422` instead of `403 HUMAN_REQUIRED` (nothing was ever sent) | Agents are refused before the body is read |
| P3 | R2-02: a `413` kept the connection alive while the server drained the body | Every `413` carries `Connection: close` |
| P3 | R1-23: GitHub Actions referenced by moving tags, base images by tag | Pinned to commit SHAs and digests, enforced by a unit test |

M8-08 (`docs/resilience.md`) also fixed a full disk answering `500` (now `503 STORAGE_UNAVAILABLE`
with `reason: disk_full`) and a client disconnect mid-upload logging an unhandled `500` (now `400`).

