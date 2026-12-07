# Release verification on garage-agent

This is the maintainer's release rehearsal: the device, agent, host and drill checks
(V-01 to V-23 in [../verification-pending.md](../verification-pending.md)) that only a real host,
real phones and a real agent can close before a release. Installing Accession does not require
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
- [Part 3. Phones on the lab (V-19, V-01, V-08, V-09, V-18, V-10)](#part-3-phones-on-the-lab-v-19-v-01-v-08-v-09-v-18-v-10)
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
- **The live instance** is `~/accession` on port 8090, installed and claimed as in
  [garage-agent-hermes.md](garage-agent-hermes.md) §1 to §4. **The lab** is a second install in
  `~/accession-lab`, made with the installer in Part 2 and deleted in Part 6; fictional data goes
  there only. **The drill** is a hand-made scratch instance in `~/accession-drill` (Part 7).
- Each install's helper manages its own directory (`~/accession-lab/accession` the lab,
  `~/accession/accession` the live one), whatever `ACCESSION_DIR` says.
- **No secrets in argv.** Tokens and keys travel through pipes and `0600` files, never as
  command-line arguments.
- Paste whole blocks. **Replace every `<placeholder>`** first; the step says where its value comes
  from.
- Install the two tools some blocks use: `sudo apt-get install -y jq tcpdump`.
- Set these once; a new terminal starts with `. ~/accession-vars.sh`. `TAG` is the release under
  test (a candidate such as `v1.0.0-rc.1` while rehearsing):

```sh
cat > ~/accession-vars.sh <<'EOF'
export TAG=v1.0.0
export VERSION="${TAG#v}"
export IMAGE="ghcr.io/elemental-development-engineering/accession:$VERSION"
export LIVE="$HOME/accession"
export LAB="$HOME/accession-lab"
EOF
. ~/accession-vars.sh && echo "$TAG $LIVE $LAB"
```

Later steps append `PUBLIC_URL`, `LAN_IP`, `LAB_PORT`, `LAB_HTTPS_PORT`, `LAB_URL` and
`ADMIN_USER` to that file, then source it again. A block that uses `PUBLIC_URL` or `LAB_URL` runs
in a subshell that checks the value first, so an empty value or one without a host name
(`https://`, `https://:8443`) stops the block and your terminal stays open:

```text
(
. ~/accession-vars.sh; case "$PUBLIC_URL" in https://[A-Za-z0-9]*) ;; *) echo "PUBLIC_URL unset or has no host (expected https://<host>)"; exit 1 ;; esac
...the rest of the block...
)
```

Two helpers, used from Part 4 on (paste them again in a new terminal). `mlab` runs a command in
the lab container; `mctl` runs `accessionctl` **as `hermes`**, with the address and token file
`agent add` wrote for that account:

```sh
. ~/accession-vars.sh
mlab() { (cd "$LAB" && docker compose exec -T accession "$@"); }
mctl() { sudo -H -u hermes sh -c '. "$HOME/.config/accession/env"; export ACCESSION_URL; exec "$HOME/.local/bin/accessionctl" "$@" --token-file "$HOME/.config/accession/token"' mctl "$@"; }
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
| V-07 | PyPI `accessionctl` reserved | 9.2 |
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
| V-19 | Phones and the built-in certificate | 3.1 |
| V-20 | The installer's Linux-only paths: addresses, ports, Tailscale route, proxy trust; unfinished-restore and leftover paths | 1.1, 2.1, 10.1 |
| V-21 | Scanning the installer's terminal QR code with a phone | 2.2 |
| V-22 | `agent add --user` with a real second account | 4.1 |
| V-23 | A same-host agent's once-a-day plain-HTTP notice | 4.5 |

## Part 1. The live instance (V-03, V-05, V-20)

**1.1 The install and what the installer wrote (V-05, V-20).** Install and claim the live
instance exactly as in [garage-agent-hermes.md](garage-agent-hermes.md) §1 and §2 (with
`--version "$VERSION"` for a candidate), answering yes to Tailscale. Keep the installer's output
for V-05 and V-20. Then check what it detected and wrote:

```sh
. ~/accession-vars.sh
cd "$LIVE"
grep -E '^(COMPOSE_PROJECT_NAME|PUID|PGID|ACCESSION_BIND|ACCESSION_HTTP_PORT|ACCESSION_HTTPS_PORT|HTTPS_HOSTS|TRUSTED_PROXIES|ACCESSION_TRUSTED_PEER|ACCESSION_TAILSCALE|ACCESSION_TAILSCALE_URL)=' .env
ip -4 route get 1.1.1.1 | sed -n 's/.* src \([0-9.]*\).*/\1/p'      # this host's LAN address
hostname; hostname -f
docker network inspect accession_default --format '{{(index .IPAM.Config 0).Gateway}}'
tailscale serve status
ls -ln "$LIVE"
```

Expected (to be confirmed on the first real install; record what you see):

- `PUID=1000`, `PGID=1000`, and `data/` and `backups/` owned by `1000`; `ACCESSION_BIND=0.0.0.0`;
  `ACCESSION_HTTP_PORT=8090`; `ACCESSION_HTTPS_PORT=8443`, or the next free port if something
  else holds 8443 (the summary then said "Port 8443 is in use; using … for https").
- `HTTPS_HOSTS` holds the LAN address printed by `ip route`, the short host name and, if
  `hostname -f` is a dotted name, that name too.
- No `TRUSTED_PROXIES` and no `ACCESSION_TRUSTED_PEER` line (the installer no longer writes
  them; deployment.md §3 Profile 2); `ACCESSION_TAILSCALE=on`, and `ACCESSION_TAILSCALE_URL` is
  the `https://…ts.net` address that `tailscale serve status` maps to `http://127.0.0.1:8090`.
- If the installer printed a `sudo tailscale serve …` line instead, note it in V-20: that is the
  path for a host where `tailscale serve` needs root.

Record the address and check it from here, with the certificate verified (no `-k`):

