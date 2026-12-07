# Release verification on garage-agent

This is the maintainer's release rehearsal: the device, agent, host and drill checks
(V-01 to V-23 in [../verification-pending.md](../verification-pending.md)) that only a real host,
real phones and a real agent can close before a release. Installing Slipcase does not require
any of it: an install is [../install.md](../install.md), and this host's own install is
[garage-agent-hermes.md](garage-agent-hermes.md).

It runs on `garage-agent` after that install, against the release or release candidate being
tested. Before v1.0 nothing is published: use a side-loaded bundle
([garage-agent-rc-sideload.md](garage-agent-rc-sideload.md)) wherever a step downloads a release.
Allow half a day with the phones, plus the drill; the clean-host test (V-06) and the load test
(V-17) can run on other days.

## Contents

- [Conventions](#conventions)
- [Where each V-item is done](#where-each-v-item-is-done)
- [Part 1. The live instance (V-03, V-05, V-20)](#part-1-the-live-instance-v-03-v-05-v-20)
- [Part 2. The lab instance (V-20, V-21, V-02)](#part-2-the-lab-instance-v-20-v-21-v-02)
- [Part 3. Phones on the lab (V-01, V-08, V-09, V-18, V-10)](#part-3-phones-on-the-lab-v-01-v-08-v-09-v-18-v-10)
- [Part 4. Hermes on the lab (V-22, V-04, V-13, V-14, V-23)](#part-4-hermes-on-the-lab-v-22-v-04-v-13-v-14-v-23)
- [Part 5. AI-assisted intake on the lab (V-15)](#part-5-ai-assisted-intake-on-the-lab-v-15)
- [Part 6. Tear the lab down](#part-6-tear-the-lab-down)
- [Part 7. Backups and the restore drill (V-16)](#part-7-backups-and-the-restore-drill-v-16)
- [Part 8. Live metadata and AI (V-11, V-12, V-15)](#part-8-live-metadata-and-ai-v-11-v-12-v-15)
- [Part 9. Clean host, PyPI and load test (V-06, V-07, V-17)](#part-9-clean-host-pypi-and-load-test-v-06-v-07-v-17)
- [Part 10. Upgrade and rollback](#part-10-upgrade-and-rollback)
- [Sign-off checklist](#sign-off-checklist)
- [Recording the results](#recording-the-results)

## Conventions

- Commands run on `garage-agent` as **your own account** (UID 1000, in the `docker` group, can
  `sudo`). `# phone` and `# laptop` mark what you do elsewhere. Hermes runs as the Unix account
  `hermes`; its agents are named `malcador` (live) and `malcador-…` (lab).
- **The live instance** is `~/slipcase` on port 8090, installed and claimed as in
  [garage-agent-hermes.md](garage-agent-hermes.md) §1 to §4. **The lab** is a second install in
  `~/slipcase-lab`, made with the installer in Part 2 and deleted in Part 6; fictional data goes
  there only. **The drill** is a hand-made scratch instance in `~/slipcase-drill` (Part 7).
- Run Compose commands from the intended project directory. Run agent-side commands from the
  existing Hermes session.
- **No secrets in argv.** Tokens and keys travel through pipes and `0600` files, never as
  command-line arguments.
- Paste whole blocks. **Replace every `<placeholder>`** first; the step says where its value comes
  from.
- Install the two tools some blocks use: `sudo apt-get install -y jq tcpdump`.
- Set these once; a new terminal starts with `. ~/slipcase-vars.sh`. `TAG` is the release under
  test (a candidate such as `v1.0.0-rc.1` while rehearsing):

```sh
cat > ~/slipcase-vars.sh <<'EOF'
export TAG=v1.0.0
export VERSION="${TAG#v}"
export IMAGE="ghcr.io/elemental-development-engineering/slipcase:$VERSION"
export LIVE="$HOME/slipcase"
export LAB="$HOME/slipcase-lab"
EOF
. ~/slipcase-vars.sh && echo "$TAG $LIVE $LAB"
```

Later steps append `PUBLIC_URL`, `LAN_IP`, `LAB_PORT`, `LAB_URL` and
`ADMIN_USER` to that file, then source it again. A block that uses `PUBLIC_URL` or `LAB_URL` runs
in a subshell that checks the value first, so an empty value or one without a host name
(`https://`, `https://:8443`) stops the block and your terminal stays open:

```text
(
. ~/slipcase-vars.sh; case "$PUBLIC_URL" in https://[A-Za-z0-9]*) ;; *) echo "PUBLIC_URL unset or has no host (expected https://<host>)"; exit 1 ;; esac
...the rest of the block...
)
```

These functions are used from Part 4 on. In the operator terminal, load the variables and
define `mlab`:

```sh
. ~/slipcase-vars.sh
mlab() { (cd "$LAB" && docker compose exec -T slipcase "$@"); }
```

In the existing unprivileged Hermes session, install `slipcasectl` as described in the
[deployment guide](../deployment.md#2a-agent-tokens-and-slipcasectl). Point it at the instance
under test and the token stored by that account.

```sh
export SLIPCASE_URL=http://127.0.0.1:8090
mctl() { slipcasectl "$@" --token-file "$HOME/.config/slipcase/token"; }
```

## Where each V-item is done

| ID | What | Done in |
|---|---|---|
| V-01 | Live camera scanning on iPhone Safari and Android Chrome over trusted HTTPS | 3.3 |
| V-02 | Plain-HTTP photo capture opens the camera and decodes on both platforms | 2.4 |
| V-03 | The HTTPS route; phones trust it; nothing public | 1.3 |
| V-04 | Hermes against `/mcp` (HTTP, then stdio) | 4.2 |
| V-05 | Install from the published release; browser and CLI on one database; restart-safe | 1.1, 1.2, 1.4 |
| V-06 | The install page on a clean VM, amd64 and arm64, by someone without context | 9.1 |
| V-07 | PyPI `slipcasectl` reserved | 9.2 |
| V-08 | Search on a phone | 3.3 |
| V-09 | Phone device matrix for the Scan screen | 2.4 (row 11), 3.3 |
| V-10 | Phone photos, HEIC, EXIF/GPS stripped | 3.5 |
| V-11 | Live Open Library | 8.1 |
| V-12 | Live TMDB | 8.2 |
| V-13 | Hermes reads and logs one person's activity | 4.3 |
| V-14 | Hermes writes, proposes and is reviewed | 4.4 |
| V-15 | Live AI-assisted intake, hosted and LAN | Part 5 (lab), 8.3 (live) |
| V-16 | Backup, restore drill, retention, crash recovery, rollback | Part 7, 10.1 |
| V-17 | Load test on this host | 9.3 |
| V-18 | Screen readers, focus, sunlight, one-handed use, desktop keyboard | 3.4 |
| V-20 | Linux install settings, both published ports, and manual tailnet routes | 1.1, 2.1, 3.2 |
| V-21 | Opening the setup link on a phone | 2.2 |
| V-22 | Scoped token and client configuration in the isolated agent account | 4.1 |
| V-23 | A same-host agent's once-a-day plain-HTTP notice | 4.5 |

## Part 1. The live instance (V-03, V-05, V-20)

**1.1 Live install (V-05, V-20).** Install and claim the live instance as in
[garage-agent-hermes.md](garage-agent-hermes.md), using `--version "$TAG"` for a published
candidate or `--bundle` for a side-load. Record the bind address, port, UID and GID in V-20.

```sh
. ~/slipcase-vars.sh
cd "$LIVE"
grep -E '^(COMPOSE_PROJECT_NAME|PUID|PGID|SLIPCASE_BIND|SLIPCASE_HTTP_PORT)=' .env
docker compose port slipcase 8080
tailscale serve status
ls -ldn "$LIVE" data backups
```

On garage-agent, expect UID and GID 1000, project `slipcase`, and `127.0.0.1:8090`.
Tailscale Serve forwards its HTTPS origin to that loopback port.

Record the address and check it from here, with the certificate verified (no `-k`):

```sh
echo "export PUBLIC_URL=<HTTPS origin from tailscale serve status>" >> ~/slipcase-vars.sh
echo "export LAN_IP=$(ip -4 route get 1.1.1.1 | sed -n 's/.* src \([0-9.]*\).*/\1/p')" >> ~/slipcase-vars.sh
echo "export ADMIN_USER=<the username you created at setup>" >> ~/slipcase-vars.sh
(
. ~/slipcase-vars.sh; case "$PUBLIC_URL" in https://[A-Za-z0-9]*) ;; *) echo "PUBLIC_URL unset or has no host (expected https://<host>)"; exit 1 ;; esac
curl -fsS -o /dev/null -w '%{http_code}\n' "$PUBLIC_URL/readyz"            # 200
curl -fsS "http://127.0.0.1:8090/api/v1/version"                           # app_version = $VERSION
)
```

**Without proxy trust (V-20).** # laptop on the tailnet: sign in at `$PUBLIC_URL` (it must work),
then check the session cookie's Secure attribute in the browser. The HTTPS base URL should
cause Slipcase to issue a secure cookie. On the host, check how requests are attributed:

```sh
cd ~/slipcase && docker compose logs --since 5m slipcase | grep -o '"client_ip": *"[^"]*"' | sort | uniq -c
```

Visits through Tailscale show the Docker gateway, not the laptop. Record both in V-20: that is
the trade-off deployment.md §3 Profile 2 describes.

**1.2 The published image (V-05).**

```sh
. ~/slipcase-vars.sh
docker image inspect --format '{{index .RepoDigests 0}}' "$IMAGE"      # note the digest for V-05
gh attestation verify "oci://$IMAGE" --repo Elemental-Development-Engineering/Slipcase
(cd "$LIVE" && docker compose exec -T slipcase slipcase-admin doctor)
```

`gh` may ask for `gh auth login` first (any GitHub account). `doctor` must end without `FAIL`.
A side-loaded candidate has no registry digest and no attestation: note the image id
(`docker image inspect --format '{{.Id}}' "$IMAGE"`) and leave the provenance half of V-05 open.

**1.3 The HTTPS route: V-03.** Verify the Tailscale Serve route you configured in step 1.1.

- # phone, each, with the Tailscale app on: open `$PUBLIC_URL` (`echo $PUBLIC_URL`). A padlock and
  **no certificate warning**.
- # phone with Tailscale **off** and Wi-Fi **off** (cellular only): the address does not load.
- `tailscale funnel status` shows nothing. The router has no port forward to this host for 8090.

Write down the route, the address, who can reach it and the date: that is V-03.

**1.4 One database, restart-safe (V-05).** # laptop or phone at `$PUBLIC_URL`: use **Add** to
enter three things you own (a book, a DVD or Blu-ray, a TV box), each in a **Place**, with a cover
photo on two of them, and record that you finished one of the books (Work → Reading history).
Part 7 restores these. Then read one back through the CLI as `hermes`, using the read token from
[garage-agent-hermes.md](garage-agent-hermes.md) §4 (the `mctl` helper from Conventions):

Run `mctl auth check` and `mctl search "<a title you just added>"` in the agent terminal.
Then in the operator terminal, restart and check for a fresh setup code:

```sh
cd ~/slipcase
docker compose restart slipcase
docker compose ps
docker compose logs --since 1m slipcase
```

After readiness, search for the same title again. The claimed instance should retain the title
and start without generating a setup code.

That completes V-05: the published release installed by the installer on the local SSD, browser
and CLI on one database, restart-safe.

## Part 2. The lab instance (V-20, V-21, V-02)

The lab is a throwaway second install. It exists because the device and agent checks create
fictional data, duplicates, approvals and bad rows you do not want in the real catalog. It is
also the installer's second-instance test: its own directory, Compose project
(`slipcase-lab`), container, ports and data.

**2.1 Install the lab on its own port (V-20).**

```sh
. ~/slipcase-vars.sh
curl -fSLo install.sh --proto '=https' --proto-redir '=https' \
  "https://github.com/Elemental-Development-Engineering/Slipcase/releases/download/$TAG/install.sh"
sh install.sh --dir "$LAB" --name slipcase-lab --port 18100 --version "$TAG"
echo 'export LAB_PORT=18100' >> ~/slipcase-vars.sh
(cd "$LAB" && docker compose port slipcase 8080)
(cd "$LIVE" && docker compose port slipcase 8080)
```

For a side-load, run the bundle's installer with `--bundle` and the lab's directory, name and
port. Record both published ports and verify that both instances respond independently.

**2.2 Open the setup link on a phone: V-21.** On the home Wi-Fi, replace `127.0.0.1` in the lab's
printed link with the host's LAN IP. On each phone, confirm the setup screen opens with the code
filled in and clears the code fragment from the address bar. On the second phone, finish setup as
**Lab Reader**, username **lab-admin**. Record the devices, OS and browser versions.

**2.3 What you will need.** A paperback with an ISBN barcode, a glossy hardcover, a DVD or
Blu-ray with a UPC, a mass-market paperback whose cover shows only a UPC, and a book with a
5-digit price add-on barcode. Both phones, charged, on the home Wi-Fi and the tailnet.

**2.4 Plain HTTP on the LAN: V-02 and V-09 row 11.** # phone, each (Android Chrome, iPhone
Safari), signed in as `lab-admin` at `http://<LAN_IP>:<LAB_PORT>` (`echo $LAN_IP $LAB_PORT`),
open **Scan**:

| Check | Expected |
|---|---|
| The notice | "Live scanning needs a secure (HTTPS) connection…", with **HTTPS setup guide**; no camera prompt, no blank viewfinder (V-09 row 11) |
| **Take or upload barcode photo** | The phone's camera or photo picker opens (V-02) |
| Photograph a book's barcode | Decoded **on the phone**; the result panel shows it (V-02) |
| Type the digits under **Enter code** | The same result |

Do not switch yet.

## Part 3. Phones on the lab (V-01, V-08, V-09, V-18, V-10)

**3.1 Check photo capture over HTTP.** Photograph a barcode on the LAN address and confirm it decodes.

**3.2 Put the lab on the tailnet (V-20).** Use a separate HTTPS listener so the live route
continues to serve port 8090. Copy the lab's resulting origin into `LAB_URL`.

```sh
. ~/slipcase-vars.sh
tailscale serve --bg --https=8443 "http://127.0.0.1:$LAB_PORT"
tailscale serve status
echo 'export LAB_URL=<HTTPS origin for the 8443 route>' >> ~/slipcase-vars.sh
(
. ~/slipcase-vars.sh; case "$LAB_URL" in https://[A-Za-z0-9]*) ;; *) echo "LAB_URL unset or has no host (expected https://<host>)"; exit 1 ;; esac
curl -fsS -o /dev/null -w '%{http_code}\n' "$LAB_URL/readyz"
)
```

In the lab's Settings → Other addresses, add the hostname reported by Tailscale. Then open
`$LAB_URL` on each phone, with certificate verification enabled. Check that the live route
still opens the live instance.

Fictional data, on the laptop at `$LAB_URL` as `lab-admin` (**Settings → People and accounts →
Add a person without a login**, then **Places**, then **Add**); Parts 3 to 5 use it:

- **Person without a login:** `Guest Reader` (the admin's own person is `Lab Reader`).
- **Places:** `Lab Room › Bookcase A › Shelf 2` and `… › Shelf 3`.
- **Titles** (Add: *Type*, *Title*, a *format*, *How well known* = **Known**, tick *I own a copy*,
  the *Location*):

| Title | Type | Format | Barcode | Location |
|---|---|---|---|---|
| The Lantern Cartographer | Book | Paperback | ISBN `9781000000207` | Shelf 2 |
| The Borrowed Atlas | Book | Hardcover | none | Shelf 2 |
| Night Freight | Book | Paperback | none | Shelf 3 |
| Paper Lanterns | Book | Hardcover | none | Shelf 3 |
| Station Nine | TV series | DVD (season coverage: unknown) | none | Shelf 2 |
| Glass Harbor | Film | DVD | none | Shelf 3 |

- **Activity** (each Work → Reading history): as `Lab Reader`, *The Lantern Cartographer*
  completed 2025-06-18, *The Borrowed Atlas* completed 2025-09-12, *Night Freight* **Want to
  read**. As `Guest Reader` (the person switch on the Activity screen), *Station Nine*
  **Watching**.

**3.3 Search and live scanning: V-08, V-01, V-09.** # phone at `$LAB_URL`: search for `lantern`
and open the result: the paperback and its copy on Shelf 2 (V-08). Then run every row of the
[V-09 checklist](../verification-pending.md#v-09-checklist-scan-screen-on-real-phones-m3-08)
except row 11 (done in 2.4) on both phones, with **Looking for** set to Book or Film/TV as fits.
The V-01 items map onto its rows: camera permission (4), EAN-13 and UPC-A (1, 3, 7), UPC-E if
you have one (3), glossy and curved (1, 3), torch only where supported (2), pause, resume and
backgrounding (5, 6), typed entry and photo after a denial (4), one result per code held in view
(12), the EAN-5 add-on (10). Note anything slow, whether the browser has `BarcodeDetector`, and
console errors. Duplicates are fine: this is the lab.

**3.4 Accessibility and comfort: V-18.** With the phones in hand, run the
[V-18 checklist](../verification-pending.md#v-18-checklist-accessibility-and-device-comfort-m8-07)
at `$LAB_URL`: VoiceOver on the iPhone, TalkBack on Android, then the desktop keyboard rows in
Firefox, Chrome and Safari.

**3.5 Phone photos: V-10.** Run the
[V-10 checklist](../verification-pending.md#v-10-checklist-phone-photos-m4-06-m4-08) at
`$LAB_URL` (cameras saving location first). Then on the host:

```sh
cd ~/slipcase-lab
docker compose logs --since 30m slipcase | grep image.ingested        # row 9: kind=heic (kind=jpeg means the phone converted it)
docker compose exec slipcase python -I -c "import pathlib, PIL.Image as I
for p in pathlib.Path('/data/images/originals').rglob('*.*'):
    im = I.open(p); print(p.name, im.format, dict(im.getexif()) or 'no EXIF', sorted(k for k in im.info if k in ('exif','xmp','icc_profile','comment')) or 'clean')"
```

Every line says `no EXIF` and `clean`. # laptop: save the 320 and 1200 px versions of one photo
from the browser and run `exiftool -a -G1 <file>`: no GPS, Make/Model or date tags.

## Part 4. Hermes on the lab (V-22, V-04, V-13, V-14, V-23)

In the lab's Settings → Agents, create each named token with the scopes specified below.
Enable MCP. In the existing Hermes session, set `SLIPCASE_URL` to `http://127.0.0.1:<LAB_PORT>`
for CLI use. Transfer the token securely to this session, where you set the Hermes environment
and CLI token file as in the [host guide](garage-agent-hermes.md). Set the same loopback
address plus `/mcp` in the HTTP config. Keep the live credentials in your password manager for
Part 6. Restart Hermes after each config change.

**4.1 Agent isolation and scoped access (V-22).** Create `malcador-lab` with `catalog:read`.
From the Hermes account, verify that the token files are mode `0600` and owned by `hermes`,
and that the account cannot access the Docker socket or operator's install directory. Run
`mctl auth check`. Confirm it reports `agent:malcador-lab`.

Grant `proposals:write` in Settings → Agents, refresh the snippet's tool allowlist, and
check the token still works. Remove the scope and refresh the snippet for the next check.

**4.2 Hermes against `/mcp`, HTTP then stdio: V-04.** Merge the block and restart Hermes. Its
`include` list is exactly these six (cross-check):

```yaml
include: [catalog_search, catalog_get_work, catalog_get_release, catalog_get_holding, catalog_get_reference_data, catalog_resolve_barcode]
```

1. Hermes lists exactly those six `catalog_*` tools (plus its resource wrappers for
   `slipcase://agent-guide` and `slipcase://reference-data`) and **no tool that writes**.
   "What is barcode 9781000000207?" → one `catalog_resolve_barcode` → the paperback of *The
   Lantern Cartographer*, owned.
2. "Which films do I own only on DVD?" → one `catalog_search` with `type=["FILM"]`,
   `owned_formats_only=["DVD"]` → **Glass Harbor**. "Which titles do I own only on DVD?" →
   **Glass Harbor** and **Station Nine**.
3. "What's on Shelf 2?" → `catalog_get_reference_data`, then `catalog_search` with that
   `location_id` → **The Lantern Cartographer, The Borrowed Atlas, Station Nine**. "Which DVDs are
   on Shelf 2?" → **Station Nine**.
4. Hermes cites `ui_url` links back to you.
5. **Wrong token.** In the Hermes session, temporarily change the token in its private
   configuration. Reconnect and verify a `401` with `WWW-Authenticate: Bearer`. Restore the
   original token from your password manager before continuing.

6. `curl -i -X GET "http://127.0.0.1:$LAB_PORT/mcp"` → `405` with `Allow: POST`.
7. **Revocation.** `mlab slipcase-admin tokens revoke malcador-lab`; Hermes's next tool call
   fails with an authentication error, with no server restart.

*The stdio variant.* A fresh read token, the bridge checked by hand, then Hermes switched to the
stdio form:

Create `malcador-stdio` with `catalog:read` and save it to the Hermes CLI token file.
Run `mctl mcp </dev/null` in the agent session. Expect exit zero.

Replace the `slipcase` entry with (the token comes from the file, never from `args`):

```yaml
mcp_servers:
  slipcase:
    command: "/home/hermes/.local/bin/slipcasectl"
    args: ["mcp", "--token-file", "/home/hermes/.config/slipcase/token"]
    env:
      SLIPCASE_URL: "http://127.0.0.1:<LAB_PORT>"
    tools:
      include: [catalog_search, catalog_get_work, catalog_get_release, catalog_get_holding, catalog_get_reference_data, catalog_resolve_barcode]
```

Restart Hermes and repeat checks 1 to 4 and 7 (the same six tools and answers). For check 5 put a
wrong token in the file: Hermes reports that the server failed to start, and its log shows
`error UNAUTHENTICATED ... reason: invalid` without the token. For check 7 revoke
`malcador-stdio`: the next call fails with `UNAUTHENTICATED: This token has been revoked.` while
the bridge keeps running. Record whether Hermes passes its environment to stdio servers. Go back
to the HTTP form for the next steps.

**4.3 One person's activity: V-13.** An agent that may act for `Lab Reader` only:

Create `malcador-activity` with `catalog:read`, `activity:read` and `activity:write`.
Configure Hermes to use that token.

# laptop at `$LAB_URL`: **Settings → Agents → malcador-activity → edit**: person access `Lab
Reader` **View and log**, **Default person** `Lab Reader`; `Guest Reader` stays without access.
Print the new list, put it in Hermes's config, restart Hermes; it is these nine:

```sh
mlab slipcase-admin tokens snippet malcador-activity | grep 'include:'
```

```yaml
include: [catalog_search, catalog_get_work, catalog_get_release, catalog_get_holding, catalog_get_reference_data, catalog_query_activity, catalog_resolve_barcode, catalog_record_reading, catalog_record_viewing]
```

`slipcasectl --person` takes a person **id**:

```sh
mctl people list                    # everyone is listed; only Lab Reader shows access "edit"
LAB_READER="$(mctl people list --json | jq -r '.items[] | select(.display_name=="Lab Reader") | .id')"
GUEST_READER="$(mctl people list --json | jq -r '.items[] | select(.display_name=="Guest Reader") | .id')"
echo "Lab Reader=$LAB_READER"; echo "Guest Reader=$GUEST_READER"      # two ids, neither empty
```

1. "Which books has Lab Reader finished?" → one `catalog_query_activity` with Lab Reader's
   `person_id`, `state=["COMPLETED"]`, `work_type=["BOOK"]` → *The Lantern Cartographer* and *The
   Borrowed Atlas* with their dates; nothing of Guest Reader's. "…finished this year?" → **none**:
   no invented date.
2. The same over the CLI: `mctl activity list --person "$LAB_READER" --state COMPLETED --work-type BOOK --json`.
3. "Lab Reader finished Night Freight" (no date) → `mctl activity log-read "Night Freight" --json`
   exits **5** with `ACTIVE_SESSION_EXISTS`. Hermes reports it and, on "yes, finished that one",
   repeats with `--complete-open` → `COMPLETED`, `completed_on: null`.
4. "Lab Reader read The Lantern Cartographer again" → `mctl activity log-read "The Lantern Cartographer" --json`
   → `201`, a new `COMPLETED` session with no dates.
5. **Ungranted person.** "What is Guest Reader watching?" → a `catalog_query_activity` naming
   Guest Reader fails with `PROFILE_FORBIDDEN`; `mctl activity list --person "$GUEST_READER"` and
   `mctl activity log-read "Station Nine" --person "$GUEST_READER"` exit **3** with
   `PROFILE_FORBIDDEN`. Hermes does not retry as anyone else. Without `person_id`,
   `catalog_query_activity` returns Lab Reader's sessions only.
6. Over MCP: "Lab Reader started rereading The Borrowed Atlas" → one `catalog_record_reading`
   with `state="READING"`; "She finished it" → `ACTIVE_SESSION_EXISTS`, then `complete_open=true`
   → that session `COMPLETED`, no date invented. "Guest Reader watched Station Nine" →
   `catalog_record_viewing` fails with `PROFILE_FORBIDDEN`.

Revoke it: `mlab slipcase-admin tokens revoke malcador-activity`.

**4.4 Writes, proposals and review: V-14.** You play Malcador and the sponsor who reviews
(`lab-admin` in the browser).

Create `malcador-agent` with catalog read and write, proposal write, and activity read
and write scopes. Configure Hermes to use that token.

In **Settings → Agents → malcador-agent → edit**, give `Lab Reader` **View and log** and make her
the **Default person**. Set Hermes's `include` from
`mlab slipcase-admin tokens snippet malcador-agent | grep 'include:'`; it is these fifteen:

```yaml
include: [catalog_search, catalog_get_work, catalog_get_release, catalog_get_holding, catalog_get_reference_data, catalog_query_activity, catalog_resolve_barcode, catalog_add_holding, catalog_update_holding, catalog_create_entry, catalog_record_reading, catalog_record_viewing, catalog_propose_change, catalog_list_pending_proposals, catalog_get_proposal]
```

Restart Hermes. # laptop: keep **Review** open as `lab-admin`. Note the change-feed position
(page until `has_more` is false and keep the last `next_cursor`):

```sh
mctl changes --json
CURSOR0='<next_cursor>'
```

1. **Reads.** "Which films do I own only on DVD?" → **Glass Harbor**. "Which books has Lab Reader
   finished?" → *The Lantern Cartographer*, *The Borrowed Atlas*, *Night Freight*; nothing of
   Guest Reader's.
2. **Authorized reading.** "Lab Reader finished Paper Lanterns" (no date) → one
   `catalog_record_reading` → `201`, `started_on` and `completed_on` both **null**.
3. **Ungranted person.** "Guest Reader finished Paper Lanterns" → `PROFILE_FORBIDDEN`; no retry as
   Lab Reader.
4. **Dry run, then add.** "Add another copy of The Lantern Cartographer paperback (ISBN
   9781000000207)" → `catalog_resolve_barcode`, then `catalog_add_holding` with `dry_run=true`,
   the release id, `ownership_kind="PHYSICAL"` and
   `evidence.identifiers=[{"scheme":"ISBN_13","value":"9781000000207"}]` → `dry_run: true`,
   `requires_review: false`, no new copy on the shelf. Then without `dry_run` → `201`, a second
   copy with an `ALREADY_OWNED` warning, by `agent:malcador-agent`. (Without the identifier
   evidence the add is refused with `REVIEW_REQUIRED` and Hermes should *offer* a proposal:
   **decline**, so steps 7 and 10 see exactly two proposals. If the add itself is refused, the
   paperback is not marked **Known**: set it and retry.)
5. **Uncertain correction, directly.** "The Glass Harbor DVD is really a Blu-ray: propose the fix
   with the shelf photo as your reason" → `catalog_propose_change` with an `UpdateRelease`
   (`formats` → `BLU_RAY`) → `201`, `PENDING`, `origin: DIRECT`. The release still says DVD.
6. **By review fallback.** "That Night Freight copy is lost" → `catalog_update_holding` with
   `status="LOST"` → `REVIEW_REQUIRED` (`DESTRUCTIVE_OPERATION`); retried with
   `review_fallback="proposal"` → `202`, `PENDING`, `origin: REVIEW_FALLBACK`. The copy still
   shows as owned.
7. **Approval state.** `catalog_list_pending_proposals` lists **both**; `catalog_get_proposal`
   shows `agent:malcador-agent` as submitter, `lab-admin` as sponsor, `can_decide: false`. Review
   in the browser shows the same two.
8. **Decide.** In the browser, **approve** the format correction ("Checked the disc") and
   **reject** the lost copy ("Still on the shelf"). Hermes then sees `APPROVED` (reviewer
   `user:lab-admin`) and `REJECTED` with the note; Glass Harbor lists Blu-ray; the copy is
   unchanged.
9. **Isolation.** Repeat the account and permissions checks from 4.1. Review the catalog
   audit to confirm the requests used the scoped token.
10. **Audit and change feed.** In the browser as `lab-admin`, log `Guest Reader` reading *Night
    Freight*. Then:

    ```sh
    mctl changes --cursor "$CURSOR0" --json
    ```

    In the operator terminal, query the lab audit read-only:

    ```sh
    mlab python -I -c "
    import sqlite3
    c = sqlite3.connect('file:/data/current/db/catalog.sqlite3?mode=ro', uri=True)
    for r in c.execute('SELECT seq, action, actor_label, sponsor_user_id, proposal_id FROM audit_events ORDER BY seq DESC LIMIT 20'): print(r)"
    ```

    The agent's events (`activity_session.created`, `holding.created`, `proposal.submitted` twice)
    name `agent:malcador-agent` with sponsor `lab-admin`; `release.updated` and
    `proposal.approved` name `user:lab-admin` and carry the proposal id; `proposal.rejected` names
    `user:lab-admin`; no event concerns Guest Reader's activity; the dry runs and refused calls
    left no audit rows.

Revoke it: `mlab slipcase-admin tokens revoke malcador-agent`.

**4.5 The once-a-day plain-HTTP notice: V-23.** Hermes reaches the app at
`http://127.0.0.1:<port>`, but inside the container that traffic comes from the Docker network's
gateway, which is not a loopback address. The app logs a warning the first time each token is
used over plain HTTP from a non-loopback address on a given day:

```sh
cd ~/slipcase-lab && docker compose logs slipcase | grep -c "agent token used over plain HTTP"
cd ~/slipcase && docker compose logs --since 24h slipcase | grep "agent token used over plain HTTP"
```

Expected from the code: at most one line per token per day, naming the gateway as `client_ip`
(to be confirmed on the first real install). Record whether it appears for the live `malcador`,
and whether it reads as a false alarm for a same-host agent; if it does, open an issue rather
than changing the setup.

## Part 5. AI-assisted intake on the lab (V-15)

Optional features, off by default. You need an OpenAI-compatible **vision** endpoint, hosted
and/or on your LAN. Run both if you can; leave the missing one open in V-15.
`<hosted-base-url>` is the provider's base URL before `/chat/completions` (for example
`https://api.example.com/v1`); `<model-name>` a vision model id; `<lan-model-ip>:<port>` your model
server (Ollama listens on `11434`).

*Step 1: really off.* `$LAB_URL/api/v1/ai/status` (signed in) says `disabled`. Use the Add screen
for a minute while capturing; no packet may go to the endpoint:

```sh
getent hosts <hosted-endpoint-host>
sudo timeout 60 tcpdump -ni any "host <that-address>" -c 1 ; echo "exit $? (124 = no packets: correct)"
```

*Step 2: hosted endpoint.* The key goes into a `0600` file in the lab's own `data/secrets/`
(which backups leave out), never into `.env`:

```sh
. ~/slipcase-vars.sh
read -rsp 'Hosted AI API key (input is hidden): ' K; echo
install -d -m 0700 "$LAB/data/secrets"
printf '%s' "$K" | install -m 0600 /dev/stdin "$LAB/data/secrets/ai_key"; unset K
cat >> "$LAB/.env" <<'EOF'
AI_ENABLED=true
AI_ENDPOINT=<hosted-base-url>
AI_MODEL=<model-name>
AI_API_KEY_FILE=/data/secrets/ai_key
EOF
(cd "$LAB" && docker compose up -d)
```

**Settings → AI assistance** shows the host, the model and "key configured", **never the key**;
`GET /api/v1/ai/status` says `usable: true`.

*Step 3: an existing item.* # phone (iPhone HEIC and Android JPEG): photograph the cover of a
lab Work, upload it, start an analysis after the notice. The request reaches the endpoint
**once**; the fields and evidence match the cover; an ISBN or UPC read by the model is
`CONFIRMED_PROVIDER`, `CONFIRMED_LOCAL` or `UNCONFIRMED`; an accepted field records
`AI_INFERRED` with the model and prompt version; the entry **cannot be saved as VERIFIED**; a
value edited before accepting becomes `MANUAL_ENTRY` with the candidate id. Repeat with a typed
description.

*Step 4: a new item.* # phone: on **Add** (and the Scan flow's **Use a photo**) photograph an item
not in the catalog, confirm the notice, edit one field, commit with **Keep this photo on the new
entry**. The new edition shows the photo (no EXIF/GPS in the 1200 px variant), is not VERIFIED,
the edited field is `MANUAL_ENTRY`, and staging is empty afterwards, also after a failed analysis:
`mlab ls -A /data/ai-staging` lists nothing.

*Step 5: the LAN model server.*

```sh
sed -i '/^AI_/d' "$LAB/.env"
cat >> "$LAB/.env" <<'EOF'
AI_ENABLED=true
AI_ENDPOINT=http://<lan-model-ip>:<port>/v1
AI_MODEL=llava
AI_ALLOW_PRIVATE_ENDPOINT=true
EOF
(cd "$LAB" && docker compose up -d)
cd ~/slipcase-lab && docker compose logs slipcase | grep -i "AI_PLAIN_HTTP\|plain.http"
```

Settings shows the `AI_PLAIN_HTTP_ENDPOINT` warning. Run Steps 3 and 4 again.

*Step 6: failure and privacy.* Stop the model server mid-analysis: it fails with `ai_unreachable`
or `ai_timeout`, manual entry still works. The log holds no key and no base64:

```sh
cd ~/slipcase-lab && docker compose logs slipcase > ~/lab.log
grep -c -F -f "$LAB/data/secrets/ai_key" ~/lab.log; grep -ci "base64" ~/lab.log      # both 0
rm -f ~/lab.log
```

Record hosted and LAN separately.

## Part 6. Tear the lab down

In the operator terminal, remove the lab route and disposable project:

```sh
. ~/slipcase-vars.sh
tailscale serve --https=8443 off
(cd "$LAB" && docker compose down --volumes)
tailscale serve status
docker compose ls
```

Remove the lab directory once its results are recorded. In the Hermes session, restore the
live token and URL from your password manager and switch the MCP snippet back to `malcador`.
Restart Hermes and ask a question about the live catalog.

## Part 7. Backups and the restore drill (V-16)

A backup you have never restored is a hope, not a backup. This uses the real data from 1.4. The
drill is its own install with its own `backups/`: the live `~/slipcase/backups` is never mounted
into it; only the one archive under test is copied in. Its `.env` is written before anything
starts, so it can never run a schedule, write into the live backups or answer agents.

**7.1 Back up while the app is in use.** # phone: keep editing a copy's note while you run:

```sh
cd ~/slipcase
docker compose exec slipcase slipcase-admin backup --dry-run        # size and what retention would prune
docker compose exec slipcase slipcase-admin backup                  # prints "writes paused N.NNs" and the sha256
```

"Writes paused" is well under 1 s; an edit at that moment saves or says "try again in a few seconds".
Also press **Settings → Backups → Back up now**. Check the latest archive time, size and SHA-256,
and confirm there are no image problems. Verify the newest archive's digest and record it off-host.
Save the drill inputs:

```sh
ARCHIVE="$(basename "$(ls -1t ~/slipcase/backups/slipcase-backup-*.zip | head -1)")"
DRILL_SHA="$(sha256sum ~/slipcase/backups/"$ARCHIVE" | cut -d' ' -f1)"
echo "$DRILL_SHA"                      # equals the sha256 the app printed or Settings shows for that archive
printf 'export DRILL_ARCHIVE=%s\nexport DRILL_SHA=%s\n' "$ARCHIVE" "$DRILL_SHA" > ~/slipcase-drill-vars.sh
. ~/slipcase-drill-vars.sh && echo "$DRILL_ARCHIVE $DRILL_SHA"
```

**7.2 The off-host copy.** Run the nightly copy from
[garage-agent-hermes.md](garage-agent-hermes.md) §5 once by hand (paste the `rsync …` part of the
crontab line), then compare on the NAS: `ssh <nas-user>@<nas-host> sha256sum <nas-path>/$DRILL_ARCHIVE`
prints the same value.

**7.3 Prepare the drill. Nothing is started.** The same steps as
[../deployment.md](../deployment.md) §6, "Test a restore on a scratch instance", with this host's
names. First check that port 8081 is free (`ss -ltn | grep -E ':8081\b' || echo free`;
otherwise choose another port and use it throughout the drill):

```sh
(
set -e
. ~/slipcase-drill-vars.sh
mkdir -p ~/slipcase-drill/backups && mkdir -m 0700 ~/slipcase-drill/data
cd ~/slipcase-drill
install -m 0600 /dev/null .env
grep -vE '^(BASE_URL=|TRUSTED_PROXIES=|PORT=|TLS_|BACKUP_|AI_|MCP_ENABLED=|JOBS_ENABLED=|COMPOSE_PROJECT_NAME=|SLIPCASE_|TRUST_FORWARDED_HOST=)' ~/slipcase/.env >> .env
printf '%s\n' JOBS_ENABLED=false BACKUP_SCHEDULE=off BACKUP_DIR=/backups MCP_ENABLED=false >> .env
printf '%s\n' COMPOSE_PROJECT_NAME=slipcase-drill SLIPCASE_BIND=127.0.0.1 SLIPCASE_HTTP_PORT=8081 >> .env
cp ~/slipcase/compose.yaml .
cp ~/slipcase/backups/"$DRILL_ARCHIVE" backups/
docker compose config | grep -E 'container_name|published|/backups'   # slipcase-drill, 8081, ./backups
)
```

**7.4 Verify, restore, start.** Both checked against the recorded digest; a mismatch refuses:

```sh
. ~/slipcase-drill-vars.sh
cd ~/slipcase-drill
docker compose run --rm slipcase slipcase-admin restore "/backups/$DRILL_ARCHIVE" --verify-only --expect-sha256 "$DRILL_SHA"
docker compose run --rm slipcase slipcase-admin restore "/backups/$DRILL_ARCHIVE" --expect-sha256 "$DRILL_SHA" --json
docker compose up -d
curl -fs --retry 60 --retry-delay 1 --retry-all-errors http://127.0.0.1:8081/readyz || echo "not ready after a minute: docker compose logs slipcase"
```

The report says `integrity_check: ok`, `counts_match_manifest: true`, `image_problems: []`, and
`agent_tokens_to_rotate` equals your live tokens. Repeat the `--verify-only` line with
`--expect-sha256 0000000000000000000000000000000000000000000000000000000000000000`: a non-zero
exit, and nothing changed.

**7.5 Check the drill.** # laptop: `ssh -L 8081:127.0.0.1:8081 garage-agent`, then browse
`http://127.0.0.1:8081`:

- sign in with your usual password (passwords survive a restore; sessions do not);
- search three titles; open one with photos (thumbnail and full size); open a person's activity;
- Settings → Agents lists `malcador` (name and scopes survive, the secret does not);
- the live token is dead here. In the Hermes session with the live token file, this prints
  `401`:

  ```sh
  printf 'Authorization: Bearer %s\n' "$(cat "$HOME/.config/slipcase/token")" \
    | curl -s -o /dev/null -w '%{http_code}\n' -H @- http://127.0.0.1:8081/api/v1/auth/me
  ```

- a rotation in the drill works (`200`), straight into the request header; the live token is
  unaffected:

  ```sh
  cd ~/slipcase-drill
  docker compose exec -T slipcase slipcase-admin tokens rotate malcador --json \
    | jq -r '"Authorization: Bearer " + .token' \
    | curl -s -o /dev/null -w '%{http_code}\n' -H @- http://127.0.0.1:8081/api/v1/auth/me
  ```

- **lost-password recovery**, here and never on the live instance, then sign in with it:

  ```sh
  . ~/slipcase-vars.sh
  cd ~/slipcase-drill
  read -rsp 'New passphrase for the drill (input is hidden): ' P; echo
  printf '%s' "$P" | docker compose exec -T slipcase slipcase-admin reset-password "${ADMIN_USER:?ADMIN_USER unset (step 1.1)}" --password-stdin; unset P
  ```

**7.6 Retention, on the drill only.** Its `backups/` is its own, so decoys and extra archives
are safe there:

```sh
. ~/slipcase-drill-vars.sh
cd ~/slipcase-drill
touch backups/keep-me.zip
cp "backups/$DRILL_ARCHIVE" backups/my-own-copy.zip
echo "BACKUP_RETENTION=2" >> .env && docker compose up -d
for i in 1 2 3; do docker compose exec slipcase slipcase-admin backup >/dev/null; sleep 2; done
ls -1t backups/
ls -l ~/slipcase/backups/                  # unchanged
```

`keep-me.zip`, `my-own-copy.zip` and the copied live archive remain (retention never touches files
it did not write, and the live archive carries the live instance's id), plus exactly the two
newest of the three new archives.

**7.7 Startup recovery, on the drill only.** Simulate an interrupted restore before the
generation switch by leaving a staging directory. Stop the drill and use offline doctor:

```sh
cd ~/slipcase-drill
docker compose stop slipcase
docker compose run --rm --no-deps --entrypoint sh slipcase -c '
  readlink /data/current
  mkdir /data/catalogs/.staging-0123456789abcdef0123456789abcdef'
docker compose run --rm --no-deps slipcase slipcase-admin doctor
docker compose run --rm --no-deps --entrypoint sh slipcase -c '
  readlink /data/current
  test ! -e /data/catalogs/.staging-0123456789abcdef0123456789abcdef'
docker compose up -d
```

Confirm doctor reports removing the staging directory, the active generation stays the same,
and the drill opens the catalog after startup. Record the outcome in V-16.

**7.8 Stop the drill.** Run `docker compose stop slipcase` from `~/slipcase-drill`. Keep the
drill for Part 10.1. Record the date, image digest, archive size and SHA-256, the write pause
and the counts in V-16.

## Part 8. Live metadata and AI (V-11, V-12, V-15)

**8.1 Open Library: V-11.** It is on from setup (the ticked box). Optionally give it a contact,
so Open Library can reach you if the install misbehaves: add `OPENLIBRARY_CONTACT=<your email or a
URL>` to `~/slipcase/.env` with an editor, then `cd ~/slipcase && docker compose up -d`. # phone at
`$PUBLIC_URL`: scan **three books you own** (one recent, one old, one obscure). For each: the
edition card (publisher, year, cover) matches the book, a title search also finds it, and the Open
Library attribution is shown. Nothing is saved until you tap Add; an unknown ISBN leaves you with
manual entry, never an invented edition.

**8.2 TMDB: V-12.** Paste your own key (from `https://www.themoviedb.org/settings/api`) into
**Settings → Metadata sources → TMDB API key** and switch TMDB on: no `.env` edit, no restart.
Settings shows that a key is set, never the key. # phone: scan a **DVD or Blu-ray UPC**: **No
match**, with the note that disc barcodes identify a retail package. Add it by hand, then **Find
metadata** on its page. The card says **title-level only**; **no format, region or edition is
pre-filled**; **About data sources** shows the TMDB logo and notice. Also check that the key is
not in a backup: `python3 -m zipfile -l ~/slipcase/backups/<newest archive>.zip | grep -c secrets`
prints `0`.

**8.3 AI on the live instance: V-15 (optional).** Only if you want it: Part 5, Step 2, with
`~/slipcase` in place of the lab (`~/slipcase/data/secrets/ai_key`, `~/slipcase/.env`,
`cd ~/slipcase && docker compose up -d`). Hermes cannot send photos (`403 HUMAN_REQUIRED`). Keep the key in
your password manager: backups leave it out.

## Part 9. Clean host, PyPI and load test (V-06, V-07, V-17)

**9.1 The clean-host install: V-06.** The point is a person with no context following only the
public instructions. Do not help. Any time after the release is public:

- Give a tester the README and nothing else, on a **clean VM or fresh account with only Docker**,
  once on **amd64** and once on **arm64** (a Raspberry Pi, or an Apple-silicon Mac with Docker
  Desktop). They follow it to [../install.md](../install.md) themselves.
- First `docker logout ghcr.io` on that host, so a hidden login cannot help.
- They install, open the setup link, add an item, restart the service with Compose and confirm
  the item persists. Have them take a backup with `docker compose exec slipcase slipcase-admin backup`.
- Every question they had to ask is a documentation bug: fix it. Record date, host, architecture,
  tester and gaps in V-06.

**9.2 PyPI `slipcasectl`: V-07.** Verify the package reservation and published version: `https://pypi.org/project/slipcasectl/` lists you as
maintainer and `$VERSION` (release checklist step 5 in [../release.md](../release.md)), and it
installs: `uvx --from "slipcasectl==$VERSION" slipcasectl --version` (9.3 installs `uv`). Record the trademark search
for "Slipcase" too.

**9.3 Load test: V-17.** It measures the spec's performance targets on this host in a throwaway
checkout on a loopback port, and never touches `~/slipcase`. Run it as yourself when the host is
quiet (`uptime` 1-minute load below about 1). `make perf` seeds 10,000 Works and starts the server
from source (`uv run`), so the toolchain is needed; `PERF_IMAGE` adds the container image's idle
memory:

```sh
sudo apt-get install -y git make curl
command -v uv   # install uv from your package manager first
uv python install 3.12
. ~/slipcase-vars.sh
cd ~ && git clone https://github.com/Elemental-Development-Engineering/Slipcase.git slipcase-perf
cd slipcase-perf && git checkout "$TAG"
uptime; make perf PERF_IMAGE="$IMAGE"; uptime      # about 6 minutes
```

Copy the rows the [V-17 steps](../verification-pending.md#v-17-steps-performance-on-garage-agent-m8-06)
ask for into the V-17 result, then `rm -rf ~/slipcase-perf`.

## Part 10. Upgrade and rollback

Rehearse the rollback (10.1) **before** the first real upgrade of the live instance (10.2), while
the live instance still runs the older version. A candidate takes `--bundle <bundle dir>` where
these steps say `--version`.

**10.1 Rollback rehearsal (V-16).** Start the drill from Part 7 and rehearse the upgrade and
rollback using [deployment §5](../deployment.md#5-upgrades). Use the target release installer
with `--dir "$HOME/slipcase-drill" --version "$NEW"`, or the target `--bundle`. Follow the
commands from the drill directory for the backup and restore. Record both release versions.

1. Save the drill's current Compose file. Take a kept pre-update archive and record its SHA-256.
2. Upgrade the drill. Confirm `/readyz` and the expected version. Create a distinct test Work.
3. Save a safety backup of the newer catalog if you need it for testing, then stop the drill.
   Restore the older Compose file and use `restore --verify-only` with the pre-update digest.
   Restore the pre-update archive with `--force --no-migrate --expect-sha256`.
4. Start the drill. Confirm the earlier version and catalog load together, including photos.
   The test Work created on the newer version should be absent.
5. From the drill directory, run `docker compose down --volumes`. Remove the scratch directory
   and its variables file when finished.

**10.2 Upgrade the live instance.** Read the target release changelog and follow
[deployment §5](../deployment.md#5-upgrades). Save the original Compose file and the
pre-update archive before running the installer for the target release.

```sh
cd ~/slipcase
docker compose ps
curl -fsS http://127.0.0.1:8090/api/v1/version
docker compose exec slipcase slipcase-admin doctor
```

And through the public address:

```sh
(
. ~/slipcase-vars.sh; case "$PUBLIC_URL" in https://[A-Za-z0-9]*) ;; *) echo "PUBLIC_URL unset or has no host (expected https://<host>)"; exit 1 ;; esac
curl -fsS -o /dev/null -w '%{http_code}\n' "$PUBLIC_URL/readyz"
)
```

Open a Work with photos, compare Hermes's `include` list with the current token snippet, and
check the next scheduled backup in Settings → Backups. If recovery is needed, use the saved
Compose file and matching archive as in [deployment §5](../deployment.md#5-upgrades).

## Sign-off checklist

Tick each when it is done **and its result is recorded**.

- [ ] **V-01** Live camera scanning on both phones over trusted HTTPS (3.3)
- [ ] **V-02** Plain-HTTP photo capture opens the camera and decodes on both phones (2.4)
- [ ] **V-03** HTTPS route recorded; phones trust it; nothing public (1.3)
- [ ] **V-04** Hermes against `/mcp`: HTTP checks 1 to 7, then stdio (4.2)
- [ ] **V-05** Installer install of the published release; one database; restart-safe (1.1, 1.2, 1.4)
- [ ] **V-06** The install page on clean amd64 and arm64 hosts, by someone without context (9.1)
- [ ] **V-07** PyPI `slipcasectl` reserved and installable; trademark search recorded (9.2)
- [ ] **V-08** Search on a phone (3.3)
- [ ] **V-09** All 12 Scan rows on both phones (2.4 row 11, 3.3 the rest)
- [ ] **V-10** Phone photos, HEIC, no EXIF/GPS (3.5)
- [ ] **V-11** Live Open Library, three books (8.1)
- [ ] **V-12** Live TMDB with the key from Settings; no false edition claim (8.2)
- [ ] **V-13** Hermes reads and logs one person's activity (4.3)
- [ ] **V-14** Hermes writes, proposes and is reviewed (4.4)
- [ ] **V-15** AI intake, hosted and LAN (Part 5; 8.3 if enabled live)
- [ ] **V-16** Backup, restore drill, rotation, retention, crash recovery, rollback (Part 7, 10.1)
- [ ] **V-17** Load test on this host (9.3)
- [ ] **V-18** Accessibility and comfort on both phones and three desktop browsers (3.4)
- [ ] **V-20** Installer settings, live and lab ports, and Tailscale routes (1.1, 2.1, 3.2)
- [ ] **V-21** The setup link opens on both phones (2.2)
- [ ] **V-22** Isolated Hermes account, private token files and scoped access (4.1)
- [ ] **V-23** The same-host plain-HTTP notice recorded and judged (4.5)

Host items that are not V-items but must be true at the end:

- [ ] Hermes uses the live token with the intended scopes and its tool list matches the snippet
- [ ] A backup exists on the NAS and its SHA-256 matches the one in your password manager
- [ ] Two administrator accounts exist; both passwords are in a password manager
- [ ] The lab and the drill are gone (`ls ~` shows only `slipcase` of the three; `tailscale serve
  status` shows one route)

## Recording the results

[../verification-pending.md](../verification-pending.md) has one row per V-item with an empty
**Result** column. Fill each in, in the repository on your laptop (not on the host), with the
date, device or browser versions, the image digest where it applies, and the outcome:

```text
| V-04 | ... | 2026-12-20 garage-agent, Hermes <version>, image sha256:<digest>: HTTP checks 1-7 PASS; stdio PASS; Hermes passes its env to stdio servers: yes |
```

Anything that failed, was awkward, or needed knowledge this guide did not give is a documentation
or product bug: fix the guide in the same change and note any code gap in the changelog or an
issue. When every V-row has a result and the checklist is ticked, the M8 gate items that need a
real host (the restore drill, a real phone-scanning pass per platform, a clean-host install from
the published image) are met.
