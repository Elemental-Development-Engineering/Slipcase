# accessionctl

Command-line client for [Accession](../../README.md), the self-hosted household media catalog.
It talks to the server's REST API (`/api/v1`), and `accessionctl mcp` proxies its `/mcp`; it never
opens the database. Contract:
`docs/api-contract.md` (sections 1-6, 8, 9, 10).

Commands: catalog (`search`, `work`, `release`, `holding`, `identifier`, `format`, `location`,
`provider`, `series`, `reference-data`, `catalog add`), scanning (`scan`), metadata and images
(`metadata`, `works enrich`, `jobs`, `images`), reading and viewing history (`activity`, `people`),
proposals and the change feed (`proposal`, `changes`), `agent-guide`, `auth check`, and the stdio
MCP bridge (`accessionctl mcp`). Install it from the release tag, or from PyPI once the name is
reserved at 1.0 (V-07 in `docs/verification-pending.md`); see `docs/deployment.md` §2a.

## Install

```bash
cd clients/accessionctl
uv sync                 # development
uv run accessionctl --help
# or, once published:  uv tool install accessionctl
```

Python 3.12 or newer.

## Configuration

| Setting | Source |
|---|---|
| Server URL | `ACCESSION_URL` or `--api-url` (`--url` is an alias) |
| Agent token (`acc_<12>_<43>`) | `ACCESSION_TOKEN`, or `--token-file PATH` |

The token is deliberately **not** accepted as a flag value: it would end up in shell history and
process lists. Until the Settings → Agents screen ships (M6), an admin creates the token on the
server with `accession-admin tokens create --name <agent> --sponsor <user> --scope catalog:read`
(see docs/deployment.md §2a); it is shown once. Keep it in the environment or in a `chmod 600` file. accessionctl never prints the token; `--verbose` logs requests and
responses to stderr with `Authorization` (and cookies) redacted. A token file readable by other
users produces a warning. The token is validated before any request: it must be exactly
`acc_<12 [a-z0-9]>_<43 base64url>`, and a token file must hold exactly one token line (no
comments); a malformed token exits 3 with a message that never shows the value. Root-relative
`ui_url` values are shown resolved against the API URL in human output (`--json` stays raw).

Sending the token over plain `http://` to a non-loopback host prints a warning on stderr and
continues (loopback addresses, `localhost` and `https://` do not warn).

```bash
export ACCESSION_URL=https://catalog.example.lan
export ACCESSION_TOKEN=...            # or: --token-file ~/.config/accession/token
```

## Commands

Every command accepts `--json`, `--api-url`, `--token-file` and `--verbose` after the command name.
With `--json`, stdout is the API's JSON body (sorted keys, 2-space indent, UTF-8), and nothing
else. Warnings, errors and the idempotency key go to stderr.

```bash
accessionctl auth check                       # GET /api/v1/auth/me: actor, sponsor, scopes
accessionctl search "lantern keeper" --type BOOK,FILM [--limit N --offset N]
accessionctl work show <work-id>
accessionctl catalog add --file entry.json    # POST /api/v1/catalog-entries
accessionctl catalog add --file - --dry-run   # entry JSON on stdin; nothing is written
```

`catalog add` options:

- `--dry-run` sends `?dry_run=true`. The server validates and runs the review policy, then rolls
  back, and answers `200` with the would-be result plus `dry_run`, `requires_review`, `review`.
- `--idempotency-key KEY` (1-200 visible ASCII). If omitted, a UUID is generated. The key is
  printed to stderr as `idempotency-key: ...` so a retry can reuse it. A retry with the same key
  and body replays the stored result (`Idempotent-Replayed`) instead of creating a second copy.
  A dry run does not consume the key.

## Scan commands (M3)

```bash
accessionctl scan resolve 9780306406157                      # POST /intake/resolve, read-only
accessionctl scan resolve 0012345678905 --hint book --symbology EAN_13
accessionctl scan resolve --file codes.txt                   # batched, read-only
accessionctl scan add 9780306406157 --work-type book --work-title "Demo" --location LOC_ID
```