```sh
echo "export PUBLIC_URL=$(sed -n 's/^ACCESSION_TAILSCALE_URL=//p' "$LIVE/.env")" >> ~/accession-vars.sh
echo "export LAN_IP=$(ip -4 route get 1.1.1.1 | sed -n 's/.* src \([0-9.]*\).*/\1/p')" >> ~/accession-vars.sh
echo "export ADMIN_USER=<the username you created at setup>" >> ~/accession-vars.sh
(
. ~/accession-vars.sh; case "$PUBLIC_URL" in https://[A-Za-z0-9]*) ;; *) echo "PUBLIC_URL unset or has no host (expected https://<host>)"; exit 1 ;; esac
curl -fsS -o /dev/null -w '%{http_code}\n' "$PUBLIC_URL/readyz"            # 200
curl -fsS "http://127.0.0.1:8090/api/v1/version"                           # app_version = $VERSION
)
```

**Without proxy trust (V-20).** # laptop on the tailnet: sign in at `$PUBLIC_URL` (it must work),
then in the browser's developer tools (Application or Storage → Cookies) the session cookie is
the plain `accession_session`: with no `TRUSTED_PROXIES` the app sees the proxied visit as plain
http. Then on the host:

```sh
cd ~/accession && docker compose logs --since 5m accession | grep -o '"client_ip": *"[^"]*"' | sort | uniq -c
```

Visits through Tailscale show the Docker gateway, not the laptop. Record both in V-20: that is
the trade-off deployment.md §3 Profile 2 describes.

**1.2 The published image (V-05).**

```sh
. ~/accession-vars.sh
docker image inspect --format '{{index .RepoDigests 0}}' "$IMAGE"      # note the digest for V-05
gh attestation verify "oci://$IMAGE" --repo Elemental-Development-Engineering/Accession
~/accession/accession doctor
```

`gh` may ask for `gh auth login` first (any GitHub account). `doctor` must end without `FAIL`.
A side-loaded candidate has no registry digest and no attestation: note the image id
(`docker image inspect --format '{{.Id}}' "$IMAGE"`) and leave the provenance half of V-05 open.

**1.3 The HTTPS route: V-03.** The installer chose Tailscale Serve. Prove it is trusted and
private:

- # phone, each, with the Tailscale app on: open `$PUBLIC_URL` (`echo $PUBLIC_URL`). A padlock and
  **no certificate warning**.
- # phone with Tailscale **off** and Wi-Fi **off** (cellular only): the address does not load.
- `tailscale funnel status` shows nothing. The router has no port forward to this host for 8090,
  the built-in HTTPS port or anything else. (The plain and built-in addresses answer on the home
  network by design; nothing makes them public.)

Write down the route, the address, who can reach it and the date: that is V-03.

**1.4 One database, restart-safe (V-05).** # laptop or phone at `$PUBLIC_URL`: use **Add** to
enter three things you own (a book, a DVD or Blu-ray, a TV box), each in a **Place**, with a cover
photo on two of them, and record that you finished one of the books (Work → Reading history).
Part 7 restores these. Then read one back through the CLI as `hermes`, using the read token from
[garage-agent-hermes.md](garage-agent-hermes.md) §4 (the `mctl` helper from Conventions):

```sh
mctl auth check
mctl search "<a title you just added>"          # the browser's record: one database
~/accession/accession restart
~/accession/accession stop && ~/accession/accession start
cd ~/accession && docker compose logs --since 3m accession | grep -c "ACCESSION SETUP CODE" || echo "no new setup code: correct"
mctl search "<the same title>"                  # still there
```

That completes V-05: the published release installed by the installer on the local SSD, browser
and CLI on one database, restart-safe.

## Part 2. The lab instance (V-20, V-21, V-02)

The lab is a throwaway second install. It exists because the device and agent checks create
fictional data, duplicates, approvals and bad rows you do not want in the real catalog. It is
also the installer's second-instance test: its own directory, Compose project
(`accession-lab`), container, ports and data.

**2.1 Install it, and watch the ports move (V-20).**

```sh
. ~/accession-vars.sh
curl -fsSL "https://github.com/Elemental-Development-Engineering/Accession/releases/download/$TAG/install.sh" \
  | sh -s -- --dir "$LAB" --name accession-lab --version "$VERSION" --no-tailscale
```

(A side-loaded candidate: `sh <bundle>/install.sh --dir "$LAB" --name accession-lab --no-tailscale`.)
Without `--name` the lab would be named after its directory, which is the same here; a name
already taken by another install is refused with the choices (deployment.md §8, "Two installs
on one computer"). Do **not** open
the setup link yet. Expected: "Port 8080 is in use; using … for http" (8080 is gluetun's; the
port it picks skips 8090 too) and "Port 8443 is in use; using … for https" (the live instance
holds 8443), the container `accession-lab`, and no Tailscale question. Record the ports:

```sh
echo "export LAB_PORT=$(sed -n 's/^ACCESSION_HTTP_PORT=//p' "$LAB/.env")" >> ~/accession-vars.sh
echo "export LAB_HTTPS_PORT=$(sed -n 's/^ACCESSION_HTTPS_PORT=//p' "$LAB/.env")" >> ~/accession-vars.sh
. ~/accession-vars.sh && echo "lab: http $LAB_PORT, https $LAB_HTTPS_PORT"
docker ps --format '{{.Names}}\t{{.Ports}}' | grep accession       # accession and accession-lab, different ports
grep -E '^(COMPOSE_PROJECT_NAME|ACCESSION_TAILSCALE)=' "$LAB/.env"   # accession-lab; no ACCESSION_TAILSCALE line
```

**2.2 Scan the terminal QR code: V-21.** The summary ends with a QR code of the setup link
(`http://$LAN_IP:$LAB_PORT/setup#code=…`). With each phone on the home Wi-Fi, point the camera
at the QR code on the terminal (the terminal where you ran the installer, and once more in an SSH
session from the laptop: `~/accession-lab/accession setup-link` prints it again):

| Check | Expected |
|---|---|
| The camera app recognises the code | It offers to open an `http://<LAN address>:<lab port>/setup#code=…` link |
| Open it | The setup page, with the code already filled in; the address bar no longer shows `#code=…` |
| Light and dark terminal themes | Both scan (note any that does not) |

On the first phone, stop at the filled-in form. On the second, finish setup: name **`Lab
Reader`**, username **`lab-admin`**, a password. Record both phones, OS and browser versions.

**2.3 What you will need.** A paperback with an ISBN barcode, a glossy hardcover, a DVD or
Blu-ray with a UPC, a mass-market paperback whose cover shows only a UPC, and a book with a
5-digit price add-on barcode. Both phones, charged, on the home Wi-Fi and the tailnet.

**2.4 Plain HTTP on the LAN: V-02 and V-09 row 11.** # phone, each (Android Chrome, iPhone
Safari), signed in as `lab-admin` at `http://<LAN_IP>:<LAB_PORT>` (`echo $LAN_IP $LAB_PORT`),
open **Scan**:

