# M2 review record — "Complete ownership model and searchable catalog"

Branch `m2-catalog-core`; reviewed as `git diff mvp...HEAD`. Severities: P0 data loss /
security bypass / broken gate; P1 spec/plan/contract violation; P2 real bug or missing required
test; P3 nit.

## Integration findings (before review, found by the integrator)

| ID | Finding | Disposition |
|---|---|---|
| I-01 | Waves 2A and 2B both shipped `GET /works` and overlapping list/search helpers in `services/catalog/views.py` | Merge dfd7037: 2B owns `GET /works` and `GET /search` (`api/v1/search.py`); dead M1 helpers deleted from `views.py`; `PENDING_M2_KEYS` emptied |
| I-02 | The MCP branch (M2-12) predated 2A: it called detail views from their old module and relaxed output schemas for keys 2A now emits | f47d5a2: MCP uses `services/catalog/detail.py`; `PENDING_FIELDS` relaxation removed (schemas strict) |
| I-03 | `accessionctl` edits auto-fetched the revision when `--if-match` was omitted (last-writer-wins, violates M2-09) | 722e8c2: `--if-match` required; `--latest` is the explicit opt-in; exit 2 with a hint otherwise |
| I-04 | Frontend used hand-written M2 types | 12f6df8: types derived from `openapi.json`; editor-visible Places page (`catalog:write`); add-flow series |
| I-05 | Search validation message left `{item!r}` literal (Pydantic only substitutes `{key}`) | 1f4c900 + regression test |
| I-06 | M1 gate demo added a VERIFIED release with no format (now rejected by INV-08) | ffecce4: demo release carries a PAPERBACK format |

Real-backend smoke runs (frontend via the Vite proxy; CLI live suite incl. the M2 scenario)
passed before review.

## Round 1 (base `mvp`, head `f47d5a2`): 0 P0, 0 P1, 3 P2, 6 P3

| ID | Sev | Finding | Disposition |
|---|---|---|---|
| R1-01 | P2 | PATCH re-sending unchanged `creators`/`formats` without optional nullable keys bumped the revision and wrote an audit row (`exclude_unset` trimmed nested items) | Fixed 33d6a25: whole-set child items dumped with defaults before comparing; no-op + real-change tests |
| R1-02 | P2 | `formats_incompatible_with_holdings` counted retired holdings while telling the user to "retire" them | Fixed 33d6a25: keep counting every Holding (INV-05 is status-agnostic; INV-07 lets status move back to OWNED), message and api-contract §8.13 now say "move to a matching release or change ownership kind"; test proves the suggested fix works |
| R1-03 | P2 | Read-only users saw working write controls on Location/Provider/Holding/Release/Work pages, identifiers panel, add-copy and `/add` | Fixed 3ca8d86: all write controls gated on `canWriteCatalog`; `/add` behind `RequireCatalogWrite`; `tests/readonly.test.tsx` |
| R1-04 | P3 | Clearing season coverage with `[]` failed when `all_seasons_known` was stored true | Fixed 33d6a25: a kept `all_seasons_known` resets to false when coverage is cleared; contract note; test |
| R1-05 | P3 | A typed add-on was silently dropped when a different `addon` field was sent | Fixed 33d6a25: 422 `addon_conflict`; tests for conflict and matching/single cases |
| R1-06 | P3 | Holding form hints pointed to Settings for locations/providers | Fixed 3ca8d86: "Add one under Places" link, editors only |
| R1-07 | P3 | Places lists stopped silently at 200 rows | Fixed 3ca8d86: "Showing N of TOTAL" (paging deferred) |
| R1-08 | P3 | Library dropped `year_from`/`year_to`/`missing`; no "move copy to another release" control | Fixed 3ca8d86: URL round-trip + controls; Holding edit form moves a copy between the Work's releases |
| R1-09 | P3 | `make seed-demo` still said "not implemented until M2" | Fixed 33d6a25: loads the fictional fixture into the dev DB; refuses a non-empty DB |

Checked and found fine in round 1 (summary): MCP surface is exactly five read-only tools + two
resources, bearer-only, off by default, no scope bypass via resources, Host/Origin enforced;
every M2 route uses `Reader`/`Writer`; If-Match 428/409, idempotency replay/mismatch, dry-run
rollback, audit and FTS refresh on every new write; search semantics identical over REST and
MCP; migration 0002 round trip from a populated DB-001 (byte-identical holdings, FK/integrity
clean, transactional); INV-08/INV-13/identifier rules; CLI exit codes; frontend If-Match and
conflict handling.

## Round 2 (fix diff `f47d5a2..5a91316` + round-1 items): 0 P0, 0 P1, 0 P2, 4 P3 — **mergeable**

All nine round-1 items verified fixed. R1-01 probed across creators, series, formats and
contents (no-ops do not bump; reorder/quantity/role_detail/content_role changes do; dry-run and
replay correct). R1-02 decision judged sound. R1-03: `readonly.test.tsx` run against the
pre-fix components fails 7 of 13. R1-05: no false positives across UPC-A/E, EAN-8/13, GTIN-14,
ISBN-10 and grouped inputs.

| ID | Sev | Finding | Disposition |
|---|---|---|---|
| R2-01 | P3 | `addon_conflict` missing from api-contract field codes and the `addon` rule | Fixed (merge-prep commit): both rows updated |
| R2-02 | P3 | After `make seed-demo` nobody can sign in (fixture users have no password; setup wizard gone) | Fixed: seed-demo prints the `accession-admin create-admin` next step |
| R2-03 | P3 | Empty-library "Add your first title" link shown to viewers | Fixed: gated on `canWriteCatalog` |
| R2-04 | P3 | No tests for "Move to another release", the Places hint link and the truncation note; stale "Retire or move" text in a mocked message | Mock text fixed; the three UI tests carried to M3 (added with the M3-05 intake UI tests) |

Test results at round 2: backend 1179 passed, frontend 82, CLI 155 (+5 live, run separately
against a real server); `make ci` green (lint, tests, OpenAPI drift, licenses/notices, audit,
image build, install smoke, Trivy, gate demo).

Not verified here: the reference Hermes agent (M2-12 Verify) — V-04 in
`docs/verification-pending.md`, run at the first garage-agent install (M8-12).