`scan resolve CODE [--symbology S] [--scheme S] [--hint BOOK|FILM|TV_SERIES] [--addon DIGITS]`
prints the classification, `match_status` (`OWNED`, `KNOWN_RELEASE`, `CANDIDATES`, `NONE`), every
match (kind, label, work ids, owned count, confidence, URL) and warnings such as
`TRY_INSIDE_ISBN`. Exit 0 for any `match_status`. A wrong check digit is exit 6 and prints the
expected check digit; the code is never repaired.

`scan resolve --file PATH|-` resolves many codes and **writes nothing**: it only calls
`/intake/resolve-batch`, 50 codes per request (a longer file is sent as several requests; at
most 5000 codes). The file has one code per line:

```text
# comments and blank lines are skipped
9780306406157
0099999000016,film      # CODE,HINT; HINT is BOOK, FILM or TV_SERIES (any case)
```

A line is `CODE` or `CODE,HINT` (an empty hint uses `--hint`; a code is 1-64 characters and has no
comma; `#` starts a comment only at the start of a line). `--symbology` and `--scheme` apply to
every line; `--addon` does not work with `--file`. Results print in input order as a table of
line number, input, status (the match status, or the error code such as
`INVALID_IDENTIFIER (expected check digit 8)`) and top match. `--json` prints
`{"results": [...]}` merged across requests, with `{"error": ...}` items for failed codes. Exit 0
when every code resolved (whatever its status), 6 when any code had an error; all results are
printed either way. Bad lines are a usage error (exit 2) before any request is sent.

`scan add CODE` calls `POST /intake/commit`: the `catalog add` entry (Work, Release, Holding) plus
the scanned identifier, in one transaction. Flags:

- scan: `--symbology`, `--hint`, `--addon`, `--source`, `--accept-invalid`
- Work: `--work-id ID` (existing) or new-Work flags `--work-type`, `--work-title`,
  `--work-year`, `--work-language`, ... (same fields as `work create`, prefixed `--work-`),
  `--creator NAME:ROLE`
- Release: `--release-id ID` (existing) or `--release-display-name`, `--release-year`, ... (as
  `release create`, prefixed `--release-`), `--format CODE[:QTY]`; with neither, a new Release
- Holding: the `holding create` flags unprefixed (`--kind`, `--location`, `--provider`,
  `--condition`, ...). A PHYSICAL Holding is added by default; `--no-holding` skips it
- `--acknowledge-duplicates`, `--file PATH|-` (a JSON entry body used as the base, without
  `scan`), `--set FIELD=VALUE`
- `--dry-run` and `--idempotency-key KEY`: as for `catalog add`; a key is generated and printed to
  stderr when omitted, and a retry with the same key replays the stored result

When the code is already stored on another Release the server answers `POSSIBLE_DUPLICATE` (exit
5): the error lists the existing Release; rerun with `--release-id ID` to add a copy of it, or
with `--acknowledge-duplicates` for a genuinely different edition.

## Metadata, jobs and images (M4)

Provider metadata is a suggestion layer (api-contract section 11): nothing reaches the catalog
until a candidate is accepted. Providers are off until an admin enables them.

```bash
accessionctl metadata search "The Lantern Keeper" --type FILM --year 1993   # POST /metadata/search
accessionctl metadata candidate list --work-id WORK_ID --status OPEN
accessionctl metadata candidate get CANDIDATE_ID                           # per-field preview
accessionctl metadata candidate accept CANDIDATE_ID --field work.title --field work.original_year \
    --expected-work-revision 4
accessionctl metadata candidate decline CANDIDATE_ID
accessionctl works enrich WORK_ID --provider openlibrary --wait            # queue, then poll the job
accessionctl jobs get JOB_ID
accessionctl images upload cover.jpg --release-id RELEASE_ID --role COVER --primary
accessionctl images list --release-id RELEASE_ID
accessionctl images get IMAGE_ID                                           # GET /images/{id}
accessionctl images update IMAGE_ID --role BACK --no-primary --position 2  # PATCH /images/{id}
accessionctl images delete IMAGE_ID
```