| Check | Expected |
|---|---|
| The notice | "Live scanning needs a secure (HTTPS) connection…", with **Switch to the secure address**; no camera prompt, no blank viewfinder (V-09 row 11) |
| **Take or upload barcode photo** | The phone's camera or photo picker opens (V-02) |
| Photograph a book's barcode | Decoded **on the phone**; the result panel shows it (V-02) |
| Type the digits under **Enter code** | The same result |

Do not switch yet.

## Part 3. Phones on the lab (V-19, V-01, V-08, V-09, V-18, V-10)

**3.1 The built-in certificate: V-19.** Run the
[V-19 checklist](../verification-pending.md#v-19-checklist-automatic-https-on-real-phones-adr-0014)
on both phones against the lab: the plain address is `http://<LAN_IP>:<LAB_PORT>` and the secure
one `https://<LAN_IP>:<LAB_HTTPS_PORT>`. The fingerprint to compare with is in
`mlab accession-admin doctor | grep tls`. Row 8 restarts with `~/accession-lab/accession restart`;
row 9 adds a name to `HTTPS_HOSTS` in `~/accession-lab/.env`, then restarts the same way.

**3.2 Put the lab on the tailnet.** The live camera checks run over a certificate the phones
already trust. The helper sets up the lab's own Tailscale route (a free tailnet HTTPS port), as
the installer did for the live instance:

```sh
~/accession-lab/accession https
echo "export LAB_URL=$(sed -n 's/^ACCESSION_TAILSCALE_URL=//p' "$LAB/.env")" >> ~/accession-vars.sh
(
. ~/accession-vars.sh; case "$LAB_URL" in https://[A-Za-z0-9]*) ;; *) echo "LAB_URL unset or has no host (expected https://<host>)"; exit 1 ;; esac
curl -fsS -o /dev/null -w '%{http_code}\n' "$LAB_URL/readyz"          # 200, certificate verified
grep -cE '^(TRUSTED_PROXIES|ACCESSION_TRUSTED_PEER)=' "$LAB/.env"       # 0: no proxy trust is written
mlab accession-admin hosts list                                         # the lab's tailnet name, in the lab only
(cd "$LIVE" && docker compose exec -T accession accession-admin hosts list)   # the live one is unchanged
)
```

If it printed a `sudo tailscale serve …` line, run that line (it ends with `… https`). Record the
route (V-20: a second Tailscale route next to the live one).

The lab was set up at its LAN address, so that is its base URL; the helper registers the new
tailnet name with it as an other address. # laptop at `http://<LAN_IP>:<LAB_PORT>`, as
`lab-admin`: **Settings → Other addresses** lists the host name of `$LAB_URL`, and a browser at
`$LAB_URL` gets the app, not the "does not answer to this address" page. Record in V-20 if the
name was missing (then add it there, or with
`docker compose exec accession accession-admin hosts add <name>` in `$LAB`).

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
cd ~/accession-lab
docker compose logs --since 30m accession | grep image.ingested        # row 9: kind=heic (kind=jpeg means the phone converted it)
docker compose exec accession python -I -c "import pathlib, PIL.Image as I
for p in pathlib.Path('/data/images/originals').rglob('*.*'):
    im = I.open(p); print(p.name, im.format, dict(im.getexif()) or 'no EXIF', sorted(k for k in im.info if k in ('exif','xmp','icc_profile','comment')) or 'clean')"
```

Every line says `no EXIF` and `clean`. # laptop: save the 320 and 1200 px versions of one photo
from the browser and run `exiftool -a -G1 <file>`: no GPS, Make/Model or date tags.

## Part 4. Hermes on the lab (V-22, V-04, V-13, V-14, V-23)

Each agent below is connected to the lab with `agent add`, which replaces `hermes`'s token file
and `ACCESSION_TOKEN`: the live `malcador` is disconnected until Part 6 puts it back. Merge each
printed block into `/home/hermes/.hermes/config.yaml` (`sudo -H -u hermes ${EDITOR:-nano}
/home/hermes/.hermes/config.yaml`), replacing the previous `accession` entry, and restart Hermes
the way you normally do. Record the Hermes version and every outcome.

**4.1 `agent add` with a real second account: V-22.** First the refusal: a throwaway account in
the `docker` group must be turned away before anything is created.

```sh
sudo adduser --disabled-password --gecos '' accprobe && sudo usermod -aG docker accprobe
~/accession-lab/accession agent add probe --user accprobe; echo "exit $?"      # 1, "FAIL … docker group", and the fix
mlab accession-admin tokens list | grep -cw probe || echo "no token was created: correct"
sudo deluser --remove-home accprobe
```

Then the real one, read-only:

```sh
~/accession-lab/accession agent add malcador-lab --user hermes --access read
sudo -H -u hermes sh -c 'stat -c "%a %U %n" ~/.config/accession/token ~/.config/accession/env ~/.hermes/.env; ls ~/.hermes/skills/accession; ~/.local/bin/accessionctl --version'
```

Expected: "all 6 checks passed", the token handed over, the skill and `accessionctl` installed
(from the image, no download), "Checked: hermes reached http://127.0.0.1:<LAB_PORT> as
agent:malcador-lab", and the `mcp_servers` block. The files are `600` and owned by `hermes`;
`SKILL.md` is listed; `accessionctl --version` is the lab's version. No token appeared on screen.
Then change its access and back, with the same secret:

```sh
~/accession-lab/accession agent access malcador-lab propose     # prints the block with catalog_propose_change and the proposal tools
mlab accession-admin tokens list | grep malcador-lab             # catalog:read proposals:write
mctl auth check                                                  # still accepted: the secret did not change
~/accession-lab/accession agent access malcador-lab read
```
(If the summary said `accessionctl` was not installed, it names the reason, usually that `hermes`
has no `uv`, `pipx` or Python 3.12 with `venv`; `mctl` and the stdio variant need it, MCP over
HTTP does not.)
`~/accession-lab/accession agent list` shows the agent and that MCP is on.

**4.2 Hermes against `/mcp`, HTTP then stdio: V-04.** Merge the block and restart Hermes. Its
`include` list is exactly these six (cross-check):

```yaml
include: [catalog_search, catalog_get_work, catalog_get_release, catalog_get_holding, catalog_get_reference_data, catalog_resolve_barcode]
```

1. Hermes lists exactly those six `catalog_*` tools (plus its resource wrappers for
   `accession://agent-guide` and `accession://reference-data`) and **no tool that writes**.
   "What is barcode 9781000000207?" → one `catalog_resolve_barcode` → the paperback of *The
   Lantern Cartographer*, owned.
2. "Which films do I own only on DVD?" → one `catalog_search` with `type=["FILM"]`,
   `owned_formats_only=["DVD"]` → **Glass Harbor**. "Which titles do I own only on DVD?" →
   **Glass Harbor** and **Station Nine**.
3. "What's on Shelf 2?" → `catalog_get_reference_data`, then `catalog_search` with that
   `location_id` → **The Lantern Cartographer, The Borrowed Atlas, Station Nine**. "Which DVDs are
   on Shelf 2?" → **Station Nine**.
4. Hermes cites `ui_url` links back to you.
5. **Wrong token.** Append a character, reconnect, expect an authentication error (`401` with
   `WWW-Authenticate: Bearer`), then restore:

   ```sh
   sudo -H -u hermes sh -c 'cp ~/.hermes/.env ~/.hermes/.env.good && sed -i "s/^ACCESSION_TOKEN=.*/&Z/" ~/.hermes/.env && { cmp -s ~/.hermes/.env ~/.hermes/.env.good && echo "NOT TAMPERED: stop" || echo "token tampered"; }'
   # reconnect Hermes, ask anything: auth error expected
   sudo -H -u hermes sh -c 'mv ~/.hermes/.env.good ~/.hermes/.env'
   ```

6. `curl -i -X GET "http://127.0.0.1:$LAB_PORT/mcp"` → `405` with `Allow: POST`.
7. **Revocation.** `mlab accession-admin tokens revoke malcador-lab`; Hermes's next tool call
   fails with an authentication error, with no server restart.

*The stdio variant.* A fresh read token, the bridge checked by hand, then Hermes switched to the
stdio form:

```sh
~/accession-lab/accession agent add malcador-stdio --user hermes --access read
mctl mcp </dev/null; echo "exit $? (0 = connected, then stdin closed)"
```

Replace the `accession` entry with (the token comes from the file, never from `args`):

```yaml
mcp_servers:
  accession:
    command: "/home/hermes/.local/bin/accessionctl"
    args: ["mcp", "--token-file", "/home/hermes/.config/accession/token"]
    env:
      ACCESSION_URL: "http://127.0.0.1:<LAB_PORT>"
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

```sh
~/accession-lab/accession agent add malcador-activity --user hermes --access read
mlab accession-admin tokens scopes malcador-activity --add activity:read,activity:write
```

# laptop at `$LAB_URL`: **Settings → Agents → malcador-activity → edit**: person access `Lab
Reader` **View and log**, **Default person** `Lab Reader`; `Guest Reader` stays without access.
Print the new list, put it in Hermes's config, restart Hermes; it is these nine:

```sh
mlab accession-admin tokens snippet malcador-activity | grep 'include:'
```

```yaml
include: [catalog_search, catalog_get_work, catalog_get_release, catalog_get_holding, catalog_get_reference_data, catalog_query_activity, catalog_resolve_barcode, catalog_record_reading, catalog_record_viewing]
```

`accessionctl --person` takes a person **id**:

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

Revoke it: `mlab accession-admin tokens revoke malcador-activity`.

**4.4 Writes, proposals and review: V-14.** You play Malcador and the sponsor who reviews
(`lab-admin` in the browser).

```sh
~/accession-lab/accession agent add malcador-agent --user hermes --access write
mlab accession-admin tokens scopes malcador-agent --add activity:read,activity:write
```

In **Settings → Agents → malcador-agent → edit**, give `Lab Reader` **View and log** and make her
the **Default person**. Set Hermes's `include` from
`mlab accession-admin tokens snippet malcador-agent | grep 'include:'`; it is these fifteen:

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
9. **No privileges.** `~/accession-lab/accession agent check malcador-agent` passes every
   isolation check, and `sudo -H -u hermes ls ~/accession-lab/data` is refused. Everything went
   through `/mcp` or `accessionctl`.
10. **Audit and change feed.** In the browser as `lab-admin`, log `Guest Reader` reading *Night
    Freight*. Then:

    ```sh
    mctl changes --cursor "$CURSOR0" --json
    mlab python -I -c "
    import sqlite3
    c = sqlite3.connect('file:/data/db/catalog.sqlite3?mode=ro', uri=True)
    for r in c.execute('SELECT seq, action, actor_label, sponsor_user_id, proposal_id FROM audit_events ORDER BY seq DESC LIMIT 20'): print(r)"
    ```

    The agent's events (`activity_session.created`, `holding.created`, `proposal.submitted` twice)
    name `agent:malcador-agent` with sponsor `lab-admin`; `release.updated` and
    `proposal.approved` name `user:lab-admin` and carry the proposal id; `proposal.rejected` names
    `user:lab-admin`; no event concerns Guest Reader's activity; the dry runs and refused calls
    left no audit rows.

Revoke it: `mlab accession-admin tokens revoke malcador-agent`.

**4.5 The once-a-day plain-HTTP notice: V-23.** Hermes reaches the app at
`http://127.0.0.1:<port>`, but inside the container that traffic comes from the Docker network's
gateway, which is not a loopback address. The app logs a warning the first time each token is
used over plain HTTP from a non-loopback address on a given day:

```sh
cd ~/accession-lab && docker compose logs accession | grep -c "agent token used over plain HTTP"
cd ~/accession && docker compose logs --since 24h accession | grep "agent token used over plain HTTP"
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
. ~/accession-vars.sh
read -rsp 'Hosted AI API key (input is hidden): ' K; echo
install -d -m 0700 "$LAB/data/secrets"
printf '%s' "$K" | install -m 0600 /dev/stdin "$LAB/data/secrets/ai_key"; unset K
cat >> "$LAB/.env" <<'EOF'
AI_ENABLED=true
AI_ENDPOINT=<hosted-base-url>
AI_MODEL=<model-name>
AI_API_KEY_FILE=/data/secrets/ai_key
EOF
~/accession-lab/accession restart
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
~/accession-lab/accession restart
cd ~/accession-lab && docker compose logs accession | grep -i "AI_PLAIN_HTTP\|plain.http"
```

Settings shows the `AI_PLAIN_HTTP_ENDPOINT` warning. Run Steps 3 and 4 again.

*Step 6: failure and privacy.* Stop the model server mid-analysis: it fails with `ai_unreachable`
or `ai_timeout`, manual entry still works. The log holds no key and no base64:

```sh
cd ~/accession-lab && docker compose logs accession > ~/lab.log
grep -c -F -f "$LAB/data/secrets/ai_key" ~/lab.log; grep -ci "base64" ~/lab.log      # both 0
rm -f ~/lab.log
```

Record hosted and LAN separately.

## Part 6. Tear the lab down

```sh
~/accession-lab/accession uninstall --delete-data     # type "uninstall", then the directory path
tailscale serve status                                 # only the live route is left
docker ps -a --format '{{.Names}}' | grep accession    # only accession
~/accession/accession agent rotate malcador            # hermes gets a working live token again
```

`uninstall` also removes the lab's tailnet route (or prints the `sudo tailscale serve … off` line
to run). Put the live block back into Hermes's config (the `include` line from
`cd ~/accession && docker compose exec -T accession accession-admin tokens snippet malcador | grep 'include:'`,
and the live URL `http://127.0.0.1:8090/mcp`), restart Hermes, and ask it one question. Fill in
V-01, V-02, V-04, V-08 to V-10, V-13 to V-15, V-18, V-19, V-21 and V-22 now, while you remember.

