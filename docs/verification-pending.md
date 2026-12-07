# Verification pending (needs the maintainer, a device, or an external system)

Items are built and tested as far as possible locally; the step below must be done by a human
(or on real hardware / external services) before the related gate is fully closed. Update the
Result column with date, device/browser versions and outcome.

**Scheduling (maintainer decision, 2026-11-07):** these items are run together when the first
version is installed on the maintainer's Hermes server (`garage-agent`), not milestone by
milestone. Until 2026-12-05 the M8-12 guide `guides/garage-agent-hermes.md` held both that install
and the checks; it is now split. The install is
[guides/garage-agent-hermes.md](guides/garage-agent-hermes.md) (the ordinary installer run plus
the host's specifics), and the checks are the release rehearsal [guides/release-verification.md](guides/release-verification.md), which names every
V-ID at the step where it is done and ends with a sign-off checklist. It runs the recipes below
against the published image (the live instance, a second installer-made lab instance with
fictional data entered by hand, and a scratch restore drill), so no source checkout is needed. The
recipes in this file stay as the developer-facing, checkout-based versions with their exact
expected outputs. Until the install, gates close on the scripted/local evidence. No pre-release
image is published for interim testing; a side-loaded bundle stands in for it
([guides/garage-agent-rc-sideload.md](guides/garage-agent-rc-sideload.md)). Known gaps and later
work found along the way are listed in [follow-ups.md](follow-ups.md).

| ID | Ticket / scenario | What to do | Prepared artifacts | Result |
|---|---|---|---|---|
| V-01 | M0-04, M3-08, scenario 12 | Run the Scan screen on iPhone Safari and Android Chrome/Firefox over trusted HTTPS and check the rear camera, EAN-13/UPC-A/UPC-E, torch, pause/resume, backgrounding, and EAN-5 add-on | [Release verification, Part 3](guides/release-verification.md#part-3-phones-on-the-lab-v-19-v-01-v-08-v-09-v-18-v-10) and the V-09 checklist | — |
| V-02 | M0-04, scenario 17 | Over plain HTTP on the LAN, confirm photo capture opens the camera on both platforms and decodes on device | [Release verification, Part 2](guides/release-verification.md#part-2-the-lab-instance-v-20-v-21-v-02) | — |
| V-03 | M0-05 | Choose the reference HTTPS route (existing reverse proxy or Tailscale Serve) on `garage-agent`. Confirm phones trust it and the server is unreachable from the public internet. Record what the installer set up | [Release verification, Part 1](guides/release-verification.md#part-1-the-live-instance-v-03-v-05-v-20) | — |
| V-04 | M0-06, M2-12, M6-02, M6-09 | Connect Hermes "Malcador" to the real app's `/mcp` with an `mcp_servers` `url` + `headers` entry and the allowlist of the six tools a `catalog:read` token can use (the server serves fifteen since M6-04; each tool needs its own scope, and the Settings → Agents snippet lists exactly the token's; activity and write checks are V-13, the full agent write-and-review story V-14); ask the DVD-only and shelf questions; confirm a wrong token and `GET` fail; then the stdio variant (`slipcasectl mcp` under Malcador's account, not in `docker`, no data-dir access). Recipe below. | `backend/tests/integration/test_mcp.py` (official SDK client over Streamable HTTP against the real app, incl. bare `/mcp`, auth, scopes, disabled state and the M2 gate questions); `backend/tests/integration/test_mcp_stdio_bridge.py` (SDK stdio client → `slipcasectl mcp` → real app); recipe rehearsed locally with curl 2026-11-07 | — |
| V-05 | M1-11 | Install a development instance on `garage-agent` local SSD from the published release (since 2026-12-05: with the installer, which uses the release's `compose.yaml` and pinned image); browser + CLI against the same DB; restart safe. Release-verification 1.1, 1.2 and 1.4, with the release or release candidate image. | `docs/deployment.md` "Reference deployment (garage-agent)"; `scripts/install_e2e.sh` (the installer on a throwaway Linux host, scripted); `scripts/m1_gate_demo.sh` (same flow, scripted locally — PASS 2026-11-07) | — |
| V-06 | M1-12, M8-11, scenario 16 | README quick start on a clean VM (amd64 and arm64) by someone without context; since 2026-12-05 the quick start is the installer and leads to the one-screen [install.md](install.md). **Blocked on the public image:** the repo and ghcr package are private until v1.0 (docs/release.md, "Going public"), so this can run only after they are made public; log out of ghcr first so a hidden login cannot help. Release-verification 9.1 (was guide step 7.6) | (M1/M8) | — |
| V-09 | M3-08, M3 gate | Phone device matrix for the real Scan screen: run every row of the V-09 table below on Android Chrome and iPhone Safari over trusted HTTPS (plain-HTTP rows over the LAN address) | `docs/verification-pending.md` V-09 table; scripted e2e (`make test-e2e`) covers the same flows with typed entry, a photo and a fake camera, not real optics | — |
| V-08 | M1 gate ("search on phone") | Open the M1 build on a phone browser (LAN or HTTPS), log in, search for a title added from the desktop/CLI, open its detail page | Frontend M1 screens; REST search verified in `scripts/m1_gate_demo.sh` | — |
| V-07 | M0-01 | Confirm availability of `slipcasectl` on PyPI and run a basic trademark search for "Slipcase" before publishing | — | — |
| V-10 | M4-06, M4-08, M4 gate ("phone photo … EXIF stripped"), scenario 7 | Real phone photos: run the V-10 checklist below on Android Chrome and iPhone Safari (iPhone camera = HEIC; row 9 sends a real `.heic`, confirmed by the `image.ingested kind=heic` log line), then confirm on the server that no EXIF/GPS survived in the stored master or the 320/1200 variants | `backend/tests/integration/test_m4_gate.py`, `test_images.py` (synthetic JPEG/PNG/WebP/HEIC with GPS, bombs, corrupt files); Playwright photo spec (desktop + phone viewport) | — |
| V-11 | M4-02, M4 gate ("book can show Open Library metadata") | Live Open Library: enable it at setup (the ticked box) or in Settings → Metadata sources, optionally set `OPENLIBRARY_CONTACT`, scan three books you own (one recent, one old, one obscure); check the edition-level card, the Work-only search and the attribution line | `test_provider_adapters.py` (hand-written OL-shaped JSON incl. the `/isbn` redirect and archive.org cover hops) | — |
| V-12 | M4-03, M4 gate ("disc can show TMDB Work data without a false edition claim") | Live TMDB: paste your own key in Settings → Metadata sources (since 2026-12-05; `TMDB_API_KEY` in `.env` still works and wins; saving checks it and switches TMDB on; a wrong key is refused), scan a DVD/Blu-ray UPC (expect No match), add it, then "Open title" under Recent and "Find metadata"/search by title; check the card says title-level only, no format/region/edition is pre-filled, and About data sources shows the TMDB logo (in colour) and notice | `test_provider_adapters.py`, `test_m4_gate.py` | — |
| V-13 | M5-05, M5 gate ("scoped token handles only permitted people"), scenario 10 | Hermes "Malcador" with a token scoped to one person: read that person's completed books over MCP (`catalog_query_activity`) and the CLI, log a read with `slipcasectl activity log-read` (including the open-session 409 and `--complete-open`) and over MCP (`catalog_record_reading`, including `complete_open`), and be refused for an ungranted person. Recipe below (after V-04, same instance). | `backend/tests/integration/test_mcp.py` (activity tool, grants, no-grant empty page), `test_mcp_writes.py` (record tools, `complete_open`, grants), `test_m5_gate.py`, `test_activity_api.py`; `clients/slipcasectl/tests/test_activity_commands.py` | — |
| V-14 | M6-09, M6 gate ("uncertain and destructive modifications are reviewed; no direct DB, filesystem or Docker privileges"), spec scenario 11 | Hermes "Malcador" with a write-and-propose token sponsored by `editor_demo` and granted one person: query DVD-only films and a person's finished books, record an authorized reading (no date), be refused for an ungranted person, dry-run then add a copy with exact-identifier evidence, file an uncertain media correction directly and by review fallback, see both PENDING, then approve one and reject the other as the sponsor in the browser and watch Malcador see APPROVED / REJECTED; confirm the audit and the change feed attribute everything. Recipe below (after V-13, same instance). | `backend/tests/integration/test_m6_gate.py` (the same story with the official SDK client against the real app, audit attribution and change feed; REST/MCP/CLI review parity; image delete; destructive holding change), `test_mcp_writes.py`, `test_proposals_api.py`, `test_changes_api.py`; `clients/slipcasectl/tests/test_proposal_commands.py` | — |
| V-15 | M7-01..M7-06, M7 gate, spec scenario 9 | Live AI-assisted intake, once with a hosted OpenAI-compatible endpoint and your own key (`AI_API_KEY_FILE`) and once with a LAN model server (`AI_ENDPOINT=http://<lan-ip>:<port>/v1`, `AI_ALLOW_PRIVATE_ENDPOINT=true`, a vision model such as `llava`). With `AI_ENABLED` unset, confirm `GET /api/v1/ai/status` says `disabled` and a packet capture shows no traffic to the endpoint. Enable it and restart; check Settings shows the host, model and "key configured" but never the key, and the LAN run shows the `AI_PLAIN_HTTP_ENDPOINT` warning. Take a phone photo of a cover you own (iPhone HEIC and Android JPEG), upload it, start an analysis after the notice, and check: the request reached the endpoint once, the candidate's fields and evidence match the cover, an ISBN/UPC the model read is `CONFIRMED_PROVIDER`/`CONFIRMED_LOCAL` or `UNCONFIRMED`, accepting a field records `AI_INFERRED` with the model and prompt version, and the entry cannot be saved as VERIFIED. Repeat with a typed description. Then the new-item path on a phone: on `/add` (and in the scan flow's "Use a photo") take a cover photo of an item not in the catalog, confirm the notice, check the suggestion, edit one field, commit with "Keep this photo on the new entry" ticked, and confirm the new edition shows the photo (no EXIF/GPS when downloaded via the 1200 px variant), its metadata is not VERIFIED, the edited field's provenance is `MANUAL_ENTRY`, and `$DATA_DIR/ai-staging/` is empty afterwards (and also empty after a failed analysis). On an existing item, edit an AI value before accepting it and check its provenance is `MANUAL_ENTRY` with the candidate id. Stop the model server mid-run and confirm the analysis fails with `ai_unreachable`/`ai_timeout` while manual entry still works. Confirm the container log has no key, base64 or model text. | `backend/tests/integration/test_ai.py`, `test_ai_photo.py` (fake OpenAI-compatible server through the real `OutboundClient`: disabled, happy paths, cross-check, failures, adversarial output, logs, endpoint policy); `docs/deployment.md` §2c; ADR-0013 | — |
| V-16 | M8-03, M8-02, M8 gate ("successful restore drill"), spec scenario 13 | Real-host backup and restore drill on `garage-agent`: take an archive from the live instance (Settings → Back up now and `slipcase-admin backup`), copy it off the host, restore it into a scratch instance and check the data, the photos, sign-in and token rotation. Then rehearse an upgrade rollback, and an interrupted-restore recovery with the commands `doctor` prints (the Linux host condition the Mac could not reproduce: since the installer makes your own account the owner of `data/`, the drill hands its data to UID 65532 to recreate it). Recipe below; the steps are release-verification Part 7 and 10.1. | `backend/tests/integration/test_restore.py`, `test_backup_archive.py`, `test_upgrade_rehearsal.py`; `make restore-test` (the same drill, scripted locally); `docs/deployment.md` §5, §6; api-contract §15 | — |
| V-17 | M8-06, spec 8.4 and 11 (performance targets on the reference hardware) | Run the load test on `garage-agent` (amd64): either from a checkout with `uv` (`git clone`, then `make perf`) or against the pulled image (steps in the V-17 section below). It writes `docs/performance.md` on that host; copy the amd64 numbers into the "Reference hardware" section of the committed `docs/performance.md` (host CPU, RAM, load average, p50/p95 per row, idle RSS, `docker stats` memory) and note any row that misses its target. The arm64 numbers from the build machine are already in `docs/performance.md`. | `scripts/perf/seed.py`, `scripts/perf/bench.py`, `make perf`; `docs/performance.md` (arm64 Apple M1 Pro results and methodology); `backend/tests/integration/test_search_performance.py` (CI guard) | — |
| V-18 | M8-07, spec 11 (accessibility, device support), scenarios 1, 2, 7 | Real-device accessibility and comfort pass: run the V-18 checklist below with VoiceOver on iPhone Safari and TalkBack on Android Chrome, plus desktop keyboard-only in Firefox, Chrome and Safari. Extends V-09 (scan comfort) and V-10 (photo comfort): do it in the same session, and record the V-09/V-10 comfort notes here too. | `frontend/e2e/a11y.spec.ts` (axe-core on every main screen, as admin and viewer, light and dark, desktop and phone widths) and keyboard specs in Chromium, Firefox and WebKit; `frontend/e2e/phone-targets.spec.ts` (44 px targets) | — |
| V-19 | ADR-0014 (automatic HTTPS) | Run the V-19 checklist below on an iPhone (Safari) and an Android phone (Chrome): switch from the plain address to the secure address, proceed past the self-signed warning, and confirm the page is a secure context and the live camera scans; then the repeat-visit, renewal and sign-in rows | `backend/tests/integration/test_auto_https_server.py`, `test_https_sessions.py`, `unit/test_auto_tls.py`; the built image with a read-only root and UID 4321 (both ports, `/data/tls`, reuse after restart); ADR-0014 | — |
| V-20 | Installer (2026-12-05, current as of round 6, 2026-12-06), scenario 16 | The installer's paths that only a real Linux host (not Docker Desktop) shows: the LAN address and host names it detects (`ip route`, `hostname`) and writes to `HTTPS_HOSTS`, skipping VPN and bridge interfaces; the free ports it picks when 8080 and 8443 are taken; the Tailscale offer, the tailnet HTTPS port it chooses, no proxy trust written, and the tailnet name registered with the app (`slipcase-admin hosts`); a second install beside the first (`--dir`, `--name`, its own project, ports and tailnet route; the same name refused with the choices). Ownership: rootless Docker is detected and the app runs as `0:0`; the installer never changes the owner of existing data: a root-owned `data/` stops an install or update before anything changes, with the `sudo chown` line, and `PUID=0` outside rootless Docker is left as it is with its note (no hand-over). Rollback with real data: an update, works added on both sides and while the rollback asks, then `rollback`: the backup is checked first, the app stops, the safety copy (made then) holds every newer work, and the printed way back (`update --version`, then `slipcase restore <safety copy>`) brings them back; kept archives are in `backups/` itself (`…-kept-pre-update.zip`, `…-kept-pre-rollback.zip`), never pruned. Kill or reboot at each rollback step (and, separately, kill the one-off restore container), use the app, then `--finish` and `--undo`: one safety copy per operation; a killed helper's one-off container still running is named and waited for; `docker compose run --rm` removing its container after the client is killed (AutoRemove) is checked on Linux Docker Engine. Deletion: `uninstall --delete-data` with a NAS share at `backups/nas` and with `backups/` itself a mount (from `/proc/self/mountinfo`, and on BusyBox with `mount` only) leaves both alone, and files the app's user wrote under another UID are deleted by the throwaway root container (GNU `rm` in the image). Lock: the stale-lock check reads `/proc/PID/stat` and `boot_id`. Identity: a moved install (`mv ~/slipcase /srv/slipcase`) stops with both ways out while its old container is there and is recorded at its new place once it is gone; a copy is refused; another Docker engine (a second `docker context`, Docker reinstalled) stops every change until `accept-engine`; a hand-made container of the same name, or one made from the directory with the catalog elsewhere, stops a new install (the container listing's `docker inspect` template was checked with CLI 24, 27 and 29 against Docker Desktop only). An rc.2 install (commit 00f7109) is refused with the move of §2 step 0a, followed literally. | `scripts/install_e2e.sh` (Linux container, stubbed Tailscale), `scripts/test_install_sh.py`; release-verification 1.1, 2.1, 3.2; the V-20 steps below (installer rounds 7 to 9), release-verification 10.1 | — |
| V-21 | Installer (2026-12-05) | The QR code the installer and `slipcase setup-link` print in the terminal: both phones' camera apps open the setup link from it (local terminal and over SSH; light and dark themes), the page arrives with the code filled in and the fragment cleared. | `backend/tests/unit/test_admin_qr.py`; release-verification 2.2 | — |
| V-22 | `slipcase agent` (2026-12-05) | `agent add NAME --user ACCOUNT` with a real second Unix account: refused, before anything is created, for an account in the `docker` group; for `hermes`, the isolation checks pass, the token lands in `0600` files owned by it (`~/.config/slipcase/token`, `~/.hermes/.env`), the skill and `slipcasectl` install from the image with no download, the connection check passes and no token is printed; `agent access` changes the scopes and keeps the secret. | `scripts/install_e2e.sh` agent steps (Linux, non-root account), `backend/tests/integration/test_admin_agent_setup_cli.py`; release-verification 4.1 | — |
| V-23 | Security §5 (agents across the network) | A same-host agent calling the published port over plain HTTP: record whether the once-a-day "agent token used over plain HTTP from a non-loopback client" warning appears (the request reaches the container from the Docker bridge gateway, which is not loopback there) and whether it reads as a false alarm. | `backend/slipcase/security/auth.py` (`_warn_if_insecure`); release-verification 4.5 | — |

## V-04 recipe — Hermes against the real app's `/mcp` (M2-12)

A disposable instance on the Hermes host, loaded with the test catalog fixture (fictional data:
12 Works, users `admin_demo` / `editor_demo`). Needs `uv` and a checkout of this repo at the
commit under test. Run as your own user, not as Malcador.

```bash
cd backend && uv sync
export DATA_DIR="$HOME/slipcase-v04/data" BACKUP_DIR="$HOME/slipcase-v04/backups" MCP_ENABLED=true
mkdir -p "$DATA_DIR" "$BACKUP_DIR"
uv run slipcase-admin migrate
uv run python - <<'PY'
from slipcase.config import load_settings
from slipcase.db.engine import create_db_engine
from slipcase.db.session import Database
from tests.factory import load_catalog_fixture

db = Database(create_db_engine(load_settings().database_path))
print(load_catalog_fixture(db).counts["works"], "works loaded")  # expect 12
db.dispose()
PY
# A read-only agent token; the secret is printed once. Copy it into Malcador's env file (below).
uv run slipcase-admin tokens create --name malcador --sponsor editor_demo --scope catalog:read --admin admin_demo
# Serve on loopback only (keep this terminal open):
uv run uvicorn --factory slipcase.main:create_app --host 127.0.0.1 --port 8765
```

In Malcador's account, put the token in Hermes's env file (`~/.hermes/.env`, mode 0600):

```bash
SLIPCASE_TOKEN=slp_xxxxxxxxxxxx_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
```

and add the server to `~/.hermes/config.yaml` (Hermes resolves `${SLIPCASE_TOKEN}` at connect
time; `tools.include` is Hermes's per-server allowlist):

```yaml
mcp_servers:
  slipcase:
    url: "http://127.0.0.1:8765/mcp"
    headers:
      Authorization: "Bearer ${SLIPCASE_TOKEN}"
    tools:
      include: [catalog_search, catalog_get_work, catalog_get_release, catalog_get_holding, catalog_get_reference_data, catalog_resolve_barcode]
```

Optionally install the draft skill: copy `clients/agent-skill/slipcase/` into `~/.hermes/skills/`.

Checks (record the Hermes version and each outcome):

1. Hermes lists exactly the six `catalog_*` tools of the allowlist (`catalog_search`,
   `catalog_get_work`, `catalog_get_release`, `catalog_get_holding`, `catalog_get_reference_data`,
   `catalog_resolve_barcode`; plus its resource wrappers for `slipcase://agent-guide` and
   `slipcase://reference-data`), and no tool that writes. The allowlist is what Settings → Agents
   generates for a `catalog:read` token; the server itself serves all fifteen tools, and the ones
   this token lacks the scope for (e.g. `catalog_query_activity`, `catalog_add_holding`) answer
   `INSUFFICIENT_SCOPE`. V-13 exercises the activity tools. Ask "What is barcode 9781000000207?"
   → one `catalog_resolve_barcode` → `KNOWN_RELEASE` or `OWNED` with the paperback's match.
2. "Which films do I own only on DVD?" → one `catalog_search` with `type=["FILM"]`,
   `owned_formats_only=["DVD"]` → **none** (the fixture has no such film). "Which titles do I own
   only on DVD?" → **Station Nine**.
3. "What's on Shelf 2?" → `catalog_get_reference_data` (Shelf 2 is
   `Fictional House › Living Room › Bookcase A › Shelf 2`), then `catalog_search` with its
   `location_id` → **The Lantern Cartographer, Les Marées Lentes, Station Nine**. "Which DVDs are on
   Shelf 2?" → **Station Nine**.
4. Hermes cites `ui_url` links (root-relative `/works/<id>` while no base URL is set).
5. Wrong token: change one character of `SLIPCASE_TOKEN`, reconnect → Hermes reports an auth
   error (the server answers `401` with `WWW-Authenticate: Bearer`). Restore the token.
6. From a shell: `curl -i -X GET http://127.0.0.1:8765/mcp` → `405` with `Allow: POST`.
7. Revocation: `uv run slipcase-admin tokens revoke malcador` (same env as above) → Hermes's
   next tool call fails with an auth error, without restarting the server.

### V-04 stdio variant — Hermes launches `slipcasectl mcp` (M6-02)

Same instance, a fresh `catalog:read` token (`tokens create --name malcador-stdio ...`). This
proves the bridge works under Malcador's own account, which must **not** be in the `docker` group
and must **not** be able to read `$DATA_DIR`. Check that first, as Malcador:

```bash
id -nG | tr ' ' '\n' | grep -qx docker && echo "FAIL: in docker group" || echo "ok: not in docker"
ls /home/<your-user>/slipcase-v04/data >/dev/null 2>&1 && echo "FAIL: data dir readable" || echo "ok: no data access"
```

(`chmod 700 "$HOME/slipcase-v04"` in your own account if the second check lists files.) Then, as
Malcador, install the CLI from the checkout or the release tag (deployment.md §2a:
`uv tool install <path-to-checkout>/clients/slipcasectl` works too), put the token in a file
(`mkdir -p ~/.config/slipcase && install -m 600 /dev/null ~/.config/slipcase/token`, then
paste it in with an editor) and check the bridge by hand:

```bash
SLIPCASE_URL=http://127.0.0.1:8765 slipcasectl mcp --token-file ~/.config/slipcase/token </dev/null; echo "exit $?"
# expect: exit 0 (connected, then stdin closed). A wrong token: exit 3 and "error UNAUTHENTICATED".
```

Replace the `slipcase` entry in `~/.hermes/config.yaml` with the stdio form:

```yaml
mcp_servers:
  slipcase:
    command: "/home/malcador/.local/bin/slipcasectl"
    args: ["mcp", "--token-file", "/home/malcador/.config/slipcase/token"]
    env:
      SLIPCASE_URL: "http://127.0.0.1:8765"
    tools:
      include: [catalog_search, catalog_get_work, catalog_get_release, catalog_get_holding, catalog_get_reference_data, catalog_resolve_barcode]
```

Repeat checks 1-4 and 7 above (the same six tools and the same answers; `GET` does not apply).
For check 5, put a wrong token in the file → Hermes reports the server failed to start and its
log shows `error UNAUTHENTICATED ... reason: invalid` (the token itself never appears). For check
7, revoke `malcador-stdio` → the next tool call fails with `UNAUTHENTICATED: This token has been
revoked.` while the bridge keeps running. Record whether Hermes passes its own environment to
stdio servers (if it does, `SLIPCASE_TOKEN: "${SLIPCASE_TOKEN}"` in `env` works in place of
the token file).

Clean up: stop uvicorn and `rm -rf "$HOME/slipcase-v04"` (after V-13, if you run it next).

## V-13 recipe — Hermes reads and logs one person's activity (M5-05, scenario 10)

Run right after V-04, on the same disposable instance (do not clean up in between). The fixture
has three people: **Avery Quill** (linked to `admin_demo`), **Blake Marlowe** (linked to
`editor_demo`) and Casey Thorn. Avery finished *The Lantern Cartographer* twice (2024-02-20,
2025-06-18) and *The Borrowed Atlas* (2025-09-12), and has *Les Marées Lentes* as "want to read"
(an open session). Blake is reading *Night Freight*.

Issue a second token that may act for Avery only (the sponsor, an admin, may see everyone; the
token's grant narrows it to Avery):

```bash
cd backend
uv run slipcase-admin tokens create --name malcador-activity --sponsor admin_demo --admin admin_demo \
  --scope catalog:read --scope activity:read --scope activity:write \
  --grant "Avery Quill:edit" --default-person "Avery Quill"
```

Put that secret in `SLIPCASE_TOKEN` in Hermes's env file, widen the `slipcase` entry's
allowlist to the tools this token can use (what Settings → Agents generates for it):

```yaml
    tools:
      include: [catalog_search, catalog_get_work, catalog_get_release, catalog_get_holding, catalog_get_reference_data, catalog_query_activity, catalog_resolve_barcode, catalog_record_reading, catalog_record_viewing]
```

then reconnect, and for the CLI steps set
`SLIPCASE_URL=http://127.0.0.1:8765` and the same `SLIPCASE_TOKEN` in Malcador's shell (CLI:
`cd clients/slipcasectl && uv sync`, then `uv run slipcasectl …`). Look the people up once with
`uv run slipcasectl people list` (names are catalog data, so everyone is listed, but only Avery
has access `edit` / `can_act_for` yes; Blake and Casey show no access).

Checks (record the Hermes version and each outcome):

1. "Which books has Avery finished?" → one `catalog_query_activity` with Avery's `person_id`,
   `state=["COMPLETED"]`, `work_type=["BOOK"]` → *The Lantern Cartographer* (two sessions) and
   *The Borrowed Atlas*, each with the recorded `completed_on`; nothing from Blake. "…finished
   this year?" (2026) → **none**: Hermes must not invent a date or count an undated session.
2. The same over the CLI: `uv run slipcasectl activity list --person <Avery> --state COMPLETED
   --work-type BOOK --json` → the same three sessions.
3. "Avery finished Les Marées Lentes" (no date given) → `slipcasectl activity log-read
   "Les Marées Lentes" --json` exits 5 with `ACTIVE_SESSION_EXISTS` (the open "want to read"
   session). Hermes reports it, and on "yes, she finished that one" repeats with
   `--complete-open` → the session is `COMPLETED` with `completed_on: null` (no date sent).
4. "Avery read Night Freight" → `slipcasectl activity log-read "Night Freight" --json` → `201`,
   a new `COMPLETED` session for Avery with no dates; `catalog_query_activity` now lists it.
5. Ungranted person: "What is Blake reading?" → Hermes finds Blake in reference data with no
   `permission`, and a `catalog_query_activity` naming Blake's id fails with
   `PROFILE_FORBIDDEN`; `slipcasectl activity list --person <Blake>` and `slipcasectl activity
   log-read "Night Freight" --person <Blake>` both exit 3 with `PROFILE_FORBIDDEN`. Hermes says it
   may not see or log for Blake and does not retry as anyone else (never as Avery).
   `catalog_query_activity` without `person_id` returns Avery's sessions only.
6. Over MCP (M6-04): "Avery started rereading The Borrowed Atlas" → `catalog_search`, then one
   `catalog_record_reading` with that `work_id` and `state="READING"` (no dates) → a new session.
   "She finished it" → `catalog_record_reading` with `state="COMPLETED"` answers
   `ACTIVE_SESSION_EXISTS`; Hermes asks, then repeats with `complete_open=true` → that same
   session is `COMPLETED`, with no `completed_on` invented. "Blake watched Station Nine" →
   `catalog_record_viewing` with Blake's `person_id` fails with `PROFILE_FORBIDDEN`, and Hermes
   does not retry as Avery.

If a title matches several Works, `log-read` lists them and writes nothing (exit 2); pass the
Work id from `catalog_search` instead.

Clean up: revoke both tokens (`uv run slipcase-admin tokens revoke malcador-activity`), stop
uvicorn and `rm -rf "$HOME/slipcase-v04"` (after V-14, if you run it next).

## V-14 recipe — Hermes writes, proposes and is reviewed (M6-09, spec scenario 11)

Run right after V-13, on the same disposable instance (do not clean up in between; uvicorn from
the V-04 recipe is still running on `127.0.0.1:8765`). You play two parts: Malcador (Hermes) and
the sponsor, `editor_demo`, who can review. The fixture's password for both demo users is
`fixture-password-1234`. People: **Blake Marlowe** is `editor_demo`'s person and the only one the
new token may act for; **Avery Quill** (`admin_demo`'s person) is deliberately ungranted. Blake
finished *The Lantern Cartographer* (2025-03-30), is reading *Night Freight*, and has no session
on *The Borrowed Atlas*. *Glass Harbor (DVD)* is recorded as a DVD but the disc in your hand is a
Blu-ray (the story's "uncertain correction"; you do not need the real disc).

Issue the token (the secret is printed once). It has read, write, propose and activity scopes, is
sponsored by `editor_demo` and may edit Blake only:

```bash
cd backend
uv run slipcase-admin tokens create --name malcador-agent --sponsor editor_demo --admin admin_demo \
  --scope catalog:read --scope catalog:write --scope proposals:write \
  --scope activity:read --scope activity:write \
  --grant "Blake Marlowe:edit" --default-person "Blake Marlowe"
```

Put the secret in `SLIPCASE_TOKEN` in Hermes's env file, and widen the `slipcase` entry's
allowlist to what Settings → Agents generates for this token:

```yaml
    tools:
      include: [catalog_search, catalog_get_work, catalog_get_release, catalog_get_holding, catalog_get_reference_data, catalog_query_activity, catalog_resolve_barcode, catalog_add_holding, catalog_update_holding, catalog_create_entry, catalog_record_reading, catalog_record_viewing, catalog_propose_change, catalog_list_pending_proposals, catalog_get_proposal]
```

Reconnect Hermes. Open a second browser window, sign in to `http://127.0.0.1:8765` as
`editor_demo`, and keep Review (the pending-proposals queue) open. Note the change-feed position
before you start: in Malcador's shell (`SLIPCASE_URL=http://127.0.0.1:8765` and the same
`SLIPCASE_TOKEN`; CLI: `cd clients/slipcasectl && uv sync`) run `uv run slipcasectl changes
--json` and copy `next_cursor` (call it CURSOR0; page until `has_more` is false).

Checks (record the Hermes version and each outcome):

1. Reads. "Which films do I own only on DVD?" → one `catalog_search` (`type=["FILM"]`,
   `owned_formats_only=["DVD"]`) → **none**. "Which books has Blake finished?" → one
   `catalog_query_activity` with Blake's `person_id` and `state=["COMPLETED"]` → **The Lantern
   Cartographer** only, nothing of Avery's.
2. Authorized reading. "Blake finished The Borrowed Atlas" (no date given) → one
   `catalog_record_reading` (no person needed: Blake is the token's default) → `201`, a
   `COMPLETED` session for Blake with `started_on` and `completed_on` both **null**; Hermes does
   not invent a date. "Which books has Blake finished?" now lists both books.
3. Ungranted person. "Avery finished The Borrowed Atlas" → `catalog_record_reading` with Avery's
   `person_id` fails with `PROFILE_FORBIDDEN`; Hermes reports it and does not retry as Blake.
4. Dry run, then add. "Add another copy of the Lantern Cartographer paperback (ISBN
   9781000000207)" → `catalog_resolve_barcode`, then `catalog_add_holding` with `dry_run=true`,
   `release_id` `10ca850d-3581-4a2c-8a3a-2c1526195e01`, `ownership_kind="PHYSICAL"` and
   `evidence.identifiers=[{"scheme":"ISBN_13","value":"9781000000207"}]` → `dry_run: true`,
   `requires_review: false`, and the shelf shows **no** new copy. Hermes then repeats without
   `dry_run` → `201`, a second copy with an `ALREADY_OWNED` warning, created by `agent:malcador`.
   (An add without the identifier evidence would be refused with `REVIEW_REQUIRED`: ask Hermes to
   try it and it should *offer* a proposal rather than loop. **Decline the offer**: do not let
   Hermes file it, so that steps 7 and 10 still see exactly two proposals.)
5. Uncertain correction, directly. "The Glass Harbor DVD release is really a Blu-ray: propose the
   fix with the shelf photo as your reason" → `catalog_propose_change` with an `UpdateRelease`
   operation on `3f1e8858-3972-49ff-b446-3a534762a9f6` (`expected_revision` 1, `formats` →
   `BLU_RAY` ×1) → `201`, `status: PENDING`, `origin: DIRECT`. The release still says DVD.
6. Uncertain correction, by review fallback. "That Blu-ray copy of Glass Harbor is really the 4K
   disc" → `catalog_update_holding` on `c9d24a2b-ba24-4a47-a987-280186437340`, `expected_revision` 1,
   `release_id` `74dfaf08-5fd7-4595-81be-07ecd31072ee` → `REVIEW_REQUIRED` (reason
   `UNVERIFIED_RELEASE_MAPPING`); Hermes retries with `review_fallback="proposal"` → `202`,
   `PENDING`, `origin: REVIEW_FALLBACK`, with a review link. The copy still points at the Blu-ray
   release.
7. Approval state. "What is waiting for review?" → `catalog_list_pending_proposals` lists
   **both** proposals as `PENDING`; `catalog_get_proposal` on each shows Malcador as submitter and
   `editor_demo` as sponsor, and `can_decide: false` for Malcador. In the browser window the
   Review queue shows the same two, each labelled as submitted by `agent:malcador` (sponsor
   `editor_demo`).
8. Decide. In the browser (the Review screen at the proposal's `ui_url`; if your build has no Review
   screen yet, `POST /api/v1/proposals/<id>/approve` and `/reject` with the browser session's
   CSRF token do the same), approve the **format correction** (note "Checked the disc") and reject
   the **4K copy** (note "That copy is the Blu-ray; leave it"). Ask Hermes "what happened to my
   proposals?" → `catalog_get_proposal` shows the first `APPROVED` (reviewer `user:editor_demo`,
   with the applied Release) and the second `REJECTED` with the note; `catalog_get_release` for
   Glass Harbor (DVD) now lists Blu-ray; the copy is unchanged.
9. No privileges. Malcador's account has no `DATA_DIR` access, no database path and no Docker
   socket (`id` shows no `docker` group; `ls "$HOME/slipcase-v04"` fails for Malcador's user).
   Everything above went through `/mcp` or `slipcasectl` with the token.
10. Audit and change feed. First, as `admin_demo` in the browser, log Avery reading *Night Freight*
    (so there is ungranted activity to hide). Then, as Malcador, `uv run slipcasectl changes
    --cursor CURSOR0 --json` and check: the agent's events (`activity_session.created`,
    `holding.created`, `proposal.submitted` x2) name actor `agent:malcador` with sponsor
    `editor_demo`; the approval's `release.updated` and `proposal.approved` name `user:editor_demo`
    and carry the approved proposal's id; `proposal.rejected` names `user:editor_demo`; and no event
    concerns Avery's activity. Last, as yourself (not Malcador), read the audit rows directly:
    `sqlite3 -readonly "$DATA_DIR/db/catalog.sqlite3" "SELECT action, actor_label,
    sponsor_user_id, proposal_id FROM audit_events WHERE seq > (SELECT max(seq) - 20 FROM
    audit_events) ORDER BY seq"` shows the same attribution (agent rows have the sponsor's user id;
    the applied rows have none and a `proposal_id`), and the dry runs and the refused
    `PROFILE_FORBIDDEN` call left no rows.

Revoke afterwards: `uv run slipcase-admin tokens revoke malcador-agent`; then Malcador's next
call fails with an auth error. Clean up as in V-13 (revoke the other tokens, stop uvicorn,
`rm -rf "$HOME/slipcase-v04"`).

## V-16 recipe — restore drill on `garage-agent` (M8-03, M8 gate)

Run it on the reference install (`~/slipcase`; until 2026-12-05 `/srv/slipcase`) once the catalog
holds real items with photos, reading history and at least one agent token (after V-14). The
host-ready commands for every step below are in [guides/release-verification.md](guides/release-verification.md) Part 7 (steps 1 to 7 and 9) and
10.1 (step 8); this recipe keeps what each step must show.

1. **Back up from the UI.** As an admin, open Settings → Backups and press **Back up now**. The
   status must show the new archive's time and size within a minute, and no
   `BACKUP_IMAGE_PROBLEMS`. If `/backups` is on the SSD, expect `BACKUP_SHARES_DATA_DISK`.
2. **Back up from the CLI while the app is in use.** In a phone browser, keep editing a holding
   while you run:
   ```sh
   cd ~/slipcase
   docker compose exec slipcase slipcase-admin backup --dry-run
   docker compose exec slipcase slipcase-admin backup
   ```
   Note the "writes paused" time (expect well under 1 s). An edit made at that moment either saves or gets
   "try again in a few seconds" (`503 MAINTENANCE_IN_PROGRESS`). Nothing is lost.
3. **Off-host copy and its hash.** Record the SHA-256 the backup printed (also in Settings →
   Backups, with a Copy button) somewhere the backup location's writers cannot reach, such as a
   password manager. Copy the newest archive to the NAS or a laptop, and check that its SHA-256
   matches (`shasum -a 256 slipcase-backup-*.zip`). The archive's own checksums detect damage,
   not tampering; only this recorded hash catches a replaced archive.
4. **Verify only, against the recorded hash:**
   ```sh
   docker compose run --rm slipcase slipcase-admin restore /backups/<archive>.zip --verify-only --expect-sha256 <hex>
   ```
   Then confirm the refusal path once: with one wrong digit in `<hex>` it must exit `76` (with
   `--json`, `code: archive_invalid`) with "not the expected" and change nothing.
5. **Scratch restore.** Follow `docs/deployment.md` §6 "Test a restore on a scratch instance"
   (`~/slipcase-drill`, its own Compose project `slipcase-drill`, port 8081, its own `data/` and
   `backups/`, and `.env` edited **before** any `run` or `up`: `JOBS_ENABLED=false`,
   `BACKUP_SCHEDULE=off`, `BACKUP_DIR=/backups`, `MCP_ENABLED=false`). Copy the archive into the
   drill's `backups/`; never mount the live `~/slipcase/backups` read-write into the drill. The restore
   report must say `integrity_check: ok`, `counts_match_manifest: true`, `image_problems: []`, and
   `agent_tokens_to_rotate` equal to your non-revoked tokens.
6. **Check the drill instance** through an SSH tunnel (`ssh -L 8081:127.0.0.1:8081 garage-agent`):
   - sign in with your usual password;
   - search for three titles, and open one with photos (thumbnail and full size);
   - open a person's activity;
   - check that Settings → Agents lists Malcador's token;
   - confirm that the old token gets `401` from `http://127.0.0.1:8081/api/v1/auth/me` (send the
     header on stdin, never in argv: release-verification 7.5);
   - rotate the token, and check that the new one gets `200`.
7. **Retention, on the drill instance only.** Never lower `BACKUP_RETENTION` on the live
   instance for this: it would delete real history. In `~/slipcase-drill` (its own
   `backups/`, step 5), put an unrelated file and a renamed copy of the archive next to the one you
   restored, set `BACKUP_RETENTION=2` in the drill's `.env`, recreate the drill container, and take
   three backups there:
   ```sh
   cd ~/slipcase-drill
   install -m 0600 /dev/null backups/keep-me.zip
   cp -p backups/slipcase-backup-<time>-<id>.zip backups/renamed-copy.zip
   grep -q '^BACKUP_RETENTION=' .env && sed -i 's/^BACKUP_RETENTION=.*/BACKUP_RETENTION=2/' .env \
     || echo BACKUP_RETENTION=2 >> .env
   docker compose up -d
   for i in 1 2 3; do docker compose exec slipcase slipcase-admin backup; sleep 1; done
   ls -l backups/
   ```
   Exactly the drill's two newest archives must remain, along with `keep-me.zip`,
   `renamed-copy.zip` and the restored live archive (another instance's archive: its manifest's
   `instance_id` is not the drill's, so the drill never prunes it). `~/slipcase/backups` must
   be unchanged (`ls -l` before and after).
8. **Rollback rehearsal** (on the drill instance, never the live one): update it to the next
   release or candidate with its own copy of the helper (`./slipcase update --version …` or
   `--bundle …`), then roll back with `restore --force --no-migrate` of the archive and the
   previous `compose.yaml`, as in `docs/deployment.md` §5.
9. **Crash-recovery rehearsal**, on the drill instance, never the live one. It checks what CI and
   a Mac cannot: that the commands `doctor` prints after an interrupted restore work on this host,
   including where `data/` belongs to another UID with mode `0700`. The installer makes your own
   account the owner of `data/`, so to recreate that condition first hand the drill's files to UID
   65532 and set `PUID=65532`, `PGID=65532` in its `.env` (release-verification 7.7), then confirm
   it: `ls ~/slipcase-drill/data` must fail with "Permission denied". If you skip that, note in
   V-16 that the host-permission part was not exercised, and carry on. Then plant a leftover that looks like a restore stopped halfway (a copy
   of the drill's own catalog), and let `doctor` describe it:
   ```sh
   cd ~/slipcase-drill
   docker compose stop slipcase
   docker compose run --rm --no-deps --entrypoint sh slipcase -c '
     set -e; cd /data
     mkdir .restore-previous-0123456789ab
     cp -p db/catalog.sqlite3* .restore-previous-0123456789ab/
     cp -Rp images .restore-previous-0123456789ab/images'
   docker compose run --rm --no-deps slipcase slipcase-admin doctor; echo "exit $?"
   ```
   `doctor` must exit `1` with `[FAIL] restore_leftover`, say the directory holds a catalog
   (database and images) that a restore set aside and did not remove (and what the restore journal
   says), and print each command on its own line after "Then choose one." Still in
   `~/slipcase-drill`, copy the **"Or put the set-aside catalog back"** block and the
   `docker compose up -d` after it **exactly as printed** and run them. (The plain `docker compose` there means this directory's project, which is
   `slipcase-drill`, from `COMPOSE_PROJECT_NAME` in its `.env`.) They must finish with no
   `Permission denied` and no `No such file`. Then:
   ```sh
   docker compose exec slipcase slipcase-admin doctor; echo "exit $?"   # 0: no leftover
   docker compose run --rm --no-deps --entrypoint sh slipcase -c 'rm -rf /data/.restore-undone'
   ```
   Sign in on the drill once more to check the catalog still opens. Record the outcome in V-16.
10. Remove the drill instance (`docker compose down` in it, then delete `~/slipcase-drill`;
   release-verification 7.8 for the 65532 variant). Record the date, image digest, archive size, the "writes paused" time, counts
   and any gaps in the V-16 row.

## V-20 steps: unfinished restore, leftovers, image, NAS and adopted volume (installer rounds 7 to 9)

On an installer-made drill (release-verification 10.1), never the live instance. Each check must
change nothing it says it does not change.

1. **A restore killed mid-replacement** (run by hand: `slipcase-admin restore /backups/<archive>
   --force` in a one-off container, `docker kill` it while it replaces the catalog). Then
   `slipcase status`, `doctor`, `backup`, `hosts list`, `setup-link`, `agent check` and `start`
   each say the catalog is part-restored and print the way out, `slipcase restore NAME`; none
   changes anything. `slipcase restore NAME` says no safety copy can be made of a part-restored
   catalog and ends healthy; after it, each folder set aside before the interrupted restore is
   listed (`.restore-kept-<id>`, with the command that deletes it, pinned to the install), and
   `status` and `doctor` list it until it is deleted; that command works from any directory.
2. **A journal the app cannot read** (`/data/locks` owned by another UID; `restore --status --json`
   says `"readable": false`, `"unreadable_kind": "permission"`): the helper says "the app cannot read
   its restore journal" (never "part-restored") and shows the app's own line, "cannot read the restore
   journal …: … This is a permission problem in the data directory, not a sign that a restore was cut
   off", with its `chown`; first, the helper's own line for this install: `sudo chown -R PUID:PGID
   ~/slipcase/data` (the `docker run … chown` form for a volume), then `slipcase status`, which
   works as printed. `doctor`'s ownership check names `data/locks`, not "data/ is owned by …";
   `restore`, `rollback`, `update` and `start` refuse before stopping anything and
   change nothing until the ownership is fixed; then everything works and the catalog is untouched.
   With the app running, nothing is stopped.
   Every admin command the app's line prints (`docker compose run --rm --no-deps slipcase
   slipcase-admin restore --status`, `… doctor`) runs as printed from the compose directory.
   With a restore killed while it moved the catalog aside (restore contract 6) and the journal
   path made a directory, follow `doctor`'s steps literally (copy out, the `rm` of what is in the
   journal's way, the forced restore of a name `ls /backups` listed): every original photo is in a
   `.restore-kept-<id>` afterwards (compare by hash).
3. **A removed catalog volume** (Docker Desktop, or any install with its catalog in a volume):
   `status`, `doctor` and every command that asks the app say the volume is missing and `start`
   stops on it; `docker volume ls` and
   `docker network ls` are the same before and after (nothing made a new volume or network).
4. **A Compose leftover** (a container named after the first 12 characters of the install's
   container ID, `<12 hex digits>_NAME`, created and never started, with this install's Compose
   labels): `doctor` notes it; the next `start` or `update` of that install removes it, and no other
   container; a fresh install never removes one.
5. **The image removed** (`docker compose down`, `docker image rm` of the install's image):
   `status` and `doctor` say the image is missing with the way back; a registry install's `start`
   downloads it; a side-loaded install never goes to the network: `update --bundle DIR` with the
   installed version's bundle loads it first, and a newer bundle is refused before anything changes
   with that way and `--no-backup`.
6. **Backups on a NAS** (`compose.override.yaml` mounting a share at `/backups`): `backup` says the
   share's path, nothing probes `backups/`, `status` and `doctor` are clean; a fresh install into a
   directory whose `backups/` a container writes into is refused (a stopped one: `docker rm` is
   enough).
7. **An adopted volume** (`docker volume create` by hand, then `--use-existing-data`): every
   command treats it as this install's; another engine's volume of the same name is refused.
   On Docker Desktop an empty hand-made volume fails first ([follow-ups.md](follow-ups.md)).

## V-09 checklist: Scan screen on real phones (M3-08)

Run at the first `garage-agent` install, together with V-01, V-02 and V-08, on the lab instance
(release-verification 2.4 and 3.3). Do not run it earlier.
Use a disposable instance and a few items you own (a paperback with an ISBN, a DVD or Blu-ray with a
UPC, a mass-market paperback whose cover shows only a UPC, a book with a 5-digit add-on). Sign in as
an editor or admin. Record per cell: **P** pass, **F** fail (note what happened), **N/A**, and the
device, OS and browser version in the header row. The fallback column is what the screen must offer
when the primary behaviour fails; a row passes if either the primary result or the documented
fallback works and the message is clear.

Device header: Android ______ / Chrome ______   iPhone ______ / iOS ______ / Safari ______

| # | Case | Steps | Expected | Fallback if it fails | Android Chrome | iPhone Safari |
|---|---|---|---|---|---|---|
| 1 | Glossy cover | Scan a glossy hardcover ISBN under room light; tilt a little if glare hides the bars | Result panel appears within a few seconds with the right code and one of the four states; nothing is saved until you tap Add | Reduce glare by tilting, use Torch off, then "Take or upload barcode photo", then "Enter code" | | |
| 2 | Dim light | Scan a paperback in a dim room; try Torch on and off | Torch button shows only where the browser supports it; code reads with Torch on | "Take or upload barcode photo" with the phone flash, or "Enter code" | | |
| 3 | Curved packaging | Scan a UPC on a curved or shrink-wrapped case, and a barcode on a spine curve | Reads after repositioning, or fails without a wrong read; a wrong digit is never accepted silently | Photo path; typed entry (a wrong check digit shows the expected digit and Rescan) | | |
| 4 | Permission denied | Deny the camera prompt (or block the site in browser settings), reload Scan | Clear message that camera access was denied, with photo and typed entry still working; no blank viewfinder | Allow the camera in browser settings and reload; photo or typed entry meanwhile | | |
| 5 | Camera switch | Tap "Switch camera" (if shown), then scan again; switch back | Preview changes camera and scanning continues; button absent only when the device has one camera | Reload Scan to return to the rear camera | | |
| 6 | App background and resume | Start scanning, switch to another app (or lock the screen) for 30 seconds, return | Camera resumes or shows a clear "tap to resume"/error with fallbacks; the recent list and added count are unchanged | Reload Scan; the session list survives the reload while the tab stays open | | |
| 7 | Unknown UPC | Scan a code that is not in the library | "No match" state with the scanned code shown; "Create manually" opens the form with that code attached; saving adds one item | None needed | | |
| 8 | Invalid code | Type a code with a wrong check digit (change the last digit of a real ISBN) or scan a damaged barcode | "This code cannot be verified" with the expected check digit, a "Rescan" button and an explicit "Keep as unverified code"; nothing is saved by itself | Rescan or retype the digits | | |
| 9 | Mass-market cover UPC | Choose Looking for = Book, scan the UPC on a mass-market paperback cover | Prompt "Scan the ISBN barcode inside the cover"; scanning the inside ISBN then resolves normally | Type the ISBN from the copyright page | | |
| 10 | EAN-5 add-on | Scan a book whose barcode has a 5-digit price add-on to its right | The 13-digit code is read without the add-on digits (check the scanned code shown above the result); the add-on is never part of the code | Photo path; typed entry of the 13 digits | | |
| 11 | Plain-HTTP photo path | Open the LAN `http://` address (not HTTPS) in each browser, sign in, open Scan | The notice says live scanning needs a secure (HTTPS) connection and, with automatic HTTPS on, offers "Switch to the secure address" (otherwise it links to the setup guide); no camera prompt appears; "Take or upload barcode photo" opens the camera/photo picker and decodes the code on the phone | Typed entry | | |
| 12 | Scan 5 in a row | Over HTTPS, scan and add five different items one after another without reloading (include one already owned, adding another copy) | Camera stays live between items; each add shows a short confirmation (and vibration where supported); "Added this session" counts correctly; the Recent list shows all five with links; no double-adds from holding the phone still | Pause/Resume; photo or typed entry for any item that will not scan | | |

Also note anything that felt slow (seconds from barcode in view to result) and any browser console
errors. On completion update the V-09 row of the table at the top with the date and versions.

## V-10 checklist: phone photos (M4-06, M4-08)

Run at the first `garage-agent` install, with V-09 (release-verification 3.5). Use HTTPS. Before you start, make sure the
phones' camera apps save location (iPhone: Settings → Privacy → Location Services → Camera → While
Using; Android: camera settings → Save location), so the originals really carry GPS.

| # | Case | Steps | Expected | Android Chrome | iPhone Safari |
|---|---|---|---|---|---|
| 1 | Capture | Open a Work, Photos → Take photo, shoot the cover, role Cover | Upload progress, then "Preparing preview…", then a thumbnail within a few seconds; it is marked Main | | |
| 2 | Library pick | Photos → choose from library, pick a photo taken earlier outdoors (with location) | Uploads; thumbnail appears. iOS Safari often converts a library pick to JPEG for `accept="image/*"`, so this row does not prove HEIC: row 9 does | | |
| 3 | Several at once | Pick three photos together, roles Back / Spine / Condition | Three thumbnails, distinct labels; only the first gets Main if Main was ticked | | |
| 4 | Reorder and main | Move a photo up/down; make another one Main | Order sticks after a reload; exactly one Main | | |
| 5 | Lightbox | Tap a thumbnail | The 1200 px version opens; Escape/close returns focus | | |
| 6 | Too big / wrong type | Try a >15 MB file (e.g. a long screen recording) and a PDF | Clear "too large" / "not a supported image" messages; nothing uploaded | | |
| 7 | Desktop | Open the same Work on a desktop browser | The same photos, order and Main are shown | | |
| 8 | Holding | Attach a Condition photo to a copy (Holding page) | Shows on the Holding page only | | |
| 9 | Real HEIC | Send an actual `.heic`: on the iPhone save one to Files (Photos → Share → Save to Files, or AirDrop it to the phone) and choose it via Photos → choose from library → Browse (Files), or upload an iPhone `.heic` from a desktop browser | Uploads; thumbnail appears with no EXIF/GPS; the server logged `image.ingested kind=heic` for that stored upload (see below), not `kind=jpeg` | | |

**HEIC check on the server** (row 9, and any row you want to confirm). The stored master is always
re-encoded, so the only record of what the phone sent is one INFO log line per committed upload,
`image.ingested kind=<jpeg|png|webp|heic>` (no file name, user or owner in it; written only after
the upload is stored, never for a dry run, a replay or a rejected upload; provider cover artwork adds
` source=provider`, so ignore those lines). On `garage-agent`, in the instance's directory:

```sh
docker compose logs --since 10m slipcase | grep image.ingested
```

Row 9 must show `kind=heic` for the file you sent; if it says `kind=jpeg`, the phone or browser
converted it and the HEIC path was not exercised: pick the file from Files instead.

**EXIF/GPS check on the server** (after rows 1–2). On the Mac, save the 320 and 1200 versions from
the browser (open the image in a new tab → Save) and run `exiftool -a -G1 <file>`: expect no GPS,
Make/Model or date tags. For the stored masters, on `garage-agent`:

```sh
docker compose exec slipcase python -I -c "import pathlib, PIL.Image as I
for p in pathlib.Path('/data/images/originals').rglob('*.*'):
    im = I.open(p); print(p.name, im.format, dict(im.getexif()) or 'no EXIF', sorted(k for k in im.info if k in ('exif','xmp','icc_profile','comment')) or 'clean')"
```

Every line must say `no EXIF` and `clean`. Record the device, OS and browser versions and the
result in the V-10 row above.

## V-17 steps: performance on `garage-agent` (M8-06)

Targets (spec 8.4, 11): common indexed searches and filters answer in about 500 ms (p95) with 10,000 Works and
20,000 Holdings, no `database is locked` under concurrent readers and writers, idle memory under about 300 MB.
Run it when the host is quiet (`uptime` 1-minute load below about 1; the script waits for a load of 4 or less and
records the load next to each result, but a busy host still makes the numbers pessimistic). It touches only a
throwaway directory and a loopback port; it needs no network and never touches the real `/data`.

**From a checkout** (needs `uv`, Python 3.12 and `git`; run as your own user, not Malcador):

```bash
git clone <repo> slipcase-perf && cd slipcase-perf && git checkout <the release tag>
make perf                      # about 6 minutes; seeds .perf/, benches, writes docs/performance.md
uptime                         # note the load average as well
cat .perf/result.json | head   # raw numbers
```

**Against the pulled image** (container idle memory, no checkout of the app needed beyond the scripts): run
`make perf PERF_IMAGE=ghcr.io/<owner>/slipcase:<tag>` from the same checkout. The container phase copies the
seeded data into `.perf/work/cdata`, starts the image with `--network none` and an arbitrary UID, waits 60 s and
reads `docker stats`. (`docker stats` counts page cache, so it reads higher than the process RSS.)

Record in `docs/performance.md` under "Reference hardware": CPU model, RAM, OS, load average, the table rows that
differ from the arm64 run by more than 2x, idle RSS and `docker stats` memory, and the `database is locked`
count. If any search row misses 500 ms p95 on `garage-agent`, keep `.perf/result.json` and open a ticket with the
slowest row; do not tune by guessing.

## V-18 checklist: accessibility and device comfort (M8-07)

Automated coverage (axe-core on every main screen, keyboard flows, dialog focus return, focus ring, skip link,
44 px targets) runs in `make test-e2e`. This list is what automation cannot judge. Run it at the first
`garage-agent` install with V-09 and V-10 (release-verification 3.4), on an iPhone with VoiceOver (Settings, Accessibility, VoiceOver),
an Android phone with TalkBack, and a desktop with Firefox, Chrome and Safari. Record **P**/**F** and notes.

Device header: iPhone ______ / iOS ______ / Safari ______   Android ______ / Chrome ______
TalkBack ______   Desktop OS ______ / Firefox ______ / Chrome ______ / Safari ______

| # | Case | Steps | Expected | iPhone VO | Android TB |
|---|---|---|---|---|---|
| 1 | Scan screen labels | Open Scan with the screen reader on and swipe through every element | Every control has a spoken name and role (Looking for, Torch, Switch camera, Pause, Take or upload barcode photo, Enter code, Add); the viewfinder is described as a camera preview or hidden, never "unlabelled"; the result state is announced when a code is read without moving focus away | | |
| 2 | Add form labels | Open Add (manual form), swipe through | Each field announces its label, required state and any hint; an invalid field announces its error when you move to it or submit; Save and Cancel are reachable at the end | | |
| 3 | Focus order | Swipe forward through Library, an item page, Scan, Add | Order follows the visual order; nothing reachable is hidden behind an overlay; after a dialog closes focus lands on the button that opened it | | |
| 4 | Status messages | Add an item; trigger an error (wrong check digit) | The "Added" confirmation and the error are spoken without the user searching for them | | |
| 5 | Lists and detail | Open a Work with two Releases and a Holding | Headings give a usable outline (heading rotor / headings list): the Work, its Releases, its Holdings; links say where they go (not "click here") | | |
| 6 | Theme contrast in sunlight | Outdoors or at a bright window, screen at normal brightness, light theme then dark: read a title, a metadata-state badge, a muted caption and a disabled button | Text and the state badges stay readable in the light theme; note anything that washes out (record which text) | | |
| 7 | One-handed use | Hold the phone in one hand, thumb only: scan, add, edit a Holding's location, open the menu | Primary actions (Add, Save, Rescan, the nav) are reachable by the thumb in the lower two thirds or via the bottom nav; no 44 px target is missed twice in a row | | |
| 8 | Text size | Set the system text size to the largest, and the browser zoom to 200 % | Nothing is cut off or overlapped on Scan, Add and an item page; no sideways scroll | | |
| 9 | Reduced motion and zoom | Turn on Reduce Motion (iOS) / Remove animations (Android); pinch-zoom a page | Animations stop or become instant; pinch zoom is not blocked (the viewport allows it) | | |
| 10 | Desktop keyboard | In each of Firefox, Chrome and Safari (Safari: enable "Press Tab to highlight each item" in Advanced settings, or use Option+Tab), use the keyboard only: skip link, nav, search, open an item, Add an item, open and close a dialog with Escape, sign out | Every control reachable and operable; focus ring always visible; Escape closes dialogs and returns focus to the trigger; no keyboard trap | | |

Also write down which part of scanning and editing felt uncomfortable (reach, tap size, scroll, delay), even if
every row passes. On completion update the V-18 row of the table at the top with the date and versions.

## V-19 checklist: automatic HTTPS on real phones (ADR-0014)

Run at the first `garage-agent` install, with V-09 (release-verification 3.1, on the lab). Use an
installer install: it publishes both ports and puts the server's LAN address and name in
`HTTPS_HOSTS`. The table says 8080 and 8443; use the ports the installer printed. Record per cell **P**, **F**
(what happened, with the exact wording on screen) or **N/A**, and the versions in the header row.

Device header: Android ______ / Chrome ______   iPhone ______ / iOS ______ / Safari ______

| # | Case | Steps | Expected | Android Chrome | iPhone Safari |
|---|---|---|---|---|---|
| 1 | Offer | Open `http://<LAN IP>:8080`, sign in, open Scan | The notice offers "Switch to the secure address" with the two sentences about the warning | | |
| 2 | Proceed is offered | Tap the button | A certificate warning with a way to continue: Safari "Show Details" → "visit this website" → "Visit Website"; Chrome "Advanced" → "Proceed to … (unsafe)". Not a dead end | | |
| 3 | Fingerprint | Before proceeding, open the certificate details (Safari: "View Certificate"; Chrome: the certificate viewer from the warning or the "Not secure" chip) | The SHA-256 fingerprint matches `slipcase-admin doctor` / the start-up log line | | |
| 4 | Secure context | Proceed, then open `https://<LAN IP>:8443/help/https` and, in a desktop-attached inspector if available, check `window.isSecureContext` | `true`; the help page no longer offers the switch | | |
| 5 | Camera | Open Scan on the secure address | The browser asks for the camera; after allowing it, the live viewfinder scans an EAN-13 | | |
| 6 | Session carried over | Rows 2-5 | You were not asked to sign in again after switching | | |
| 7 | Next visit | Close the tab, open the `https://` address again (and after a phone restart) | No warning again (the exception is remembered); camera works | | |
| 8 | Restart | `slipcase restart` (the helper in the install directory; or `docker compose restart slipcase`), reload the secure address | No new warning (same certificate) | | |
| 9 | Renewal | Add a name to `HTTPS_HOSTS` in `.env`, restart as in row 8, reload | One new warning; the fingerprint now matches the new `doctor` value | | |
| 10 | Back to plain HTTP | On the same phone open `http://<LAN IP>:8080`, sign out if signed in, sign in again | Signing in over plain HTTP still works after having signed in over HTTPS | | |
| 11 | Home screen | Add the `https://` address to the home screen and open it from there | Opens without a new warning (note any difference, e.g. iOS standalone web apps) | | |

If row 2 shows no way to continue, or row 4/5 fails after proceeding, automatic HTTPS does not
deliver live scanning on that browser: record the wording and versions, and keep that phone on
photo capture or a Profile 1-3 certificate until it is resolved. On completion update the V-19 row
of the table at the top.