- `accept` applies the named `--field`s and nothing else. Like an edit it needs the revision you
  read: `--expected-work-revision` for `work.*` fields, `--expected-release-revision` for
  `release.*` fields (a stale one exits 5). `--overwrite-confirmed` allows replacing a value a
  person entered or confirmed; `--work-id`/`--release-id` name the target of an unmatched candidate.
- `works enrich` prints the job id and returns at once; `--wait` polls `GET /jobs/{id}` every
  `--poll-interval` seconds (default 2) up to `--timeout` (default 120). A `FAILED` or `CANCELLED`
  job, or a timeout, exits 1 (the job keeps running on a timeout). When the Work already had an
  active lookup (`created: false`) queued by someone else whose job this credential cannot read,
  `--wait` exits 0 with a `note:` line (`--json`: `"job_readable": false` and `"note"`): their
  lookup stages candidates for the Work, so list them with `metadata candidate list --work-id`.
- `images upload` sends `multipart/form-data` (`file`, one of `work_id`/`release_id`/`holding_id`,
  `role`, `is_primary`, `position`, `replaces_image_id`); `images list` reads the owner's `images`
  summary (display order: the primary first, then `position`); `images get` shows one image and
  its variants. `images update` sends only the fields you give (`--role`, `--primary` or
  `--no-primary`, `--position` 0-999; at least one, else exit 2) as `PATCH /images/{id}`.
- Every write takes `--dry-run` and `--idempotency-key` (a key is generated and printed to stderr
  when omitted). Provider attribution is printed with candidate output; show it wherever you
  display provider data.

## Activity and people (M5)

Reading and viewing history belongs to a person. The token's grants decide whom you can see or
act for; everything else is invisible (lists leave them out, naming one gives
`403 PROFILE_FORBIDDEN`, exit 3).

```bash
accessionctl people list                       # who exists; can_act_for says whom you may log for
accessionctl activity log-read (WORK | --work ID) [--person ID] [--state COMPLETED|READING|WANT_TO_READ|PAUSED|DNF]
        [--started-on D] [--completed-on D] [--release ID] [--holding ID] [--complete-open | --alongside-open] [--dry-run]
accessionctl activity log-watch (WORK | --work ID) [--state COMPLETED|WATCHING|PLAN_TO_WATCH|STOPPED] ...
        # FILM / TV_SERIES; TV is series-level (never episodes); watching has no PAUSED
accessionctl activity list [--person ID] [--work ID] [--state S] [--current] [--completed-year Y]
        [--work-type T] [--sort=-started_on] [--limit N --offset N]
accessionctl activity show ID
accessionctl activity update ID [--state S] [--started-on D] [--completed-on D] [--release ID]
        [--holding ID] [--clear FIELD] (--if-match REV | --latest)
accessionctl activity set-state ID --state S [--completed-on D]   # reads the revision first
accessionctl activity summary [--person ID]    # current counts, completed this year
```

- `WORK` is a Work id, or a title/ISBN. A non-id is searched (books for `log-read`, films and TV
  for `log-watch`); zero matches exit 4, several list the candidates on stderr and exit 2 with
  nothing written. `--work ID` may be given instead of the `WORK` argument (exactly one of the
  two; both exit 2). `--started`/`--finished` are aliases of `--started-on`/`--completed-on`.
- **No date is ever sent unless you give it**: `log-read WORK` records a COMPLETED session with
  no dates. Dates are `YYYY-MM-DD`; a future date is `422 date_in_future` (exit 6).
- `--person` is optional when the token has a default person (else `422 person_required`).
- Writes carry an `Idempotency-Key` (printed to stderr, `--idempotency-key` to reuse) and honour
  `--dry-run`.