## Part 7. Backups and the restore drill (V-16)

A backup you have never restored is a hope, not a backup. This uses the real data from 1.4. The
drill is its own install with its own `backups/`: the live `~/accession/backups` is never mounted
into it; only the one archive under test is copied in. Its `.env` is written before anything
starts, so it can never run a schedule, write into the live backups or answer agents.

**7.1 Back up while the app is in use.** # phone: keep editing a copy's note while you run:

```sh
cd ~/accession
docker compose exec accession accession-admin backup --dry-run        # size and what retention would prune
docker compose exec accession accession-admin backup                  # prints "writes paused N.NNs" and the sha256
~/accession/accession backup                                          # prints "Backup saved: PATH (N bytes)"
```

"Writes paused" is well under 1 s; an edit at that moment saves or says "try again in a few seconds".
The helper's `backup` prints the archive's path and size, not a hash. Also press **Settings →
Backups → Back up now**: within a minute it shows the new archive's time, size and SHA-256, and no
`BACKUP_IMAGE_PROBLEMS`. Compute the SHA-256 of the file the helper named (the newest archive; on
macOS use `shasum -a 256`), record it off the host (your password manager), and store the drill's values:

```sh
ARCHIVE="$(basename "$(ls -1t ~/accession/backups/accession-backup-*.zip | head -1)")"
DRILL_SHA="$(sha256sum ~/accession/backups/"$ARCHIVE" | cut -d' ' -f1)"
echo "$DRILL_SHA"                      # equals the sha256 the app printed or Settings shows for that archive
printf 'export DRILL_ARCHIVE=%s\nexport DRILL_SHA=%s\n' "$ARCHIVE" "$DRILL_SHA" > ~/accession-drill-vars.sh
. ~/accession-drill-vars.sh && echo "$DRILL_ARCHIVE $DRILL_SHA"
```

