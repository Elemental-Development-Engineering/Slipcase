# Contributing to Accession

Thanks for your interest! The repository opens to the public with v1.0
(see [docs/release.md](docs/release.md)); until then it is private. The documentation index is
[docs/README.md](docs/README.md).

## License of contributions

Accession is MIT-licensed. Contributions are accepted under the same license
(inbound = outbound); there is no CLA. By submitting a change you confirm you have the right to
license it under MIT.

## Ground rules

- Read `docs/spec.md`, `docs/implementation-plan.md` and the relevant `docs/adr/` first.
- All mutations go through the domain service layer (permissions, audit, idempotency, revisions).
  Routes, CLI, MCP and jobs are adapters.
- Never invent metadata: no fabricated editions, UPC→disc mappings or season coverage.
- Tests accompany every change (positive, negative, edge). CI never depends on live providers or AI.
- No secrets, real user media or production databases in the repository.

## Workflow

- One milestone ticket (or a small group) per short-lived branch/PR, referencing ticket IDs
  (e.g. `M2-04`).
- PR description: task IDs, behavior summary, tests run (actual commands and results), API or
  migration impact, UI screenshots, threat/privacy impact where relevant, rollback note.
- `make lint` and `make test` must pass locally (`make help` lists every target; `make ci` is
  everything the CI workflow runs).

## Versioning and releases

- Semantic versioning. Pre-1.0 minor versions may change APIs; the REST API is versioned
  separately under `/api/v1`.
- Images: `ghcr.io/elemental-development-engineering/accession:<x.y.z>` plus `x.y` and `x`
  tags. Documentation never uses `latest`.
- Each release updates `CHANGELOG.md` and regenerates `THIRD_PARTY_NOTICES.md`.
