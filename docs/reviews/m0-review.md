# M0 review record

Branch `m0-foundations`. Reviews are performed by a fresh reviewer subagent each round, which gets no
implementer reasoning. Severity: P0 data loss/security bypass/broken gate; P1 spec/plan violation;
P2 real bug or likely-to-bite gap or missing tests; P3 nit. P0–P2 must be fixed before merge.

## Round 1 (base `e22233e`): 0 × P0, 1 × P1, 10 × P2, 7 × P3

| ID | Sev | Finding | Disposition |
|---|---|---|---|
| R1-01 | P1 | Catalog fixture and validator followed a pre-domain-model schema (ISBN_10 stored, add-on in raw_value, wrong enums and columns, partial dates) | Fixed: fixture regenerated in canonical storage form with `input_scheme` and `match_key`; validator mirrors domain-model constants, CHECKs and invariants; mutation tests added (`b6ee844`) |
| R1-02 | P2 | Ticket status marks inconsistent with the legend (M0-01/04/06) | Fixed: `[~]` with carry-over notes |
| R1-03 | P2 | V-04 artifacts insufficient: `/mcp` 307, hard-coded token, no run recipe | Fixed: spike dispatcher serves bare `/mcp`; token and hosts from env; V-04 recipe with Hermes config |
| R1-04 | P2 | Authenticated GET `/mcp/` opened a hanging SSE stream; contract claimed 405 | Fixed: POST-only gate returns 405 with `Allow: POST`; tested; contract updated |
| R1-05 | P2 | Whitespace add-on merged when the concatenation was a valid length/checksum | Fixed: a valid head plus a 2/5-digit token is always split (warning `AMBIGUOUS_ADDON`); exhaustive UPC-E+EAN-2 test |
| R1-06 | P2 | Two contradictory lookup rules; EAN-8 padding missed | Fixed: indexed `identifiers.match_key` (GTIN-14); barcode lookup by `match_key`; partial unique `(release_id, match_key)` |
| R1-07 | P2 | Review policy before idempotency replay | Fixed: pipeline authn → authz → idempotency → revision → review → invariants → write → audit → FTS → idem insert → commit |
| R1-08 | P2 | Holding `release_id` change could orphan activity edition context | Fixed: sessions rewritten in the same transaction or 422; audited; `catalog:write` only |
| R1-09 | P2 | Unset BASE_URL made the setup wizard unreachable via proxy/LAN; static allowlist | Fixed: runtime allowlist in our `HostOriginMiddleware`; Host check exempt while unclaimed (setup code protects); SDK check disabled |
| R1-10 | P2 | Proposal authorisation unspecified | Fixed: `proposals:write` required; submit validated as the submitter; approve re-validated as the reviewer; submitter must be active; revision checked at approval |
| R1-11 | P2 | Plan §5.5 fixture scenarios missing, carry-over unlisted | Fixed: explicit carry-overs to M1-03/M1-07/M4-06/M6-04/M6-05 |
| R1-12 | P3 | GTIN-14 indicator 9 accepted | Fixed: `UNSUPPORTED` + warning; `accept_invalid` not applicable |
| R1-13 | P3 | `media_hint`/`addon` to classifier mapping undefined | Fixed in api-contract §9 |
| R1-14 | P3 | Dry-run of file-writing routes | Fixed: dry run never writes to the filesystem |
| R1-15 | P3 | `release_date` CHECK NULL pitfall; TV→FILM type change | Fixed: CHECK requires year; type change rules in INV-24 |
| R1-16 | P3 | Origin matching under-specified | Fixed: scheme+host+port; `null` rejected; Referer fallback |
| R1-17 | P3 | Dangling entry point, unrecorded commands, wrong ref, untested contextvars claim | Fixed: entry point removed until M1; commands recorded; wording corrected |
| R1-18 | P3 | Add-on detection depends on decoder ignoring add-ons | Accepted: real check is V-01 item 8 |

## Round 2 (verifies round 1 at `425f786`): 0 × P0, 0 × P1, 3 × P2, 6 × P3

All round-1 code/test fixes verified (R1-09 partially, which produced R2-01/R2-03).

| ID | Sev | Finding | Disposition |
|---|---|---|---|
| R2-01 | P2 | Setup behind a TLS-terminating proxy failed the scheme+port Origin rule and would store an `http` base_url | Fixed: while unclaimed/no base URL, the Origin host is compared with the Host header; base_url derived from the validated Origin; `TRUSTED_PROXIES` recommended for proxy profiles |
| R2-02 | P2 | ReviewPolicy ran before invariants, so invalid changes could be filed as proposals | Fixed: invariants (staged writes) → ReviewPolicy → audit → FTS → idempotency → commit |
| R2-03 | P2 | After `create-admin`, non-loopback access lost; a mistyped base_url locks the admin out | Fixed: exemption lasts until a base URL is configured; `create-admin --base-url`; Settings banner; `base_url_host_mismatch` unless confirmed; `set-base-url` / `BASE_URL` recovery; doctor warning |
| R2-04 | P3 | `/mcp` foreign-Origin rule untested and contradicted the bearer exemption | Fixed in docs + M2 checklist item (implemented in M2-12) |
| R2-05 | P3 | Validator missed `(release_id, match_key)` uniqueness and INV-25 | Fixed + mutation tests |
| R2-06 | P3 | INV-17 422 could leak activity existence | Fixed: no ids in details; residual signal accepted in T13 |
| R2-07 | P3 | Doc inconsistencies (D9 wording, health exemption, warnings table, match_key in examples) | Fixed |
| R2-08 | P3 | Carry-overs not mirrored in target tickets | Fixed: notes on M1-03, M1-07, M4-06, M6-04, M6-05 |
| R2-09 | P3 | `EAN-13+5` symbology split a valid ISBN | Fixed + test |