**7.2 The off-host copy.** Run the nightly copy from
[garage-agent-hermes.md](garage-agent-hermes.md) §5 once by hand (paste the `rsync …` part of the
crontab line), then compare on the NAS: `ssh <nas-user>@<nas-host> sha256sum <nas-path>/$DRILL_ARCHIVE`
prints the same value.

**7.3 Prepare the drill. Nothing is started.** The same steps as
[../deployment.md](../deployment.md) §6, "Test a restore on a scratch instance", with this host's
names. First check that ports 8081 and 8444 are free (`ss -ltn | grep -E ':(8081|8444)\b' || echo free`;
if not, change them in the last `printf` line):

```sh
(
set -e
. ~/accession-drill-vars.sh
mkdir -p ~/accession-drill/backups && mkdir -m 0700 ~/accession-drill/data
cd ~/accession-drill
install -m 0600 /dev/null .env
grep -vE '^(BASE_URL=|TRUSTED_PROXIES=|PORT=|TLS_|BACKUP_|AI_|MCP_ENABLED=|JOBS_ENABLED=|COMPOSE_PROJECT_NAME=|ACCESSION_|HTTPS_HOSTS=)' ~/accession/.env >> .env
printf '%s\n' JOBS_ENABLED=false BACKUP_SCHEDULE=off BACKUP_DIR=/backups MCP_ENABLED=false >> .env
printf '%s\n' COMPOSE_PROJECT_NAME=accession-drill ACCESSION_BIND=127.0.0.1 ACCESSION_HTTP_PORT=8081 ACCESSION_HTTPS_PORT=8444 >> .env
cp ~/accession/compose.yaml ~/accession/accession .
cp ~/accession/backups/"$DRILL_ARCHIVE" backups/
docker compose config | grep -E 'container_name|published|/backups'   # accession-drill, 8081, 8444, ./backups
)
```

