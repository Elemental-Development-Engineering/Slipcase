# Slipcase — Release verification (M8-10)

Status: 2026-11-09, branch `m8-acceptance` (base `m8-hardening` at `ac72406`). This is the evidence
record for the plan's M8-10 ticket: the eighteen acceptance scenarios of `docs/spec.md` §12, the
release security and privacy review, and the M8 gate. The tag and change log are prepared in
`CHANGELOG.md` and `docs/release.md`. No tag exists yet.

How to read a section:

- **Automated evidence** lists the tests that fail if the scenario breaks. Backend paths are
  relative to `backend/tests/` (`make test-backend`). `clients/…` is the CLI suite
  (`make test-cli`). `frontend/tests/…` is Vitest (`cd frontend && pnpm test`). `frontend/e2e/…`
  is Playwright against the real backend and the built SPA (`make test-e2e`). `scripts/…` are
  scripted demos against the real image. A Playwright or Vitest test is named by its title in
  quotes.
- **Human / device / host** names the parts that only a person, a real phone, the reference host
  or a live service can check, and the V-item in `docs/verification-pending.md` that covers each.
  All V-items run together at the first `garage-agent` install, through
  `docs/guides/release-verification.md` (maintainer decision, 2026-11-07; until 2026-12-05 the
  checks were part of `docs/guides/garage-agent-hermes.md`, now the host's install only).
- **Status** is one of:
  - **PASS (automated)**: nothing in the scenario needs a device or a person;
  - **PASS (automated) + V-xx pending**: everything that can be automated passes, and the rest is
    a named V-item;
  - **GAP**: something that could be automated is not.

  No scenario is a GAP.
- `tests/unit/test_acceptance_doc.py` checks that every scenario 1–18 has a section here and that
  every test this file names exists. Like `docs/security-test-matrix.md`, the file is an index
  that a test keeps honest.

The tests named `test_scenario_NN_*` and `scenario-NN.spec.ts` were written for M8-10. They close
the parts of a scenario that earlier milestone gates covered only in pieces. They run through the
real interfaces: REST, the official MCP SDK client over Streamable HTTP, and `slipcasectl`
against a live uvicorn server, or a browser against the built SPA.

## Summary

| # | Scenario | Status |
|---|---|---|
| 1 | Book barcode | PASS (automated) + V-09, V-11, V-18 pending |
| 2 | Unknown barcode | PASS (automated) + V-09 pending |
| 3 | Film release (DVD and 4K) | PASS (automated) |
| 4 | Combo pack | PASS (automated) |
| 5 | TV box set | PASS (automated) |
| 6 | Physical + digital | PASS (automated) |
| 7 | Images | PASS (automated) + V-10, V-18 pending |
| 8 | Reading history | PASS (automated) |
| 9 | AI assist | PASS (automated) + V-15 pending |
| 10 | Agent reads | PASS (automated) + V-04, V-13 pending |
| 11 | Agent writes | PASS (automated) + V-14 pending |
| 12 | Scanner security | PASS (automated) + V-01, V-03, V-09 pending |
| 13 | Restart/restore | PASS (automated) + V-05, V-16 pending |
| 14 | No provider/AI connectivity | PASS (automated) |
| 15 | API correctness | PASS (automated) |
| 16 | Fresh third-party install | PASS (automated) + V-06 pending (blocked until the image is public) |
| 17 | Plain-HTTP degraded mode | PASS (automated) + V-02, V-09 pending |
| 18 | Agent onboarding | PASS (automated) + V-04 pending |

Product defects found by the M8-10 tests: none. Every new scenario test passed against the
unchanged product code. Three findings were about the tests, the evidence and the docs, not the
product (see "Findings"):

- the base branch's backend suite was red because `docs/README.md` did not list
  `performance.md`;
- security.md T6 and T7 had no row in the security test matrix;
- three opt-in CLI live-server tests had gone stale (rewritten in M8 review round 1B).

## Scenario 1 — Book barcode

> On a phone, scan a valid ISBN; see exact/approximate edition from Open Library; correct fields;
> add to a selected shelf; scan again and see `Already owned` with `Add another copy` option.

**Automated evidence**

- `integration/test_acceptance_scenarios.py::test_scenario_01_book_barcode_edition_shelf_and_already_owned`
  runs the whole flow over REST against the real Open Library adapter and a mocked upstream:
  - the ISBN resolves to an `EXACT_IDENTIFIER` `WORK_AND_RELEASE` candidate;
  - the person corrects the title and keeps the provider's creators and publisher;
  - the copy goes on a chosen shelf;
  - the second scan is `OWNED` with one copy and makes no provider call;
  - "Add another copy" gives the same Release a second Holding.
- `integration/test_m4_gate.py::test_a_scanned_book_shows_open_library_metadata`: the M4 gate,
  covering provenance on the committed fields.
- `frontend/e2e/scan-typed.spec.ts::"typed scan of several items in a row without a page reload"`:
  in the browser on the real Scan screen, with the live scanner running on a fake camera, the
  same code again shows "Already owned" and "1 owned"; "Add another copy" gives two holdings; the
  shelf default carries over; no reload.
- `frontend/tests/scan-candidates.test.tsx::"an ISBN hit shows edition-level confidence and commits candidate_id + confirmed_fields"`
  and `::"an edited field is the user's own value: it leaves confirmed_fields and is sent as a plain field"`:
  the edition card and the field correction.
- `integration/test_provider_adapters.py::test_policy_hosts_attribution_and_no_credentials`: the
  Open Library adapter's hosts and attribution.

**Human / device / host:** a real phone camera decoding a real book (V-09, V-01). Live Open
Library with three real books, one recent, one old and one obscure (V-11). Scanning comfort with
VoiceOver and TalkBack (V-18).

**Status:** PASS (automated) + V-09, V-11, V-18 pending.

**Deviations:** none. "Exact/approximate" is shown as the candidate's `confidence_category`
(ADR-0005).

## Scenario 2 — Unknown barcode

> Scan an unrecognized code; use guided manual entry; save provisional release with code
> preserved; find it instantly later by identifier.

**Automated evidence**

- `integration/test_acceptance_scenarios.py::test_scenario_02_unknown_barcode_manual_provisional_found_by_identifier`:
  - the code resolves to `NONE`;
  - the manual entry saves a `PROVISIONAL` Release that keeps the code (raw, normalized and
    `OPTICAL_SCAN`) and claims no provider data;
  - the code is then found by the search `identifier` filter, by free text, and as `OWNED` on
    the next scan.
- `integration/test_m2_worked_examples.py::test_8_7_unknown_upc_saved_as_provisional_release`
  (domain-model §8.7), including a wrong check digit stored only as a flagged `CUSTOM`.
- `frontend/e2e/scan-typed.spec.ts::"typed scan of several items in a row without a page reload"`:
  in the UI, an unknown code goes through "Create manually" with the code attached, and a wrong
  check digit shows the expected digit and saves nothing.

**Human / device / host:** a real phone camera (V-09) and comfort (V-18).

**Status:** PASS (automated) + V-09 pending.

**Deviations:** none.

## Scenario 3 — Film release

> Add the same film as a DVD and as a 4K UHD Blu-ray; browse one Work with two separate
> Releases/Holdings and correct format/location.

**Automated evidence**

- `integration/test_m2_worked_examples.py::test_8_2_film_dvd_bd_uhd_storefront_and_file`: one
  Work with separate DVD, Blu-ray and 4K Releases, each with its own Holding. The DVD copy and
  the 4K copy are each asserted on its own Release with its own location path and id (movie
  shelf), with per-Release owned counts and owned formats.
- Correcting a format and a location afterwards:
  `integration/test_m2_worked_examples.py::test_8_2_film_format_and_location_edit` edits a
  Release recorded as DVD to 4K UHD and moves its copy to another place (each against its
  revision), and checks the Work detail shows the 4K format and the new location, and that a stale
  revision is refused with `409`.
- `integration/test_catalog_scenarios.py::test_film_in_every_ownership_kind_without_merging`
  checks the same at the domain layer.

**Human / device / host:** none.

**Status:** PASS (automated).

**Deviations:** none.

## Scenario 4 — Combo pack

> Add one physical combo-pack holding with both DVD and Blu-ray media components; it counts as
> one box owned, not two copies.

**Automated evidence**

- `integration/test_m2_worked_examples.py::test_8_3_combo_one_release_two_formats_one_holding`:
  one Release has two formats and one Holding, and the Work's `owned_holding_count` is 1.
- `integration/test_m2_worked_examples.py::test_8_4_trilogy_one_release_three_contents_one_holding`
  checks a multi-film box: one Holding across three Works.
- `integration/test_catalog_scenarios.py::test_combo_is_one_release_with_two_formats_and_one_holding`.

**Human / device / host:** none.

**Status:** PASS (automated).

**Deviations:** none.

## Scenario 5 — TV box set

> Add a TV series release that covers seasons 1–5; accurately show season coverage and no
> unsupported episode completeness claim.

**Automated evidence**

- `integration/test_m2_worked_examples.py::test_8_5_tv_seasons_specials_and_unknown_coverage`:
  "Seasons 1–5 listed; episode coverage unverified" with the `COVERAGE_UNVERIFIED` warning, an
  unknown-coverage set, and no "complete series" in the summary label.
- `integration/test_catalog_scenarios.py::test_tv_packages_specials_and_unknown_coverage`.

**Human / device / host:** none.

**Status:** PASS (automated).

**Deviations:** none.

## Scenario 6 — Physical + digital

> Own a physical Blu-ray and separately a digital-storefront license of the same Film Work; query
> returns both kinds with correct provider/location.

**Automated evidence**

- A **Blu-ray** physical copy and a storefront licence of one Film Work, found by search query for
  each ownership kind: `integration/test_m2_worked_examples.py::test_8_2_physical_blu_ray_and_storefront_license_found_by_search`:
  - `GET /search` with `ownership_kind=PHYSICAL` plus the shelf (`location_id`) returns the Work,
    and with `STOREFRONT_ENTITLEMENT` plus the storefront (`digital_provider_id`) returns it too;
  - both kinds in one query (`PHYSICAL,STOREFRONT_ENTITLEMENT`) return it once;
  - the wrong shelf, the wrong provider and a kind that is not owned (`OWNED_FILE`) return
    nothing;
  - the Work detail shows the shelf path on the Blu-ray copy and the storefront provider on the
    licence.
- `integration/test_m2_worked_examples.py::test_8_2_film_dvd_bd_uhd_storefront_and_file`:
  - `PHYSICAL`, `OWNED_FILE` and `STOREFRONT_ENTITLEMENT` Holdings of one Work (in Work detail,
    not through search; the DVD is the physical format there, the Blu-ray test above is the
    scenario's own);
  - the shelf path on the physical copy;
  - the NAS and storefront providers on the digital ones;
  - a storefront licence refuses a shelf location (INV-04).
- `integration/test_catalog_scenarios.py::test_film_in_every_ownership_kind_without_merging`.

**Human / device / host:** none.

**Status:** PASS (automated).

**Deviations:** none. A digital licence is recorded as owned, not as perpetual (SC-10).

## Scenario 7 — Images

> Use an iPhone or Android browser to photograph an item cover and upload it; image appears on
> correct Work/Release/Holding with stripped EXIF and regenerated thumbnail.

**Automated evidence**

- `integration/test_m4_gate.py::test_a_phone_photo_persists_with_sensitive_exif_stripped`: a
  phone JPEG with GPS and orientation is attached to a Holding; the 320 and 1200 WebP variants
  carry no EXIF.
- `integration/test_images.py::test_upload_strips_exif_gps_and_applies_orientation` and
  `::test_png_webp_and_heic_are_accepted_and_sanitised` (HEIC included);
  `::test_variants_job_and_variant_route`.
- `frontend/e2e/photos.spec.ts::"upload a photo on a Work, see the 320 thumbnail and open the 1200 lightbox"`
  runs in three projects: Pixel 7, a 360 px phone and desktop.

**Human / device / host:** a real iPhone (HEIC) and an Android camera, then a server-side check
that no EXIF or GPS survived (V-10). Photo comfort (V-18).

**Status:** PASS (automated) + V-10, V-18 pending.

**Deviations:** none.

## Scenario 8 — Reading history

> Two household people independently complete the same book; one rereads it; record all three
> sessions, including ability to log an unowned book.

**Automated evidence**

- The M5 gate:
  - `integration/test_m5_gate.py::test_two_people_log_the_same_book`;
  - `::test_one_person_rereads_it_and_history_is_preserved`;
  - `::test_an_unowned_book_is_logged`;
  - `::test_no_person_sees_or_edits_ungranted_history`.
- `frontend/e2e/activity.spec.ts::"two people, a reread and an unowned book: separate histories and no ungranted access"`.

**Human / device / host:** none.

**Status:** PASS (automated).

**Deviations:** none.

## Scenario 9 — AI assist

> From a cover photo, optional model proposes a candidate with evidence; user approves/corrects
> before commit; turning AI off does not block normal entry.

**Automated evidence**

These run against a fake OpenAI-compatible server through the real `OutboundClient`.

- `integration/test_ai_photo.py::test_cover_photo_of_a_new_item_to_a_confirmed_entry_with_the_photo`;
  `integration/test_ai.py::test_cover_photo_to_candidate_then_a_person_accepts`,
  `::test_text_analysis_cross_checks_identifiers`,
  `::test_rerun_stages_one_new_candidate_per_analysis_and_creates_no_canonical_rows` and
  `::test_adversarial_output_is_rejected_as_data`.
- AI off: `integration/test_ai.py::test_disabled_by_default_makes_no_request_of_any_kind` and
  `::test_ai_off_intake_is_unchanged`.
- `frontend/e2e/ai.spec.ts::"use a photo on /add: notice, suggestion, edit one field, commit with the photo kept"`,
  `::"a photo of an existing title: ask AI, accept with an explicit overwrite"` and
  `::"the model fails (HTTP 500): a clear message, and the entry is finished by hand"`.
- `frontend/e2e/ai-off.spec.ts::"AI off: the API says so and nothing AI-related is visible except one read-only Settings line"`.
  Every other e2e project also runs with AI off.

**Human / device / host:** a live hosted model and a LAN model server, with a packet capture
showing nothing is sent while AI is off (V-15).

**Status:** PASS (automated) + V-15 pending.

**Deviations:** none. AI is off by default, and only a person can start an analysis (ADR-0013).

## Scenario 10 — Agent reads

> An authorized agent (reference: Malcador via Hermes) answers "Which of my films are only on
> DVD?" or "Which books have I finished this year?" from authenticated structured API/MCP results.

**Automated evidence**

- `integration/test_acceptance_scenarios.py::test_scenario_10_agent_answers_dvd_only_and_finished_this_year`:
  - an agent token scoped to read the catalog and one person's activity asks both questions over
    the official MCP SDK client, REST and `slipcasectl`, and gets the same answer on each;
  - the film owned on DVD and 4K is excluded;
  - last year's completed read is excluded by `completed_year`.
- `integration/test_m6_gate.py::test_m6_09_reference_agent_story`: the reference agent's story
  over MCP.
- `integration/test_mcp.py::test_m2_gate_films_owned_only_on_dvd` and
  `::test_query_activity_and_get_work_see_only_granted_people`.

**Human / device / host:** Hermes "Malcador" connected to the real `/mcp` (V-04), and a token
scoped to one person over MCP and the CLI (V-13).

**Status:** PASS (automated) + V-04, V-13 pending.

**Deviations:** the automated agent is a scripted MCP SDK client, not a language model. The
reference agent itself is V-04/V-13. The M6 review's I-11 noted that the M6-09 fixture's
DVD-only query returned no films. It is closed: the M6 gate and the scenario-10 test both assert
a positive answer (`docs/reviews/m6-review.md`).

## Scenario 11 — Agent writes

> The agent dry-runs, then adds a high-confidence authorized holding, and submits a low-confidence
> metadata correction that lands in the review queue (directly or via review fallback). Agent
> identity, sponsor and decision are auditable.

**Automated evidence**

- `integration/test_m6_gate.py::test_m6_09_reference_agent_story`, over the official MCP client:
  - a dry run, then an add with exact-identifier evidence;
  - a correction filed directly and one filed through `review_fallback`;
  - the sponsor approves one and rejects the other;
  - the audit names the agent and the sponsor for every action, and the reviewer on what an
    approval applied.
- The M6 gate parity tests: `::test_review_required_is_identical_over_rest_mcp_and_cli`,
  `::test_a_destructive_holding_change_is_reviewed` and
  `::test_an_agent_image_delete_is_refused_with_no_proposal`.
- `integration/test_catalog_m1_gate.py::test_agent_dry_runs_then_adds_a_second_copy`;
  `integration/test_catalog_idempotency_audit.py::test_agent_writes_record_the_sponsor`.
- `frontend/e2e/review.spec.ts::"an agent's proposal is approved from the queue and the change appears"`
  and `::"stale: a person's edits since the proposal survive approval, also through a second conflict"`.

**Human / device / host:** Hermes "Malcador" with a write-and-propose token (V-14).

**Status:** PASS (automated) + V-14 pending.

**Deviations:** none.

## Scenario 12 — Scanner security

> Phone-camera scanning works at the documented HTTPS hostname without exposing the app publicly.

Nothing automated can show a phone camera working at that hostname. The hostname-and-phone part of
this scenario rests on **V-01** (the scanner on real phones over trusted HTTPS), **V-03** (the
HTTPS route is chosen, phones trust it, nothing is public) and **V-09** (the device matrix on the
Scan screen). What the tests below prove is the app's side of it: the scanner starts only in a
secure context, the app refuses hosts it was not configured for, and it works behind a
TLS-terminating proxy and with its own TLS files.

**Automated evidence**

- In a secure context the live scanner really starts and stays running across items:
  `frontend/e2e/scan-typed.spec.ts::"typed scan of several items in a row without a page reload"`
  (a fake camera in Chromium, which is not a phone).
- The scanner never asks for the camera outside a secure context:
  `frontend/tests/scanner.test.ts::"is secure-context gated: never calls getUserMedia when insecure"`.
- Nothing is exposed beyond the configured host:
  - `integration/test_security_hardening.py::test_a_foreign_host_is_refused_on_every_route_before_anything_else`;
  - `integration/test_host_origin.py::test_configured_rejects_foreign_host`;
  - `integration/test_setup_api.py::test_setup_through_a_tls_terminating_proxy`.
- Built-in TLS files are checked at runtime: `unit/test_config.py::test_tls_files_checked_at_runtime`.
- Operator-provided TLS startup is covered by `integration/test_data_dir.py::test_operator_tls_uses_the_configured_port`.

**Human / device / host:**
- the scanner checklist on iPhone Safari and Android Chrome and Firefox over trusted HTTPS (V-01);
- choosing the HTTPS route on `garage-agent` and confirming it is not public (V-03);
- the device matrix on the real Scan screen (V-09).

**Status:** PASS (automated) + V-01, V-03, V-09 pending.

**Deviations:** emulation is not a physical camera test (plan §15.1). The scenario's claim about a
phone at the documented HTTPS hostname is **not** established by the automated evidence: it is
V-01, V-03 and V-09, and is open until they are recorded.

## Scenario 13 — Restart/restore

> Container restart preserves data and uploaded images; a backup restores catalog, holdings, user
> activity and photos to a clean instance.

**Automated evidence**

- `integration/test_acceptance_scenarios.py::test_scenario_13_restart_keeps_everything_and_its_backup_restores_cleanly`:
  - a restarted app over the same data directory serves every exported table row unchanged, the
    photo's variant bytes and its master checksum;
  - that instance's backup then restores the same rows and photo bytes into a clean directory.
- `integration/test_restore_atomic_swap.py::test_verify_and_publish` checks the active generation
  and completion record. `::test_killed_restore_preserves_generation` kills a restore during
  staging and after verification, then starts the app and checks its catalog.
- The M8-03 restore drill:
  - `integration/test_restore.py::test_clean_instance_restore_brings_everything_back`;
  - `::test_restored_instance_serves_search_images_and_logins`;
  - `::test_a_damaged_archive_changes_nothing`.
- `integration/test_backup_archive.py::test_archive_holds_db_every_referenced_image_manifest_and_export`.
- `integration/test_images.py::test_images_survive_a_restart`.
- `integration/test_upgrade_rehearsal.py::test_failed_upgrade_is_safe_and_recovery_by_restore_is_reproducible`.
- Scripted against the real image: `scripts/m1_gate_demo.sh` (restart without loss) and
  `scripts/restore_drill.sh` (`make restore-test`). Both were run on 2026-11-09; see
  "Commands run".

**Human / device / host:** a restart on `garage-agent` (V-05), and the real-host backup, restore
and upgrade-rollback drill (V-16).

**Status:** PASS (automated) + V-05, V-16 pending.

**Deviations, accepted in api-contract §15 B9 and the ADR-0007 amendment:**
- agent tokens come back from a restore as identities that must be rotated, because their hashes
  are redacted from archives;
- sessions do not survive a restore;
- provider keys are re-entered after a restore (security.md §6).

## Scenario 14 — No provider/AI connectivity

> Disable all providers and models; manual cataloging, search, and reading history continue to
> function.

**Automated evidence**

- `integration/test_acceptance_scenarios.py::test_scenario_14_no_providers_or_ai_manual_search_and_history_work`:
  - every provider is disabled and AI is off by default (`AI_UNAVAILABLE`);
  - a scanned code resolves to `NONE`;
  - a manual entry, a search and a reading-history entry all work;
  - the provider upstream received no request.
- `integration/test_m4_gate.py::test_turning_providers_off_leaves_functionality_intact`;
  `integration/test_resilience.py::test_provider_outage_keeps_manual_intake_working` and
  `::test_ai_outage_on_a_photo_leaves_nothing_staged_and_manual_intake_works`;
  `integration/test_providers.py::test_providers_are_off_by_default`.
- `frontend/e2e/metadata-optional.spec.ts::"providers off: Find metadata explains it is optional, search degrades, editing still works"`
  and the AI-off e2e test of scenario 9.

**Human / device / host:** none. The V-15 packet capture with AI off adds to this.

**Status:** PASS (automated).

**Deviations:** none.

## Scenario 15 — API correctness

> Invalid token cannot read records; read-scoped token cannot mutate; identical idempotent commit
> calls do not double-add an item.

**Automated evidence**

- `integration/test_acceptance_scenarios.py::test_scenario_15_invalid_and_read_tokens_and_idempotent_commits`:
  - an invalid token gets 401 over REST and MCP, and exit 3 from the CLI, which never prints it;
  - a read-only token gets `INSUFFICIENT_SCOPE` over all three surfaces and writes nothing;
  - identical holding creates, sequential and six concurrent with one key, add exactly one copy
    each;
  - an MCP replay with the same `idempotency_key` returns the same copy with
    `idempotent_replayed`.
- The full agent permission negative suite, generated from the route registry and `tools/list`:
  - `integration/test_permission_matrix.py::test_route_refuses_the_credential`;
  - `::test_tool_refuses_the_credential`;
  - `::test_cli_refuses_the_credential`;
  - `::test_every_agent_reachable_route_is_probed_for_each_bad_credential`.
- `integration/test_catalog_idempotency_audit.py::test_concurrent_identical_requests_produce_one_holding`
  and `::test_read_only_token_cannot_write`;
  `integration/test_intake_commit.py::test_concurrent_retries_produce_one_holding`.
- `frontend/e2e/scan-retry.spec.ts::"a commit whose response is lost is retried with the same key and saves exactly one copy"`.
- `clients/slipcasectl/tests/test_live_server.py::test_bad_token_is_exit_3` and
  `::test_read_only_token_cannot_add`. These are opt-in and need a live server. They were run
  against a disposable instance on 2026-11-09 and passed.

**Human / device / host:** none.

**Status:** PASS (automated).

**Deviations:** none.

## Scenario 16 — Fresh third-party install

> On a clean Linux host (one amd64, one arm64), following only the README: pull the published
> image, start it with compose under a non-default UID, claim it with the setup code from the
> log, add a first item manually, and produce a backup in `/backups`.

**Automated evidence**

- `make smoke` (`scripts/install_smoke.sh`), against the real image:
  - an empty volume owned by an arbitrary UID (4321);
  - a read-only root and all capabilities dropped;
  - the setup code read from the log;
  - `POST /setup` and `/readyz`;
  - a restart;
  - **a backup written by the real image under that UID**: `slipcase-admin backup`, then
    `ls /backups` lists an `slipcase-backup-*.zip` owned by the container UID, and
    `restore --verify-only` accepts it.
- `scripts/m1_gate_demo.sh` goes on from setup to a first manual item.
- The release workflow smokes and scans each pushed per-platform digest, amd64 and arm64:
  `unit/test_release_workflow.py::test_the_pushed_per_platform_digests_are_smoked_and_scanned`,
  `::test_build_pushes_both_platforms_by_digest_with_attestations` and
  `::test_release_assets_are_pinned_to_the_tag`.
- First run:
  - `integration/test_setup_api.py::test_empty_db_prints_a_code_and_restart_rotates_it`;
  - `::test_concurrent_claims_let_exactly_one_succeed`;
  - `::test_after_the_first_user_setup_gives_409`.
- A backup in `/backups`:
  - `integration/test_backup_archive.py::test_cli_backup_writes_an_archive_and_records_it`;
  - `::test_post_queues_one_backup_job_and_get_reports_it`;
  - `::test_worker_tick_runs_a_scheduled_backup`;
  - `frontend/e2e/backups.spec.ts::"an admin backs up from Settings; a non-admin sees no button and gets 403"`.
- The README's links and the docs index are checked by `unit/test_doc_links.py`.

**Human / device / host:** someone other than the maintainer installs on clean amd64 and arm64
VMs from the README alone (V-06).

**Status:** PASS (automated) + V-06 pending.

**Deviations:** V-06 is **blocked until the repository and the ghcr package are public**. They are
private until v1.0 (`docs/release.md` "Going public"; V-06). The scenario's final proof is
therefore after publication, not before the tag. CI's install test (spec §13) is manual-only
during the build-from-scratch phase. `make ci` is its local equivalent, and the triggers are
re-enabled before going public (plan M8-11).

## Scenario 17 — Plain-HTTP degraded mode

> Over plain HTTP on the LAN, the live scanner is clearly unavailable with guidance, while
> photo-capture scanning and typed codes still add an item.

**Automated evidence**

- These run on a non-loopback host name over plain HTTP, where `window.isSecureContext` is false:
  - `frontend/e2e/scan-photo.spec.ts::"plain HTTP (non-secure context): no camera attempt, the photo path resolves and adds"`:
    photo capture decodes a barcode image in the browser and adds an item, with no camera
    request;
  - `frontend/e2e/scenario-17.spec.ts::"plain HTTP: the live scanner is unavailable with guidance and a typed code adds an item"`:
    the typed-code half, written for M8-10.
- `frontend/tests/scan-page.test.tsx::"insecure context: explains, never calls getUserMedia, typed entry resolves via the API"`.
- Cookies in degraded mode:
  `integration/test_security_hardening.py::test_plain_http_degraded_mode_cookie_keeps_httponly_and_samesite`.

**Human / device / host:** on both phone platforms over the LAN address, photo capture opens the
camera and decodes on the device (V-02), plus the plain-HTTP rows of V-09.

**Status:** PASS (automated) + V-02, V-09 pending.

**Deviations:** plain HTTP has no `Secure` cookie and allows LAN sniffing. This is accepted for
the degraded mode by the maintainer (security.md T15).

## Scenario 18 — Agent onboarding

> An administrator creates an agent in Settings, pastes the generated MCP config into an MCP
> client (reference: Hermes), and the agent completes a search, a dry-run add and a proposal using
> only the agent guide and tool descriptions.

**Automated evidence**

- `integration/test_acceptance_scenarios.py::test_scenario_18_pasted_snippet_search_dry_run_add_and_proposal`:
  1. An admin issues a token through the Settings API and fetches its snippets. The secret
     appears in none of them.
  2. The generic MCP JSON is pasted into the official MCP SDK client with only
     `${SLIPCASE_TOKEN}` filled in.
  3. Every tool in the Hermes allowlist has a description, and the agent guide resource is read.
  4. A search by identifier, a dry-run add that writes nothing, and a proposal that lands
     `PENDING` in the review queue.
- `frontend/e2e/agents.spec.ts::"issue, copy, use, revoke: the revoked token fails on the next request"`:
  Settings → Agents in the browser (issue, copy the Hermes snippet, use, revoke).
- `integration/test_agent_tokens_admin.py::test_pasted_http_snippet_connects_with_only_the_env_var_filled_in`,
  `::test_snippet_allowlist_is_the_tools_the_token_scopes_can_use` and
  `::test_snippets_reference_the_env_var_never_the_token`.
- `integration/test_mcp.py::test_hermes_allowlists_and_the_agent_guide_name_served_tools`.
- M6-08: a fresh agent, not the reference one, completed `docs/agent-sample-tasks.md` from the
  guide, the skill and the tool schemas alone (M6 gate note in the plan).

**Human / device / host:** the pasted Hermes snippet connecting Malcador (V-04).

**Status:** PASS (automated) + V-04 pending.

**Deviations:** the automated client is scripted, as in scenario 10. The language-model part was
M6-08's fresh-agent run.

## Release security/privacy review

Done 2026-11-09 against `docs/security.md` (§6, §7, §8 T1–T19, §9) and
`docs/security-test-matrix.md`.

**Threat model coverage.** Every threat row T1–T19 has a control and at least one test in the
matrix, with one exception that this review found: **T6 and T7 had no row.** They are host-trust
threats: an agent with a shell on the host, or in the `docker` group. Their main controls are
deployment ones (a separate Unix account, no `/data` bind, not in the `docker` group), and their
residual risk is accepted in security.md §8. The application's part of the control is now
tested, in a new "Host isolation (T6, T7)" section of the matrix:

- `integration/test_data_dir.py::test_preflight_creates_private_dirs`: `/data` is `0700`;
- `integration/test_admin_cli.py::test_doctor_warns_when_the_data_dir_is_readable_by_others`
  (new): `doctor` flags a readable `/data`;
- `clients/slipcasectl/tests/test_mcp_bridge.py::test_no_cli_module_can_reach_the_database_docker_or_the_host`
  (new): no CLI module imports the server package, SQLite, an ORM, Docker or a process launcher.

Severity P3: a gap in the evidence, not in the product. It is fixed.

**Privacy promises checked against the code**

| Promise | How it was checked | Result |
|---|---|---|
| No telemetry or phone-home | Grepped `backend/slipcase`, `frontend/src`, `index.html` and both `pyproject.toml`/`package.json` for outbound HTTP clients (`httpx`, `requests`, `urllib`, `aiohttp`, `http.client`, `socket`, `fetch`, `XMLHttpRequest`, `sendBeacon`, `WebSocket`, `EventSource`) and analytics SDKs (`sentry`, `posthog`, `segment`, `mixpanel`, `plausible`, `gtag`, `datadog`, `newrelic`, `opentelemetry`, update checks) | Pass. The only outbound client is `providers/http.py` `OutboundClient`, used by the provider service and the AI client. `healthcheck.py`'s `http.client` calls `127.0.0.1` only. The SPA's `fetch`/`XMLHttpRequest` calls are same-origin, and CSP is `connect-src 'self'`. No analytics dependency. `unit/test_frontend_html_sinks.py` and `make check-assets` keep third-party URLs out of the SPA. |
| Outbound requests only to enabled providers | `ProviderService.enabled()` filters by `PROVIDERS_ENABLED` or the stored per-provider setting, which is off when unset. Every request goes through `OutboundClient`'s per-provider host allowlist (T11). The AI client is built only when `AI_ENABLED` is true. | Pass: `integration/test_providers.py::test_providers_are_off_by_default`, `::test_redirects_are_followed_only_within_the_allowlist`, `::test_hosts_resolving_to_non_public_addresses_are_refused`; `integration/test_m4_gate.py::test_a_scanned_book_shows_open_library_metadata` (books never reach TMDB); `integration/test_acceptance_scenarios.py::test_scenario_14_no_providers_or_ai_manual_search_and_history_work`. The conftest makes any real DNS or transport use fail every backend test. |
| Secrets never logged | The log scrubber (security.md §7), route-template access logs, and the AI path logging only ids, sizes and hashes | Pass: `unit/test_log.py::test_scrubber_masks_corpus`; `integration/test_auth_api.py::test_logs_contain_no_credentials`; `integration/test_runtime_api.py::test_access_log_uses_route_template_and_no_query`; `integration/test_ai.py::test_logs_carry_no_key_bytes_prompt_or_model_text`, `::test_settings_show_ai_without_the_key`. |
| EXIF stripped | Every upload is re-encoded to a sanitised master; variants are WebP without EXIF | Pass: `integration/test_images.py::test_upload_strips_exif_gps_and_applies_orientation`; `integration/test_m4_gate.py::test_a_phone_photo_persists_with_sensitive_exif_stripped`. A real phone is V-10. |
| Backups and exports leave secrets out | security.md §6, api-contract §15 B4 | Pass: `integration/test_backup_archive.py::test_secrets_staging_sessions_and_token_hashes_are_excluded`; `integration/test_export.py::test_json_export_is_versioned_complete_and_secret_free`; `integration/test_restore.py::test_restored_token_does_not_authenticate_before_rotation`. |
| AI off by default | `AI_ENABLED` defaults to false, and no client is built or name resolved while it is | Pass: `unit/test_config.py::test_defaults_match_adr_0010`; `integration/test_ai.py::test_disabled_by_default_makes_no_request_of_any_kind`; `frontend/e2e/ai-off.spec.ts::"AI off: the API says so and nothing AI-related is visible except one read-only Settings line"`. Live packet capture is V-15. |

**Supply chain (T19).** `make audit` and `make image-scan` were last recorded on 2026-11-08: no
known vulnerabilities and no fixable HIGH or CRITICAL finding (security.md §11). They need the
network and were not re-run for this record. Re-run both before tagging (docs/release.md
checklist).

**Open findings carried into the release.** Neither is a P0–P2 security issue.

- Under a saturating read load, a concurrent writer can still wait past `busy_timeout`. It now
  answers `503 STORAGE_UNAVAILABLE` (`database_busy`, `Retry-After: 1`) with nothing stored, so a
  retry with the same key is safe; request threads are capped (`REQUEST_THREADS`, docs/concurrency.md)
  so readers starve the writer less. It does not appear at household pace, and nothing is
  corrupted or duplicated (`integration/test_resilience.py::test_a_lock_held_past_the_timeout_is_503_database_busy_and_the_retry_adds_one_holding`).
  The saturation row is re-measured after the merge (docs/performance.md); on `garage-agent`, V-17.
- Archive confidentiality depends on where the archive is stored. At-rest encryption is out of
  scope for the MVP (T14; deployment.md §6).

## Findings

| Sev | Finding | Disposition |
|---|---|---|
| P2 | `make test-backend` failed on the base branch (`m8-hardening` at `ac72406`). `unit/test_doc_links.py::test_the_docs_index_lists_every_document` failed because the merge of wave 1-C added `docs/performance.md` after wave 2 had added the docs-index check, and the index never gained the new file. | Fixed: `docs/README.md` lists `performance.md` and `acceptance.md`. |
| P3 | security.md T6/T7 (host-trust threats) had no row in `docs/security-test-matrix.md`, and the app's part of the control had only partial tests | Fixed: "Host isolation (T6, T7)" matrix section; new `integration/test_admin_cli.py::test_doctor_warns_when_the_data_dir_is_readable_by_others` and `clients/slipcasectl/tests/test_mcp_bridge.py::test_no_cli_module_can_reach_the_database_docker_or_the_host` |
| P3 | Three opt-in CLI live-server tests have been stale since the M6 review policy: `clients/slipcasectl/tests/test_live_server.py::test_m1_gate_agent_flow`, `::test_m2_catalog_scenario` and `::test_m3_scan_scenario`. They have an agent token create unverified Works and Releases directly, which now correctly answers `REVIEW_REQUIRED` (SC-05, ADR-0006). `make test-cli` skips them without a live server, so nothing caught the drift. | Marked `xfail(strict=True)` at M8-10. **Fixed in M8 review round 1B (R1B-12):** the mark is gone and the three flows were rewritten for the review policy. A person (REST) creates the VERIFIED Release and approves the proposals; the agent adds copies with `EXACT_IDENTIFIER` evidence and files the rest with `--review-fallback proposal`; `REVIEW_REQUIRED` (exit 7) is asserted only at the steps where it is expected. They are still opt-in and ran against a live server (see "Commands run"). |

## M8 gate status

> Release only after a *successful restore drill*, at least one real phone-scanning pass per
> platform, the full agent permission negative test suite, and a clean-host install from the
> published image. (implementation-plan M8)

| Condition | Status | Evidence / what remains |
|---|---|---|
| Successful restore drill | **Ready, needs V-16 at first install** | Automated: `integration/test_restore.py`, `integration/test_upgrade_rehearsal.py`, the scenario-13 test. `make backup && make restore-test` ran locally on 2026-11-09 (see "Commands run"). Real host: V-16. |
| At least one real phone-scanning pass per platform | **Pending V-01, V-02, V-09 (and V-10) at first install** | Emulated e2e passes in Chromium with a fake camera, and on plain HTTP with photo capture. iPhone Safari and Android Chrome are not tested yet. |
| Full agent permission negative test suite | **PASS (automated)** | `integration/test_permission_matrix.py`: every REST route, MCP tool and CLI command, with each bad credential (security-test-matrix.md "Agent permission negative suite"). A real agent adds V-14. |
| Clean-host install from the published image | **Ready, needs V-06 after publication** | `make smoke` and `scripts/m1_gate_demo.sh` against a locally built image. The release workflow smokes each pushed per-platform digest. The published image is private until v1.0, so V-06 can run only after going public (docs/release.md). |

**Release decision:** the release is not shipped until V-01/V-02/V-09, V-16 and V-06 are recorded
in `docs/verification-pending.md`. Everything that can be checked from a checkout passes.

## Commands run (2026-11-09, this branch)

| Command | Result |
|---|---|
| `make lint` (ruff, ruff format, mypy, ESLint, tsc, for the backend, frontend and CLI) | pass |
| `make test-backend` | 2997 passed, 0 skipped (after M8 review round 3). Measured with `cd backend && uv run pytest --collect-only -q \| tail -1` (2997 collected) and the `make test-backend` run itself; the number is the same with or without `clients/slipcasectl/.venv` (the doc-link test skips `.venv` and `node_modules`, which earlier changed the count by one case per Markdown file a venv holds) |
| `make test-cli` | 368 passed, 6 skipped (the opt-in live-server tests) |
| The CLI live-server tests against a disposable instance (`SLIPCASECTL_LIVE_URL`/`_TOKEN`/`_READONLY_TOKEN`, plus `_ADMIN_USER`/`_ADMIN_PASSWORD` for the sponsor flows; server on a temporary `DATA_DIR`, admin and tokens from `slipcase-admin`) | 6 passed, 0 xfailed (round 1B rewrote the three flows) |
| `cd frontend && pnpm test` (Vitest) | 26 files, 339 tests passed |
| `make test-e2e` (Playwright, 17 projects incl. `scenario-17.spec.ts`) | 71 passed |
| `make seed-demo backup restore-test` (disposable `DEV_DATA`) | backup verified (12 Works, 14 Holdings, 9 activity sessions); restore drill OK: schema current, search index rebuilt, 4 tokens to rotate. The demo seed has no photos; restores with photos are covered by `integration/test_restore.py` and the scenario-13 test. |
| `make smoke` (image built from this tree, arm64, UID 4321, read-only root, cap-drop ALL) | install smoke PASS, including a backup written to `/backups` by the container UID and `restore --verify-only` on it |
| `GATE_IMAGE=slipcase:smoke scripts/m1_gate_demo.sh` | M1 GATE DEMO PASS, including the restart without loss |

Not re-run, because they need the network: `make audit` and `make image-scan`. They were clean on
2026-11-08 (security.md §11). Re-run both before tagging.
