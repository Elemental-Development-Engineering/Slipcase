# M5 review record — "Reading and basic viewing history"

Branch `m5-activity`; reviewed as `git diff mvp...HEAD`. Severities: P0 data loss / security or
privacy bypass / broken gate; P1 spec/plan/contract violation; P2 real bug or missing required
test; P3 nit.

## Integration notes (before review)

| ID | Note | Disposition |
|---|---|---|
| I-01 | Wave 1 (backend + contract §12, decisions A1–A23) first; wave 2 frontend and CLI in parallel against the generated types | Merged without conflicts |
| I-02 | Agent skill intro still said read-only (M2) after the CLI gained activity writes | Fixed 02cec3d |
| I-03 | The new activity e2e found that Sign out never signed out (pre-existing since M1: clearing the query cache orphaned the signed-in user record) | Fixed 86e62bd with a regression test |
| I-04 | Adding Activity to the nav would overflow at 320 px | Places, Settings and Account moved into a "More" menu; labels from `md` |

`make ci` before review (07054fd): green — backend 1692, frontend 227, CLI 280 (+6 live), e2e 18,
image build, smoke, Trivy, scripted M1 gate.

## Round 1 (base `mvp`, head `07054fd`): 0 P0, 1 P1, 3 P2, 5 P3

No privacy or authorization bypass found (session/person/list/summary/Work detail/search/MCP/
idempotency/admin/password paths checked); the scripted gate covers every clause.

| ID | Sev | Finding | Disposition |
|---|---|---|---|
| R1-01 | P1 | A terminal-state create skipped the open-session check: `log-read` (default COMPLETED) made a duplicate and left the open session hidden; `--complete-open` could never fire; docs said 409 | Fixed a0337f0: any create while an open session exists is 409 unless `alongside_open: true` (terminal only, else 422); an open session always counts as current (INV-18, one ordering in `current_order_sql`); CLI `--complete-open`/`--alongside-open`; UI offers finish-the-open-one or log-a-separate-past-one |
| R1-02 | P2 | Contract/plan show `log-read --work <id>`; CLI only takes WORK positionally | Fixed 7ff9ad4: `--work ID` or positional, exactly one |
| R1-03 | P2 | Hermes skill allowlist, agent guide and V-04 omit `catalog_query_activity`; no V-item for the M5 part of scenario 10 | Fixed f382a08: six tools in SKILL allowlist, agent guide and V-04; new V-13 for scenario 10; test pins allowlists to `TOOL_NAMES` |
| R1-04 | P2 | Search activity filter's grant check is route-only (INV-34 asks for the service too) | Fixed 04020f7: search service checks scope and grant itself |
| R1-05 | P3 | CLI `WATCH_STATES` includes PAUSED | Fixed ac7d171 |
| R1-06 | P3 | Write-only token reads session data via 409 details / PATCH bodies | Fixed b608cb0: decision A24 (read-your-writes for edit-granted people only) pinned by a test |
| R1-07 | P3 | Holding 422 lists every person's session ids to a catalog editor | Fixed f9ab8f0: details carry only holding and release ids |
| R1-08 | P3 | Retired granted profiles unreachable in the UI | Fixed 94f9150: inactive granted people offered read-only, labelled |
| R1-09 | P3 | No API-level concurrency test for one open session | Fixed 7387d31: 6 concurrent POSTs → one 201, rest 409, one row, one audit |

`make ci` after round-1 fixes (7437366): green — backend 1699, frontend 231, CLI 296 (+6 live),
e2e 18, image build, smoke, Trivy, scripted M1 gate.

## Round 2 (fix diff `07054fd..219a971`): 0 P0, 0 P1, 0 P2, 3 P3

All nine round-1 items verified fixed (R1-01, R1-04, R1-07 by revert-and-rerun; probes: explicit
`alongside_open: false` = omitted → 409, non-bool → 422, dry run validates fully, an alongside past
session is not current, `activity_state=COMPLETED` search doesn't match while a session is open).
R1-08 partial (R2-01). Docs consistent with code.

| ID | Sev | Finding | Disposition |
|---|---|---|---|
| R2-01 | P3 | Inactive person's sessions report `can_edit: true`; Work detail/session page show actions that always fail | Fixed 48b80da: `can_edit` false for inactive people; `is_active` on Work detail activity entries, labelled "(inactive)" |
| R2-02 | P3 | "End the open session" / `--complete-open` attempt illegal moves (e.g. WANT_TO_READ→DNF) | Fixed adc35e3: UI and `--complete-open` only take a legal move from the 409's `details.state` (otherwise log a separate past one) |
| R2-03 | P3 | CLI 409 text suggests pausing (doesn't clear the conflict); README lists STOPPED for books | Fixed 94c32fa: "finish or end it" per Work type in CLI, server hint, contract and UI; README terminal states corrected |

Round 2 left no P0–P2, so per the plan no further review round; the P3 fixes are covered by tests
and `make ci` (da6cebd): green — backend 1699, frontend 233, CLI 298 (+6 live), e2e 18, image
build, smoke, Trivy, scripted M1 gate. **M5 closed.**

Not verified here: Hermes reading a scoped person's finished books and logging a read over MCP/CLI
(V-13, with V-04), run at the first `garage-agent` install (M8-12).
