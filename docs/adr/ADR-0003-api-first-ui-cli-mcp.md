# ADR-0003: API-first; UI, CLI and MCP over one domain layer

Status: Accepted, 2026-11-07

## Context

Spec principle 1 requires human–agent parity. The web UI, `accessionctl` and MCP tools must apply
the same validation, permissions, review policy and audit. Plan §3.2 and §6.1 make the domain
service layer the only mutation boundary. Frontend/backend type drift is a known risk (spec §15).

## Decision

1. **Domain commands and queries are the only mutation path.** Examples are
   `CreateCatalogEntry`, `UpdateWork(expected_revision)` and `AddHolding`. Each command receives an
   actor context: kind, id, label, effective scopes, profile grants and request id. All writes go
   through these commands:
   - REST routes;
   - MCP tools;
   - jobs;
   - proposal approval;
   - `accession-admin`, except schema migrations, which run as raw SQL through Alembic.

   Routes never issue domain SQL.
2. **Mutation pipeline.** Each mutation runs as one `BEGIN IMMEDIATE` transaction (D11, D17), in
   this order:
   1. authenticate (resolve the actor);
   2. authorise (effective scopes and profile grants);
   3. look up the idempotency record (D17): a stored result with the same fingerprint is
      replayed as-is; the same key with a different fingerprint returns
      `409 IDEMPOTENCY_MISMATCH`;
   4. check the revision precondition (D5);
   5. enforce domain invariants: validate the command and **stage** its canonical writes inside
      a `SAVEPOINT`;
   6. evaluate `ReviewPolicy` (D19) on the validated command. If review is required, roll back to
      the savepoint (discarding the staged writes) and then either return
      `403 REVIEW_REQUIRED` with `details.proposal`, or, with `review_fallback=proposal`, file
      the proposal (proposal rows, its audit row and the idempotency record of the `202`) and
      commit;
   7. write audit rows (D25);
   8. update `search_index` (D10);
   9. insert the idempotency record;
   10. commit.

   Because invariants run before the review policy, a proposal is never filed for an invalid
   change, and a dry run reports invariant errors before it reports `requires_review`. A replay
   (step 3) stops the pipeline: it never re-evaluates the revision precondition or the review
   policy, and it never files a second proposal. Dry-run skips the idempotency lookup and insert
   and the audit rows, runs the other steps, and then rolls back (D18). The transaction never
   makes provider calls.
3. **REST is the public contract.**
   - It lives under `/api/v1` (D13).
   - Write schemas are Pydantic v2 with `extra="forbid"` (D15).
   - Errors use the envelope from D15.
   - Lists use offset pagination (D14).
   - Precondition, idempotency, dry-run and review-fallback semantics are specified in
     docs/api-contract.md.
4. **OpenAPI is generated from code.** `backend/openapi.json` is generated and checked in. From M1
   on, this snapshot is the machine-readable source of truth. CI fails if regenerating it changes
   the file. The frontend client and types are generated from it with `openapi-typescript` +
   `openapi-fetch` (D1). docs/api-contract.md must stay consistent with the snapshot.
5. **`accessionctl` is a thin REST client.** It uses stdlib `argparse` and `httpx` only, plus `mcp`
   for the bridge (D2). It never touches SQLite. It offers `--json`, stable exit codes and
   `--dry-run`.
6. **MCP tools are adapters.** They call the same domain services with the same actor resolution
   (ADR-0009). They return the same result DTOs inside MCP structured content, add `ui_url` deep
   links, and enforce a budget of ≤ 15 tools.
7. **Parity is tested.** A shared action table (plan §15.4) runs through REST, CLI and MCP. The
   tests compare DB state, audit rows and error codes, not just response text.

## Alternatives considered

| Alternative | Why rejected |
|---|---|
| UI-specific endpoints, agent API later | Agents would get a second, weaker validation path. Breaks parity and the M1 agent-first adjustment. |
| GraphQL | Weaker fit for typed command semantics such as idempotency, dry-run and If-Match. Its tooling does not match the OpenAPI → TS pipeline. |
| MCP tools calling REST over HTTP in-process | Adds a loopback hop and duplicates auth parsing. Calling services directly with the same actor resolution is simpler. Only the stdio bridge uses REST, because it runs out of process. |
| Hand-written OpenAPI / hand-maintained TS types | Drift risk. Two sources of truth. |
| Generic CRUD over ORM models | Exposes DB shape. Cannot express invariants, review policy or bundles. |

## Consequences

- Every feature ships a command handler, a DTO, a route and tests. MCP and CLI coverage are added
  in their milestones.
- Schema changes require the OpenAPI snapshot and generated client to be updated in the same PR
  (plan §17.2).
- Transaction scope is explicit, which makes it testable. The composite create
  (`POST /api/v1/catalog-entries`, D20) is reused by intake commit in M3/M4 instead of a second
  importer.
- Because the API is versioned, breaking changes require `/api/v2`. Additive fields are allowed in
  v1.

## Tests/evidence that would cause reconsideration

- A parity test showing an MCP or CLI path producing state or errors that differ from REST for the
  same command.
- Any discovered domain write that bypasses the service layer, such as a route doing raw ORM
  writes.
- OpenAPI generation unable to express a needed contract, such as discriminated unions (D20),
  closely enough for the generated TS client.

### Pipeline notes (review round 3)

- `ReviewPolicy` evaluates against the **pre-change state** (read before the staged writes, or
  passed in by the command), so reasons like `USER_CONFIRMED_FIELD_CHANGE` see the values being
  overwritten, not the staged ones.
- Staged steps (invariants, writes) must have **no filesystem side effects**; files (images,
  backups) are written only after the review decision, outside the SAVEPOINT, using the
  stage-then-commit pattern of ADR-0007.
- The `202` (proposal filed) path writes proposal rows, audit, the idempotency record and commits;
  it does not touch `search_index` (no canonical rows changed).
