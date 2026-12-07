# Accession — Outage and restart behaviour (M8-08)

Status: M8, 2026-11-08. Sources: plan §14 M8-08, §3.4 (jobs), §10.3; ADR-0004 (SQLite),
ADR-0007 (image storage); api-contract §3 (errors), §5 (idempotency).

What happens to data when something outside the app fails: a provider or the AI endpoint is
down, SQLite is busy, the disk is full, a client disconnects, the process dies, or a token is
revoked mid-flow. The guarantee in every case is the same: **no silent corruption and no
duplicate Holding**. A write either commits whole or leaves nothing (no row, no image file, no
idempotency record), and a retry with the same `Idempotency-Key` is always safe.

The tests are in `backend/tests/integration/test_resilience.py` (abbreviated `R::` below). Faults
are injected, never real:

- outages are `httpx.MockTransport` handlers that raise;
- the SQLite writer lock is held by a second connection;
- a full disk is `OSError(ENOSPC)` from `os.fsync`, or a genuine `SQLITE_FULL` (a
  `max_page_count` cap);
- a killed process is a `BaseException` that nothing in the app catches;
- a restart is a second `create_app` over the same `$DATA_DIR`.

After each scenario the test checks `PRAGMA integrity_check`, `PRAGMA foreign_key_check`, search
index drift (`search_index.find_drift`), orphan files under `images/` and the AI staging area, and
that no Holding was created twice.

## Scenarios

| Scenario | Test | Behaviour |
|---|---|---|
| Metadata provider offline: connection refused, DNS failure, timeout | `R::test_provider_outage_keeps_manual_intake_working[connect-refused,dns-failure,timeout]` | `POST /intake/resolve` still answers `200` from local data (`match_status: NONE`, no candidates). `POST /metadata/search` gives `503 PROVIDER_UNAVAILABLE` (`reason: all_failed`). Manual `POST /intake/commit` gives `201` with exactly one Work, Release, identifier and Holding. `POST /works/{id}/enrich` queues a job that goes back to `PENDING` with backoff and stages no candidate. Only the provider negative cache (`ERROR` rows, short TTL) is written. |
| AI endpoint offline (description) | `test_ai.py::test_failures_leave_a_failed_job_and_manual_entry_works` (M7) | The analysis job is `FAILED` (`ai_unreachable`, `ai_timeout`, …) after one attempt, there is no candidate, and manual entry works. |
| AI endpoint offline (photo of a new item) | `R::test_ai_outage_on_a_photo_leaves_nothing_staged_and_manual_intake_works` | `202`, then `FAILED` (`ai_unreachable`) after exactly one request. The staged photo is purged, no image is created, and a manual scan commit gives `201`. |
| SQLite busy briefly (another writer holds the lock for less than `busy_timeout`) | `R::test_a_brief_lock_is_waited_out_and_the_entry_commits_once` | The write waits for the lock (`busy_timeout`, 5 s in production) and commits once: `201`, one Holding. |
| SQLite locked past `busy_timeout` | `R::test_a_lock_held_past_the_timeout_is_503_database_busy_and_the_retry_adds_one_holding`, `test_mcp_writes.py::test_a_busy_database_is_the_same_503_as_a_tool_error` | `503 STORAGE_UNAVAILABLE` with `details: {reason: database_busy}` and `Retry-After: 1`, with no driver text; an MCP tool returns the same envelope as a tool error. The transaction was never started (or was rolled back), so nothing is stored: no row, no idempotency record, and the staged image file is removed. A retry with the same key then gives `201` (not a replay, because nothing was stored), and a further retry replays. One Holding. |
| Disk full on the image write (`ENOSPC` on the master) | `R::test_disk_full_on_the_image_write_leaves_no_file_and_no_row` | `503 STORAGE_UNAVAILABLE` with `details: {reason: disk_full}` and `Retry-After: 60`; no path is named. There is no image, job, audit or idempotency row and no temp file. Once space is back, the same key gives `201`. |
| Disk full on the database write (`SQLITE_FULL`) | `R::test_disk_full_on_the_database_write_rolls_the_entry_back` | The same `503 STORAGE_UNAVAILABLE` (`disk_full`), also when SQLite has already rolled the transaction back itself and the error surfaces as a failed `ROLLBACK TO SAVEPOINT`. Nothing is stored, a second attempt gives the same answer, and reads still work. |
| Disk full at the commit of an upload | `R::test_disk_full_at_the_commit_of_an_upload_removes_the_staged_file` | The master file is written just before the commit (ADR-0007 rule 5). When the commit fails, the file is removed again: `503`, with no file and no row. A retry gives `201`. |
| Disk full while the variants job writes | `R::test_disk_full_while_writing_variants_retries_the_job_cleanly` | The `IMAGE_VARIANTS` job goes back to `PENDING` with backoff and leaves no variant or temp file. The image shows `variants: []` and the master is intact. The next attempt makes both variants. |
| Interrupted upload (client disconnects mid-body), multipart image and JSON entry | `R::test_an_interrupted_upload_leaves_nothing_behind[multipart-image,json-entry]` | `400` for both (the client is gone). No row, no image file, and nothing is left in the multipart spool directory. Before M8-08 the multipart case gave an unhandled `500` with a logged traceback. |
| Job killed mid-run, then restart (`IMAGE_VARIANTS`, reclaimable) | `R::test_a_variants_job_killed_mid_run_is_reclaimed_after_restart_without_duplicates` | The job stays `RUNNING` under its lease. A restart while the lease is valid neither reclaims nor re-claims it. After expiry it is reclaimed (`PENDING`), then succeeds on attempt 2. There are exactly two variants, the 320 px file of the killed attempt is replaced (deterministic key) rather than orphaned, and there is one job row. |
| Job killed after staging, before recording success (`METADATA_FETCH`, reclaimable) | `R::test_a_metadata_fetch_killed_after_staging_reuses_its_candidates_after_restart` | Reclaimed after the lease expires, and succeeds on attempt 2. The re-run reuses the identical open candidates, so the count is unchanged and no other table moves. |
| Job killed mid-request (`AI_CANDIDATE`, not reclaimable) | `R::test_an_ai_job_killed_mid_request_is_failed_and_never_resent_after_restart` | After the lease expires the job is `FAILED` ("not retried"), never re-sent (one model request in total, api-contract §14.1 I8), and has no candidate. |
| Response lost, server restarts, client retries with its key | `R::test_a_lost_response_retried_after_restart_replays_and_adds_one_holding` | The second process replays the stored result (`Idempotent-Replayed: true`, same body). One Holding and one idempotency record. |
| Process dies before the commit, restart, retry | `R::test_a_crash_before_the_commit_then_restart_and_retry_adds_one_holding` | The open transaction dies with the process and nothing is stored. After restart the same key creates the entry once (`201`, not a replay), and a further retry replays. One Holding. |
| Token revoked between two steps of an agent flow (resolve → dry run → commit) | `R::test_a_token_revoked_between_two_steps_of_an_agent_flow_writes_nothing` | Steps before the revocation succeed. The commit and its retry with the same key give `401 UNAUTHENTICATED` (`reason: revoked`). Nothing is written except the revocation's own audit row. |
| Token revoked between MCP calls | `test_mcp_writes.py::test_revoked_token_cannot_write`, `test_mcp.py::test_a_tool_call_succeeds_and_revocation_stops_the_next_one` (M6) | The next call is refused by the `/mcp` gate and nothing is written. |
| Token revoked or user disabled while a job is queued | `test_jobs.py::test_a_revoked_token_cannot_run_its_queued_job`, `::test_a_user_who_lost_access_cannot_run_their_queued_job` (M4) | The job fails with `actor_not_allowed`, and nothing is written in the actor's name. |
| Concurrent retries of one scan | `test_intake_commit.py::test_concurrent_retries_produce_one_holding` (M3) | One Holding (`BEGIN IMMEDIATE` serialises the idempotency check). |
| Busy lock under the job worker | `test_jobs.py::test_a_busy_claim_logs_one_warning_and_the_next_poll_runs_the_job`, `::test_a_busy_heartbeat_warns_and_keeps_the_lease` | The claim (or a purge or recovery step) that finds the lock held logs one warning without a traceback and is retried at the next poll. A heartbeat that finds it held warns and keeps the lease; the next beat retries. |
| Disk-full classification | `R::test_only_a_full_volume_counts_as_disk_full` | Only `ENOSPC`/`EDQUOT` and `SQLITE_FULL` count; a locked database or `EACCES` does not. |

