# M6 review record — "Full agent-facing service and human review"

Branch `m6-agent-service`; reviewed as `git diff mvp...HEAD`. Severities: P0 data loss / security or
privacy bypass / broken gate; P1 spec/plan/contract violation; P2 real bug or missing required
test; P3 nit.

## Integration notes (before review)

| ID | Note | Disposition |
|---|---|---|
| I-01 | Wave 1 in parallel: proposals/review policy/review REST/change feed (contract §13, P1–P19); MCP hardening + stdio bridge; agent administration (rotate, snippets, audit) | Merged 63d3f97; conflicts were unions (route registry, contract tests, §7 rows) |
| I-02 | Rotation (wave 1-C) predated `agent_tokens.rotated_at` (DB-006, wave 1-A) | Fixed in the merge: rotate sets it; test asserts it |
| I-03 | Intake commit now documents `202 ProposalFiled`, widening the generated success type | Fixed in the merge (intake.ts): client types the 200 body (humans are never reviewed, P18) |
| I-04 | Agent image delete/replace went unreviewed (images are not proposable, P3), contrary to security.md | Fixed cb18c10: `DESTRUCTIVE_OPERATION` → `403 REVIEW_REQUIRED`, `details.proposal: null`, also with review_fallback; uploads stay direct; §13.2 and security.md updated |
| I-05 | M6 policy diverted the M1 gate demo's agent copy add (no evidence) | Fixed d7a8e37: the Release stores an ISBN and the agent sends it as evidence; the demo also checks that the add without evidence needs review |
| I-06 | P4 (proposals:write stands in for catalog:write when the sponsor holds it) narrows ADR-0006 §6 | Recorded in contract §13.1 P4 and ADR-0006; for the reviewer to judge |
| I-07 | Wave 2: MCP read/write tools (15 tools, ADR-0009 maximum; `catalog_record_reading`/`_viewing`), review UI, CLI proposal/changes/`--review-fallback` | Merged without conflicts |
| I-08 | **Open:** CLI `activity log-read --complete-open` with a fixed `--idempotency-key` logs a duplicate on retry after the PATCH succeeded (the POST's 409 is not stored). The MCP tool avoids it with a server-side derived-key lookup | Fixed as R1-03 |
| I-09 | Wave 3: agent guide/skill rewritten for M6, `docs/agent-tools.json` published from `tools/list` with a drift check, sample tasks; M6-09 scenario test (`test_m6_gate.py`, 4 tests, no xfails) and V-14 Hermes recipe | Merged; `deployment.md` Hermes allowlists now point to the scope-filtered snippet |
| I-10 | **Scenario 18 run** (fresh Haiku agent, given only the guide, skill, tool schemas and the tasks without the answer key): 7/8 pass, task 5 partial (left out the photo id: the docs did not say how an image id is obtained). Its doc feedback: `review_fallback` on activity tools, which key to reuse with `complete_open`, image ids as evidence, client-side allowlist | Guide and task 5 clarified (see below); the answer key wrongly expected a catalog-copied UPC as evidence, fixed |
| I-11 | M6-09 note for the reviewer: the scenario's DVD-only query returns no films with its fixture (the positive case is the M2 gate test) | Open, P3 at most |

`make ci` before wave 3 (41c0db7): green — backend 1821, frontend 264, CLI 346 (+6 live), e2e 22,
image build, smoke, Trivy, scripted M1 gate.

`make ci` before review (b8c892e): green — backend 1828, frontend 264, CLI 346 (+6 live), e2e 22,
image build, smoke, Trivy, scripted M1 gate.

## Round 1 (base `mvp`, head `b8c892e`; two reviewers: backend core / agent surfaces): 1 P0, 1 P1, 3 P2, 12 P3

No authorization bypass, scope laundering, non-atomic approval or rollback leak found; the closed
command set, P4 sponsor bound, P9/P10, feed visibility, MCP transport and REST/MCP parity checked.

| ID | Sev | Finding | Disposition |
|---|---|---|---|
| R1-01 | P0 | MCP `complete_open` PATCHes the create arguments verbatim, so an agent's `null` ("not given") clears a person's recorded `started_on`/`release_id` on the open session (reproduced) || Fixed c42d729: REST `POST /activity-sessions` takes `complete_open` (A25): one command, one idempotency record, applies only given fields (null = not given); MCP passes it through (derived-key PATCH removed); regression test |
| R1-02 | P1 | A multi-operation proposal touching one entity twice records later bases after the earlier staged writes: listed `stale: true` at filing, a phantom human edit in the diff, and the UI's modify-and-approve path always 409s (reproduced) || Fixed c69f755: each base recorded once at its pre-proposal revision; bases checked up front; `stale` and diff `original` from the pre-proposal state; UI re-sends `expected + (current − base)`; tests approve as-is and modified |
| R1-03 | P2 | CLI `log-read --complete-open` retried with the same key logs a second session (= I-08; reproduced) || Fixed 3776ca9: CLI `--complete-open` is one POST with `complete_open: true`; retry replays; live and mocked tests |
| R1-04 | P2 | Review UI approves a stale create (moved non-target base: e.g. the Release a Holding goes on) in one click without showing what moved; modify-and-approve recomputes bases || Fixed 09706ef: `ProposalView.moved_bases`; UI shows each moved record (rev X → Y, link) and requires an acknowledgement; approve body `acknowledged_base_revisions` checked on both paths (409 if it moved again) |
| R1-05 | P2 | `changes --follow` exits on the first 5xx/429/network error and loses its cursor; no backoff during catch-up || Fixed 955d881: retries 5xx/429/network with capped backoff and `Retry-After`; always prints the last cursor; 0.2 s pacing while `has_more` |
| R1-06 | P3 | `/review/:id` needs `proposals:approve`; a `proposals:write`-only human cannot open or withdraw their own proposal (P10) || Fixed 623d003: `/review/:id` open to the submitter (server 404 and `can_withdraw` decide); queue stays reviewer-only |
| R1-07 | P3 | A conflict choice survives a refetch that brings a newer value for the same field || Fixed f104424: decision panel keyed on proposal revision + hash of target/base revisions and current values |
| R1-08 | P3 | Docs: deployment.md "these six" (it is seven); guide §7 and task 5 say `review_fallback` exists only on holding/entry tools (all six write tools accept it) || Fixed 0c9d23b |
| R1-09 | P3 | Snippet allowlist uses token scopes, not effective (token ∩ sponsor); empty `include: []` || Fixed 4006dd1: effective scopes for active tokens (stated scopes as fallback otherwise); empty list omits `tools:` |
| R1-10 | P3 | V-14 step 4 invites a third proposal, breaking steps 7 and 10 || Fixed 965b20c |
| R1-11 | P3 | Gate "DVD-only films" asserts `total == 0` (no positive case); bridge `--verbose` logs two lines per request || Fixed dde2e87 (positive DVD-only film and a DVD+Blu-ray negative) and 4369f3e (`httpx` logger raised) |
| R1-12 | P3 | Oversized change-feed cursor → 500 || Fixed 6f3e399: cursor bounded below 2**63, else 422 `invalid_cursor` |
| R1-13 | P3 | Feed `entity_type` filter accepts `settings`/`setup` but stored type is `app_setting` (422) || Fixed 6f3e399, 256bf6e: `app_setting`, no `settings`/`setup`; fixture uses a real settings PATCH |
| R1-14 | P3 | No DB-006 CHECK-constraint tests || Fixed 24b6f0a: `test_migration_db006.py` (6 tests) |
| R1-15 | P3 | Modify-and-approve skips base checks for creates (design note; with R1-04) || Fixed with R1-04 (09706ef) |
| R1-16 | P3 | Approve/reject of an already-decided own proposal says SELF_APPROVAL_FORBIDDEN, not PROPOSAL_NOT_PENDING; revoke idempotency label still `{token_id}`; domain-model §4.6 nullability and `SetSeasonCoverage` example || Fixed 817ded5 (PROPOSAL_NOT_PENDING first; domain-model §4.6) and 495ce92 (revoke label `{id}`) |

`make ci` after round-1 fixes (ddd1c8c): green — backend 1848, frontend 271, CLI 353 (+6 live),
e2e 22, image build, smoke, Trivy, scripted M1 gate.

## Round 2 (fix diff `b8c892e..fbec94b`): 0 P0, 0 P1, 1 P2, 6 P3

All 16 round-1 findings verified closed (each failure scenario re-run against the fixed code).

| ID | Sev | Finding | Disposition |
|---|---|---|---|
| R2-01 | P2 | UI rebase `expected + (current − base)` assumes every earlier operation on the target still runs and bumps the revision; when a person already made op 1's change, or the reviewer keeps every field of op 1, op 2 is sent one revision too high and 409s on every retry (reproduced) || Fixed d8e5969, 3633efd: no-op fields/ops dropped; each kept op on a target gets a running revision (current, +1 per earlier kept op); backend bumps once per applied update and never for a no-change one (checked); P8 reworded; model, integration and e2e tests. Residual P3: an UpdateWork type change also bumps its Releases, which the per-target count does not see |
| R2-02 | P3 | Change-feed cursor with a non-ASCII digit (`²`) → 500 || Fixed 39cc5d2: `[0-9]{1,19}` and `ValueError` → `invalid_cursor` |
| R2-03 | P3 | `changes --follow`: `Retry-After: 0`/negative spins, `nan` crashes, a request-build error retries forever || Fixed 4d4eea6: `Retry-After` clamped to [base, cap], non-finite falls back; `ApiError.sent` distinguishes unbuilt requests (not retried) |
| R2-04 | P3 | Empty-allowlist snippet comment is cut off mid-sentence || Fixed 235dc7d |
| R2-05 | P3 | Effective-scopes snippet test would pass with the old code (sponsor never demoted) || Fixed 1b573e2: sponsor demoted; test fails with stated scopes (checked) |
| R2-06 | P3 | A moved base that was deleted shows the acknowledgement but approval always 409s; conflict radios render when `can_decide` is false || Fixed a6c6ada |

`make ci` after round-2 fixes (71bff5a): green — backend 1850, frontend 279, CLI 367 (+6 live),
e2e 23, image build, smoke, Trivy, scripted M1 gate.

## Round 3 (fix diff `251046d..3c7f042`): 0 P0, 0 P1, 2 P2, 2 P3

R2-02 … R2-06 verified closed. R2-01 closed for updates on distinct fields, open as R3-01/R3-02.

| ID | Sev | Finding | Disposition |
|---|---|---|---|
| R3-01 | P2 | UI drop rule compares each op with the pre-proposal value, not the value earlier kept ops leave: `[notes="Temp", notes=null]` silently drops op 2 (release ends "Temp"); `[title=S, title=S, description=d]` on a moved Work counts the no-op op 2 and op 3 409s on every retry (reproduced against the real backend) || Fixed 922e2f0, f847632 (user chose the server-side design): approve takes `resolutions` (per op/field: proposed, current, edited; or skip) and `seen_revisions` (naming a moved base is the acknowledgement); the server applies the filed ops in order against live values and revisions, skipping no-ops; client revision arithmetic and the `operations`/`acknowledged_base_revisions` inputs removed; P5/P8/§13.3/§13.5 rewritten |
| R3-02 | P2 | AttachIdentifier already made by a person: the view's `current` is always null, so the UI counts it and the next op on the owner is sent one revision high → 409 loop (reproduced) || Fixed 922e2f0: an attach already on the owner (or a delete already gone) is skipped at approval and recorded (`ALREADY_ATTACHED`/`ALREADY_DELETED`); view flag `already_applied` (display only) |
| R3-03 | P3 | Self-submitting admin with a deleted base is told "reject" but only Withdraw is shown || Fixed ef6c3c8 |
| R3-04 | P3 | `ui_rebased_body` in the backend test copies the UI algorithm (and drops empty-payload DeleteIdentifier where the UI keeps it) || Fixed 922e2f0: `ui_rebased_body` replaced by tests of the new approve API |

`make ci` after round-3 fixes (1fa652f): green — backend 1860, frontend 281, CLI 367 (+6 live),
e2e 23, image build, smoke, Trivy, scripted M1 gate.

## Round 4 (fix diff `9c20fca..a9a9042`; the user chose a focused round 4 with the server-side design): 0 P0, 0 P1, 1 P2, 4 P3

R3-01 … R3-04 verified closed (round-3 repros re-run against the new model and API).

| ID | Sev | Finding | Disposition |
|---|---|---|---|
| R4-01 | P2 | The UI sends every base in `seen_revisions` but the cap was 100, and a proposal can rely on up to 20 × 52 records: such a proposal could never be approved (reproduced with 120) | Fixed: the UI (and the test helper) name only moved bases (an unmoved one is checked at its filed revision anyway); cap derived as `MAX_OPERATIONS × (MAX_CONTENTS + 2)` = 1040; §13.5 updated; test files 3 box sets of 40 Works, a person edits all 120, approval with 100 is 409 and with all 120 is 200 |
| R4-02 | P3 | An agent's no-change update shows "Already done by a person" | Fixed: the hint says "Already in the record" (approving it records `NO_CHANGE`) |
| R4-03 | P3 | Revert test cases `as-filed`/`skip-1` would pass if nothing ran | Fixed: each case also asserts the revision bumps (2/1/2/0) |
| R4-04 | P3 | Stale "modify-and-approve" wording in the catalog fixture and a ReviewPage comment | Fixed |
| R4-05 | P3 | `NO_CHANGE`/`ALREADY_DELETED` skips are decided before the reviewer's scope check (nothing is written; every approver role holds `catalog:write`) | Accepted for the MVP; logged for M8 hardening (check scopes before deciding a skip) |

**Verification of the round-4 fixes** (fresh reviewer, 275e755): R4-01 … R4-04 closed, no new
defects. It confirmed that a base not named in `seen_revisions` is held to its filed revision; its
probe (unmoved at page load, edited after → 409, nothing applied) is now
`test_an_unmoved_base_edited_after_the_page_loaded_is_409`.

## Closed

M6 closed 2026-11-08 after 4 rounds (round 4 at the user's choice, with the server-side rebase
design) and verification. Open: R4-05 (P3, logged for M8). Hermes checks V-04 (incl. stdio), V-13
and V-14 run at the first install.
