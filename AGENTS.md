# Slipcase repository instructions

## Project overview and layout

Slipcase is a self-hosted household catalog for owned physical and digital books, films, and TV series, with per-person reading and viewing history.

| Path | Responsibility |
| --- | --- |
| `backend/slipcase/` | Python service, REST and MCP adapters, domain logic, jobs, and admin CLI |
| `frontend/` | React and TypeScript web app |
| `clients/slipcasectl/` | REST CLI and stdio MCP bridge |
| `clients/agent-skill/slipcase/` | Runtime household catalog agent skill |
| `ops/slipcase/` | Rust `slipcase` host CLI for Docker Compose operations |
| `docs/` | Specifications, API contract, ADRs, operator and agent guides |
| `scripts/` | Build, release, and verification tooling |

`AGENTS.md` governs coding agents modifying this repository. `docs/agent-guide.md` and `clients/agent-skill/slipcase/SKILL.md` govern runtime agents using a household catalog through `/mcp` or `slipcasectl`. Use `CONTRIBUTING.md` and `docs/README.md` to find the relevant design and contribution rules.

## Core domain invariants

- Preserve `Work → Release → Holding`. A Work is the creative title, a Release is a published edition or package, and a Holding is one owned copy or entitlement. Barcodes are lookup identifiers and must never serve as primary keys. Reading and viewing history belongs to a person and a Work, independent of ownership.
- Never fabricate editions, disc pressings, TV season completeness, or reading or watching dates. Preserve uncertainty and send uncertain catalog changes through the proposal workflow.
- Every canonical write must go through `slipcase.services.pipeline.Pipeline` while holding `MaintenanceGate`. This applies to REST, MCP, CLI, jobs, proposals, and the admin CLI. Never use raw `db.write()` to bypass the pipeline or gate for canonical, image, or variant state.
- Preserve a single app process with SQLite WAL and FTS5. Serve the web app, REST, and MCP on one HTTP port (`PORT=8080` by default) behind a reverse proxy or Tailscale Serve that terminates HTTPS. Operator-provided `TLS_CERT_FILE` and `TLS_KEY_FILE` can enable HTTPS on that same port.
- Require atomic generation-directory restore so the database and images switch together.

## Mandatory explicit state machines

- Model every stateful backend entity and multi-step workflow with a typed `StrEnum`, an explicit `Mapping[State, frozenset[State]]` transition table, and one transition enforcer. Persisted states require matching database `CHECK` constraints. Test every valid and invalid source-to-target transition.
- Model every stateful frontend async or UI flow with a TypeScript discriminated union and `useReducer` or a pure transition function. This includes camera scanning, intake and add submissions, photo upload queues, AI assist, dialogs and wizards, and enrichment. Never encode the workflow with sibling flags such as `loading`, `error`, `duplicates`, or `busy`, or with unguarded `useEffect` chains.
- Give each state one meaning. An unreadable file must never be reported as `"started"`.

## Security and homelab safety

- Never use `dangerouslySetInnerHTML`, `innerHTML`, `eval`, or unvalidated `href` schemes. Validate externally supplied link schemes on both the backend and frontend, allowing only `http:` and `https:`.
- Keep third-party CDN URLs out of built frontend assets. `pnpm check:assets` in `frontend/` checks the build output.
- Bound expensive operations with the Argon2id semaphore, image decode limiter, and upload spool cap. Throttle before password verification and enforce the spool cap before reading multipart bodies.
- Route all server-side outbound HTTP, including provider and AI requests, through `OutboundClient`. Preserve DNS-pinned SSRF protection, streaming decompression caps, and real total deadlines.
- Never trust client-supplied `X-Forwarded-Host` blindly. Validate `X-Forwarded-For` entries as IP addresses. Enforce strict size limits while streaming archive extraction and use `PRAGMA trusted_schema = OFF` for untrusted SQLite databases.
- Never interpolate untrusted input into shell commands, trust an unprivileged user's `PATH`, or add `curl | sh` for unverified third-party scripts.
- Keep secrets out of logs, database audit rows, idempotency records, and backups. Preserve the `slp_` token prefix. Write secret files atomically with mode `0600`, using `O_NOFOLLOW` and `O_CLOEXEC` when opening them.

## Testing, schema drift, and verification

Run these commands from the repository root.

| Command | Purpose |
| --- | --- |
| `make lint` | Lint and type-check the backend, frontend, REST CLI, Rust host CLI, and shell scripts |
| `make test` | Run backend, frontend, REST CLI, Rust host CLI, and script tests |
| `make test-backend` | Run backend tests |
| `make test-frontend` | Run frontend tests |
| `make test-cli` | Run REST CLI tests |
| `make lint-rust` | Check Rust formatting and run Clippy |
| `make test-rust` | Run host CLI tests |
| `make build-host-cli` | Build the release-mode host CLI for the current platform |
| `make api-schema` | Regenerate REST OpenAPI, frontend API types, and MCP tool schemas |
| `make api-schema-check` | Check generated API artifacts for drift |
| `make check-assets` | Build the frontend and check for third-party resource URLs |

- Keep `backend/openapi.json`, `docs/agent-tools.json`, and `frontend/src/lib/api/schema.d.ts` in lockstep with the implemented API schemas. Regenerate and review all three whenever API schemas change.
- Organize tests by domain or feature. Never create milestone-numbered files such as `test_m2_*`, `test_restore_contract_4.py`, or `fixtures-m5.ts`.

## Git and contribution hygiene

- Never add `Co-Authored-By` trailers to commit messages.
- Keep working trees clean. Never commit `.claude/`, `.dev-data/`, local databases, or secrets.
- Verify changes to links under `docs/` with `cd backend && uv run pytest tests/unit/test_doc_links.py -q` before handing off.