**7.4 Verify, restore, start.** Both checked against the recorded digest; a mismatch refuses:

```sh
. ~/accession-drill-vars.sh
cd ~/accession-drill
docker compose run --rm accession accession-admin restore "/backups/$DRILL_ARCHIVE" --verify-only --expect-sha256 "$DRILL_SHA"
docker compose run --rm accession accession-admin restore "/backups/$DRILL_ARCHIVE" --expect-sha256 "$DRILL_SHA" --json
docker compose up -d
curl -fs --retry 60 --retry-delay 1 --retry-all-errors http://127.0.0.1:8081/readyz || echo "not ready after a minute: docker compose logs accession"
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
- the live token is dead here; as yourself (the header goes on stdin, never in argv), this prints
  `401`:

  ```sh
  sudo sh -c 'printf "Authorization: Bearer %s\n" "$(cat /home/hermes/.config/accession/token)"' \
    | curl -s -o /dev/null -w '%{http_code}\n' -H @- http://127.0.0.1:8081/api/v1/auth/me
  ```

- a rotation in the drill works (`200`), straight into the request header; the live token is
  unaffected:

  ```sh
  cd ~/accession-drill
  docker compose exec -T accession accession-admin tokens rotate malcador --json \
    | jq -r '"Authorization: Bearer " + .token' \
    | curl -s -o /dev/null -w '%{http_code}\n' -H @- http://127.0.0.1:8081/api/v1/auth/me
  ```

- **lost-password recovery**, here and never on the live instance, then sign in with it:

  ```sh
  . ~/accession-vars.sh
  cd ~/accession-drill
  read -rsp 'New passphrase for the drill (input is hidden): ' P; echo
  printf '%s' "$P" | docker compose exec -T accession accession-admin reset-password "${ADMIN_USER:?ADMIN_USER unset (step 1.1)}" --password-stdin; unset P
  ```

**7.6 Retention, on the drill only.** Its `backups/` is its own, so decoys and extra archives
are safe there:

```sh
. ~/accession-drill-vars.sh
cd ~/accession-drill
touch backups/keep-me.zip
cp "backups/$DRILL_ARCHIVE" backups/my-own-copy.zip
echo "BACKUP_RETENTION=2" >> .env && docker compose up -d
for i in 1 2 3; do docker compose exec accession accession-admin backup >/dev/null; sleep 2; done
ls -1t backups/
ls -l ~/accession/backups/                  # unchanged
```

`keep-me.zip`, `my-own-copy.zip` and the copied live archive remain (retention never touches files
it did not write, and the live archive carries the live instance's id), plus exactly the two
newest of the three new archives.

**7.7 Crash recovery, on the drill only.** It checks that the commands `doctor` prints after an
interrupted restore work on this host. The installer makes your own account the owner of `data/`;
to also exercise a host where your shell cannot enter `data/` (a hand-made install with another
UID, the case a Mac cannot reproduce), first hand the drill's files to the image's own user:

```sh
cd ~/accession-drill && docker compose stop accession
docker run --rm --user 0 --entrypoint sh -v "$HOME/accession-drill:/w" "$(sed -n 's/^ *image: *\([^ ]*\).*/\1/p' compose.yaml)" -c 'chown -R 65532:65532 /w/data /w/backups'
sed -i 's/^PUID=.*/PUID=65532/; s/^PGID=.*/PGID=65532/' .env
ls ~/accession-drill/data                                  # must fail: Permission denied
```

Then plant a leftover that looks like a restore stopped halfway:

```sh
cd ~/accession-drill
docker compose stop accession
docker compose run --rm --no-deps --entrypoint sh accession -c '
  set -e; cd /data
  mkdir .restore-previous-0123456789ab
  cp -p db/catalog.sqlite3* .restore-previous-0123456789ab/
  cp -Rp images .restore-previous-0123456789ab/images'
