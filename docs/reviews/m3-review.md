# M3 review record — "Excellent scanning workflows"

Branch `m3-scan-intake`; reviewed as `git diff mvp...HEAD`. Severities: P0 data loss /
security bypass / broken gate; P1 spec/plan/contract violation; P2 real bug or missing required
test; P3 nit.

## Integration notes (before review)

| ID | Note | Disposition |
|---|---|---|
| I-01 | zxing-wasm's bundled default CDN prefix tripped `check:assets` | Narrow allowlist entry; the prefix is dead code behind the `locateFile` override, and `connect-src 'self'` blocks it at runtime anyway (reviewer confirmed: zero off-host requests, zero CSP violations) |
| I-02 | Frontend scanner core was built in parallel with the intake API against hand-written types | Types regenerated from `openapi.json` (2b40a94); the TEMP types were removed in wave 2 |
| I-03 | Playwright suite is fast (~9–13 s) | Added to `make ci` (092fe55) |

## Round 1 (base `mvp`, head `092fe55`): 0 P0, 1 P1, 2 P2, 6 P3

| ID | Sev | Finding | Disposition |
|---|---|---|---|
| R1-01 | P1 | Typed ISBN-10 ending in X rejected client-side | Fixed eaf149c: trailing X on exactly 10 characters, uppercased; numeric keypad hint removed so X can be typed |
| R1-02 | P2 | Live camera could replace a typed/photo result mid-confirmation; stale resolves could overwrite newer ones | Fixed eaf149c + c5d83c3: camera input only when idle; typed/photo latch the gate until Scan next; per-lookup sequence ids drop stale responses; race tests |
| R1-03 | P2 | 8-digit code valid as EAN-8 and UPC-E looked up only as EAN-8; commit could create a duplicate Release bypassing POSSIBLE_DUPLICATE | Partly fixed 4abf56e (regressed the add-a-copy path, see R2-01); completed by 7970022 and the round-3 fixes: one identity rule (`identifier_rules.reading_keys`) for resolve, lookup, search, duplicate/collision checks and review evidence; stored reading unchanged |
| R1-04 | P3 | Clear list remounted the intake panel and dropped its idempotency key | Fixed c5d83c3: panel keyed by lookup id |
| R1-05 | P3 | Sign-out kept the scan session (retry bodies and keys) for the next user | Fixed 2a031a7: storage key scoped by user; cleared on logout (a 401 keeps the same user's list since R2-06; a different user binding purges it) |
| R1-06 | P3 | No link to the HTTPS setup guide from the plain-HTTP notice | Fixed 2a031a7 + c5d83c3: in-app `/help/https` page |
| R1-07 | P3 | Camera control errors escaped as unhandled rejections; a late stream could open after the tab was hidden | Fixed eaf149c: errors routed to the error state; open-generation guard stops late streams; tests |
| R1-08 | P3 | e2e "camera live" assertion only checked `<video>` visibility | Fixed a5e97ce: Pause enabled and a live track on `srcObject`, at start and after the 5th item |
| R1-09 | P3 | Dead code (`lastBody`, `commitDryRun`) | Fixed c5d83c3 |

Also fixed during round 1: a 1-in-64 flaky assertion in `tests/unit/test_auth_primitives.py`
(the "different secret" could equal the original).

`make ci` after the fixes (f69ed5f): green — backend 1257, frontend 136, CLI 185 (+6 live),
e2e 3, image build, smoke, Trivy, scripted gate.

## Round 2 (fix diff `092fe55..f69ed5f`): 0 P0, 1 P1, 1 P2, 5 P3

Round-1 items R1-01, R1-02 and R1-04..R1-09 verified fixed. R1-03 was only partly fixed and
regressed the add-a-copy path.

| ID | Sev | Finding | Disposition |
|---|---|---|---|
| R2-01 | P1 | Regression from R1-03: a typed ambiguous code was a POSSIBLE_DUPLICATE of the very Release it was being added to (the "already attached" check and review evidence still compared the main key only); the UI's "Add a copy to it instead" looped | Fixed 7970022: one identity rule, `identifier_rules.reading_keys` + `_same`, used by already-attached, collisions, POSSIBLE_DUPLICATE, review evidence, resolve and lookup; tests for the direct add and the recovery path |
| R2-02 | P2 | Reverse direction: typed EAN-8 stored first, later scanned as UPC-E → NONE and a duplicate Release | Fixed 7970022: UPC-A/UPC-E inputs also match *typed* (no symbology) EAN-8 rows of the compressed form; scanned EAN-8 and scanned UPC-E stay distinct; tests both ways |
| R2-03 | P3 | `AMBIGUOUS_8_DIGIT` twice on an existing-Release commit | Fixed 7970022: emitted once, by identifier preparation |
| R2-04 | P3 | Intake's separate duplicate pre-check ran before field 422s and its collision warning missed the other reading | Fixed 7970022: pre-check removed; the entry command's own check sees both readings (422 before 409) |
| R2-05 | P3 | domain-model §6 still said lookups use `match_keys[0]`; collision message wording | Fixed 7970022 |
| R2-06 | P3 | A 401 wiped the same user's stored retries (risking a duplicate copy on manual re-add) | Fixed 7970022: 401 unbinds memory only; a different user binding purges other users' sessions; tests |
| R2-07 | P3 | A corrected code couldn't replace an invalid one without Rescan; stale notice | Fixed 7970022: invalid is replaceable by typed/photo input; scanNext clears the notice; test fails without the fix |

## Round 3 (fix diff `f69ed5f..7970022`): 0 P0, 1 P1, 0 P2, 4 P3

All seven round-2 items verified fixed (probes in both directions, unambiguous-code regression
sweep clean, SQL parameterised, MULTI-INDEX OR on `ix_identifiers_match_key`).

| ID | Sev | Finding | Disposition |
|---|---|---|---|
| R3-01 | P1 | Pre-existing since round 1: search's `identifier=` filter used only the main key, so it disagreed with resolve for ambiguous 8-digit codes (the Library identifier filter showed nothing) | Fixed (round-3 commit): `SearchSpec.identifier_keys/identifier_loose_keys` with a shared `detail.match_key_predicate` used by search and `stored_identifiers`; free-text `q` also searches the typed-EAN-8 reading of a compressible UPC; tests both directions |
| R3-02 | P3 | "Ambiguous" meant `symbology IS NULL`, while the classifier treats any symbology not naming EAN-8/UPC-E as unsettled | Fixed: `names_8_digit_symbology` (Python) and `SETTLING_SYMBOLOGIES` (SQL) share the classifier's test; test with `code_128` |
| R3-03 | P3 | In-request de-duplication and `scan_identifier_conflict` compared `match_key` only | Fixed: `same_identifier` uses the shared rule; tests for `POST /releases` and intake commit |
| R3-04 | P3 | A declared `EAN_8` no longer settles matching on M2 routes, contradicting §9 wording | Decision: keep the symmetric rule (a stored row can't record the declaration); api-contract §9 now says a declared scheme picks the stored reading only, and a later definitive scan of a typed ambiguous row is `IDENTIFIER_ALREADY_ATTACHED` |
| R3-05 | P3 | Review record stale (no round 2; R1-03/R1-05 dispositions) | Fixed |

## Round 4 (focused: fix diff `7970022..0aa0912` + the 8-digit rule end to end; user-approved): 0 P0, 1 P1, 1 P2, 2 P3

Per-path consistency table checked resolve, resolve-batch, commit (new/existing), lookup, search
`identifier=`/`q=`, `POST /releases`, attach and review evidence; `match_key_predicate` SQL safe;
unambiguous-code sweep clean.

| ID | Sev | Finding | Disposition |
|---|---|---|---|
| R4-01 | P1 | Free-text platform symbologies (`org.gs1.UPC-E`, `UPC-E0`, `FORMAT_UPC_E`, `org.gs1.EAN-8`) settled the tie at resolve but were stored as `OTHER`, so commit stored a different reading (and a scanned EAN-8 became "ambiguous") | Fixed: `stored_symbology` falls back to the classifier's substring test; parametrised test asserts resolve's reading = stored row with no reclassify/ambiguity warnings |
| R4-02 | P2 | Round-3 loose FTS terms let `q=` with a UPC-A form match a *scanned* EAN-8 | Fixed: loose terms removed from `_code_terms`; `q=` matches the code as written + canonical forms; `identifier=` applies the full rule; negative test |
| R4-03 | P3 | Declared `UPC_E` then scanned EAN-8 is not symmetric with the typed-EAN-8 case | Documented as a known asymmetry (a scanned EAN-8 is definitive) in domain-model §6 and api-contract §9 |
| R4-04 | P3 | Docs said "no symbology" where the rule is "no settling symbology"; search missing from the list | Fixed in domain-model §6 and api-contract §3 |

Round-4 fixes verified independently (fefdf8e): the round-4 probes pass 6/6; resolve's reading
equals the stored row for platform symbology names; `q=` never uses loose keys; docs match
behaviour, including the declared-UPC_E asymmetry. No new P0–P2. `make ci` green (backend 1274,
frontend 138, CLI 185 + 6 live, e2e 3, image, smoke, Trivy, gate). **M3 closed.**

Not verified here: real-device scanning on Android and iPhone over HTTPS (M3-02, M3-08, M3 gate)
— V-01, V-02, V-08 and V-09 in `docs/verification-pending.md`, run at the first garage-agent
install (M8-12).
