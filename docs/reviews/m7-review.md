# M7 review record — "Optional AI-assisted intake"

Branch `m7-ai-assist`; reviewed as `git diff mvp...HEAD`. Severities: P0 data loss / security or
privacy bypass / secret leak / broken gate / AI required for basic use; P1 spec/plan/contract
violation; P2 real bug or missing required test; P3 nit.

## Integration notes (before review)

| ID | Note | Disposition |
|---|---|---|
| I-01 | Wave 1 (backend): settings and the LAN-aware endpoint policy (ADR-0013), strict extraction, client, `AI_CANDIDATE` job, routes `GET /ai/status`, `POST /ai/analyses`, `GET /ai/analyses/{id}`, cross-check, `AI_INFERRED` accept; contract §14 I1–I18 | Merged (943106c) |
| I-02 | Wave 1 decision: only a USER with `catalog:write` may start an analysis; agents get `403 HUMAN_REQUIRED`, so an agent can't send household photos to an outside model. Agents can still read the suggestions and accept or decline them under the normal review rules | Kept as the default (§14.1); the user was told |
| I-03 | Wave 2 (UI): notice gate, progress, review, entry points (/add, scan flow, photo panel), read-only Settings block, fake model server and AI e2e projects, phone sweep (it caught 20 px candidate checkboxes; now 44 px) | Merged (8a9674c) |
| I-04 | Wave 2 API gap: `POST /images` needs an owner, so a cover photo of a new, uncataloged item couldn't be analysed, against spec §6.1 and the M7 gate ("from a cover photo") | Fixed before review (22fce0f…f842f45): multipart `POST /ai/analyses`, ephemeral staging (I19–I21), optional attach on commit |
| I-05 | Wave 2 API gap: candidate accept took only field names, so an existing item's AI fields couldn't be edited before accepting (M7-05 "editable fields") | Fixed before review: `edited_values` on CandidateAcceptRequest, recorded as MANUAL_ENTRY (§11.3) |
| I-06 | Gap fixes kept the staged original until attach, failure, cancel or the 24 h TTL (the brief said purge at job end, which can't coexist with attach at commit); a kept photo always goes on the new Release | Recorded in I20/I21; for the reviewer to judge |

`make ci` before review (1ba306c): green — backend 1937, frontend 306, CLI 367 (+6 live), e2e 30,
image build, smoke, Trivy, scripted M1 gate.

## Round 1 (base `mvp`, head `1ba306c`; one reviewer): 0 P0, 1 P1, 4 P2, 7 P3

No SSRF, secret, prompt-injection, rendering, authz or staging-traversal defect found; outbound
policy, strict extraction, job lifecycle, attach transaction, idempotency and AI-off behaviour
checked. Reviewer's runs: backend 1937, lint clean, schema checks up to date, Vitest 306, e2e 30.

| ID | Sev | Finding | Disposition |
|---|---|---|---|
| R1-01 | P1 | /add with accepted AI creators silently drops creators the person adds (body confirms `work.creators` and sends none) | Fixed 9f56f59: AI creators prefill the editor; `work.creators` stays confirmed only while unchanged, any edit sends the full list as the person's own (the scan flow has no creators editor) |
| R1-02 | P2 | Identical OPEN AI candidates are reused across analyses and users; the reused row's provenance is rewritten, so one person's decline closes another's suggestion | Fixed 6050ef8: AI candidates are always new rows, never rewritten; non-AI reuse unchanged; two-user test |
| R1-03 | P2 | `release.identifiers` is `EXACT_IDENTIFIER` when any identifier is confirmed, so an invented one is labelled exact | Fixed 88fff64: exact only when every identifier is confirmed; I11 reworded |
| R1-04 | P2 | Accepting AI values into an existing VERIFIED record leaves it VERIFIED | Fixed f460453 (my default, user told): an AI value applied as-is moves a VERIFIED target to NEEDS_VERIFICATION in the same transaction, audited, warning `AI_VALUE_DOWNGRADED_VERIFIED`; `edited_values`, non-AI candidates and unchanged values don't; UI warns first; I22 |
| R1-05 | P2 | The review note promises "Needs verification" but the scan flow and /add's Work save PROVISIONAL | Fixed c6eee7c, 31eb3b2: the suggested state goes on the new Work and Release in both flows (a photo-only draft without a candidate stays PROVISIONAL) |
| R1-06 | P3 | JSON bodies 1–15 MB get `REQUEST_TOO_LARGE`, larger ones `UPLOAD_TOO_LARGE`; JSON validated before the 503/403 checks | Fixed fc6cb2a: the 15 MB allowance applies to multipart only (validation order left) |
| R1-07 | P3 | security.md says mixed public/private DNS answers are refused; code refuses them only for http or non-443 | Fixed b352313: doc matches code; test pins it |
| R1-08 | P3 | `_CONTROL` misses U+FEFF, U+2060, U+061C | Fixed 1a5e427 (+U+180E) |
| R1-09 | P3 | "Keep this photo" is pre-ticked (spec §5: opt-in), absent without a candidate, and its deletion wording is inaccurate | Fixed ce8e056: unticked by default, offered without a candidate, "deletes it within about a day" |
| R1-10 | P3 | Non-`AiCallError` failures show the "server restarted" message | Fixed 3f4749d: new `internal` code; `interrupted` only for lease expiry |
| R1-11 | P3 | Notice says "Analyse" (button is "Send to AI"); oversized non-2xx and bad-gzip error mapping | Fixed ec44483: wording; oversized non-2xx → `ai_http_error`; bad gzip on 2xx → `ai_output_invalid/invalid_encoding` |
| R1-12 | P3 | Plan M7-05/06 still `[~]`, notice checkbox unticked, gate not recorded | At close |

`make ci` after round-1 fixes (3c652a6): green — backend 1963, frontend 317, CLI 367 (+6 live),
e2e 30, image build, smoke, Trivy, scripted M1 gate.

## Round 2 (fix diff `1ba306c..m7-r1`, head `bd83d3e`): 0 P0, 0 P1, 1 P2, 4 P3

R1-02, -03, -04, -05, -06, -07 and -11 resolved; R1-01, -08, -09 and -10 partially (the
remainders are R2-01..R2-04). Reviewer's runs: backend 1963, Vitest 317, e2e 30, lint clean.

| ID | Sev | Finding | Disposition |
|---|---|---|---|
| R2-01 | P2 | The R1-01 fix makes "Use these in the form" on /add clear creators the person typed when AI creators aren't accepted (or with no candidate) | Fixed e961696: creators set only when `work.creators` is accepted; tests for unticked and no-candidate |
| R2-02 | P3 | Scan-flow "Add by hand and keep the photo" opens the form with keep-photo unticked | Fixed 45f7670: that button is the opt-in, so the box starts ticked; other paths unticked |
| R2-03 | P3 | Failure text containing "expired"/"disabled"/… is returned as `actor_not_allowed` with the raw exception text (could include a staging path) | Fixed cf9935d, a949886: the worker marks only real actor failures `actor_not_allowed:`; fixed messages for `actor_not_allowed` and `internal`; no raw exception text |
| R2-04 | P3 | (a) non-2xx with an unsupported `Content-Encoding` is `ai_output_invalid`; (b) tag characters U+E0000–E007F and other `Cf` characters survive `_clean`; (c) §3.1 lacks `AI_VALUE_DOWNGRADED_VERIFIED`; (d) the accept success ignores `warnings` | Fixed 56c85a3: status checked first; strip by category (`Cc`, `Cf`, tag block, …; §14.5); §3.1 row; success text names the downgrade |
| R2-05 | P3 | Stale test names; `suggested_metadata_state` still uses "any identifier confirmed" while R1-03 uses "all" | Fixed 1d53c42: PROVISIONAL only when every valid identifier is confirmed (I12); tests renamed |

Open for round 3: the work type from the extraction still sets the /add form's type without being
an accepted field (the person can change it before saving).

`make ci` after round-2 fixes (afb3021): green — backend 1989, frontend 320, CLI 367 (+6 live),
e2e 30, image build, smoke, Trivy, scripted M1 gate.

## Round 3 (fix diff `bd83d3e..m7-r2`, head `a8dc0a0`): 0 P0, 0 P1, 0 P2, 2 P3

R2-01 … R2-05 resolved. The `actor_not_allowed:` marker can't be spoofed (`last_error` is
`"{type}: {msg}"` and only the job-error prefixes are stripped); stripping happens after the length
checks and blank-after-stripping fails closed. The open question (the extraction's work type sets
the /add form type) is not a defect: I11 makes type and formats prefill-only, `work.type` isn't
provenance-tracked, and the field is editable. Verdict: ready to merge, M7 gate met. Reviewer's
runs: backend 1989, Vitest 320, e2e 30, lint clean.