docker compose run --rm --no-deps accession accession-admin doctor; echo "exit $?"
```

`doctor` exits `1` with `[FAIL] restore_leftover`, says the directory holds a catalog (database
and images) that a restore set aside and did not remove (and what the restore journal says), and
prints each command on its own line after "Then choose one." Still in `~/accession-drill`, run the
**"Or put the set-aside catalog back"** block and the `docker compose up -d` after it **exactly as
printed** (plain `docker compose` here means the `accession-drill` project, from `.env`). No
`Permission denied`, no `No such file`. Then:

```sh
curl -fs --retry 60 --retry-delay 1 --retry-all-errors http://127.0.0.1:8081/readyz && echo
docker compose exec accession accession-admin doctor; echo "exit $?"     # 0: no leftover
docker compose run --rm --no-deps --entrypoint sh accession -c 'rm -rf /data/.restore-undone'
```

Sign in on the drill once more. Record in V-16 whether you ran the 65532 variant.

**7.8 Remove the drill** (the rollback rehearsal, 10.1, makes its own with the installer). `cd ~/accession-drill && docker compose down`; after the 65532 variant its files are not
yours, so empty it from a throwaway container first (the `docker run … --user 0` line above with
`-c 'rm -rf /w/data /w/backups'`); then `rm -rf ~/accession-drill`. Keep `~/accession-drill-vars.sh`: 10.1 needs it and removes it at the end.
Record the date, image digest, archive size and SHA-256, the "writes paused" time, the counts and any gap
in V-16.

## Part 8. Live metadata and AI (V-11, V-12, V-15)

**8.1 Open Library: V-11.** It is on from setup (the ticked box). Optionally give it a contact,
so Open Library can reach you if the install misbehaves: add `OPENLIBRARY_CONTACT=<your email or a
URL>` to `~/accession/.env` with an editor, then `~/accession/accession restart`. # phone at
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
not in a backup: `python3 -m zipfile -l ~/accession/backups/<newest archive>.zip | grep -c secrets`
prints `0`.

**8.3 AI on the live instance: V-15 (optional).** Only if you want it: Part 5, Step 2, with
`~/accession` in place of the lab (`~/accession/data/secrets/ai_key`, `~/accession/.env`,
`~/accession/accession restart`). Hermes cannot send photos (`403 HUMAN_REQUIRED`). Keep the key in
your password manager: backups leave it out.

## Part 9. Clean host, PyPI and load test (V-06, V-07, V-17)

**9.1 The clean-host install: V-06.** The point is a person with no context following only the
public instructions. Do not help. Any time after the release is public:

- Give a tester the README and nothing else, on a **clean VM or fresh account with only Docker**,
  once on **amd64** and once on **arm64** (a Raspberry Pi, or an Apple-silicon Mac with Docker
  Desktop). They follow it to [../install.md](../install.md) themselves.
- First `docker logout ghcr.io` on that host, so a hidden login cannot help.
- They install, open the setup link (once from the QR code on a phone), add a first item,
  run `~/accession/accession restart` and see it persist, and run `~/accession/accession backup`.
- Every question they had to ask is a documentation bug: fix it. Record date, host, architecture,
  tester and gaps in V-06.

**9.2 PyPI `accessionctl`: V-07.** Agents no longer need PyPI (`agent add` installs the CLI from
the image), but the name must be reserved: `https://pypi.org/project/accessionctl/` lists you as
maintainer and `$VERSION` (release checklist step 5 in [../release.md](../release.md)), and it
installs: `uvx --from "accessionctl==$VERSION" accessionctl --version` (9.3 installs `uv`). Record the trademark search
for "Accession" too.

**9.3 Load test: V-17.** It measures the spec's performance targets on this host in a throwaway
checkout on a loopback port, and never touches `~/accession`. Run it as yourself when the host is
quiet (`uptime` 1-minute load below about 1). `make perf` seeds 10,000 Works and starts the server
from source (`uv run`), so the toolchain is needed; `PERF_IMAGE` adds the container image's idle
memory:

```sh
sudo apt-get install -y git make curl
command -v uv >/dev/null || curl -LsSf https://astral.sh/uv/install.sh | sh
export PATH="$HOME/.local/bin:$PATH"
uv python install 3.12
. ~/accession-vars.sh
cd ~ && git clone https://github.com/Elemental-Development-Engineering/Accession.git accession-perf
cd accession-perf && git checkout "$TAG"
uptime; make perf PERF_IMAGE="$IMAGE"; uptime      # about 6 minutes
```

Copy the rows the [V-17 steps](../verification-pending.md#v-17-steps-performance-on-garage-agent-m8-06)
ask for into the V-17 result, then `rm -rf ~/accession-perf`.

## Part 10. Upgrade and rollback

Rehearse the rollback (10.1) **before** the first real upgrade of the live instance (10.2), while
the live instance still runs the older version. A candidate takes `--bundle <bundle dir>` where
these steps say `--version`.

**10.1 Rollback rehearsal, on a drill (V-16).** Never on the live instance. The helper works
only on an installer-made install (one with `accession.record`): the drill from 7.3 is made by
hand, so its copy of the helper refuses it (as [../deployment.md](../deployment.md) step 0a
explains for any such install). Remove that drill (7.8, keeping `~/accession-drill-vars.sh`), then
make the rehearsal's drill with the installer at the live instance's (older) version, restore the
7.1 archive into it, upgrade it and roll it back. Check that ports 8081 and 8444 are free first
(`ss -ltn | grep -E ':(8081|8444)\b' || echo free`):

```sh
. ~/accession-drill-vars.sh
curl -fsSL https://github.com/Elemental-Development-Engineering/Accession/releases/latest/download/install.sh \
  | sh -s -- --yes --dir ~/accession-drill --name accession-drill --local-only --no-tailscale \
      --port 8081 --https-port 8444 --version <the older version>   # or: --bundle <the older bundle>
printf '%s\n' JOBS_ENABLED=false BACKUP_SCHEDULE=off MCP_ENABLED=false >> ~/accession-drill/.env
cp ~/accession/backups/"$DRILL_ARCHIVE" ~/accession-drill/backups/
cd ~/accession-drill
./accession restore "$DRILL_ARCHIVE"                      # type restore; it restarts with the settings above
./accession update --version <the newer version>          # or: --bundle <the newer bundle>; it says where its backup went
ls compose.yaml.before-*                                  # the older version's compose file
curl -fsS http://127.0.0.1:8081/api/v1/version            # the newer app_version
./accession update --version <the older version>; echo "exit $?"   # refused: older than installed (needs --force)
./accession rollback                                      # type "rollback"
curl -fsS http://127.0.0.1:8081/api/v1/version            # the older app_version again
```

Before you type `rollback`, check what it printed: the backup's date and age, what is lost, and
the safety copy (`backups/accession-backup-…-kept-pre-rollback.zip`, made by the newer version
and kept by the app, like the `…-kept-pre-update.zip` from before the update: `./accession status`
lists both with the command that removes each) with the two commands
that return to it. Add a work on the newer version before the rollback, and after it follow those
commands on the drill: the work is back.

By hand, the rollback is the same as `deployment.md` §5 ("Rollback after a successful upgrade").

**V-20, installer rounds 7 and 8, on the same drill** (after the rollback, with the app stopped
and `$DRILL_ARCHIVE` in its `backups/`). Each check says what must print and what must not change:

- *An unfinished restore.* Run `docker compose run --rm --no-deps accession accession-admin restore
  /backups/"$DRILL_ARCHIVE" --force` and `docker kill` its one-off container (`docker ps`) while it
  replaces the catalog (retry if it ended first). `./accession status` and `./accession doctor` say
  the catalog is part-restored and print `Restore one with: ./accession restore NAME`; `doctor`
  also runs the app's own check, which says the same. `backup`, `hosts list`, `setup-link`,
  `agent check` and `start` each stop, say so with the same way out, and change nothing (the
  container stays down). `./accession restore "$DRILL_ARCHIVE"` says no safety copy can be made
  of a part-restored catalog, asks you to type `restore`, and ends healthy: `status` says ready,
  `doctor` has no `FAIL`. After the restore, each folder set aside before the interrupted one is
  listed (`/data/.restore-kept-<id>`, what it holds, and the command that deletes it, pinned to this
  install); `status` and `doctor` list it too. Run that command (from any directory): the folder is
  gone and `status` no longer lists it.
- *A journal the app cannot read.* With the app stopped, hand `data/locks` to another UID
  (`sudo chown -R 12345 ~/accession-drill/data/locks`). `status` and `doctor` say "the app cannot
  read its restore journal" (never "part-restored") and show the app's own line ("cannot read the
  restore journal …: … not a sign that a restore was cut off", with the `chown` that gives it
  back). `restore`, `rollback`, `update` and `start` refuse before stopping anything and change nothing (compare `ls backups/`, `cat accession.record` and `docker ps -a` before and
  after) until the ownership is put back (`sudo chown -R "$(id -u)" data/locks`, or the app's
  user). Then `restore` works as above.