## Round 3 (verifies round 2 at `37cf1bf`): 0 × P0, 0 × P1, 2 × P2, 5 × P3

All round-2 dispositions verified except R2-03 (partial → R3-02) and R2-09 (regression → R3-01).

| ID | Sev | Finding | Disposition |
|---|---|---|---|
| R3-01 | P2 | R2-09 guard stopped splitting declared add-ons whose concatenation validates (UPC-A+2 → GTIN-14 etc.) | Fixed: when the symbology names the main type, lengths decide (main → no add-on; main+n → split); checksum heuristic only for unnamed types; exhaustive/sampled tests per add-on symbology |
| R3-02 | P2 | Lock-out guard compared host only; wrong scheme/port still locked the admin out | Fixed: guard compares full origin with the validated `Origin`; renamed `base_url_origin_mismatch` / `confirm_origin_change` |
| R3-03 | P3 | Rebinding residuals while exemption lasts | Fixed: residuals documented in T12; window bounded by deriving `base_url` at first non-loopback admin login |
| R3-04 | P3 | Proxy must preserve Host | Fixed: requirement stated; `X-Forwarded-Host` honoured only from `TRUSTED_PROXIES` |
| R3-05 | P3 | Loopback setup pins localhost | Fixed: never derive `base_url` from a loopback Origin |
| R3-06 | P3 | `Secure` rule named env var | Fixed: effective base URL |
| R3-07 | P3 | Pipeline: pre-change state for policy, no FS in staged steps, 202 path & FTS | Fixed: ADR-0003 pipeline notes + api-contract |

Per the process, three rounds were completed with P2 findings remaining at round 3; fixes applied and the maintainer was asked whether to run a fourth round.

## Round 4 (focused; verifies round 3 at `bba812e`): 0 × P0, 0 × P1, 2 × P2, 4 × P3

| ID | Sev | Finding | Disposition |
|---|---|---|---|
| R4-01 | P2 | R3-01's length rule regressed expanded UPC-E / 13-digit UPC-A main forms under add-on symbologies | Fixed by design change: add-on-declaring symbologies are rejected (`ADDON_SYMBOLOGY_UNSUPPORTED`); clients send the add-on in a separate field; no concatenation guessing remains. Exhaustive test that no such symbology yields a VALID identifier |
| R4-02 | P2 | Loopback rule and first-login derivation only in two places; contradicting text elsewhere | Fixed: one normative "Base URL derivation" rule in ADR-0010; brief, security §4.1, api-contract §8.3/§8.4 refer to it; login side effect and audit event specified |
| R4-03 | P3 | Origin guard undefined without `Origin` | Fixed: reference origin = Origin, else Referer, else guard skipped (non-browser intent) |
| R4-04 | P3 | Rebinding first-login residual | Fixed: audited `settings.base_url_derived`, admin notice, T12 residual |
| R4-05 | P3 | Stale wording (checklist, Secure flag) | Fixed |
| R4-06 | P3 | Symbology regex missed real names | Moot after R4-01 (all add-on symbologies rejected via the add-on regex, incl. `UPC-E0+2`, `EAN_13_ADDON_5`; tested) |

## Round 5 (narrow verification of round 4 at `6315550`): 0 × P0, 0 × P1, 1 × P2, 2 × P3

R4-01, R4-04, R4-05, R4-06 verified; code side clean (0 false positives over ~80 plain symbology strings). R4-02/R4-03 partial → N5-01/N5-02.

| ID | Sev | Finding | Disposition |
|---|---|---|---|
| N5-01 | P2 | Login side-effect bullet landed in §8.5 (catalog-entries) instead of §8.4 | Fixed: moved under `POST /auth/login`, optional `notice` documented |
| N5-02 | P3 | Stale guard ("validated Origin") and create-admin banner wording | Fixed: point to reference origin / derivation rule |
| N5-03 | P3 | Narrow loopback definition; Secure-flag leftovers; concurrent login double-write | Fixed: loopback = `localhost`/`*.localhost`/`127.0.0.0/8`/`::1`/`0.0.0.0` normalised; effective base URL wording; conditional write inside `BEGIN IMMEDIATE` |

## Round 6 (narrow verification of round 5 at `f50d6e9`): no P0–P2. Verdict: mergeable.

N5-01..N5-03 verified. Three P3 wording leftovers (Settings PATCH row, brief D28 TRUSTED_PROXIES sentence, ADR-0008 doctor line) fixed before merge.

**M0 gate:** met, with device/Hermes/homelab steps tracked in `docs/verification-pending.md` (V-01…V-07).
