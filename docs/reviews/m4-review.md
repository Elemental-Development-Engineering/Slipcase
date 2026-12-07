# M4 review record — "Metadata enrichment and image management"

Branch `m4-metadata-images`; reviewed as `git diff mvp...HEAD`. Severities: P0 data loss /
security bypass / broken gate; P1 spec/plan/contract violation; P2 real bug or missing required
test; P3 nit.

## Integration notes (before review)

| ID | Note | Disposition |
|---|---|---|
| I-01 | Wave 2 ran three branches in parallel (images; Open Library/TMDB + settings + CLI; frontend) against the wave-1 contract | Merged without conflicts; generated `openapi.json`/`schema.d.ts` re-checked after each merge (`make api-schema-check`) |
| I-02 | Open Library covers redirect `covers.openlibrary.org` → `archive.org` → `ia<N>.us.archive.org` (host varies) | One-label suffix entries (`.us.archive.org`) in the outbound allowlist; no bare-suffix, look-alike or TLD-wide matches; still HTTPS/443, public-IP checked and pinned per hop |
| I-03 | Frontend first built photos against hand-written types and a localStorage list | Re-wired to the served routes and the owner `images` summary (integration branch) |
| I-04 | Settings page guessed the credential env var name | `providers[].credentials_env` in the settings view |
| I-05 | Variants for an image whose uploader was revoked before the job ran would never be made | `IMAGE_VARIANTS` opts out of the active-actor check (runs as a scope-less system actor); other handlers still fail for inactive actors |
| I-06 | TMDB terms require their logo | Official unmodified SVG under `frontend/public/attribution/`, smaller than the app name, linked to themoviedb.org; served with an SVG-only CSP; trademark note in `THIRD_PARTY_NOTICES.md` |
| I-07 | No scripted M4 gate | `backend/tests/integration/test_m4_gate.py` (real OL/TMDB adapters over a fake upstream) |

`make ci` before review (cd62696 + gate test b8d493d): green — backend 1493 (+4 gate), frontend
183, CLI 224 (+6 live), e2e 4, image build, smoke, Trivy, scripted M1 gate.

## Round 1 (base `mvp`, head `b8d493d`): 0 P0, 2 P1, 13 P2, 13 P3