- *A removed catalog volume* (an install whose catalog is in a Docker volume, as on Docker
  Desktop): stop it, `docker volume rm` the volume, and note `docker volume ls` and `docker network
  ls`. `status`, `doctor`, `backup`, `hosts list`, `setup-link` and `agent list` say the volume is
  missing (never "part-restored"); `start` says so and stops. Both lists are
  the same afterwards: nothing made a new volume or network.
- *A Compose leftover.* Plant one as Compose leaves it: named after the first 12 characters of the
  install's container ID, created from the install's image and never started, with Compose's labels
  for this project and directory (`docker create --name "$(sed -n 's/^container_id=//p'
  ~/accession-drill/accession.record | cut -c1-12)_accession-drill" --label com.docker.compose.project=accession-drill
  --label com.docker.compose.service=accession --label com.docker.compose.project.working_dir=$HOME/accession-drill
  --label com.docker.compose.oneoff=False <the install's image>`). `doctor` notes it. The next
  `start` or `update` of this install removes it ("Removed … never started") and nothing else. A
  container of another name, or one that has run, is left alone and refuses the run instead; a
  fresh install never removes one (it has no container ID to prove it by).

The drill stays on loopback with its own ports and no Tailscale through the update. Record both
versions and the outcome in V-16, then remove the drill with its helper:
`~/accession-drill/accession uninstall --delete-data` (type what it asks), then
`rm ~/accession-drill-vars.sh`.

**10.2 Upgrade the live instance.**

```sh
. ~/accession-vars.sh
cd ~/accession
NEW=<the version you are upgrading to, e.g. 1.0.1>
echo "https://github.com/Elemental-Development-Engineering/Accession/blob/v$NEW/CHANGELOG.md"   # read it first
~/accession/accession update --version "$NEW"   # backs up first (note the archive it names), keeps compose.yaml.before-<old>
~/accession/accession status
curl -fsS http://127.0.0.1:8090/api/v1/version  # app_version = $NEW
```

And through the public address:

```sh
(
. ~/accession-vars.sh; case "$PUBLIC_URL" in https://[A-Za-z0-9]*) ;; *) echo "PUBLIC_URL unset or has no host (expected https://<host>)"; exit 1 ;; esac
curl -fsS -o /dev/null -w '%{http_code}\n' "$PUBLIC_URL/readyz"
)
```

Then open a Work with photos, run `~/accession/accession doctor`, and compare Hermes's `include`
list with `tokens snippet malcador` (a release can add tools). The next scheduled backup shows in
Settings → Backups. If it goes wrong, `~/accession/accession rollback` puts the old version and
the pre-update backup back; [../deployment.md](../deployment.md) §5 has both ways back by hand (a
failed migration, and a rollback after a successful one).

## Sign-off checklist

Tick each when it is done **and its result is recorded**.

- [ ] **V-01** Live camera scanning on both phones over trusted HTTPS (3.3)
- [ ] **V-02** Plain-HTTP photo capture opens the camera and decodes on both phones (2.4)
- [ ] **V-03** HTTPS route recorded; phones trust it; nothing public (1.3)
- [ ] **V-04** Hermes against `/mcp`: HTTP checks 1 to 7, then stdio (4.2)
- [ ] **V-05** Installer install of the published release; one database; restart-safe (1.1, 1.2, 1.4)
- [ ] **V-06** The install page on clean amd64 and arm64 hosts, by someone without context (9.1)
- [ ] **V-07** PyPI `accessionctl` reserved and installable; trademark search recorded (9.2)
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
- [ ] **V-19** The built-in certificate on both phones (3.1)
- [ ] **V-20** Installer on this host: addresses, ports, Tailscale routes, proxy trust, unfinished-restore and leftover paths (1.1, 2.1, 3.2, 10.1)
- [ ] **V-21** The terminal QR code opens the setup link on both phones (2.2)
- [ ] **V-22** `agent add --user hermes`: refusal, delivery, files, skill, CLI, check (4.1)
- [ ] **V-23** The same-host plain-HTTP notice recorded and judged (4.5)

Host items that are not V-items but must be true at the end:

- [ ] `hermes` passes `~/accession/accession agent check malcador`, at the access you want, and
  Hermes's `include` matches `tokens snippet malcador`
- [ ] A backup exists on the NAS and its SHA-256 matches the one in your password manager
- [ ] Two administrator accounts exist; both passwords are in a password manager
- [ ] The lab and the drill are gone (`ls ~` shows only `accession` of the three; `tailscale serve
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