## Error codes

- **Full volume** gives `503 STORAGE_UNAVAILABLE`, `details.reason: disk_full`, `Retry-After: 60`.
  This is new in M8-08; it was an unexplained `500` before. Free space, then retry with the same
  `Idempotency-Key`. The CLI exits 8 (server error).
- **Database locked for longer than 5 s** gives `503 STORAGE_UNAVAILABLE`,
  `details.reason: database_busy`, `Retry-After: 1`, rolled back, nothing stored (it was a bare
  `500` before M8). It is rare: `accession-admin` or a backup snapshot holding the writer lock
  that long, or a burst of readers starving the writer (`REQUEST_THREADS`, `docs/concurrency.md`).
  Retry with the same `Idempotency-Key`. The backup gate's `503 MAINTENANCE_IN_PROGRESS` has the
  same envelope and a `Retry-After` header (10 s, plus `details.retry_after_seconds`).
- **Provider down** gives `503 PROVIDER_UNAVAILABLE` only on routes that need a provider. Resolve,
  manual entry, search and history never depend on one.

## Out of scope

- **Really filling a disk, pulling power, kernel crashes.** SQLite's WAL with
  `synchronous=NORMAL` guarantees an atomic, consistent database after power loss (the last
  transactions may be lost, but never half-applied). Image files are written to a temp file,
  `fsync`ed and renamed. A master whose row never committed can stay on disk after a power cut
  between the file write and the commit. That is an unreferenced file (never served, never
  backed up as an image), not corruption.
- **Variant files of a job killed with SIGKILL whose re-run produced different bytes.** The keys
  are deterministic for the same master and encoder, so this does not happen today. A library
  upgrade between the crash and the restart could leave one unreferenced file.
- **Backup, restore and migration failure:** M8-02 to M8-04.