- If the person already has an open session on the Work, any `log-read` (whatever `--state`,
  the default COMPLETED included) exits 5 and names it (state, id, revision) without writing.
  Two ways on, both needing a terminal `--state` (`log-read`: COMPLETED or DID_NOT_FINISH;
  `log-watch`: COMPLETED or STOPPED) and excluding each other:
  - `--complete-open` finishes that session: it sends `complete_open: true` in the same POST
    and the server moves the open session to `--state`, changing only the dates and context you
    gave ("Session moved the open session."; with nothing open, a new session is logged). It is
    one request under one idempotency key, so re-running it with the same `--idempotency-key`
    replays the result and never logs a second session. A planned open session (WANT_TO_READ,
    PLAN_TO_WATCH) can only be completed: any other `--state` is refused
    (`invalid_state_transition`, exit 6) with a hint to use `--alongside-open`.
  - `--alongside-open` logs a separate (typically past) session and leaves the open one open and
    current (`alongside_open: true`).
- `activity update` follows the edit convention below: `--if-match REV` or `--latest`.
- `work show` prints an `activity:` block (one line per person you may view) when the token has
  `activity:read`.
- There is no single-person read route, so there is no `people show`.

## Proposals, review fallback and the change feed (M6)

A write that needs human review (exit 7, `REVIEW_REQUIRED`) can be filed as a proposal instead.

```sh
accessionctl proposal create --file PATH|-  [--dry-run] [--idempotency-key K]
accessionctl proposal list [--status PENDING|APPROVED|REJECTED|WITHDRAWN] [--mine] [--limit N] [--offset N]
accessionctl proposal show ID                    # status, reasons, per-operation diff, stale
accessionctl proposal withdraw ID [--expected-revision N] [--note TEXT] [--dry-run]
accessionctl changes [--cursor C] [--limit N] [--entity-type T[,T]] [--work-id ID] [--follow [--interval SECONDS]]
```

- **`--review-fallback proposal`** is accepted by every write on a reviewable route: `work`,
  `release` and `holding` `create`/`edit`, `identifier attach`/`delete`, `catalog add` and
  `scan add`. If the write needs review, the server files it and answers `202`; the CLI exits 0
  and prints the proposal id, status, reasons and review URL (`--json`: the `ProposalFiled`
  body). A write that does not need review is applied as usual. It combines with `--dry-run`.
- **Without the flag** a review-required write exits 7. The error text names both ways on:
  rerun with `--review-fallback proposal`, or save `details.proposal` (from `--json`) and run
  `proposal create --file FILE`. That file is exactly the `ProposalCreate` body; no editing needed.
- `proposal show` flags `STALE` (a target moved since filing) and prints each changed field as
  original / current / proposed. `proposal list --mine` shows only your own.
- `changes` prints one page and `next cursor: ...`; pass it back as `--cursor` to resume.
  `--follow` polls with the returned cursor every `--interval` seconds (default 5; no wait while
  `has_more`) until Ctrl-C, which exits 0 and prints the resume cursor to stderr. With `--json`
  it writes one event object per line (NDJSON) and nothing else on stdout. An unreadable cursor
  is `422 invalid_cursor`, exit 6. There is no approve command: tokens never hold
  `proposals:approve`.

## `accessionctl mcp`: stdio MCP bridge (M6)

For MCP clients that can only launch a command. `accessionctl mcp` is a stdio MCP server that
forwards every request to the server's `/mcp` with the configured token, so the client sees
exactly the server's tools, resources, schemas and errors, and the server enforces every rule.
It needs nothing but network access to the server (no database, data directory or Docker),
so run it under the agent's own unprivileged account.

```bash
export ACCESSION_URL=http://127.0.0.1:8080          # the server, not .../mcp
accessionctl mcp --token-file ~/.config/accession/token   # or ACCESSION_TOKEN in the env
```

- stdout carries the MCP protocol only; warnings and errors go to stderr, and `--verbose` logs
  one line per request (method and status; never headers, the token or arguments).
- If the first connection fails it prints the server's error and exits: 3 (token rejected),
  4 (`MCP_DISABLED`), 8 (server unreachable), 9 (rate limited).
