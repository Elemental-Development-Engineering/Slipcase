# ADR-0001: Greenfield single container

Status: Accepted, 2026-11-07

## Context

Accession has to install on any Linux Docker host (amd64/arm64) for operators who may not be
developers (spec §2.1, §8.1, NFR "Deployment" and "Installability"). Existing open-source catalog
apps (Shelf, OpenShelf, DiscVault) helped shape the ideas. None of them implements the
Work → Release → Holding model, scoped agent access or setup-code bootstrapping, and merging their
architectures would bring in their storage and auth assumptions. Spec principle 9 ("one container,
one data volume, no required external services") and §16 set the baseline.

## Decision

1. **Greenfield repository.** We write a new, independent implementation. We may take ideas from
   other projects but transplant no code. Layout follows plan §4.1 (D1): backend package
   `accession`, Python ≥ 3.12, `uv` with a committed lock, Ruff, mypy `--strict`, pytest. Frontend
   is React 19 + Vite + TypeScript strict + Tailwind v4 + shadcn/ui, built with pnpm.
2. **One runtime application container.** It runs one Uvicorn process with one worker (D11). That
   process serves:
   - the compiled React SPA as static files (no Node server at runtime);
   - REST `/api/v1`;
   - the optional MCP mount `/mcp` (ADR-0009);
   - the in-process durable job runner (plan §3.4).
3. **One persistent volume**, `/data`, on local disk. An optional `/backups` volume may sit on a
   NAS. No Redis, Celery, external DB or search service.
4. **TLS** comes from an existing proxy, Tailscale Serve or built-in Uvicorn TLS with
   operator-supplied files (D29, ADR-0008). None of these is a second application container.
5. **Multi-stage Dockerfile:** a Node build stage, then a `python:3.12-slim` runtime that installs
   from the lock with `uv sync --frozen --no-dev`.
6. **Clients are not servers.** `accessionctl` (including its stdio MCP bridge) runs on the agent's
   host as a REST client (D2, ADR-0011). `accession-admin` runs inside the container and only the
   operator uses it.

## Alternatives considered

| Alternative | Why rejected |
|---|---|
| Fork an existing catalog app | Its model conflates edition and copy, and it has no agent or audit layer. Retrofitting would cost more than starting fresh. |
| Separate frontend (Node/Next) container | Adds a second runtime and a second image. SSR brings nothing for a LAN app. |
| Postgres + app containers (compose stack) | Violates "one container, one volume". Heavier backups and more operator burden at household scale (ADR-0004). |
| Separate worker container for jobs | Needs a broker or shared DB coordination. Household job volume is tiny (plan §3.4). |
| Multiple Uvicorn workers | Several job runners would compete, and SQLite would see more writer contention (D11). |

## Consequences

- Install is pull image → mount `/data` → read setup code → log in (ADR-0010).
- The app scales vertically only. Horizontal scaling would need a deliberate redesign of job
  leasing and the database (plan §13.5).
- A crash in any subsystem restarts all of them together. The `restart: unless-stopped` setting and
  durable jobs cover this.
- The image must carry native dependencies (Pillow, a HEIC decoder, SQLite FTS5) for both
  architectures.
  - Spike M0-10 proved both builds work: `pillow-heif 1.8.1`, WebP and SQLite 3.46.1 with FTS5
    are all present. M4 replaced `pillow-heif` with the decode-only `pi-heif` (no GPL encoder;
    ADR-0007), which publishes cp312 wheels for both architectures.
  - The image is ≈ 606 MB uncompressed. Size reduction is an M8 task, not a blocker.
- The SPA, the API and the MCP endpoint share one origin. This makes CSP and host allowlisting
  simple (docs/security.md).

## Tests/evidence that would cause reconsideration

- Idle memory well above the ~300 MB target on the reference hardware or an arm64 SBC (M8-06), if
  it is attributable to co-locating subsystems.
- Job work (thumbnails, provider fetches) measurably degrading interactive latency beyond the
  500 ms search target, with no fix available inside one process.
- A real requirement for multi-instance or high-availability deployment.
- The multi-arch build or the arbitrary-UID install smoke test (M1-01) failing repeatedly on a
  native dependency that has no pure-Python fallback.