| ID | Sev | Finding | Disposition |
|---|---|---|---|
| R3-01 | P3 | Invisible characters are replaced with a space, splitting words: soft hyphen (new with `Cf`), ZWJ emoji, Persian ZWNJ, Devanagari ZWJ, LRM, word joiner | Fixed 562016a: `Cf`, tag block and fillers deleted; only `Cc` and U+2028/2029 become a space; ZWJ/ZWNJ kept only between two visible characters (bidi and tags always removed); §14.5; exact-string tests. Accepted: in-word ZWJ/ZWNJ could carry a covert bit pattern but not readable instructions |
| R3-02 | P3 | "Discard the AI suggestion" leaves the AI-filled values in the /add form, then saves them as the person's own (also run-1 creators after a second run) | Fixed 13ba200: applying a draft snapshots the fields it overwrites; discard restores each one still holding the AI value (later edits by the person stay); a second draft keeps the first snapshot; the scan flow has no prefilled form to discard |

`make ci` after round-3 fixes (880eaf6): green — backend 2005, frontend 324, CLI 367 (+6 live),
e2e 30, image build, smoke, Trivy, scripted M1 gate. (A search-timing test failed once in the
fixer's worktree while Vitest ran alongside; it passes alone and in this sequential run.)

The round-3 P3 fixes were not given a further reviewer round (no P0–P2 remained): I read the
R3-01 stripping diff; the fixer confirmed the new R3-01 and R3-02 tests fail before the fix. Both
are in scope for the M8 review.

## Closed

M7 closed 2026-11-08 after 3 rounds. Gate met locally (fake model server); the live model run is
V-15 at the first install. Open: none.