- While running, a server-side refusal (for example a token revoked mid-session) is returned as
  a JSON-RPC error on that call: code `-32010`, `data.error` = the REST error object
  (`docs/api-contract.md` §10.2). Tool-level errors stay `is_error` tool results.
- Client configuration (Hermes, generic MCP JSON): `docs/deployment.md` §2b.

## Editing: `--if-match` is required

Concurrent updates must conflict, not overwrite. Every `edit` of a revisioned resource (work,
release, holding, location, provider) needs the revision you read:

```bash
REV=$(accessionctl work show "$ID" --json | jq .revision)
accessionctl work edit "$ID" --title "New title" --if-match "$REV"   # stale REV: exit 5
```

Without `--if-match` the command exits 2 and prints that hint; nothing is sent. `--latest` opts
into fetch-then-PATCH (it reads the current revision, then writes): it **overwrites concurrent
changes; prefer `--if-match`**. `--if-match` and `--latest` are mutually exclusive. `format edit`
is unchanged: media formats have no revision. `identifier attach/delete` take an optional
`--if-match` (an attach never overwrites anything).

## Exit codes

From `docs/api-contract.md` section 10, plus `1` for anything the contract does not cover.

| Code | Meaning |
|---|---|
| 0 | success |
| 1 | other error (unexpected response, e.g. 413/415, non-JSON success body) |
| 2 | usage error (bad flags, missing URL, unreadable or invalid input file) |
| 3 | auth: 401/403 except REVIEW_REQUIRED; also no or malformed token configured |
| 4 | not found (404) |
| 5 | conflict or precondition (409, 428) |
| 6 | validation (400, 422) |
| 7 | review required (403 REVIEW_REQUIRED) |
| 8 | server error (5xx) or server unreachable |
| 9 | rate limited (429; see `retry after` on stderr) |

On an error, stderr gets the contract error code, message, request ID and hint. With `--json`
stderr carries the full error body instead (including `details.proposal` for review required).

## Agent flow: dry-run, then add a second copy

The M1 gate scenario: an agent adds a second physical copy of a book that is already catalogued.

```bash
export ACCESSION_URL=https://catalog.example.lan
export ACCESSION_TOKEN=...   # catalog:read + catalog:write

accessionctl auth check --json            # confirm identity, sponsor and scopes

# find the Work and its Release
accessionctl search "lantern keeper" --type BOOK --json
accessionctl work show 5c1d... --json     # note the release id

cat > entry.json <<'JSON'
{
  "work":    {"mode": "existing", "work_id": "5c1d..."},
  "release": {"mode": "existing", "release_id": "a41e..."},
  "holding": {"ownership_kind": "PHYSICAL", "status": "OWNED", "condition": "FAIR",
              "notes": "Second copy, garage"}
}
JSON

KEY=2c0f6f0e-holding-add-001
# 1. dry run: expect created.holding=true and an ALREADY_OWNED warning; nothing is written
accessionctl catalog add --file entry.json --dry-run --idempotency-key "$KEY" --json

# 2. real write with the same key
accessionctl catalog add --file entry.json --idempotency-key "$KEY" --json

# 3. a retry after a timeout replays the stored 201: the same holding id, no third copy
accessionctl catalog add --file entry.json --idempotency-key "$KEY" --json
```

If the server answers `REVIEW_REQUIRED` (exit 7), a human must approve the change; the error
body's `details.proposal` is a ready-made proposal. Check `requires_review` in dry-run output
before writing.

## Development

```bash
uv run ruff check . && uv run ruff format --check . && uv run mypy accessionctl && uv run pytest -q
```

Layout: `config.py` (URL/token resolution), `client.py` (httpx transport, redaction, error
parsing), `operations.py` (one function per route), `render.py` (human output), `cli.py`
(argparse, exit codes), `catalog_commands.py` and `scan_commands.py`; the `accessionctl mcp` stdio
bridge is built on `client.py` and `operations.py` and registered in `cli.py`.

License: MIT.