| ID | Sev | Finding | Disposition |
|---|---|---|---|
| R1-01 | P1 | No V-items for the deferred device/live checks (phone photo + EXIF strip, M4-08 mobile/desktop, iPhone HEIC, live OL/TMDB, logo render) | Fixed 3ce49fd: V-10 checklist (incl. server-side EXIF check), V-11, V-12 |
| R1-02 | P1 | Contract says an accepted candidate value is `user_confirmed: false`; code protects a person's accept | Fixed 1d74c52: code kept (ADR-0005); §11.1 + example + domain-model state the rule (person → true, agent → false); contract test checks the rule |
| R1-03 | P2 | Review-required rollback keeps staged files and after-commit callbacks (latent until M6: `replaces_image_id` + proposal would delete the live image's files) | Fixed b1c1b59: both cleared on review rollback; always-review test keeps the old files and writes nothing |
| R1-04 | P2 | 8 s provider budget not enforced inside adapters (probe: 12.1 s resolve) | Fixed 2966a2f: deadline on `ProviderContext` (no request or throttle wait past it, per-request timeouts capped, OL skips sub-fetches), `ProviderTimedOut` not cached; slow-upstream tests |
| R1-05 | P2 | Enrich returns another actor's job that `GET /jobs/{id}` then 404s | Fixed 6635594 + 30d84ce: a job is readable by its actor, admins, and anyone who could queue that job type for its (still existing) subject now; frontend/CLI treat a 404 on a `created:false` job as "someone else's lookup is running" |
| R1-06 | P2 | Photo retry recomputes `position` → idempotency mismatch → duplicate photo | Fixed dd91c23: form fields frozen per upload; a 409 mismatch refreshes and offers no retry |
| R1-07 | P2 | Outbound public-IP check lets 100.64/10 (CGNAT/Tailscale) through | Fixed 9d328d7: `is_global` (v4-mapped judged by the v4 address, 6to4/Teredo refused); tests incl. 100.100.100.100 |
| R1-08 | P2 | 15 s total deadline only checked per 64 KiB chunk (trickle never cut) | Fixed 29a3a31: per-read deadline plus a deadline-bounded socket stream in the pinned backend (reads, writes, TLS handshake) |
| R1-09 | P2 | No concurrency bound on image decode (~400 MB per 49 MP flat PNG) | Fixed 3338d26: process-wide decode limit `IMAGE_DECODE_CONCURRENCY` (default 2) shared by uploads and the variants job; in-place strip/orientation, JPEG draft decode (49 MP PNG ≈560→190 MB) |
| R1-10 | P2 | `pillow_heif` wheel bundles GPL-2.0 libx265 + LGPL libs; notices list BSD-3 only | Fixed 2c0b2bd: decode-only `pi-heif` 1.4.0 (no x265); bundled LGPL libheif/libde265 pinned in the licence gate with an LGPL notices section; committed HEIC fixture; ADR-0007 records it |
| R1-11 | P2 | Reused identical candidate keeps the old `job_id` | Fixed 0e808cd: a job reusing a row takes it over (`job_id`, `updated_at`) |
| R1-12 | P2 | Decided search-result cards stay on screen | Fixed a9bfb0a |
| R1-13 | P2 | Photo reorder wrong with position gaps / above primary | Fixed d5432e9: non-primary photos renumbered 0..n-1; primary moves disabled |
| R1-14 | P2 | No e2e photo test against the real backend | Fixed 6619a56 + 13e387b: Playwright upload → 320 thumb → 1200 lightbox at phone and desktop widths, CSRF/idempotency headers, variant 401 without cookie, backend CSP applied, no horizontal scroll (found and fixed a 622 px admin header on a 412 px phone) |
| R1-15 | P2 | CLI lacks `images get` / `images update` (parity) | Fixed 4db87fd |
| R1-16..R1-28 | P3 | TMDB notice duplicated; dead overwrite checkbox; Accept/Decline for read-only users; failed variants never shown; multi-Work release target; CLI candidate list attribution; agent-guide EXACT_IDENTIFIER caveat; "Main" on multi-select + duplicate labels; candidates never expired/purged; domain-model provenance key; stale intake docstring; httpx INFO logs URLs; search limit sliced in provider-name order | All fixed: c850e83, 7177edc, 1ccef48, 988f5d3, 0721858, af385e7, 929b612, 0bf2565, d702ded, 5dee0a6, 4df5731, ecb3d70, 3bb517e |

Found while fixing round 1:

| ID | Sev | Finding | Disposition |
|---|---|---|---|
| R1-29 | P2 | httpx inflated a whole compressed network read before the size cap applied (gzip bomb) | Fixed 8348876: `Accept-Encoding: gzip, deflate` only, other encodings refused, bounded incremental decoder (memory ≤ cap + one read); bomb tests through both transports |
| R1-30 | P3 | `test_idempotency_covers_fields_and_file` failed intermittently (409) | Fixed 6d8ebc8: the fixture's ICC profile carried a to-the-second creation time, so replays across a second boundary really differed; profile built once; regression test crosses a second boundary. Product behaviour was correct |

`make ci` after round-1 fixes (ff7db55): green — backend 1537, frontend 199, CLI 237 (+6 live),
e2e 6, image build, smoke, Trivy, scripted M1 gate. (A stale local venv still held pillow-heif;
the Makefile now runs an exact `uv sync --locked` before backend/CLI lint and tests.)

## Round 2 (fix diff `b8d493d..ff7db55`): 0 P0, 0 P1, 1 P2, 6 P3

All round-1 P1/P2 items verified fixed in code; each regression test was reverted-and-rerun and
failed without its fix. R1-14 was only partial (see R2-01).

| ID | Sev | Finding | Disposition |
|---|---|---|---|
| R2-01 | P2 | Admin header still 383 px wide at 320–375 px (fits only ≥390) | Fixed 21589f7: compact brand and nav on phones, ≥44 px targets; Playwright `photos-phone-small` (360 px) + 320 px no-horizontal-scroll checks on Library/Add/Places/Settings |
| R2-02 | P3 | Variant width could be 319/1199 (float truncation); other side truncated | Fixed 6e0c77c, 3e05eed: integer arithmetic, constrained side exact, other side rounded; parametrised sweep |
| R2-03 | P3 | New import cycle (`images.views` → jobs → worker → candidates → … → views) | Fixed d4ede3f: lazy import; test imports every `accession.*` module in a fresh interpreter |
| R2-04 | P3 | Image lacked the LGPL-3.0/GPL-3.0 texts the notices point to | Fixed 82734ea: `licenses/` texts committed and copied to `/usr/share/doc/accession/` (verified in the built image) |
| R2-05 | P3 | Polling timeout shown as "could not be made" while the job is merely pending | Fixed 08ede9b: "Still preparing — reload later"; failure actions only for FAILED/CANCELLED |
| R2-06 | P3 | V-10 couldn't prove a real HEIC reached the server (Safari may transcode) | Fixed 01f01d5: `image.ingested kind=<…>` INFO line (no user data); V-10 row 9 "Real HEIC" with a log check |
| R2-07 | P3 | Jobs read-rule wording (route table, docstring, client comments) | Fixed 94c4ca6, 6baaaa0 |

`make ci` after round-2 fixes (11fea85): green — backend 1556, frontend 201, CLI 237 (+6 live),
e2e 10, image build, smoke, Trivy, scripted M1 gate.

## Round 3 (fix diff `ff7db55..7baaf9e`): 0 P0, 0 P1, 2 P2, 3 P3

R2-02..R2-07 verified fixed (revert-and-rerun). R2-01 partial: no horizontal scroll at 320/360 px,
but not every phone target reached 44 px. Scripted M4 gate re-checked: all four clauses covered by
`test_m4_gate.py`; device half is V-10..V-12. Round 3 still had P2s, so per the plan the
maintainer was asked; decision (2026-11-07): **focused round 4** on the round-3 fixes.

| ID | Sev | Finding | Disposition |
|---|---|---|---|
| R3-01 | P2 | Phone touch targets under 44 px (Sign out 44×36, brand 21×44, photo-panel buttons 40×36, role select 37 px) | Fixed 9b8543a + c4f3d9f: `size="sm"` and default buttons ≥44×44 below `sm`, `tapLink` for stand-alone links, Sign out no longer wraps at 640–700 px; `phone-sweep` e2e at 360/320 px over the main screens (residue in R4-01..R4-03) |
| R3-02 | P2 | e2e no-horizontal-scroll check compared against `innerWidth`, which grows under mobile emulation, so it couldn't fail at phone widths (nothing overflows today measured against `clientWidth`) | Fixed fc2e65f: `horizontalOverflow` compares `scrollWidth` with `clientWidth`; a 900 px probe fails it at phone widths |
| R3-03 | P3 | `image.ingested` logged before commit (dry runs, replays, provider covers, rejected uploads) | Fixed 128cd62: logged from an after-commit callback in `UploadImage`; nothing on dry run, replay or rejection; provider covers tagged `source=provider` |
| R3-04 | P3 | Jobs read rule described as "could queue it" while `IMAGE_VARIANTS` uses `catalog:read` | Fixed bead5db (module docstring residue: R4-04) |
| R3-05 | P3 | `_fit_box` sweep test skipped the widths the old code got wrong | Fixed 18d6d41: every width from fit+1 to 3·fit; fails on the old formula |

`make ci` after round-3 fixes (e0d63e6): green — backend 1557, frontend 201, CLI 237 (+6 live),
e2e 17 (incl. the phone sweep), image build, smoke, Trivy, scripted M1 gate.

## Round 4 (focused, maintainer-approved: fix diff `3516312..e0d63e6`): 0 P0, 0 P1, 1 P2, 3 P3

R3-02, R3-03, R3-05 verified fixed (revert-and-rerun); R3-01 and R3-04 partial (below). Desktop
layouts at 1280 px checked by screenshot: not affected by the phone minimum sizes.

| ID | Sev | Finding | Disposition |
|---|---|---|---|
| R4-01 | P2 | Library table view title link 75×17 on phones; the sweep didn't visit table view | Fixed 1948d68: table title link is a `tapLink` (44 px on phones, inline text on desktop); sweep visits `/library?view=table` incl. a wrapping title |
| R4-02 | P3 | Sweep measured the union box, so a link wrapped over several 17 px lines passed | Fixed ce111d1: every `getClientRects()` line box is checked; a 3-line inline probe that passed before is flagged |
| R4-03 | P3 | Three inline call-to-action links on unswept screens; comments claimed none remained | Fixed 67c97cc: all three are tap targets; sweep visits the empty library and a copy form with no locations (setup-page link not swept: needs a mocked 409) |
| R4-04 | P3 | `jobs.py` module docstring kept the read-rule contradiction | Fixed 04ba001 |

Round-4 fixes verified independently (Sonnet; maintainer-approved focused scope): R4-01 and R4-03
fail when reverted (17–18 px links), the table-view link measures 44 px at 360/320 px and stays
inline text at 1280 px; no new findings. `make ci` (1749b94): green — backend 1557, frontend 201,
CLI 237 (+6 live), e2e 17, image build, smoke, Trivy, scripted M1 gate. **M4 closed.**

Not verified here: real phone photos incl. a real HEIC (V-10), live Open Library (V-11) and live
TMDB with the logo render (V-12) — run at the first `garage-agent` install (M8-12).

Not built in M4 (no ticket requires it): importing a provider's cover image when a candidate is
accepted. The service path (`services.images.import_provider_image`) runs provider artwork through
the same ingestion checks and is tested; wiring it to accept needs a §11.3 contract field.
