# Deploying Accession

**New here? Start with [install.md](install.md):** one command, one link, done. This page is the
reference behind it, for when you want to know exactly what the installer does, install by hand,
put Accession behind a proxy, restore a backup, or look up a setting or an error.

Accession runs as one container with one data directory and SQLite. This guide covers the
installer and the manual install, agent tokens and the CLI, MCP, optional AI, metadata provider
keys, the network profiles, HTTPS for phones, upgrades, backup, restore and disaster recovery,
privacy and security, configuration, and troubleshooting (with the common error codes). Design
background: plan §13, ADR-0010 and `docs/security.md` §5.

| I want to… | Go to |
|---|---|
| Install | [install.md](install.md); the details are §1 and §2, other network set-ups §3 and §4 |
| Update | §5 (`~/accession/accession update`) |
| Connect an agent or use the CLI | §2a tokens and `accessionctl`, §2b MCP |
| Add a metadata provider key | §2d |
| Turn on AI-assisted intake | §2c |
| Back up, restore, recover | §6 |
| Understand what leaves my network and who can do what | §10 |
| Fix an error | §8 |

> **Reference host.** The maintainer's own install on `garage-agent`, with an AI agent on the same
> machine, is [guides/garage-agent-hermes.md](guides/garage-agent-hermes.md): the ordinary
> install plus that host's specifics. The maintainer's release rehearsal on it is
> [guides/release-verification.md](guides/release-verification.md). Nothing in this document
> depends on either.

> **Docker Desktop (macOS and Windows): use a named volume for `/data`.** Docker Desktop bind
> mounts do not give SQLite WAL coherent shared memory across processes, so a write by the server
> can be invisible to `docker exec ... accession-admin` (and the other way round). The production
> default below (a bind mount on a Linux local disk) is correct for Linux hosts only. The installer
> sets up the named volume for you on Docker Desktop; by hand, apply the override in section 2,
> step 1a before you start the app.

## 1. Requirements

- Docker Engine 24+ with the Compose plugin (`docker compose`) **2.24 or newer**, on amd64 or
  arm64. The installer checks all of this and prints the command that fixes what is missing.
- A **local disk** for `data/` (not NFS/SMB/FUSE: SQLite WAL needs real file locking).
  `/backups` may be a NAS mount.
- Nothing else. Phones need a secure (`https://`) address for live-camera scanning, and the app
  serves one itself (section 3, Profile 0); Tailscale or a reverse proxy are better when you have
  them (section 4). Without HTTPS everything works except live-camera scanning; photo capture
  still works.

## 2. Install from the published image

### 0. The installer

Run this as the user who will own the install (it needs no sudo; that user must be able to run
`docker`):

```sh
curl -fsSL https://github.com/Elemental-Development-Engineering/Accession/releases/latest/download/install.sh | sh
```

It checks the host (Linux or macOS, amd64 or arm64, Docker reachable, Compose 2.24+, disk
space), creates `~/accession` with `data/` (0700) and `backups/` owned by you, writes `.env` with
your UID and primary GID (`PUID`, `PGID`) so the container runs as you (rootless Docker: `0:0`,
which is your own user outside the container), downloads `compose.yaml` and checks it against the
release's `SHA256SUMS` (the release's `compose.yaml` pins the image by tag and digest), pulls the
image, picks free host ports (8080 and 8443, or the next free ones), starts the app and waits for
`/readyz`. If Tailscale is logged in here it offers to publish the app on your tailnet
(`tailscale serve`, Profile 2 in section 3) and registers the `….ts.net` name with the app. It
lists this computer's LAN address and host name in `HTTPS_HOSTS` for the built-in certificate. On
Docker Desktop a new install keeps `/data` in the Docker volume `<name>_accession-data`
(`accession_accession-data` for `~/accession`, step 1a). It ends with the addresses, a setup link
with the code already in it (`…/setup#code=XXXX-XXXX-XXXX`), and a QR code of that link.

**What it acts on.** The installer installs only into a new or empty directory, or into an install
it made itself, and it writes down what it made in `accession.record` in the install directory
(the Compose project, the container's ID, the catalog's place, the network, each file and
directory it wrote, the copies of `compose.yaml` it keeps, the backups it asked the app to keep,
the `accession` link on your PATH; no secrets). Every later change (update, rollback, start, stop,
uninstall) acts only on what that record lists, checked against Docker at that moment: the
container must still be the one recorded (its Compose project, the directory it was made from and
an Accession image), a volume must still carry this install's Compose label. Nothing is chosen by a
file-name pattern or by a name alone. Every `docker compose` call names the project, the files and
the directory itself (`-p`, `-f`, `--project-directory`) and ignores `COMPOSE_*` variables your
shell exports.

Before a new install and before every helper command that changes something, it asks Docker which
containers use this install: made by Compose from this directory, mounting this directory, its
`data/` or the catalog volume, holding the container name, or belonging to the Compose project.
Any of them that is not the recorded container stops the run before anything changes: it names
each (image, running or not, its project and directory), and prints choices that the same check
accepts (`--name accession-2`, `--dir ~/accession-2`) and the exact `docker rm` lines to remove
them yourself. Nothing it names is ever replaced, removed or recreated. The helper's own one-off
containers (`docker compose run` of this install: a backup or a restore it started) are not
others: one still running (its helper was killed) is named as this install's admin command, and
the run stops and says to wait for it; one that has ended is ignored.

A directory holding an install made by hand (`compose.yaml`, `compose.yml`, `docker-compose.yml`,
`docker-compose.yaml`, or a `data/` the installer did not write) is refused, with a pointer to
step 0a below, which moves it to an installer-made install by a backup and a restore. A
directory without the installer's record (`accession.record`) is not the installer's: an install
made by a pre-release installer (its helper and the installer's settings in `.env`, no record) is
refused the same way, with a pointer to step 0a, from its files alone (Docker is not asked and
nothing is written), and so is the helper in such a directory.

If a Docker volume `<name>_accession-data` already exists for a new install on Docker Desktop (an
install of the same name whose directory was deleted or moved), it stops and offers three complete
commands: use that catalog (`--name <name> --use-existing-data`), a new empty one under another
name (`--name accession-2`), or deleting the volume yourself. Using it is an update of that
catalog: a one-off container backs it up first (a kept backup, below) and the installer checks
that this version can open it, and stops when a newer Accession wrote it or another user owns it
(with the `chown` line, to run only if that catalog is yours). The catalog's database is not
changed by that check; the backup adds its instance id file and its lock directory to the volume,
as any backup does. A failed or interrupted new install removes exactly what its record lists
(files, container, network, a volume it created) and nothing else: a network or volume only when
Docker said before that it was not there and says now that it is this install's and was created
after the run began (by Docker's own clock); a question Docker does not answer is never taken for
"not there". A kept backup it made stays, and running the installer again keeps it listed.

**Owners.** The installer never changes the owner of existing data. If `data/` belongs to root
(an install made with `sudo`) or is not writable by the user the app runs as, the run stops
before anything changes and prints the one `sudo chown -R PUID:PGID …/data` line. A `backups/` the
app cannot write to is a note (backups then go to the app's fallback inside its data). `PUID=0` in
`.env` outside rootless Docker (the app runs as root) is left as it is, with a note in the summary
and in `doctor` saying how to change it by hand. The one change of owner it makes is in a catalog
volume that same run created on Docker Desktop (the image's `/data` belongs to 65532).

**One at a time.** Two runs that change the same install are refused (`.accession.lock`, with the
process, its start time, the command and since when). A lock whose process is gone, or whose pid
now belongs to another process, is taken over (by one run at a time); when it cannot tell, it
stops and prints the `rm -rf …/.accession.lock` line. Reading commands (`status`, `logs`,
`doctor`, `agent list`, `agent check`) take no lock, and a read-only install directory is said to
be one. `setup-link` takes it: it makes a new link.

`uninstall --delete-data` lists what it will delete and deletes only what the record says the
installer made; your own files there stay, and so does the directory then. A path that is a mount
point, that has a mount anywhere below it (`backups/nas`), that is a link, or that another
container mounts (a `backups/` two installs share) is left alone, and it says so. Kept backups in
`backups/` go with it (it says so first). A fresh install answers on your home network over plain
HTTP and over its own built-in HTTPS ("Secure (built in)" in the summary; the browser warns once,
section 3 Profile 0); section 4 explains HTTPS on phones.

| Option | Effect |
|---|---|
| `--dir PATH` | install somewhere else (default `~/accession`, or `$ACCESSION_DIR`); a directory of its own |
| `--name NAME` | the Compose project and container name (default: the directory's name, so `accession` for `~/accession`; a second install needs another, §8 "Two installs on one computer") |
| `--version X` | a specific release, e.g. `1.0.0` (default: the latest) |
| `--force` | allow `--version` to go to an older release than the one installed |
| `--no-backup` | update without the backup made first (`rollback` then cannot undo that update) |
| `--use-existing-data` | Docker Desktop: use the catalog volume an earlier install of the same name left behind |
| `--port N`, `--https-port N` | fixed host ports instead of the first free ones |
| `--local-only` | answer on this computer only (`127.0.0.1`); `--lan` undoes it |
| `--tailscale`, `--no-tailscale` | set up `tailscale serve` without asking, or never offer it |
| `--bundle DIR` | install a side-loaded bundle (`image.tar.gz`, `compose.yaml`, `SHA256SUMS`); automatic when `image.tar.gz` sits next to the script |
| `--yes` | never ask, take the defaults (also what happens with no terminal, e.g. from a script; `curl … \| sh` still asks on your terminal) |

To read it first: `curl -fsSLO …/install.sh`, read it, then `sh install.sh`. Running it again
updates the install it made (a backup first) and never touches the catalog. It leaves a helper,
`~/accession/accession`, so you do not need to learn `docker compose`: `status`, `setup-link`,
`update [--version X | --bundle DIR] [--no-backup]`, `update --finish | --undo`,
`rollback`, `rollback --finish | --undo`, `restore NAME`, `backup`, `logs [docker logs options,
such as -f or --since 1h]`, `start`, `stop`, `restart`, `https [on|off]`, `hosts list|add|remove`
(Settings → Other addresses), `doctor`, `accept-engine` (after Docker itself was reinstalled),
`uninstall [--delete-data]`, `agent …`, `help`. `--yes` answers the confirmations of `update`,
`rollback`, `restore`, `uninstall` and `agent` (`restore` and `rollback` still print what they
will replace). The helper always manages the install it
sits in (`accession --dir PATH COMMAND` for another one). A container someone made again by hand
with `docker compose up` in the install directory (same project and name, from this directory,
an Accession image) is recorded again, with one line saying so; any other container is a
conflict, as above.

The image is public: nothing needs a registry login. If a pull says `unauthorized` or `denied`,
see Troubleshooting (§8); the usual cause is a mistyped image tag.

#### 0a. Moving a hand-made install to the installer

The installer does not take over an install you made by hand (step 1 below). To move one to an
installer-made install, take a backup with the old one, install anew, and restore that backup
into the new one. The old directory stays as it was until you delete it.

```sh
cd ~/accession                                              # the hand-made install
grep COMPOSE_PROJECT_NAME .env; docker compose ls           # note its project name (here: accession)
docker compose exec accession accession-admin backup        # prints: backup written: /backups/NAME.zip
docker compose down                                         # frees the name; data/, backups/ and volumes stay
cd ~ && mv accession accession-by-hand                      # only if the new install goes to ~/accession

curl -fsSL https://github.com/Elemental-Development-Engineering/Accession/releases/latest/download/install.sh | sh -s -- --yes
cp ~/accession-by-hand/backups/NAME.zip ~/accession/backups/
~/accession/accession restore NAME.zip                      # type restore; then sign in with your old account
```

The restore migrates the catalog to the new version when the backup is older. Agents need new
secrets afterwards (`accession agent rotate NAME`). On Docker Desktop with the old catalog in
`data/`, the new install keeps it in a Docker volume instead (step 1a), which is the point. If the
old install used other ports (`ACCESSION_HTTP_PORT`, `ACCESSION_HTTPS_PORT` in its `.env`), give
the same ones to the installer: `… | sh -s -- --yes --port 8090 --https-port 8444`.

**An install made by a pre-release installer, or an installer-made install that lost its
record** (no `accession.record` in its directory) moves the same way. Its helper refuses it, so
take the backup with the app's own command, from its directory (its project name is
`COMPOSE_PROJECT_NAME` in its `.env`):

```sh
cd ~/accession
docker compose exec accession accession-admin backup     # running: prints backup written: /backups/NAME.zip
docker compose run --rm --no-deps accession accession-admin backup   # stopped: the same, in a one-off container
```

then follow the lines above from `docker compose down`.

**Docker Desktop with the catalog already in a named volume** (step 1a: `<project>_accession-data`):
`docker compose down` leaves that volume, so the new install of the same name stops on it and
offers three commands. Either take `--use-existing-data` (the new install takes over that very
catalog after backing it up and checking it; then there is nothing to restore, so skip the `cp`
and `restore` lines), or install with another `--name` and restore the backup as above. Never run
the `docker volume rm` it also prints unless you mean it: that volume *is* your live catalog.

**Carry over by hand** what the old install had beyond the installer's settings: from the old
`.env`, lines such as `TRUSTED_PROXIES`, `TLS_CERT_FILE`/`TLS_KEY_FILE`, `BACKUP_RETENTION`, mail
settings or names you added to `HTTPS_HOSTS` (compare with `.env.example`); from the old
`compose.override.yaml`, another `backups` mount (a NAS share) or anything else you added. Put
them into the new install's `.env` and `compose.override.yaml`, then `~/accession/accession
restart`.

**Going back** to the hand-made install: remove the new one first, which keeps its data
(`~/accession/accession uninstall`; it frees the container name), then start the old one under its
old project name from its directory: `cd ~/accession-by-hand && docker compose -p accession up -d`
(after the `mv`, its directory name is no longer its project name: without `-p` Compose would use a
new name, and on Docker Desktop a new, empty volume). Once the new install is right, delete
`~/accession-by-hand`. After `--use-existing-data` the new version may have migrated that very
catalog, which the old version cannot open: first copy the backup the new install kept before it
started (`~/accession/backups/…-kept-pre-update.zip`, `accession status` lists it) into the old
`backups/`, restore it with the old version (`cd ~/accession-by-hand && docker compose -p accession
run --rm accession accession-admin restore /backups/NAME --force`), then start it as above.

### 1. By hand: the compose file

`compose.yaml` runs as-is in a directory that holds it plus `data/` and `backups/` owned by the
user the container runs as (`PUID`:`PGID`, default 1000:1000). Every host-specific value has a
default and can be set in an optional `.env` beside it (`.env.example` lists them in its first
block): `PUID`, `PGID`, `ACCESSION_BIND` (0.0.0.0, or 127.0.0.1 for this host only),
`ACCESSION_HTTP_PORT` (8080), `ACCESSION_HTTPS_PORT` (8443) and `HTTPS_HOSTS`.

```sh
mkdir -p ~/accession/backups && mkdir -m 0700 ~/accession/data && cd ~/accession
BASE=https://github.com/Elemental-Development-Engineering/Accession/releases/download/v1.0.0
curl -fsSLO "$BASE/compose.yaml" && curl -fsSLO "$BASE/SHA256SUMS" && sha256sum --ignore-missing -c SHA256SUMS
printf 'PUID=%s\nPGID=%s\n' "$(id -u)" "$(id -g)" > .env && chmod 0600 .env
docker compose up -d
```

(macOS: `shasum -a 256 -c SHA256SUMS --ignore-missing`.) Both directories must exist before
`up`: the file says `create_host_path: false`, so a missing `data/` (a disk not mounted, a moved
directory) stops the container from starting ("bind source path does not exist") instead of
Docker making an empty one and the app starting with an empty catalog. `data/` is mode 0700 and owned by the
container's UID; the image's own default user is `65532:65532`, and `user:` in `compose.yaml`
(from `PUID`/`PGID`) overrides it. Any UID works as long as the directories match; check with
`ls -ln`.

#### 1a. Docker Desktop only: named volume instead of the bind mount

Skip this on a Linux host. The installer does it for a new install on Docker Desktop, and leaves
an install whose `data/` already holds a catalog on its bind mount (moving it is a restore into a
new install, section 6). On macOS and Windows, keep `compose.yaml` as shipped and add a
`compose.override.yaml` next to it (compose merges it automatically; the `/data` mount is
replaced by target path). The volume is then called `<project>_accession-data`
(`accession_accession-data` for an install in `~/accession`):

```yaml
services:
  accession:
    volumes:
      - accession-data:/data
volumes:
  accession-data: {}
```

Docker resets the ownership of an *empty* named volume to that of the image's `/data` (65532) on
every mount, but the container runs as `PUID:PGID`. Populate and chown the volume once before the
first start (use your `PUID:PGID` if you set them; the `mkdir` matters because a volume that
already contains `/data/db` is no longer empty and keeps the ownership you set):

```sh
docker run --rm --user 0 --entrypoint sh -v accession_accession-data:/data \
  "$(awk '/image:/ {print $2}' compose.yaml)" \
  -c 'mkdir -p -m 700 /data/db && chown -R 1000:1000 /data && chmod 700 /data'
```

(That runs the image named in your `compose.yaml`.) Snapshots under `backups/` are plain files and
work from either mount type. Never delete the volume (`docker compose down -v`) unless you have a
verified snapshot.

### 2. Configuration

`.env` holds only what you set, and `.env.example` documents every optional setting with its
default. A server setting that is set in `.env` is **locked** in the UI (read-only there), so
leave the rest unset unless you want to lock them (section 7). Do not set `TZ`: the setup page
takes the timezone from your browser and you can change it in Settings.

**Do not edit `compose.yaml`.** It is replaced verbatim at every upgrade (section 5). Put host
changes (a proxy network, extra mounts) in `compose.override.yaml`, which Compose merges
automatically and which upgrades never touch; ports and the bind address go in `.env`. The pinned
image tag is the only thing that changes between releases; never use `latest`.

### Pre-release tags

A release candidate `vX.Y.Z-rc.N` publishes exactly one image tag, `X.Y.Z-rc.N`, and its release
assets pin it. It never moves the floating `X.Y` or `X` tags. To install a candidate, pass
`--version X.Y.Z-rc.N` to the installer, or use its tag in the `BASE=` line above. Upgrading from
one candidate to the next is the same as any upgrade (section 5).

### 3. Start

The installer starts the app and waits for it (`~/accession/accession status` shows the state
later). By hand, in the install directory (8080 is the default `ACCESSION_HTTP_PORT`):

```sh
docker compose up -d
docker compose ps
curl -fs --retry 60 --retry-delay 1 --retry-all-errors http://127.0.0.1:8080/readyz || echo "not ready after a minute: see docker compose logs accession"   # waits for start-up; 503 after that names what is missing
docker compose logs accession | grep "ACCESSION SETUP CODE"
```

"healthy" in `docker compose ps` only means the process answers `/healthz`. The check that
matters is `/readyz` (database, migrations and storage). If the data directory is not writable by
the container UID the app exits non-zero at startup with a log line naming the path, the UID:GID
it runs as and the `chown` command that fixes it (`docker compose logs accession`); the container
then restarts in a loop until the ownership is corrected. If storage fails later, `/readyz`
returns 503 with a storage-specific error code in the body.

### 4. Claim the instance

While no user exists, each boot makes a one-time setup code. The installer prints the setup link
with the code in it (and a QR code of it); `~/accession/accession setup-link` prints them again
until setup is done. By hand, the code and a link template are in the log:

```sh
docker compose logs accession | grep "ACCESSION SETUP CODE"
# ==== ACCESSION SETUP CODE: 7KQ2-M9XA-4VTD ==== ... or open <address>/setup#code=7KQ2-M9XA-4VTD ...
```

Replace `<address>` with the address you open Accession at, for example
`http://192.168.1.20:8080/setup#code=7KQ2-M9XA-4VTD`.
The setup page opens with the code already filled in. The code travels in the part after `#`,
which the browser never sends to the server, and the page removes it from the address bar once
it has read it. Without the link, open the app and type the code; the page says where to find it.

The form asks for three things: your name, a username and a password (at least 12 characters).
It also offers **"Look up book details online (Open Library)"**, ticked by default: scanning a
book's barcode then finds the book. Only the barcode or ISBN number and the search text go to
openlibrary.org, nothing about you or your library; untick it to keep every lookup off (you can
change it later in Settings → Metadata sources). While `PROVIDERS_ENABLED` is set, that variable
decides and the box is not used; the last screen says so. Under **Advanced** are the base URL
(pre-filled with the address you are using) and the time zone (taken from your browser; ignored
when `TZ` is set). Both can be changed later in Settings.

The code is `XXXX-XXXX-XXXX`; restarting the container prints a fresh one (an old link stops
working too). After setup the code no longer works and the wizard returns
`409 SETUP_ALREADY_COMPLETE`. The last screen leads to "Add your first item" (the scan screen) or
the library.

Alternative without the browser wizard:

```sh
docker compose exec accession accession-admin create-admin --base-url https://accession.example.net
```

Without `--base-url` the base URL is derived from the first administrator login made from a
non-loopback address, or can be set later (section 8, `set-base-url`).

### 5. After setup

1. On a phone, open Scan and tap **Switch to the secure address** (section 3, Profile 0), or use
   the Tailscale address; or accept photo-capture mode.
2. Optionally paste a TMDB key in Settings → Metadata sources (section 2d), then create person
   profiles, locations and formats.
3. Optionally enable agent access (section 2a below): issue a token with `catalog:read` first
   and widen scopes after acceptance tests.
4. Take and verify an initial backup (section 6) before serious inventory entry.

### 2a. Agent tokens and `accessionctl`

**One command, on the server.** For an agent that runs on the same computer under its own
account (the reference setup: Hermes as the Unix account `hermes`, the agent named `malcador`):

```sh
~/accession/accession agent add malcador --user hermes
```

In order, it stops with one sentence and the fixing command when a step fails:

1. refuses while setup is pending (finish it first: `~/accession/accession setup-link`);
2. checks, as `hermes` (through `sudo -H -u hermes`; the helper itself never runs as root and
   asks for sudo only for these steps), that the account is isolated: not in the `docker` group,
   cannot use Docker, cannot read the install's `data/` or `.env`, has no passwordless sudo, and
   is not the UID the container runs as. It names each failed check and its fix, and creates
   nothing until they pass (`--skip-isolation-check` accepts the risk);
3. creates the agent and its token with `accession-admin tokens create` (sponsor: the only
   administrator, or `--sponsor USERNAME`); `--access` picks the scopes: `read`
   (`catalog:read`), `propose` (the default: `catalog:read` + `proposals:write`, so it reads and
   its changes wait for a person in Review) or `write` (`catalog:read` + `catalog:write` +
   `proposals:write`). Narrow or widen it later with `agent access` (below), in Settings → Agents or with `tokens scopes`;
4. turns MCP on (`accession-admin mcp on`) unless `MCP_ENABLED` in `.env` decides it;
5. hands the token over through a pipe only: `hermes`'s `~/.config/accession/token` (with
   `ACCESSION_URL` in `~/.config/accession/env`) and, when `~hermes/.hermes` exists (or
   `--hermes`), `ACCESSION_TOKEN` in `~/.hermes/.env`, keeping that file's other lines; all mode
   `0600`. The secret is never on screen, in a command line, in shell history or in a file anyone
   else can read;
6. installs the agent skill into `~/.hermes/skills/accession` (or `--skills-dir DIR`) and
   `accessionctl` of the server's own version, both shipped in the image
   (`accession-admin clients export`), so nothing comes from PyPI or GitHub: with `uv`, else
   `pipx`, else a venv in `~/.local/share/accession/venv` (needs Python 3.12; skip with
   `--no-cli`; MCP over HTTP does not need the CLI). It offers to install `uv` only on a
   terminal, and the default is no;
7. checks the connection as `hermes` at `http://127.0.0.1:<port>` (`accessionctl auth check`
   and the MCP bridge, or `curl`), and prints one line;
8. prints the `mcp_servers` block for `~/.hermes/config.yaml` (from `tokens snippet`, with the
   loopback URL, no secret in it). Merging it and restarting Hermes is the one step left to you;
   the helper never edits that file.

Without `--user` (an agent on another machine, or one you set up yourself) the token goes into
`~/accession/agents/<name>.env` (mode `0600`, `ACCESSION_URL` and `ACCESSION_TOKEN`) for you to
hand on; `--url` sets the address in it (default: the Tailscale or network address). Afterwards:

```sh
~/accession/accession agent list              # agents, access, last used, whether MCP is on
~/accession/accession agent check malcador    # isolation and connection again
~/accession/accession agent rotate malcador   # a new secret, delivered the same way
~/accession/accession agent access malcador write   # read | propose | write: new scopes, same
                                              # secret; prints the block with the new tool list
                                              # (replace it in config.yaml, restart the agent)
~/accession/accession agent remove malcador   # revoke (type the name); --purge also deletes
                                              # the token file, skill and CLI from hermes
```

**By hand.** An **agent token** lets a script, the CLI or an AI agent use the catalog with limited rights. It is
named, has scopes (`catalog:read`, `catalog:write`, `proposals:write`, `activity:read`,
`activity:write`, `images:write`), belongs to a **sponsor** (an existing user: the token can never
exceed the sponsor's own permissions) and may be limited to named people (**grants**). A token can
never be `admin` and can never approve proposals. Start with `catalog:read` and widen it once
that works; `docs/agent-guide.md` says what each scope allows.

**In the browser (admins):** Settings → Agents → create the token. The secret (`acc_...`) is shown
**once**; the page then offers ready-made connection snippets for Hermes, generic MCP clients and
the CLI, built from your base URL, and rotate and revoke buttons.

**On the host** the same with `accession-admin` (run inside the container, as the app's user):

```sh
docker compose exec -T accession accession-admin tokens create \
  --name malcador --sponsor <your-username> --scope catalog:read --json | jq -r .token
# later, once read access is proven (or edit the scopes in Settings → Agents):
#   ... tokens create --name malcador-rw --sponsor <your-username> --scope catalog:read --scope catalog:write
docker compose exec accession accession-admin tokens list
docker compose exec accession accession-admin tokens revoke malcador
```

`--sponsor` is an existing username (default: the only active administrator). `--scope` is
repeatable and required. Optional: `--grant PERSON[:view|edit]`, `--default-person`,
`--expires-in-days N` or `--expires-at ISO8601`, `--description`, `--json`, `--token-only` (only
the secret on stdout, for a pipe; the summary goes to stderr), and `--dry-run` to validate only. Check the options for your version with
`docker compose exec accession accession-admin tokens create --help`.

**Rotate, change scopes, print the connection config.** These run the same commands as the
Settings → Agents buttons and the REST routes, and are audited as `system:admin-cli`. A token is
named by its name, id or public id.

```sh
# New secret; the old one stops working on its next request. Straight into a 0600 file:
docker compose exec -T accession accession-admin tokens rotate malcador --token-only \
  | install -m 0600 /dev/stdin ~/.config/accession/token

# Show, replace, widen or narrow the scopes (same rules as the API: never admin, never
# proposals:approve, nothing the sponsor does not hold; the secret is unchanged)
docker compose exec accession accession-admin tokens scopes malcador
docker compose exec accession accession-admin tokens scopes malcador --set catalog:read,catalog:write
docker compose exec accession accession-admin tokens scopes malcador --add activity:read
docker compose exec accession accession-admin tokens scopes malcador --remove catalog:write

# The Hermes config entries (url, headers, tools.include) for the token's scopes; never the secret
docker compose exec accession accession-admin tokens snippet malcador
docker compose exec accession accession-admin tokens snippet malcador --format json   # as the endpoint
# Only the HTTP entry, for the address the agent really uses (wins over the base URL)
docker compose exec accession accession-admin tokens snippet malcador --agent-url http://127.0.0.1:8080 --format hermes-http

# MCP on or off without the browser (the Settings switch; MCP_ENABLED in .env wins over it)
docker compose exec accession accession-admin mcp status
docker compose exec accession accession-admin mcp on

# The accessionctl wheel, its dependency wheels (for the image's Python 3.12 and CPU) and the
# agent skill, shipped in the image: unpack them anywhere, no PyPI or GitHub needed
mkdir -p ~/accession-clients && docker compose exec -T accession accession-admin clients export \
  | tar -x -C ~/accession-clients
```

`snippet` prints exactly what Settings → Agents shows: `tools.include` is built from the token's
current scopes, and the token is only the `${ACCESSION_TOKEN}` placeholder. It needs a base URL
(`accession-admin set-base-url`, or `--base-url URL` for one run). `create` and `rotate` also take
`--out FILE` (a **new** file, mode `0600`; an existing file is never overwritten), but the file is
written inside the container, so use it only with a path on a mounted volume; the pipe above is
the usual way.

**Keep the secret out of shell history, process lists and repositories.** Only its hash is stored,
so it cannot be shown again; if you lose it, `tokens rotate`. Write it straight into a `0600` file instead
of copying it around, by piping the command into the file:

```sh
install -d -m 0700 ~/.config/accession
docker compose exec -T accession accession-admin tokens create --name ci --sponsor <your-username> \
  --scope catalog:read --token-only | install -m 0600 /dev/stdin ~/.config/accession/token
```

**The CLI.** `accessionctl` talks to the REST API with a token; it never opens the database. Install
it on any machine that can reach the server, from the release tag you run (or from PyPI, once
V-07 is done: `uv tool install accessionctl==1.0.0`):

```sh
uv tool install "git+https://github.com/Elemental-Development-Engineering/Accession@v1.0.0#subdirectory=clients/accessionctl"
export ACCESSION_URL=https://accession.example.net
accessionctl auth check --token-file ~/.config/accession/token    # or ACCESSION_TOKEN in the environment
accessionctl search "some title" --token-file ~/.config/accession/token
accessionctl --help                                               # every command and the exit codes
```

The token comes from `ACCESSION_TOKEN` or `--token-file PATH`, never from a flag value. Exit codes:
0 success, 2 usage, 3 auth (401/403), 4 not found, 5 conflict, 6 validation, 7 review required,
8 server error or unreachable, 9 rate limited. From a checkout, `cd clients/accessionctl && uv run
accessionctl --help` also works.

### 2b. Connecting an MCP agent (HTTP or stdio)

**One command, on the server:** `~/accession/accession agent add <name> --user <account>` (2a)
does everything below for an agent on the same computer, checks it, and prints the Hermes
`mcp_servers` block with the loopback URL; you merge that block into `~/.hermes/config.yaml` and
restart Hermes. It never edits that file. `~/accession/accession agent check <name>` repeats the
checks at any time. Note that through Docker's published port the server sees a same-host agent
as the Docker gateway (Linux) or Docker Desktop's VM address (macOS), not as loopback, so it logs
its "agent token used over plain HTTP" warning once a day per token; the traffic itself never
leaves the computer.

**By hand.** Enable MCP first (Settings → `mcp_enabled`, or `MCP_ENABLED=true`) and issue a token as in 2a.
Run the agent under **its own unprivileged account**: not in the `docker` group, no read access
to the data directory, no `accession-admin`. It needs only the token and network access to the
server URL. Keep the token in a mode `0600` file owned by that account (for Hermes,
`~/.hermes/.env`), never in a config file under version control or on a command line.

**HTTP (preferred).** The agent connects straight to `/mcp`. Same host: use loopback
(`http://127.0.0.1:8080/mcp`); from elsewhere, HTTPS only. Hermes (`~/.hermes/config.yaml`; Hermes
fills `${ACCESSION_TOKEN}` from its env file when it connects). The `tools.include` allowlist depends on the token's scopes
(write and proposal tools appear only for tokens that hold those scopes; `docs/agent-guide.md`
has the scope-to-tool table), so take it from the token's generated snippet
(`accession-admin tokens snippet <name>`, or Settings -> Agents):

```yaml
mcp_servers:
  accession:
    url: "http://127.0.0.1:8080/mcp"
    headers:
      Authorization: "Bearer ${ACCESSION_TOKEN}"
    tools:
      # The tools this token's scopes allow; copy the list from Settings -> Agents -> Snippets.
      # A catalog:read + activity:read token gets these seven:
      include: [catalog_search, catalog_get_work, catalog_get_release, catalog_get_holding, catalog_get_reference_data, catalog_query_activity, catalog_resolve_barcode]
```

**stdio (for clients that can only launch a command).** `accessionctl mcp` is a local MCP server
that forwards every request to `<ACCESSION_URL>/mcp` with the token, so the agent sees exactly
the server's tools and the server enforces every rule. Install `accessionctl` (2a) **as the
agent's account** (`uv tool install` puts it in `~/.local/bin`), then point the client at it.
The token comes from the environment or a token file, never from `args`. Hermes:

```yaml
mcp_servers:
  accession:
    command: "/home/malcador/.local/bin/accessionctl"
    args: ["mcp"]
    env:
      ACCESSION_URL: "http://127.0.0.1:8080"
      ACCESSION_TOKEN: "${ACCESSION_TOKEN}"
    tools:
      # The tools this token's scopes allow; copy the list from Settings -> Agents -> Snippets.
      # A catalog:read + activity:read token gets these seven:
      include: [catalog_search, catalog_get_work, catalog_get_release, catalog_get_holding, catalog_get_reference_data, catalog_query_activity, catalog_resolve_barcode]
```

To keep the token out of the client's config entirely, use a token file instead of the `env`
token: `args: ["mcp", "--token-file", "/home/malcador/.config/accession/token"]` (one line, the
token only, `chmod 600`). A generic MCP JSON client takes the same values:

```json
{ "mcpServers": { "accession": {
    "command": "/home/malcador/.local/bin/accessionctl",
    "args": ["mcp", "--token-file", "/home/malcador/.config/accession/token"],
    "env": { "ACCESSION_URL": "http://127.0.0.1:8080" } } } }
```

Check the bridge by hand, as the agent's account: `ACCESSION_URL=... accessionctl mcp
--token-file ~/.config/accession/token </dev/null` exits at once with `0` when it connected, or
prints the server's error and exits non-zero (3 = token rejected, 4 = MCP disabled, 8 = server
unreachable). Logs go to stderr (`--verbose` adds one line per request); stdout carries only the
protocol. Both transports share the `/mcp` limits: 1 MiB per request and 300 requests per token
per minute (api-contract §10.1).

### 2c. Optional AI-assisted intake

Off by default; with `AI_ENABLED=false` nothing is ever sent to a model and no address is even
looked up. To turn it on, set the variables in your `.env` (they are environment-only; Settings
shows them read-only and never shows the key) and restart:

```dotenv
# A hosted OpenAI-compatible service (public: HTTPS on port 443 only)
AI_ENABLED=true
AI_ENDPOINT=https://api.example.com/v1
AI_MODEL=your-vision-model
AI_API_KEY_FILE=/run/secrets/ai_key   # or AI_API_KEY=...; never both

# ...or a model server on your own network (Ollama, llama.cpp, vLLM, LM Studio)
AI_ENABLED=true
AI_ENDPOINT=http://192.168.1.20:11434/v1
AI_MODEL=llava
AI_ALLOW_PRIVATE_ENDPOINT=true
```

- The endpoint is the one extra outbound destination. It is called with the same SSRF
  protections as the metadata providers: one exact host, no redirects, DNS checked and pinned.
- A public endpoint must be HTTPS on port 443. `AI_ALLOW_PRIVATE_ENDPOINT=true` also allows
  private (`10/8`, `172.16/12`, `192.168/16`, `fc00::/7`), Tailscale/CGNAT (`100.64/10`) and
  loopback addresses on any port. Link-local and cloud-metadata addresses (`169.254.0.0/16`) are
  always refused.
- Plain `http://` works only with the opt-in and only when the name resolves to private or
  loopback addresses. Photos and descriptions then cross your LAN unencrypted: Settings and
  `GET /api/v1/ai/status` show `AI_PLAIN_HTTP_ENDPOINT`, and startup logs a warning. Prefer
  HTTPS (or Tailscale) where you can. An `http://` endpoint without the opt-in stops startup
  with a configuration error.
- Only a signed-in person can send a photo or description, one at a time, after a notice.
  Agents cannot (`403 HUMAN_REQUIRED`), but they can read and accept the suggestions. Results
  are suggestions only and are never marked verified. See `docs/api-contract.md` §14 and
  ADR-0013.
- Check it with `GET /api/v1/ai/status` (`usable: true`). A failed analysis shows its error code
  (`ai_timeout`, `ai_auth_failed`, `ai_output_invalid`, …); manual entry is unaffected.

### 2d. Metadata providers and their keys

Accession looks up book and film data only when an admin switches a provider on, and only to
suggest: it never invents an edition or a disc pressing. Nothing is sent to a provider until you
enable it. The setup form (section 2 step 4) offers Open Library, ticked by default; everything
else is switched on in Settings → Metadata sources.

| Provider | Covers | Key | Enable |
|---|---|---|---|
| Open Library | books (ISBN lookup, covers) | none | The setup form, Settings → Metadata sources, or `PROVIDERS_ENABLED=openlibrary`. Set `OPENLIBRARY_CONTACT` (an email or URL) so Open Library can reach you if your install misbehaves. |
| TMDB | films and TV (Work-level data and artwork) | **your own** (none ships with Accession) | Create a free account at themoviedb.org, then its Settings → API page (https://www.themoviedb.org/settings/api): copy the "API Read Access Token" (starts `eyJ`) or the v3 "API Key". Paste it into Accession's Settings → Metadata sources → "TMDB API key": saving tries the key with TMDB (a refused key is not stored) and switches TMDB on. No `.env` edit and no restart: the next lookup uses it. |

Saving first checks the shape (a 32-character v3 key or a v4 token), then tries the key with one
request to TMDB (`GET /3/configuration`, at most 5 seconds). There are three outcomes:

- **TMDB accepts it:** it is stored, and the first key you save switches TMDB on.
- **TMDB refuses it** (`401`): nothing is stored and the field says "TMDB refused this key".
- **TMDB cannot say** (no connection, a timeout, a `5xx`, a rate limit, or a `403` from TMDB's
  edge): the key is stored anyway and the page says it was not checked. The first lookup is the
  real test.

With `PROVIDERS_OFFLINE=true` no request is made: the key is stored and the page says it was not
checked. If TMDB later refuses a stored key, scans and "Find metadata" say "TMDB refused the API
key" with a link back here. You can replace or remove the key there at any time; removing it
switches TMDB off.

Alternatively, set it in the environment (it then wins over a key saved in Settings, and
Settings shows it as read-only):

```sh
# .env is mode 0600. Add the line with an editor, not on a command line:
$EDITOR .env          # TMDB_API_KEY=eyJ...   and   OPENLIBRARY_CONTACT=you@example.net
docker compose up -d  # re-reads .env
```

- **Where the key lives.** A key pasted in Settings is stored in `data/secrets/tmdb_api_key`
  (mode 0600; the `secrets/` directory is 0700), never in the database. Settings shows only
  whether a key is set and where it came from; no API returns it, and it is never written to
  the log, the audit trail, an export or `doctor` output.
- **Backups do not contain it.** Full backup archives (section 6) leave out `data/secrets/`, and a
  restore never touches it, so the same holds for a key in `.env`. After a restore onto a new
  host, paste the key again (or copy `.env`). Keep it in your password manager too. A database
  file copied by hand (`db/catalog.sqlite3`) does not contain it either.
- TMDB's terms require crediting TMDB; Accession shows the credit under "About data sources".
- `PROVIDERS_OFFLINE=true` is a kill switch: no outbound provider request at all; answers come
  from the local cache. A provider outage never blocks manual entry (`docs/resilience.md`).
- Setting `PROVIDERS_ENABLED` locks the on/off switches in Settings; leave it unset to manage them
  in the UI.
- A TMDB lookup by a DVD or Blu-ray barcode is expected to give "No match": TMDB describes
  titles, not disc pressings. Search by title instead, and confirm the format yourself.

## 3. Network profiles

Accession never requests certificates from anywhere, opens no ports on your router, and must
not be exposed broadly to the internet. Inside the container it listens on HTTP `PORT` (8080)
and, by default, on HTTPS 8443 with a certificate it makes itself (Profile 0). `compose.yaml`
publishes both on every network interface of the host (`ACCESSION_BIND=0.0.0.0`), so the app
answers on your home network out of the box; `ACCESSION_BIND=127.0.0.1` (installer:
`--local-only`) keeps it to the host itself, for Profile 2 or a single-computer install. Nothing
is reachable from the internet unless your router forwards a port, which you should never do.

### Profile 0: built-in HTTPS, automatic (the default)

Nothing to set up. On first start Accession makes its own certificate in `/data/tls/` and also
answers over HTTPS on container port **8443**, beside plain HTTP on 8080. The installer and the
published `compose.yaml` (§2) already publish both: HTTPS on host port `ACCESSION_HTTPS_PORT`
(default 8443), which compose also hands to the app as `PUBLISHED_HTTPS_PORT`, and the
installer writes this computer's LAN address and host name into `HTTPS_HOSTS`. The installer's
summary and `./accession status` show the result as "Secure (built in): https://…".

On a phone, open Accession at its usual `http://` address and tap **Scan**: the notice there
offers **Switch to the secure address** (`https://<same address>:8443`). The browser warns once,
because the certificate was made by your own Accession server rather than a public authority:

- iPhone and iPad (Safari): **Show Details**, then **visit this website**, then confirm;
- Android (Chrome): **Advanced**, then **Proceed to … (unsafe)**.

After that the page is HTTPS, the camera can be used, and you stay signed in (a session started
on the `http://` address carries over). The phone remembers the choice for this certificate, so
it does not warn again until the certificate is replaced.

- **The certificate.** ECDSA P-256, SHA-256, valid for 397 days, kept across restarts and
  upgrades in `/data/tls/` (key `0600`). It names `localhost`, `127.0.0.1`, `::1`, the container
  host name and everything in `HTTPS_HOSTS`. Put the names and addresses phones will use there
  (the installer fills it in), e.g. `HTTPS_HOSTS=nas.lan,192.168.1.20`; the app also answers to
  every valid entry, on both ports, with no other setting. Accession makes a new
  certificate only when the file is missing or damaged, 30 days before it expires, or when
  `HTTPS_HOSTS` gains a name it does not cover; phones then warn once more.
- **Check it is yours.** The log prints its SHA-256 fingerprint at every start
  (`docker compose logs accession | grep "certificate SHA-256"`), and
  `accession-admin doctor` shows it too. On the phone, the warning page's details (Safari: "View
  Certificate"; Chrome: tap the "Not secure" label, then the certificate) show the same
  fingerprint. Compare a few groups of digits before you proceed the first time.
- **Other ports.** If host port 8443 is taken, the installer picks the next free one; by hand,
  set `ACCESSION_HTTPS_PORT=9443` in `.env` (with your own compose file, publish `"9443:8443"`
  and set `PUBLISHED_HTTPS_PORT=9443` so the app links to the right address). `HTTPS_PORT`
  changes the port inside the container (rarely needed).
- **Turning it off.** `AUTO_HTTPS=false` serves plain HTTP only. Supplying your own certificate
  (Profile 3) also turns it off.
- **Never blocks start-up.** If the certificate cannot be written or port 8443 is in use, the log
  shows one warning (`automatic HTTPS is off: …`) and Accession keeps serving HTTP.
- **Backups.** The certificate and its key are never in a backup archive or export, and a
  restore leaves them alone, so phones keep trusting the server after a restore. A restore onto
  another machine gets that machine's own certificate.

A certificate your phones already trust (Profiles 1 to 3) is still the better choice when you
have one: no warning, and protection from the very first visit (`docs/security.md` §5,
"Automatic HTTPS in plain words").

### Profile 1: reverse proxy container on the same Docker network

Caddy, Traefik, Nginx Proxy Manager and similar. Keep `compose.yaml` as shipped. Set
`ACCESSION_BIND=127.0.0.1` in `.env` so the published ports answer on the host only (the proxy is
then the way in from the network), attach the service to the proxy's network in
`compose.override.yaml`, and point the proxy at `accession:8080`:

```yaml
services:
  accession:
    networks: [default, proxy]
networks:
  proxy:
    external: true
```

Caddy example: `accession.example.net { reverse_proxy accession:8080 }`.

- The proxy **must preserve the browser's `Host` header** (nginx: `proxy_set_header Host $host;`).
- Set `TRUSTED_PROXIES` in `.env` to the proxy container's address or the network CIDR (find it
  with `docker network inspect proxy`), e.g. `TRUSTED_PROXIES=172.18.0.0/16`. Only then are
  `X-Forwarded-For` and `X-Forwarded-Proto` honoured, which gives correct client IPs for
  throttling and logs and correct HTTPS detection for the `Secure` cookie flag.
- Open the setup link through the proxy's address, so that becomes the base URL. If you set up
  at another address first, add the proxy's name under **Settings → Other addresses** (or make it
  the address in **Settings → Address**, or set `BASE_URL=https://accession.example.net`).

### Profile 2: host proxy or Tailscale Serve

A proxy running on the host (or `tailscale serve`) forwards to `http://127.0.0.1:<http port>`.
Set `ACCESSION_BIND=127.0.0.1` in `.env` (installer: `--local-only`) if the app should answer
only through the proxy; leave it to keep the plain and built-in addresses on your home network
too.

**Tailscale, the easy way.** When Tailscale is logged in with HTTPS certificates on for the
tailnet, the installer offers to do this, and `~/accession/accession https` does it later
(`https off` undoes it): it runs `tailscale serve` on a free tailnet HTTPS port and registers the
`….ts.net` name with the app (an "other address", so it answers there even if you set Accession
up at another address first; `https off` removes it again). It does not set `TRUSTED_PROXIES`
(optional, below), so the app needs no restart; an earlier installer's entry
(`ACCESSION_TRUSTED_PEER` in `.env`) is removed the next time it runs.

By hand, tailnet-only (not Funnel):

```sh
sudo tailscale serve --bg --https=443 http://127.0.0.1:8080
tailscale serve status                     # shows https://<host>.<tailnet>.ts.net
```

**`TRUSTED_PROXIES` is optional.** Without it everything works over the proxy, but the audit log
and the sign-in throttle see the proxy's address for every visitor, and sessions use the plain
cookie rather than the `Secure` `__Host-` one (the tailnet or the proxy's TLS still encrypts the
connection). With it, set to the address below, the app reads the visitor and `https` from the
proxy's headers; but Docker's port forwarding can deliver requests from your network from that
same gateway address, so trust it only with `ACCESSION_BIND=127.0.0.1` (`--local-only`).

Host proxies reach the container from the Docker bridge gateway of the install's Compose project
(`<project>_default`; `accession_default` for `~/accession`), not from `127.0.0.1`. To trust it:

```sh
docker network inspect accession_default --format '{{(index .IPAM.Config 0).Gateway}}'
# e.g. 172.18.0.1  ->  TRUSTED_PROXIES=172.18.0.1 in .env, then: docker compose up -d
```

Open the setup link at the `ts.net` address; if Accession is already set up, add that name under
Settings → Other addresses (or `accession-admin hosts add`, below).

### Profile 3: LAN with built-in TLS (your own certificate)

For a household LAN with no proxy and a certificate you already have. Supply your own certificate
and key (section 4), mount them read-only, and publish on the LAN address only. With these set,
`PORT` itself speaks HTTPS and the automatic HTTPS listener of Profile 0 does not start:

```yaml
services:
  accession:
    ports:
      - "192.168.1.10:8443:8443"      # your LAN IP; not 0.0.0.0
    volumes:
      - ./data:/data
      - ./backups:/backups
      - ./certs:/certs:ro
```

```ini
PORT=8443
TLS_CERT_FILE=/certs/accession.crt
TLS_KEY_FILE=/certs/accession.key
BASE_URL=https://accession.lan:8443
```

The key must be readable by the container UID. Restrict access with the host firewall to the LAN
or Tailscale interface. **Never forward the port from your router.**

### Host allowlist and `BASE_URL`

Once the first account exists (or a base URL is configured), Accession answers to these
addresses, each on any port, with no other configuration:

- the host of the base URL, if one is configured;
- every valid name and address in `HTTPS_HOSTS` (the installer writes the LAN address and host
  names there);
- `localhost`, `127.0.0.1` and `[::1]`;
- any private IP address typed as numbers: home LAN addresses (`192.168.x.x`, `10.x.x.x`,
  `172.16.x.x` to `172.31.x.x`), Tailscale `100.x.y.z` and IPv6 `fd…`/`fe80…` addresses. So
  `http://192.168.1.20:8090` keeps working beside an `https://…ts.net` base URL;
- every name under **Settings → Other addresses** (admin only, applies from the next request,
  no restart) and in `ALLOWED_HOSTS` (shown read-only in that list).

Any other name, for example a proxy name that is not the base URL, needs adding under Settings
→ Other addresses, or from the host with
`docker compose exec accession accession-admin hosts add NAME` (also `hosts list` and
`hosts remove NAME`; same checks and audit as Settings). The installer does this for the
Tailscale name it sets up. Signing in and saving work from every one of these addresses:
the app checks that a change comes from the page on the address the browser is using. A session
started on a plain `http://` address works there, and also on the `https://` address of the same
host (cookies are not separated by port). A session started on an `https://` address uses its own
cookie, `__Host-accession_session`, marked `Secure`, so it never reaches a plain-HTTP page and
never stops you signing in over `http://` in the same browser. Signing out on the `https://`
address signs that browser out of both.

A browser that opens a blocked address sees a short page saying so (status 400); scripts get the
`400 HOST_NOT_ALLOWED` JSON error. Until the first account exists, the check is relaxed so the
wizard works through any proxy hostname or LAN IP, and `accession-admin doctor` warns while that
lasts; it ends with the claim even when setup stored no base URL (for example a setup on
`http://localhost`). A wrong or lost value is recoverable with `accession-admin set-base-url URL` or the
`BASE_URL` env var.

## 4. HTTPS on phones

Browsers expose the camera only in a secure context. Plain `http://192.168.x.x` does **not**
qualify, so live scanning needs one of:

| Option | How |
|---|---|
| Built-in HTTPS, automatic (default) | Profile 0: nothing to configure; tap **Switch to the secure address** on the Scan screen and accept the warning once per phone |
| Existing reverse proxy | Profile 1 with a real or internal-CA certificate |
| Tailscale Serve | Profile 2; certificates are automatic on `*.ts.net` |
| Built-in TLS | Profile 3 with `tailscale cert <host>.<tailnet>.ts.net`, an internal CA such as step-ca, or mkcert with its root CA installed on every phone |

Test the exact path from the phones you will scan with. Agents on other machines must use HTTPS
too; with Profile 0 an agent must trust the certificate it is shown (pin the `cert.pem` from
`/data/tls/`, or better, use a certificate from Profiles 1 to 3).

**Profile 0 on a phone, step by step.** Open the usual `http://` address, sign in, tap Scan.
Tap **Switch to the secure address**. Safari: **Show Details** → **visit this website** →
**Visit Website**. Chrome: **Advanced** → **Proceed to … (unsafe)**. The Scan screen then shows
the live camera after you allow it. Bookmark or add the `https://` address to the home screen so
you land there next time. If the warning comes back later, the certificate was replaced (see
Profile 0); check the fingerprint and accept it again.

**Plain-HTTP fallback.** Over `http://` on the LAN the scanner screen offers photo capture: the
phone's camera app takes a picture of the barcode and it is decoded on the device. Typing the
number always works. Over plain HTTP the session cookie (`accession_session`) lacks `Secure` (a
browser would refuse it), and `doctor` and the diagnostics page warn. Keep it to a trusted LAN.

## 5. Upgrades

An upgrade is: back up, fetch the new release's files, change the pinned tag, pull, start, check.
With the installer's helper it is one command, and one more to go back:

```sh
~/accession/accession update        # or: update --version 1.0.1 (a side-loaded bundle: --bundle DIR)
~/accession/accession rollback      # only if the new version is not right: back to the old one
```

`update` downloads the release, checks it against its `SHA256SUMS` and gets the image before it
changes anything. Then it takes a full backup that the app keeps (`accession-admin backup --keep
pre-update`: named `accession-backup-…-kept-pre-update.zip`, never counted or pruned by retention,
and never deleted, moved or pruned by the helper) and says where; the helper takes the archive's
name and place from the app's answer, so it is found with `BACKUP_DIR` set too. If the backup fails,
the update stops there: the install's files, its version and its catalog are as they were. A
stopped app is backed up too, by a one-off container of the old version; before setup is finished
there is no catalog, and it says "No backup needed"; `--no-backup` skips it knowingly. A port the
install uses that another program has taken meanwhile stops an update before anything changes (an
update never moves a port). It keeps the old file as
`compose.yaml.before-<old version>` (with `-2`, `-3` … when that name is taken: no file is ever
overwritten), replaces `compose.yaml`, `.env.example` and the helper, keeps `.env`, the catalog,
`backups/` and `compose.override.yaml`, starts the new version and waits for it. The same version
again says "Already on X" and changes nothing that matters; an older version is refused unless
you add `--force` (a schema downgrade is not supported: use `rollback`). `accession status` lists
every kept backup with its size and the one command that removes it; only you remove one.

`rollback` checks that the backup from before the update is there and whole (`restore
--verify-only`), says what is lost (the catalog changes and photos since the backup, with its date
and age), and asks you to type `rollback`. It is one guarded restore under one operation token,
in five steps, each written to the record first and each safe to run again: (1) the images it
needs are on this computer, then the app stops and Docker must say that it stopped; (2) a **safety
copy** of the catalog as it is then, made by a one-off container of the version whose catalog it
is (kept by the app, `…-kept-pre-rollback.zip`, so what was added while it waited for you is in
it; asked again with the same token, the app returns the one it made); (3) `compose.yaml.before-<old>`
goes back in place; (4) `accession-admin restore … --no-migrate --op TOKEN --json` in a one-off
container in the foreground; (5) the old version starts. What the restore did is never guessed:
its exit status says it (0 done, with any problems the archive itself declares shown as warnings;
75 the catalog is in use; 76 refused before it touched anything, so step 3 is put back, the
version you had starts again as it was, and the helper says that nothing was changed and the
safety copy was not needed; 77 started and not finished), and anything else is asked of
the app's restore journal (`accession-admin restore --status`). Ctrl-C before the restore puts the
newer version back in place with its catalog as it was, and leaves it stopped (`accession start`
starts it); during it, the helper waits for the restore and then says what it did. It
prints where the safety copy is and how to return to it: `update --version <newer>`, then
`accession restore <safety copy>`. Agent tokens need rotating afterwards (below), and the helper
stays the newer one.

`accession restore NAME` puts the catalog from a kept backup (`status` lists them) or from an
archive in `backups/` back, with the version installed now (an older archive is migrated). It is
the same guarded restore: the archive is checked (one written by a newer Accession than the one
installed is refused here, before anything stops), you type `restore`, the app stops, the catalog
as it is is kept first (`…-kept-pre-restore.zip`), then the restore, then the start.

A restore that did not finish and that the helper did not start (one run by hand, cut off) leaves
the catalog part-restored: the app then refuses to start (exit `77`), and every admin command
that would open the catalog refuses (`76`, `restore_unfinished`); only `restore` (the way out),
`doctor`, `qr` and `clients` run. With the app not up, the helper asks the app's journal before
it changes anything, so `status`, `start`, `update`, `rollback` and every command that needs
the app (`backup`, `hosts`, `agent …`, `setup-link`, `https on`) say so and print the way out
instead of "start it": `accession restore NAME` with a whole backup (`status` lists those in
`backups/`), or `--finish`/`--undo` of an operation of its own. No safety copy can be made of a
part-restored catalog, so that restore makes none and says so; whatever was set aside before the
interrupted restore is kept in the folder(s) the app lists after the restore (`status` and
`doctor` list them too, each with the command that deletes it once you no longer need it).
`start` stops the container rather than leave it restarting, and `doctor` shows the app's own
check of the journal.

Only a journal the app could read says "part-restored". When the app cannot read its journal
(`/data/locks` owned by another user, a damaged file) or cannot be asked (Docker does not answer,
the catalog's volume or `data/` is missing), the helper shows the app's own line ("cannot read the
restore journal PATH: REASON.", with its advice: for a permission problem, the `chown` that gives
the catalog back to the app's user) or what could not be asked, and no command that changes the
install goes on, `restore` included, until it can be read; this holds with the app running too.
Asking never creates anything: a missing catalog volume, network or image is reported, never made
or downloaded. A missing network alone (after `docker compose down`) is said plainly: `start` makes
it again. A missing image is said with the way back: an install from the registry downloads it on
`start`; a side-loaded one never goes to the network: `accession update --bundle DIR` with the
installed version's bundle (or that bundle's `install.sh`) loads its image, checksums verified,
before anything else. A newer bundle is refused there, before anything changes: the backup it makes
first needs the installed version's image, so load that bundle first, or add `--no-backup`
(no backup is made, and rollback cannot undo that update).
An app version older than the restore journal keeps none, so there is nothing to ask it.

When another Accession container uses the same catalog (section 8, "One server per catalog"), the
app refuses with exit status `75`: a rollback's or restore's restore then restores nothing, and a
start or update never becomes ready. The helper shows the app's message, says so at once (instead
of waiting for its timeout), and keeps the unfinished rollback, restore or update with its two
ways out; stop the other container, then `--finish` (or `--undo`).

Kept archives are files in the backup directory; the app's Settings → Backups page lists the
backups it made on its schedule or by its button, not the kept ones: `accession status` lists
those (and `accession-admin backup --list-kept`).

An update or a rollback writes each step into `accession.record` before taking it. One that did
not finish (stopped, killed, Docker or the computer restarted, the restore failed) leaves that
step there: every command that changes the install, and the installer, then stop and print what
was under way, since when, and the two ways out, each with the backup's date and what it would
lose: `accession update --finish` or `--undo`, `accession rollback --finish` or `--undo`
(`accession restore --finish` or `--undo`); each acts only on its own kind of operation, and with
nothing unfinished says so. `--finish` runs the five steps again (one safety copy per operation).
`--undo` asks the app's journal: if this operation's restore never touched the catalog,
`compose.yaml` goes back and that version starts; if it did, the safety copy is checked and then
restored with the version the operation began with (a guarded restore with a token of its own,
which keeps a copy of the catalog first only when the journal says it is whole). While a restore
of the catalog is unfinished the app itself refuses to start (exit status `77`; the helper shows
the app's line, `Accession did not start: a restore into …`, at once) and to back it up. Before
the restore has started, `backup` still works.
`status` and `doctor` show it first. Read the changelog first, and check afterwards (step 6 below). By
hand, the same steps:

1. **Read the changelog** ([CHANGELOG.md](../CHANGELOG.md)) for the target version: new settings,
   anything that needs a manual step.
2. **Take a full backup and write down the current tag.** The archive (section 6) is the rollback
   point: it holds the database at the current schema, every photo and an export. Copy it off the
   host for a large upgrade.

   ```sh
   cd ~/accession                                                # the install directory
   grep 'image:' compose.yaml                                    # the tag you can go back to
   docker compose exec accession accession-admin backup          # note the archive name it prints
   ```

3. **Fetch the new release's files** (the same download as the install, section 2, step 1), keeping
   your `.env` and `compose.override.yaml`:

   ```sh
   NEW=v1.0.1
   BASE=https://github.com/Elemental-Development-Engineering/Accession/releases/download/$NEW
   cp compose.yaml "compose.yaml.before-$NEW"                    # rollback copy
   curl -fsSL -o compose.yaml.new "$BASE/compose.yaml"
   curl -fsSL -o .env.example.new "$BASE/.env.example"
   curl -fsSLO "$BASE/SHA256SUMS"                                # check the two files against it
   diff compose.yaml compose.yaml.new                            # expect only the image line
   diff <(grep -oE '^#?[A-Z_]+=' .env.example.new | sort -u) <(grep -oE '^#?[A-Z_]+=' .env | sort -u) | grep '^<'
                                                                 # settings that are new in this release
   mv compose.yaml.new compose.yaml
   ```

   If `diff` shows more than the image line, your copy of `compose.yaml` had local edits; move them
   into `compose.override.yaml` now. `.env` is never replaced; copy a new setting across only if you
   want it.
4. **Pull and start:**

   ```sh
   docker compose pull
   docker compose up -d
   docker compose logs --tail 50 accession
   ```

5. With `AUTO_MIGRATE=true` (default) the app snapshots the database
   (`/backups/pre-migration-<revision>-<time>.sqlite3`) and migrates on start. That snapshot keeps
   the agent token secrets, so a rollback to it needs no token rotation; but restoring it brings
   back any token you revoked after it was taken, so revoke it again (section 6, "Restore").
   With `AUTO_MIGRATE=false`, `/readyz` stays 503 until you stop the app, migrate and start it
   again (`migrate` refuses, exit `75`, while the app is running):

   ```sh
   docker compose stop accession
   docker compose run --rm accession accession-admin migrate
   docker compose start accession
   ```

6. **Verify:** `~/accession/accession status` (or `docker compose ps`) shows it running and
   healthy, `curl -fsS http://127.0.0.1:8080/readyz` returns 200, and
   `curl -fsS http://127.0.0.1:8080/api/v1/version` shows the new `app_version` (use your
   `ACCESSION_HTTP_PORT` if it is not 8080). Open the app and a Work with photos. Agents using the
   HTTP `/mcp` endpoint need nothing; an agent that runs `accessionctl mcp` (stdio) should be
   upgraded to the same tag (section 2a) and its tool allowlist re-checked against Settings →
   Agents (new releases can add tools).

**A failed migration is safe.** The whole upgrade runs in one transaction, so a migration that
fails leaves the database exactly as it was. The app stays up but **not ready** (`/readyz` and
every write answer `503 SCHEMA_NOT_READY`), and the log says why. Reads keep working. The old image
still runs on that untouched database: put the previous `compose.yaml` back
(`mv compose.yaml.before-$NEW compose.yaml`; after the helper, `compose.yaml.before-<old version>`)
and `docker compose up -d` (the helper's `rollback` does this for you). The M8-04 rehearsal tests
exactly this (api-contract §15.5).

**Rollback after a successful upgrade.** A schema downgrade is not supported. To go back, put the
previous image tag back and restore the pre-upgrade archive **without migrating** (section 6,
"Restore"). After a helper `update`, `~/accession/accession rollback` runs exactly this. By hand:

```sh
docker compose stop accession
mv compose.yaml.before-$NEW compose.yaml                   # the previous tag (helper: compose.yaml.before-<old version>)
docker compose run --rm accession accession-admin restore /backups/accession-backup-<time>-<id>.zip --force --no-migrate
docker compose up -d
```

Everything written after that backup is lost, so take the backup immediately before the upgrade. A
restore also leaves every **agent token** without a working secret: rotate each one afterwards
(section 6, "Accounts, sessions and tokens after a restore").

## 6. Backup, restore and export

Accession writes **full backup archives**: one zip per backup holding a consistent database
snapshot, every photo the catalog references, a `manifest.json` with a SHA-256 for every file,
and a JSON plus CSV export of the same data (api-contract §15.3). Archives are written atomically
to `/backups` (`BACKUP_DIR`) and named `accession-backup-<YYYYMMDDTHHMMSSZ>-<id>.zip`. If
`/backups` is not mounted or not writable, they go to `/data/backups` and Settings warns.

**What is not in an archive:** `/data/secrets/`, the automatic HTTPS certificate and key
(`/data/tls/`, left alone by a restore too), photos staged for AI analysis, temporary files,
sessions, and the agent tokens' secret hashes (section "Accounts, sessions and tokens" below).
**What is in it:** password hashes and personal reading and viewing history. Treat an archive as
being as private as the data directory: it is written `0600`, and off-host copies should be encrypted.

**Record each archive's SHA-256 off the host.** The checksums inside an archive detect damage
(a bad disk, a truncated copy), not tampering: anyone who can write `/backups` can change an
archive and its manifest together. `accession-admin backup` prints the whole file's SHA-256, and
Settings → Backups shows it with a **Copy** button. Keep it somewhere the backup location's users
cannot write (a password manager entry, a note on another machine), and restore with
`--expect-sha256 <that hash>` (section "Restore"). This matters most when `/backups` is a shared
or writable NAS folder.

### Backups on demand

- **Settings → Backups → Back up now** (admins). The page shows the last backup, its size, time
  and SHA-256, any failure, the destination, the schedule and the archives present.
- **CLI**, safe while the app runs: `~/accession/accession backup`, or in the install directory:

  ```sh
  docker compose exec accession accession-admin backup            # writes one archive, prints a summary
  docker compose exec accession accession-admin backup --dry-run  # size estimate and what retention would prune
  docker compose exec accession accession-admin backup --keep before-move   # a kept archive (below)
  docker compose exec accession accession-admin backup --list-kept          # kept archives, size and date
  docker compose exec accession accession-admin backup --mark-kept NAME.zip --keep KIND
  ```

  A **kept archive** (`accession-backup-…-kept-KIND.zip`, KIND like `pre-update`: lowercase
  letters, digits and `-`) is never counted or pruned by retention, and writing one prunes nothing;
  it stays until you delete it. `--mark-kept` keeps an existing archive of this instance (a rename
  next to it; another instance's archive in a shared backup directory is refused). `--mark-kept`
  and `--list-kept` work without the database (`--json` for a machine-readable answer). The
  installer's helper keeps its rollback points this way and lists them in `accession status`.

  **Kept archives are full copies of the catalog, every photo included, and nothing ever
  removes them**: retention does not count or prune them, and **Settings → Backups does not show
  them**, so they can quietly fill the backup disk. List them, with their sizes, and delete the
  ones you no longer need:

  ```sh
  docker compose exec accession accession-admin backup --list-kept   # name, kind, date, size
  docker compose run --rm --no-deps --entrypoint sh accession -c 'rm "/backups/$1"' sh accession-backup-<time>-<id>-kept-<kind>.zip
  ```

  (On an install made by the installer, `accession status` lists them too, and `/backups` is
  `~/accession/backups` on the host.) Keep the newest one from before an update until you are
  sure you will not roll back.

- **API:** `POST /api/v1/admin/backups` (admin; `?dry_run=true` for the plan), then poll the
  returned job. `GET /api/v1/admin/backups` gives the status.

While the snapshot is taken (usually well under a second), a new write never waits: it gets an
immediate `503 MAINTENANCE_IN_PROGRESS` with `Retry-After`, and nothing is stored. (Writes that
were already running finish first; the backup waits for them.) Reads continue. The web app
retries such a change once by itself after `Retry-After`; `accessionctl` and other API clients
show the message, so retry the write after a few seconds (the same `Idempotency-Key` never
duplicates it).

### Schedule and retention

| Variable | Default | Meaning |
|---|---|---|
| `BACKUP_SCHEDULE` | `daily` | `off`, `hourly`, `daily` or `weekly`. A backup is queued once the newest backup (of any kind, manual included) is that old. Runs in the background job worker (`JOBS_ENABLED=true`). |
| `BACKUP_RETENTION` | `7` | Archives to keep (1–1000). After each backup, older archives beyond this count are deleted. |

Both are environment settings, shown read-only in Settings. **Retention deletes only this
instance's archives:** a file is removed only if its name matches `accession-backup-*.zip` and its
manifest confirms that this installation (its `/data/instance-id`) wrote it under that name.
Anything else in `/backups` is never touched, including your own copies, renamed archives,
archives of another Accession instance sharing the folder (a restore drill, a second household)
and pre-migration snapshots. That makes a shared NAS folder safe to use. Pre-migration and
`snapshot` files are never pruned automatically; delete them yourself when you no longer need them.

Two kinds of archive are therefore never pruned and need deleting by hand when you no longer want
them: archives written **before instance ids existed** (their manifest has no `instance_id`; they
are treated as not this instance's), and archives of an installation whose `/data` was replaced
(a new host, or a new empty `data/` after a disaster gets a new instance id). Keep
`/data/instance-id` when you move `/data` to a new disk, so the old archives stay this instance's.

**A damaged `/data/instance-id` never stops a backup.** If the file is corrupt or unreadable (the
wrong owner or mode, a disk fault), the backup is still written and verified, but without an
`instance_id`, and retention pruning is **skipped for that run**: Settings shows `BACKUP_PRUNE_FAILED`
with the reason, `accession-admin backup` prints it as a warning, `backup --dry-run` (and the
dry-run API) reports it as a warning, and `accession-admin doctor` prints an `instance_id` line that
names the file. An archive without an id is never pruned, so nothing is lost, but the archives pile up
until you fix it. To fix it, stop the app, then either repair the file's owner and mode (the
container user, `0600`) or **delete it**; the next backup makes a new id. `data/` is private to the
container's user, so do either inside the container, for example
`docker compose run --rm --no-deps --entrypoint sh accession -c 'rm /data/instance-id'`. Delete it only if no
other Accession instance shares `/backups`: the archives the old id wrote are then no longer this
instance's, so they are no longer pruned automatically (delete them by hand when you no longer
want them). Archives written while the file was damaged carry no id and are treated the same way.

A backup that fails gets up to three attempts in all. If the last one fails, Settings shows the error and
the next scheduled run tries again. A full destination disk fails the backup with the
`disk_full` reason and leaves no partial archive under the final name.

### Off-host copies

A backup on the same disk as `/data` does not survive that disk (Settings warns
`BACKUP_SHARES_DATA_DISK`). Do one of the following:

- **Mount `/backups` on a NAS** or a second disk (an NFS or SMB mount is fine for `/backups`, never
  for `/data`).
- **Copy archives off the host** after each backup, for example with a nightly cron entry on the host:

  ```sh
  rsync -a --ignore-existing ~/accession/backups/accession-backup-*.zip nas:/volume1/accession/
  ```

  Encrypt the copy if it leaves your network (`restic`, `borg` or `age` all work; the archive is a
  plain zip).

### Restore

Restore replaces the catalog with the archive's content. Run it with the app **stopped**: a
restore refuses to run while a server uses the catalog, and a server refuses to start during a
restore (both say "another Accession server or a restore is using the catalog" and exit `75`;
section 8, "One server per catalog").

```sh
# 1. Check the archive without touching anything; SHA is the hash you recorded at backup time
SHA=<the 64-digit SHA-256 recorded when the backup was made>
docker compose run --rm accession accession-admin restore /backups/accession-backup-<time>-<id>.zip --verify-only --expect-sha256 "$SHA"

# 2. Optional: a last backup of the current state, in case you want it back
docker compose exec accession accession-admin backup

# 3. Stop, restore, start
docker compose stop accession
docker compose run --rm accession accession-admin restore /backups/accession-backup-<time>-<id>.zip --force --expect-sha256 "$SHA"
docker compose up -d
```

`--expect-sha256` refuses, before anything changes, a file whose SHA-256 is not the one you
recorded: a replaced or tampered archive. Without it the restore still verifies every member
against the manifest, which catches damage but not a deliberate change.

`--force` is required when a catalog already exists. Restore verifies every checksum before it
changes anything. It then extracts into a staging directory and, still there, checks the
database, migrates an older archive to the current schema (`--no-migrate` keeps the archive's
schema, for a rollback), rebuilds the search index and checks every photo. Only then does it swap
the database and photos in, by renaming them (milliseconds), and delete the old ones. If a rename
fails, the old ones are put back and nothing has changed; if even that fails, the error names the
`/data/.restore-previous-<id>/` directory that holds them. Photos the archive itself records as
missing or damaged (the backup found them so) are reported as warnings: the restore is complete.

**Exit status** (the installer and scripts rely on it):

| Status | Meaning |
|---|---|
| `0` | The restore completed (warnings, if any, are the archive's own recorded problems). |
| `75` | A server or another restore is using the catalog. Nothing changed (`code: catalog_in_use` in `--json`). |
| `76` | Refused, nothing changed (`code` in `--json`): the archive cannot be read or fails verification, or `--expect-sha256` does not match (`archive_invalid`); its schema is newer than this version (`schema_unknown`); a catalog exists and `--force` was not given (`catalog_exists`); another restore did not finish and `--force` was not given (`restore_unfinished`); a bad argument (`bad_argument`), the same `--op` with another archive (`op_mismatch`); not enough space (`disk_full`); `/data` cannot be prepared or the journal cannot be written (`cannot_prepare`); a migration or check of the staged catalog failed (`migration_failed`, `check_failed`); a rename failed and everything was put back (`rolled_back`); Ctrl-C, `docker stop` or a closed terminal before the replacement began: it cleans up and stops (`cancelled`). |
| `77` | The restore started replacing the catalog and did not finish (`code: incomplete`): it was killed (`kill -9`, `docker kill`, a crashed host) or the power failed; or a rename failed and putting everything back failed too; or the restored catalog is in place but the journal could not be marked completed (or the restore journal says `started` and could not be put back). Ctrl-C during the replacement is not one of these: it waits until the restore has completed, then exits `0`. The app will not start until a restore completes: run the same restore again, or restore another backup. |
| other | Unknown: ask `accession-admin restore --status`. |

`--json` prints one JSON object on stdout (human text goes to stderr): `result` (`completed`,
`refused` or `incomplete`), `touched`, `archive`, `op`, `warnings` (plain strings), `code` and
`reason` (for refused and incomplete), the archive's and this version's schema facts, and on
success the full report, with `kept_aside` and `kept_aside_lines` (below, "If a restore is
interrupted"). `--verify-only` exits `0` when the archive verifies (`schema_known` says
whether this version could restore it) and `76` when it does not. The JSON layout (two-space
indent, sorted keys, one key a line, UTF-8) is fixed: scripts may read it line by line
(docs/api-contract.md §15.4).

**The restore journal** (`/data/locks/restore-journal.json`) records the last restore: `started`
is written just before the first rename, `completed` once the new catalog is safely in place.
`accession-admin restore --status [--json]` prints it (`none`, `started` or `completed`, with the
archive, times and warnings); it takes no lock and needs no database, so it works while the app
runs. While it says `started`, the app refuses to start (one line, exit `77`, after the same
5-second pause as "One server per catalog"), and so does every `accession-admin` command that
would open the half-restored catalog (exit `76`, the same line; `--json`: `code:
restore_unfinished`): `backup` (all but `--list-kept`), `migrate`, `restore-snapshot`,
`snapshot`, `export`, `reindex`, `create-admin`, `reset-password`, `set-base-url`, `hosts`,
`tokens` and `mcp`. `restore` (the way out), `restore --status` and `doctor` still run (and
`qr` and `clients`, which need no catalog).

**A journal that cannot be read** is not taken for a restore that was cut off, but the app still
refuses to start (`77`) and to back up (`76`), because it cannot tell. `restore --status --json`
says `readable: false` and why (`unreadable`), and what kind of problem it is
(`unreadable_kind`); `state` stays `started` for older readers. Every message for it begins
"cannot read the restore journal …" and says what to do for that kind:

- `permission`: the file, or `/data/locks/` itself, cannot be opened (its owner or mode changed).
  Give the data directory back to the container's user (for `data/`, `sudo chown -R PUID:PGID
  data`; for a Docker volume, the one-time `chown` of section 2, step 1a), then check with
  `docker compose run --rm --no-deps accession accession-admin restore --status` (from the
  compose directory; every admin command the messages give is in this form, runnable as
  printed): once the journal can be read, it says whether a restore was
  cut off. With no `.restore-previous-*` folder in `/data` it is not a sign of one. Until then
  nothing can use the catalog; a restore cannot take its lock either, and says it is a permission
  problem.
- `damaged` (it opens but is not a journal, an empty file included) or `obstructed` (a directory
  or something else where the file belongs; or `/data/locks` itself is a file): with no
  `.restore-previous-*` folder in `/data`, a restore was probably not in progress, and the
  message gives the command that removes what is in the way; with one, a restore may have been
  cut off, so leave both.

With a `.restore-previous-*` folder there, `doctor` says the journal's line once and, for each
folder, the way forward in order: for `permission`, fixing the ownership (the `chown` is in the
journal's line, said there once) and `restore --status` again first; if the journal still cannot
be read, the command that copies the folder into `backups/` (below); for `obstructed`, the
command that removes what is in the journal's way; then the restore of a backup by hand (`docker
compose run --rm accession accession-admin restore /backups/NAME --force`, with the app stopped;
NAME is one of the archives `docker compose run --rm --no-deps --entrypoint sh accession -c 'ls
/backups'` lists, which every message naming `/backups/NAME` also says). That restore is a
takeover (below): it keeps the catalog in place, and every set-aside one, as
`/data/.restore-kept-<id>`, and deletes neither. The restore's own refusals say the same (a
`locks` that is a file, or a journal path that is a directory, is named with the `rm` that
removes it), and following either, as printed, loses no original file. Scratch directories an earlier restore left (`.restore-<id>`) are not named
by a journal it cannot read: once the restore completes, `doctor` gives the command that deletes
them.

No admin command prints a traceback for a permission or database problem under `/data`: one
`error:` line, exit `1`, and `doctor` turns it into one `FAIL` line for the check that met it.
For a permission problem (or a database SQLite may not open or write) the line names the path
and the `chown` that fixes it; for a damaged database ("database disk image is malformed", "file
is not a database") it says so, that the `chown` does not help, and to restore a backup (below);
any other database error is printed as it is. `--op TOKEN` (letters, digits, `. _ : -`)
labels a restore: the same restore with the same TOKEN after it completed does nothing and exits
`0` (`already_completed: true`; the same archive is recognised by its SHA-256, wherever it is now),
and after it was cut off it simply runs again (no `--force` needed). The same TOKEN with another
archive is refused (`op_mismatch`), after it completed and while it is unfinished alike. Another
restore (another
TOKEN, or none) over one that did not finish needs `--force`: without it, it is refused
(`restore_unfinished`, naming the unfinished one). With `--force` it **takes over**, and never
deletes the catalog from before the interrupted restore: it leaves it as
`/data/.restore-kept-<id>` (below).
`backup --keep KIND --op TOKEN` likewise makes at most one kept archive per KIND and TOKEN (a
second call returns the first, `existing: true`).

The restore reads the archive **once**: after the cheap checks (a running app, an existing
catalog without `--force`, free space: all refused before anything is copied) it copies the archive
into `/data/.restore-<id>/archive.zip` (mode `0600`) while computing the SHA-256, and verifies and
extracts only that copy, so a file changed in place after it was hashed cannot be restored. The
directory holds a lock while the command runs, so a running restore (or `--verify-only`) is never
reported as a leftover. The copy is removed when the command ends, also on Ctrl-C.

**Ctrl-C, `docker stop`, a closed terminal** (SIGINT, SIGTERM, SIGHUP): before the restore
begins replacing the catalog, it stops at once, removes its copy and exits `76` (`cancelled`,
nothing changed), even in the first second while the command is still loading. Once it has
begun, the signal waits: the restore completes and exits `0` (`--json` says which signal came,
`interrupted`). Only a kill (`kill -9`, `docker kill`) or a power cut can leave it unfinished.

**Free space in `/data`**: a restore needs about the copy plus the extracted catalog (the
archive's size, plus the size of the database and photos inside it, plus 64 MiB). `--verify-only`
needs only the copy, but because you may run it while the app is up, it refuses unless at least
256 MiB plus 5% of the space free beforehand would remain afterwards. A full volume stops the
command with `disk_full` and nothing changed; one that fills up during the restore also reports
`disk_full` and the previous catalog is left as it was.

**If a restore is interrupted** (a crash, a power cut, a killed container, or a rollback that
failed) after it began replacing the catalog, the restore journal still says `started`: the app
refuses to start (exit `77`, in a restart loop that `docker compose stop` ends at once) and says
so in one line. **The way out is the journal's: run the same restore again, or restore another
backup**; with the installer's helper, `accession rollback --finish` or `--undo` (after an
update), or `accession restore NAME`; by hand, with the app stopped,
`docker compose run --rm accession accession-admin restore /backups/NAME --force`. A restore that
completes also removes the scratch directories the interrupted ones left. Until then:

- **Do not delete `/data/.restore-previous-<id>/`, and do not move anything back by hand.** It
  holds the catalog as it was before that restore (all of it, or the part already moved aside),
  and putting it back by hand leaves the journal saying `started`, so the app still refuses.
  What happens to it depends on the way out:
  - **The same restore again** (the same `--op` and the same archive: the helper's `rollback
    --finish`, `restore --finish`) finishes that restore, and deletes the folder, as a completed
    restore deletes the catalog it replaced (the helper kept a safety copy first). A restore
    that was run without `--op` has no "same restore": running it again is a takeover, as
    below.
  - **Another backup** (another `--op`, or none: a restore by hand, the helper's `rollback
    --undo` or `restore NAME`) takes over, and **never deletes it**: once it completes, the
    folder is left as `/data/.restore-kept-<id>/`, and so is every catalog set aside by a chain
    of restores cut off one after another (each takeover carries the earlier ones forward in
    the journal), the one this restore sets aside itself, and every one set aside by a
    continuation of it (the takeover's own `--op` again, after it too was cut off).

  To keep a copy of it anyway, copy it into `backups/` (next to `compose.yaml`): run this from
  the compose directory, with the name `doctor` printed. It runs inside the container as its
  user, so it reaches `/data` whether it is a folder (`data/`) or a Docker volume (Docker
  Desktop), and it changes nothing in `/data`; run a second time it refuses (the copy is already
  there) rather than put a second copy inside the first:

  ```sh
  docker compose run --rm --no-deps --entrypoint sh accession -c 'mkdir -m 700 /backups/catalog-before-restore-<id> && cp -a /data/.restore-previous-<id>/. /backups/catalog-before-restore-<id>/'
  ```
- App start-up and `accession-admin doctor` (a `restore_journal` FAIL line with the way out,
  said once, and a `restore_leftover` one for each directory) print exactly this and nothing
  else: that copy command is the only one, there is none to move or delete files, and the
  catalog is not checked
  (`migrate` and the other commands that would open it refuse, so none of them makes an empty
  catalog inside the part-restored one).
- A `/data/.restore-done-<id>/` while the journal says `started` holds what a restore replaced,
  moved there to be deleted; the restore was killed just before it recorded that it completed.
  The journal's message says so (instead of naming a `.restore-previous-<id>` that is gone), and
  `doctor` lists it: leave it, a restore that completes deletes it.

**A catalog kept by a takeover** (`/data/.restore-kept-<id>/`) holds what a restore set aside
and no restore deleted. Its line says which: the catalog as it was before a restore (named by its
archive, its `--op` or "a restore run by hand", and when it began), what a restore that did not
finish had left in place (part of its result, part of the catalog before it, or both), what was
in place while the journal could not be read, what was in place while a set-aside catalog was
there with no unfinished restore recorded, or, for a folder the journal does not record (kept
by an older version, or while the journal could not be read), exactly that. It may be another
version's catalog (a rollback's newer one, say). Nothing uses it and no restore deletes it. The
restore that kept it lists it (`--json`: `kept_aside`, one object each with `path`, `holds`
(`full`, `db_only`, `images_only`, `empty` or `unknown`), `schema_revision`, `schema_known`,
`origin` (`catalog_before_restore`, `left_by_unfinished_restore`,
`in_place_unreadable_journal`, `in_place_unrecorded_restore` or `unknown`), `set_aside_by_op`, `set_aside_by_archive` and
`set_aside_at`; and `kept_aside_lines`, one line each; the text output: one `kept:` line each),
and so do `restore --status` and every later restore. `doctor` shows each as a `restore_kept`
**warning** (not a failure) saying what it is, that nothing uses it, and the command that deletes
it once you no longer want it:

```sh
docker compose run --rm --no-deps --entrypoint sh accession -c 'cd /data && rm -rf .restore-kept-<id>'
```

It never offers to put it back: it may be a newer version's catalog, which this version cannot
open.

An image older than this change, continuing a takeover begun by a newer one, does not know about
kept folders: it follows its own rules (it may clear away a set-aside folder this version would
keep, and the next restore no longer knows what a kept folder was). The installer's helper runs
the installed image, except `accession rollback`, which runs the previous one: so this matters
when a takeover is continued after rolling back to an image from before this change, or when you
run an older image yourself.

When the journal says `none` or `completed`, a `.restore-*` directory is only left over: by a
version from before the journal, by a restore whose journal was removed, or when a completed
restore could not clear something away (it says so in its warnings). A completed restore never
leaves a `.restore-previous-*` of its own, so a restore that begins with one there and no
unfinished restore recorded is a takeover: it keeps that folder, and the catalog in place, as
`/data/.restore-kept-<id>/` and deletes neither. Then app start-up (a log
warning) and `accession-admin doctor` (a `FAIL` line for a set-aside catalog, so the exit status
is `1`) report each one, and print the exact commands for what it actually holds, one per line:

- `/data/.restore-previous-<id>/` holds a catalog (or part of one) that a restore set aside. It
  is **never deleted automatically**. The commands run the file moves *inside the container*, as
  its user, in `/data` (`docker compose run --rm --no-deps --entrypoint sh`; the read-only root
  file system and the compose `user:` apply as usual), so they work whoever owns `data/` on the
  host. (The installer makes that you; on a hand-made install it may be another user with mode
  `0700`, and then **you cannot `cd` into it or glob in it as yourself**.) When `/data/db` holds a
  catalog, choose: **keep the catalog in place** (start the app, check it with `doctor` and by
  signing in, then delete the set-aside one):

  ```sh
  PREV=".restore-previous-<id>"                      # the directory name doctor printed
  (
    cd ~/accession || exit 1                         # the compose directory
    docker compose run --rm --no-deps --entrypoint sh accession -c 'set -e; cd /data || exit 1; rm -rf "$1"' sh "$PREV"
  )
  ```

  or **put the set-aside one back** (the files in place are kept in `/data/.restore-undone`).
  This is the case where `doctor` shows both `catalog.sqlite3` and `images` in the directory; any
  failed step stops the block, and nothing runs outside `/data` or outside the compose directory.
  When `/data/db` holds no catalog, `doctor` offers only putting it back (keeping "the catalog
  in place" would leave none), with its own commands: this block expects a catalog in place:

  ```sh
  PREV=".restore-previous-<id>"                      # the directory name doctor printed
  (
    set -e
    cd ~/accession || exit 1                         # the compose directory
    docker compose stop accession
    docker compose run --rm --no-deps --entrypoint sh accession -c '
      set -e
      cd /data || exit 1
      mkdir -m 700 .restore-undone
      mv db/catalog.sqlite3* images .restore-undone/   # the restored catalog, kept aside
      mv "$1"/catalog.sqlite3* db/
      mv "$1"/images images
      rmdir "$1"
    ' sh "$PREV"
    docker compose up -d
    docker compose exec accession accession-admin doctor
  )
  ```

  `doctor` prints a shorter list when the directory does not hold both:

  - **Only `images`** (a rollback that already put the original database back): the commands set
    the restored `images` aside and move only the originals back; they never touch `db/`. Do not
    use the block above for this: it would move the original database out of the way and fail.
  - **Empty**: nothing is left to recover. `doctor` warns (not fails); remove it with
    `docker compose run --rm --no-deps --entrypoint sh accession -c 'cd /data && rmdir "$1"' sh "$PREV"`.

  `doctor`'s list is built from what the directory actually holds. (A rollback that failed,
  exit `77`, leaves the journal `started`: its way out applies, above, not these commands.)
  Delete `/data/.restore-undone` (the same way, `rm -rf`) when you are sure.
- `/data/.restore-<id>/` and `/data/.restore-new-<id>/` (no `previous`) are scratch space, the
  archive copy and extracted files (`new`: one a kill caught while it was being made). A
  restore that is running holds a lock inside it and is never reported, at start-up or by
  `doctor`; one whose lock nobody holds any more (the restore was killed) is reported at once,
  and one without a lock file (a version before it, or one just being made) once it is an hour
  old. `doctor` warns about each.
- `/data/.restore-done-<id>/` holds what a completed restore replaced, left by a restore killed
  while it deleted it: nothing in it is needed. `doctor` warns, with the `rm -rf` command; the
  next restore that completes deletes it anyway. With no restore
  running, delete it the same way (`... -c 'cd /data && rm -rf "$1"' sh .restore-<id>`). `doctor`
  has no fix mode, so it never deletes anything.

**Accounts, sessions and tokens after a restore** (api-contract §15 B9):

- **Accounts** come back with the passwords they had when the backup was taken.
- **Sessions** do not come back, so everyone signs in again.
- **Agent tokens** come back with their names, scopes and grants, but **without a working
  secret**. The restore report lists how many tokens need it. Rotate every one (or revoke it),
  then put the new secret in the agent's configuration:

  ```sh
  docker compose exec accession accession-admin tokens list
  docker compose exec -T accession accession-admin tokens rotate malcador --json \
    | jq -r .token | install -m 0600 /dev/stdin ~/.config/accession/token
  docker compose exec accession accession-admin tokens revoke <name-you-no-longer-use>
  ```

  The same works in Settings → Agents (or `POST /api/v1/agent-tokens/{id}/rotate`).
- **Provider keys and the AI key** are environment settings, so they come from `.env`, not from
  the archive.

The older `accession-admin restore-snapshot FILE` still restores a bare database snapshot
(`accession-admin snapshot --out FILE`, or a pre-migration snapshot), without photos. **A snapshot
is not an archive for tokens:** it keeps the agent token secrets, so it brings every token back
as it was when the snapshot was taken. A token you revoked since then works again, and one you
rotated since then is back to its old secret. `restore-snapshot` prints the snapshot's time and
this reminder: revoke or rotate those tokens again (`accession-admin tokens list`). It exits `75`
next to a running app (like `restore`), `76` when it is refused with nothing changed (an existing
database without `--force`, a snapshot that fails its checks), and `0` when done. It reads the
restore journal (while it says `started` it refuses, `76` `restore_unfinished`, before and again
after taking the catalog lock) but never writes it: replacing the database from a snapshot is not
a restore that the journal records.

### Test a restore on a scratch instance

A backup you have never restored is a hope, not a backup. Restore an archive into a second,
throwaway install now and then. The drill has its own data **and its own backups directory**: the
live `~/accession/backups` is never mounted into it, so nothing the drill does can write to,
or prune, the live archives. These steps assume the installer's layout (`~/accession`, owned by
you); on a hand-made install use your own directory.

1. **Make the drill's directories and configuration, before any `run` or `up`.** Its `.env` is the
   live one without the public address (`BASE_URL`, `TRUSTED_PROXIES`), the listening port and TLS
   files (`PORT`, `TLS_*`), the AI settings (`AI_*`), every `BACKUP_*` line, and what the installer
   wrote for the live install (`COMPOSE_PROJECT_NAME`, the `ACCESSION_*` bind address, ports and
   Tailscale lines, `HTTPS_HOSTS`), with the background jobs, the schedule and MCP switched off,
   and `BACKUP_DIR` pointing at the drill's own `./backups` mount. The release rehearsal's drill
   ([guides/release-verification.md](guides/release-verification.md) 7.3) strips the same list.
   Its `compose.yaml` is the live one unchanged; the last lines of its `.env` give it its own
   project name (so its own container, `accession-drill`) and its own loopback ports. `PUID` and
   `PGID` carry over, so the container runs as you. Do not copy `compose.override.yaml` (it may
   mount the live NAS share at `/backups`).

   ```sh
   mkdir -p ~/accession-drill/backups && mkdir -m 0700 ~/accession-drill/data
   cd ~/accession-drill
   install -m 0600 /dev/null .env
   grep -vE '^(BASE_URL=|TRUSTED_PROXIES=|PORT=|TLS_|BACKUP_|AI_|MCP_ENABLED=|JOBS_ENABLED=|COMPOSE_PROJECT_NAME=|ACCESSION_|HTTPS_HOSTS=)' ~/accession/.env >> .env
   printf '%s\n' JOBS_ENABLED=false BACKUP_SCHEDULE=off BACKUP_DIR=/backups MCP_ENABLED=false >> .env
   printf '%s\n' COMPOSE_PROJECT_NAME=accession-drill ACCESSION_BIND=127.0.0.1 ACCESSION_HTTP_PORT=8081 ACCESSION_HTTPS_PORT=8444 >> .env
   cp ~/accession/compose.yaml compose.yaml
   docker compose config | grep -E 'container_name|published|/backups'   # accession-drill, 8081, 8444, ./backups
   grep -E '^(JOBS_ENABLED|BACKUP_SCHEDULE|BACKUP_DIR|MCP_ENABLED)=' .env
   ```

2. **Copy the one archive you want to test** into the drill's backups directory (a copy, so the
   live archives stay out of the drill), then restore and start:

   ```sh
   install -m 0600 ~/accession/backups/accession-backup-<time>-<id>.zip backups/
   SHA=<the SHA-256 recorded when the backup was made>
   docker compose run --rm accession accession-admin restore /backups/accession-backup-<time>-<id>.zip --expect-sha256 "$SHA" --json
   docker compose up -d
   curl -fs --retry 60 --retry-delay 1 --retry-all-errors http://127.0.0.1:8081/readyz || echo "not ready after a minute: see docker compose logs accession"
   ```

   If you would rather not copy a large archive, mount the live directory **read-only** instead:
   put `- ~/accession/backups:/live-backups:ro` under `volumes:` in the drill's `compose.yaml`
   and restore `/live-backups/accession-backup-<time>-<id>.zip`. Never mount it read-write.

Sign in on `http://127.0.0.1:8081` (an SSH tunnel works from a laptop), search for a title, and
open a photo. Then remove the drill instance:

```sh
cd ~/accession-drill && docker compose down
rm -rf ~/accession-drill
```

**Why retention cannot reach across instances anyway.** Each installation has its own id in
`/data/instance-id`, made at its first backup and written into every archive's manifest
(`instance_id`). A restore never copies it (it replaces only the database and `images/`), so a
drill restored from the live archive has a different id, and retention only ever prunes archives
whose manifest carries the instance's own id. In particular, the live archive you copied into the
drill's `backups/` **always stays there**: its manifest carries the live instance's id, so the
drill's retention never prunes it, whatever `BACKUP_RETENTION` the drill has. This is a safety
net, not a reason to share the directory: keep the drill's backups separate as above.

### Export

An export is the readable copy of the catalog for people and other tools: JSON, or a zip of CSV
files, one per table. It has no photos and no secrets (password hashes, token hashes and sessions
are excluded; users appear by name and role only).

- **Settings → Backups → Download export** (admins), or `GET /api/v1/export?format=json|csv`.
- **CLI:** `docker compose exec accession accession-admin export --format csv --out /backups/catalog.csv.zip`.

Every backup archive also contains both exports (`export/`), so an archive can be read without
Accession. There is no import in this version (api-contract §15 B11).

### Disaster recovery runbook

Pick the row that matches what happened. Every recovery starts from an archive, so the three
habits that make it work are the schedule (section "Schedule and retention"), an off-host copy
(section "Off-host copies") and one restore drill you have actually done.

| What happened | Recovery |
|---|---|
| A bad edit or a deleted record you want back | Restore the newest archive from before it into a **scratch instance** ("Test a restore on a scratch instance"), find the record there, re-enter it in the live instance. Do not restore over the live catalog for one record. The export (CSV or JSON, inside every archive) is the readable way to look. |
| The container will not start after an upgrade | Section 5: a failed migration leaves the database untouched, so put the previous `compose.yaml` back. Otherwise restore the pre-upgrade archive with `--no-migrate`. |
| The database is corrupt or `/data` is gone, host still fine | Install directory and `.env` are intact. `docker compose stop accession`, restore the newest archive into an empty `data/` (steps below), start, rotate agent tokens. |
| The disk or the whole host is lost | Install the same release on a new host (the installer with `--version`, or section 2 by hand; bring your saved `.env` if you have it), copy the newest archive onto it, stop the app, `restore` (with `--force` if the new install has already started and made an empty catalog), start. Re-do HTTPS (section 3) and set the same base URL (`accession-admin set-base-url`). Rotate every agent token and put the new secrets in the agents' configuration. People sign in with their old passwords. |
| You lost your only copy of `.env` | Everything in it is configuration, not data: run the installer again in the same directory (it writes a new `.env` and keeps `data/`), or recreate it from `.env.example`. Provider and AI keys are issued by those services, so re-enter them. |
| An archive will not verify (`restore --verify-only` reports a checksum or manifest problem) | Do not restore it. Try the next older archive; keep your off-host copies for this reason. If the copy was damaged in transit, compare its SHA-256 with the one `accession-admin backup` printed (`--verify-only --expect-sha256 <hex>` does both checks). |
| `--expect-sha256` refuses an archive that otherwise verifies | The file is not the one you recorded: it was replaced or changed after the backup. | Do not restore it. Use an off-host copy whose hash matches, and find out who can write `/backups`. |

Restore onto an empty directory:

```sh
cd ~/accession
docker compose stop accession
mkdir -m 0700 data                                            # empty, owned by you, the PUID in .env (move a bad data/ aside first)
cp /path/to/accession-backup-<time>-<id>.zip backups/
SHA=<the SHA-256 recorded when the backup was made>
docker compose run --rm accession accession-admin restore /backups/accession-backup-<time>-<id>.zip --expect-sha256 "$SHA" --json
docker compose up -d
curl -fs --retry 60 --retry-delay 1 --retry-all-errors http://127.0.0.1:8080/readyz || echo "not ready after a minute: see docker compose logs accession"
```

Afterwards check the restore report (`integrity_check: ok`, `counts_match_manifest: true`,
`image_problems: []`), open a photo, and rotate the tokens it lists in `agent_tokens_to_rotate`.

**Locked out.** `accession-admin reset-password <username>` sets a new password for any user
from the host, so a sole administrator who lost theirs recovers without a restore (section 8,
"Lost the admin password"). Keeping **two** administrator accounts and a password manager is
still the better habit.

### Never

Never `cp` a live SQLite file (it ignores the `-wal` sidecar), and never delete the Docker volume
or `~/accession/data` without a verified, off-host archive.

## 7. Configuration reference

All variables are optional and unprefixed (ADR-0010). A variable that is set overrides the UI
setting, which then shows as read-only (env-locked), so `.env.example` ships with every line
commented out: uncomment only what you want to lock. The defaults below apply when a variable is
unset. See `.env.example` for comments.

| Variable | Default | Purpose |
|---|---|---|
| `BASE_URL` | unset (wizard asks) | Public URL for links and agent snippets. With an `https` base URL on the default port, a plain-HTTP request to the same host name on port 80 counts as HTTPS (that is how an HTTPS proxy not in `TRUSTED_PROXIES` is recognised; the two look identical to the app), so http sign-in there fails closed. Do not publish Accession's HTTP port as 80 next to an `https://host` base URL without listing the proxy in `TRUSTED_PROXIES` |
| `PORT` | `8080` | Listen port inside the container |
| `TZ` | `UTC` | Household timezone |
| `DATA_DIR` / `BACKUP_DIR` | `/data` / `/backups` | In-container paths |
| `TLS_CERT_FILE` / `TLS_KEY_FILE` | unset | Built-in HTTPS with your own certificate on `PORT` (set both; turns automatic HTTPS off; Profile 3) |
| `AUTO_HTTPS` | `true` | Also serve HTTPS on `HTTPS_PORT` with a self-signed certificate kept in `/data/tls/` (Profile 0). Off when `TLS_CERT_FILE`/`TLS_KEY_FILE` are set |
| `HTTPS_PORT` | `8443` | Container port of the automatic HTTPS listener; must differ from `PORT` |
| `HTTPS_HOSTS` | unset | Comma list of extra DNS names and IP addresses for the certificate (e.g. `nas.lan,192.168.1.20`); no ports, schemes or wildcards. Every valid entry is also an allowed address (like `ALLOWED_HOSTS`). An entry that is not a valid name or address is left out of the certificate with a warning in the log and in `doctor` (never stops start-up). Empty means none. Adding a name makes a new certificate at the next start |
| `PUBLISHED_HTTPS_PORT` | unset (`HTTPS_PORT`) | The host port mapped to `HTTPS_PORT`, used to build the secure address the app offers |
| `TRUSTED_PROXIES` | unset | Proxy IPs/CIDRs whose forwarded headers are trusted |
| `ALLOWED_HOSTS` | unset | Extra host names, merged with Settings → Other addresses and `accession-admin hosts` (private IP addresses, localhost, the base URL host and `HTTPS_HOSTS` names never need listing). Once the first account exists, any other name gets "Accession does not answer to this address" |
| `MCP_ENABLED` | `false` | Agent MCP endpoint |
| `AI_ENABLED` | `false` | Optional AI-assisted intake (§2c). Environment only, shown read-only in Settings |
| `AI_ENDPOINT` | unset | OpenAI-compatible base URL ending before `/chat/completions`, e.g. `https://api.example.com/v1` or `http://192.168.1.20:11434/v1` |
| `AI_MODEL` | unset | Model name sent with each request |
| `AI_API_KEY` / `AI_API_KEY_FILE` | unset | Bearer key, or a file holding it (read in place; set one, not both). Optional for a LAN server. Never returned by the API |
| `AI_TIMEOUT_SECONDS` | `60` | Deadline for one model request, 5–300 |
| `AI_IMAGE_TRANSFER` | `confirm` | `confirm`: a person may send one photo per explicit action; `none`: text descriptions only |
| `AI_MAX_IMAGE_BYTES` | `4194304` | Largest image sent (the 1200 px WebP variant is used when it exists), 64 KiB–15 MiB |
| `AI_RESPONSE_FORMAT` | `json_schema` | `json_schema`, or `json_object` for servers without structured outputs |
| `AI_ALLOW_PRIVATE_ENDPOINT` | `false` | Allow a LAN, Tailscale (CGNAT) or loopback model server on any port, and plain `http` to it (flagged with a warning) |
| `TMDB_API_KEY` | unset | Film/TV enrichment. Optional: an admin can instead paste the key in Settings → Metadata sources (stored in `secrets/`, no restart); when set here it wins and Settings shows it read-only (§2d) |
| `PROVIDERS_ENABLED` | unset (UI setting per provider; all off) | Comma list of metadata providers to use (`openlibrary,tmdb`), or `none`. Set, it locks the list |
| `PROVIDERS_OFFLINE` | `false` | Answer only from the provider cache; no outbound provider calls |
| `JOBS_ENABLED` | `true` | Run the in-process background job worker (enrichment, image variants) |
| `IMAGE_DECODE_CONCURRENCY` | `2` | Image decodes (uploads, cover fetches, variant jobs) run at once; each may take a few hundred MB. 1–16 |
| `REQUEST_THREADS` | `16` | Threads that run requests at once, 4–200 (`docs/concurrency.md`) |
| `OPENLIBRARY_CONTACT` | unset | Contact in the Open Library User-Agent |
| `BACKUP_SCHEDULE` | `daily` | Full backup archives: `off`, `hourly`, `daily` or `weekly` (section 6). Environment only, shown read-only in Settings |
| `BACKUP_RETENTION` | `7` | Archives kept, 1–1000; retention deletes only Accession's own archives (section 6) |
| `LOG_LEVEL` | `info` | Log verbosity |
| `AUTO_MIGRATE` | `true` | Migrate (after a snapshot) at start |

Data layout under `data/`: `db/catalog.sqlite3`, `images/originals/`, `images/variants/`,
`cache/`, `jobs/`, `secrets/` (mode 0600, never exported or backed up), `tls/` (the automatic
HTTPS certificate and its `0600` key, directory `0700`; never exported, backed up or restored),
`locks/` (the backup
maintenance gate, the instance lock, the catalog lock (section 8, "One server per catalog") and
the restore journal `restore-journal.json` (section 6, "Restore"); never backed up, never replaced
by a restore, and never deleted), `tmp/` (backup work files, removed afterwards; a crashed
backup's are swept at the next start or backup),
`instance-id` (this installation's id, made at the first backup; never backed up or restored, see
section 6 "Schedule and retention").

## 8. Troubleshooting

Run `~/accession/accession doctor` first (or, in the install directory,
`docker compose exec accession accession-admin doctor`). It checks data-directory permissions,
network/FUSE filesystems, backups sharing the data disk, the certificate, and a missing base URL.

| Symptom | Cause and fix |
|---|---|
| Container exits and restarts; log says the data directory is not writable (path, UID:GID, `chown` command) | Host dir not owned by the `user:` UID. Run the `chown` the log prints (`sudo chown -R UID:GID data backups`); check `ls -ln`. `docker compose ps` shows it as restarting/starting (never healthy), so read the log. If storage breaks while running, `/readyz` returns 503 with a storage error code. |
| Container exits (status `75`) and restarts every few seconds; it says "another Accession server or a restore is using the catalog in /data" | Two copies of Accession were pointed at the same catalog, or a restore or `migrate` is still running. See "One server per catalog" below. |
| Container exits (status `77`) and restarts every few seconds; it says "a restore into /data did not finish" | A restore was interrupted after it began replacing the catalog. Stop the app, then run the same restore again or restore another backup (section 6, "If a restore is interrupted"; the helper: `accession status` prints the ways out, `accession rollback --finish`, `--undo` or `accession restore NAME`). `accession-admin restore --status` shows what was being restored. Do not delete `/data/.restore-previous-<id>/` by hand. |
| Container exits (status `77`); it says "cannot read the restore journal …" | The journal cannot be read: usually a permission problem (`unreadable_kind: permission` in `accession-admin restore --status --json`), not a restore cut off. Do what the line says: the `chown` it prints, or, for a damaged journal with no `.restore-previous-*` folder, the command that removes it (section 6, "A journal that cannot be read"). |
| `read-only file system` errors | Something writes outside `/data`, `/backups`, `/tmp`. Report it; do not drop `read_only`. |
| Lost the setup link, or no setup code in the log | `~/accession/accession setup-link` prints the link and QR code again while setup is pending. By hand: the log rotated, so `docker compose restart accession` prints a new code while no user exists. If setup is already done, sign in instead. |
| `400 HOST_NOT_ALLOWED`, or a page saying Accession does not answer to this address | The name in the address bar is not the base URL host, not a private IP address and not in the allowlist. Open Accession at its usual address (or by its LAN IP) and add the name under Settings → Other addresses, with `docker compose exec accession accession-admin hosts add NAME`, or in `ALLOWED_HOSTS`; make the proxy preserve `Host`. `doctor` warns about a certificate name the app would refuse. Recover with `accession-admin set-base-url URL`. |
| `403 CSRF_FAILED` on login or setup | The browser's `Origin` does not match the address the app sees: a proxy rewriting `Host` (or adding its own port), or plain `http://` on the base URL's `https` name. |
| Wrong client IP, or session cookie lacks `Secure` behind a proxy | `TRUSTED_PROXIES` is not set (optional for a host proxy or Tailscale: §3 Profile 2 has the trade-off) or wrong; use the address the app sees (the bridge gateway for host proxies). |
| `other containers already use this name, this directory or its catalog`, or `Conflict. The container name … is already in use` | A second install on this computer with the same name. Nothing was changed. See "Two installs on one computer" below. |
| Camera button missing or "permission denied" on phone | Not a secure context. Use HTTPS (section 4): with Profile 0, tap **Switch to the secure address** on the Scan screen; or use photo capture. |
| Phone says "This Connection Is Not Private" / "Your connection is not private" on the `https://…:8443` address | Expected the first time (Profile 0): the certificate was made by your own Accession server. Compare the fingerprint with the log or `doctor`, then Safari **Show Details** → **visit this website**, Chrome **Advanced** → **Proceed**. |
| The warning comes back on a phone that had accepted it | The certificate was replaced: it was near expiry, `HTTPS_HOSTS` gained a name, or `/data` was replaced. `doctor` shows the current one; accept it once more. |
| No "Switch to the secure address" button, or the secure address does not load | The log has `automatic HTTPS is off: …` (port 8443 in use, or `/data/tls` not writable), host port 8443 is not published in `compose.yaml`, `AUTO_HTTPS=false`, or `TLS_CERT_FILE` is set. Publish the port (and set `PUBLISHED_HTTPS_PORT` if the host port differs), fix the cause in the warning, restart. |
| Safari: no "visit this website" link, only "Go Back" | Not expected for this certificate; note the iOS version and the exact text and report it (`docs/verification-pending.md` V-19). Meanwhile use photo capture or a Profile 1-3 certificate. |
| `/readyz` 503 after upgrade | `AUTO_MIGRATE=false` and migrations pending: stop the app, `docker compose run --rm accession accession-admin migrate`, start it (§5 step 5). |
| Pull fails with `unauthorized` / `denied` / `manifest unknown` | The image tag does not exist: check the `image:` line in `compose.yaml` against the release you downloaded it from (`grep image: compose.yaml`), and that you did not edit it. The package is public and needs no login. |
| Unhealthy but serving | Wrong `PORT` or TLS settings versus the healthcheck; `docker compose exec accession python -m accession.healthcheck`. |
| Writes by the server invisible to `accession-admin` (or the reverse), or odd SQLite locking, on macOS/Windows | Docker Desktop bind mount. Use a named volume for `/data` (section 2, step 1a). |
| Slow or corrupt DB on a NAS path | `data/` must be on local disk. Move it; restore from a snapshot if needed. |

### One server per catalog

Only one Accession server may use a catalog at a time, and never while a restore (or
`accession-admin migrate`) is running on it; two at once could damage it, for example when a
newer version updates the database under an older one. The app makes sure of this itself, with a
lock file (`/data/locks/catalog.lock`) that the computer releases on its own when the process
stops, so there is nothing to clean up by hand. If a second server is started on the same
catalog, it does not start: it prints ``Accession did not start: another Accession server or a
restore is using the catalog in /data. Stop the other one first (find it with `docker ps`), then
try again.`` and waits 5 seconds, then exits with status `75` (a container with `restart:
unless-stopped` keeps retrying, slowly, until the other one is gone). `accession-admin restore`,
`restore-snapshot` and `migrate` refuse the same way, with `error:` and the same sentence, and
exit `75` at once. To fix it, run `docker ps` and stop the other container that uses this
catalog (often a leftover from an earlier install, update or hand-written compose file), or wait
for the restore to finish. On a filesystem that cannot lock files (some network shares), this
check logs one warning instead of refusing; keep `data/` on local disk, which SQLite and the
backup locks need anyway.

### Two installs on one computer

Each install is a Compose project with its own directory, name, container, ports and (on Docker
Desktop) data volume. The name is the project and container name; Compose uses it to find the
install's container, so two installs with one name would take over each other's container. The
installer and the helper check this and stop with a plain error naming the other install's
directory, before anything changes.

- **To update the existing one**, run the installer with its directory (`--dir /srv/accession`) or
  use the helper in that directory.
- **To install a second one**, give it its own directory, name and ports:
  `sh install.sh --dir ~/accession-lab --name accession-lab --port 18100 --https-port 18101`.
  Without `--name` the name is the directory's (`accession-lab` here). A name already taken by
  another install stops the installer, which names what holds it and offers a free `<name>-2` …
  `<name>-9` (and another directory) as complete commands; it never picks one by itself. Its
  helper is `~/accession-lab/accession`; with Tailscale, `https` gives it its own tailnet
  port and registers the name with that install's app only.
- **To replace the old one**, update it in place instead (`~/old/accession update`, or the
  installer with `--dir` pointing at it), or move its directory where you want it (below). Do not `docker compose down` it to free the name and install anew: on
  Docker Desktop the catalog stays in the volume `<name>_accession-data`, and a new install of that
  name stops and asks whether to use it (`--use-existing-data`) or take another name.
- **A container left by a deleted install** (its directory is gone) stops a new install of that
  name like any other container that holds it: the installer names it and prints the `docker rm`
  line, and you decide.
- **A moved install** (`mv ~/accession /srv/accession`): its record names the directory it was
  made in. While its container (made from the old place) is there, every command that changes it
  stops, says so, and prints both ways: `docker rm -f <name> && /srv/accession/accession start`
  (the catalog is in `data/` or its volume, not in the container) to carry on from the new place,
  or `mv /srv/accession ~/accession` to move it back. Once Docker says that container is gone,
  the next such command records the new place. A **copy** of an install (the original still
  there) is refused: two installs never share a name or a catalog; make a fresh install with
  `--dir` and `--name` and restore a backup into it.
- **Docker changed under the install** (Docker reinstalled or reset, another `docker context`,
  `DOCKER_HOST`): the record names the Docker engine it was made with, and every command that
  changes the install stops on another one and says why. When the new engine is where Accession
  runs from now on, `accession accept-engine` (you type `accept`) records it.

An agent account (`agent add --user ACCOUNT`) keeps one token: giving it a second install's token
needs `--replace`, and the first install's agent should then be removed.

### Lost the admin password

You do not need a restore. On the host, as the operator (anyone who can run `docker exec` already
owns the data, so this needs no old password):

```sh
cd ~/accession                                                     # the install directory
install -m 0600 /dev/null ~/newpw && ${EDITOR:-nano} ~/newpw      # one line: the new password, 12+ characters
docker compose exec -T accession accession-admin reset-password <username> --password-stdin < ~/newpw
shred -u ~/newpw 2>/dev/null || rm -f ~/newpw                     # do not leave it lying around
```

The container's filesystem is read-only, so the password goes in on standard input (`-T`, no
terminal) rather than as a copied file. Only the first line is read; its trailing newline is
dropped. `--password-stdin` and `--password-file` cannot be combined.

Or interactively (twice, no echo): `docker compose exec -it accession accession-admin reset-password <username>`.
The user's sessions are all revoked, so they sign in again with the new password; the reset is in
the audit log as `user.password_reset` (never the password). It works for any role. If sign-in
still says `429 RATE_LIMITED`, wait out `retry_after_seconds` or `docker compose restart accession`
(the throttle is in memory).

### Common errors

Every API error has the same shape: `error.code`, a human `message`, a `hint`, `details` and a
`request_id` (quote it when you report a problem: it is in the server log). Full table:
`docs/api-contract.md` §3. These are the ones a household admin will actually meet.

**Signing in and addresses**

| You see | It means | What to do |
|---|---|---|
| `401 UNAUTHENTICATED`, `invalid_credentials` | Wrong username or password. Repeated failures are throttled (`429 RATE_LIMITED`). | Retry after the `retry_after_seconds`. Forgotten password: "Lost the admin password" below. |
| `401 UNAUTHENTICATED`, `session_expired` | The browser session ended. | Sign in again. Also happens after every restore. |
| Asked to sign in after switching to the secure address | Not expected when you were signed in on the `http://` address of the same host name or IP (the session carries over). It happens when the two addresses use different names (cookies are per host name), or after signing out. | Sign in once on the secure address. |
| `401 UNAUTHENTICATED`, `invalid_setup_code` | A wrong or stale setup code. | `~/accession/accession setup-link` gives the current link; by hand, `docker compose logs accession \| grep "ACCESSION SETUP CODE"` (a restart makes a fresh one). |
| `409 SETUP_ALREADY_COMPLETE` | The instance already has an admin. | Sign in instead. |
| `400 HOST_NOT_ALLOWED` | The name you used is not one Accession answers to. Private IP addresses (LAN, Tailscale) always work. | Use the usual address or the LAN IP, then add the name under Settings → Other addresses (or `accession-admin hosts add`, or `ALLOWED_HOSTS`); make the proxy keep the `Host` header. Recover with `accession-admin set-base-url`. |
| `403 CSRF_FAILED` | The browser's origin does not match the address the request went to (a proxy rewriting `Host` or its port, or a page on another site). | Make the proxy keep the `Host` header; on the base URL's own name use `https://`, as plain `http://` there is refused. Reload and retry. |
| `404 MCP_DISABLED` | Agent access is off. | Settings → "Let agents connect over MCP", or `MCP_ENABLED=true`. |

**Agents and tokens**

| You see | It means | What to do |
|---|---|---|
| `401 UNAUTHENTICATED`, `revoked` / `expired` / `sponsor_disabled` / `invalid` | The token was revoked, passed its expiry, its sponsor was disabled, or the secret is wrong (a rotated or restored token). | Settings → Agents: check the status; rotate the token and update the agent's token file. After any restore every token needs this. |
| `403 INSUFFICIENT_SCOPE` | The token lacks the scope this tool or route needs (`details.required_scope`). | Add the scope in Settings → Agents if you want the agent to do this; then refresh its tool allowlist. |
| `403 PROFILE_FORBIDDEN` | The token has no grant on that person. | Grant the person in Settings → Agents, or leave it: the agent must not act for someone you did not grant. |
| `403 REVIEW_REQUIRED` (CLI exit 7) / `202` with a review link | The change needs a person to approve it (uncertain or destructive). | Open the link or the Review screen and approve, reject or edit. The agent can retry with `review_fallback` to file a proposal. |
| `403 SELF_APPROVAL_FORBIDDEN` | The person approving submitted the proposal. | Have someone else review it. |
| `409 PROPOSAL_SUBMITTER_INACTIVE` | The agent behind a proposal was revoked or its sponsor disabled. | Reject the proposal, or re-create it from an active token. |
| `403 HUMAN_REQUIRED` | An agent tried to send a photo to the AI model. | A signed-in person must do it. |
| `405` on `GET /mcp` | `/mcp` accepts `POST` only. | Use an MCP client, not a browser or `curl -X GET`. |
| `429 RATE_LIMITED` on `/mcp` | More than 300 requests per token per minute. | The agent should wait `Retry-After` seconds. |
| `413 REQUEST_TOO_LARGE` | The request body is over 1 MiB. | Send smaller batches. |

**Entering and editing**

| You see | It means | What to do |
|---|---|---|
| `409 REVISION_CONFLICT` / "someone else changed this" | Another person or agent edited the item first. | Reload, re-apply your change. |
| `409 POSSIBLE_DUPLICATE` | A Release with the same barcode already exists. | Add a copy of the existing Release (usually what you want), or confirm it is a different one. |
| `400 INVALID_IDENTIFIER` | A barcode or ISBN fails its check digit. | Rescan or retype; "Keep as unverified code" stores it flagged. |
| `409 ACTIVE_SESSION_EXISTS` | That person already has an open reading or viewing session on the Work. | Finish that session, or tell the agent to complete it (`complete_open`). |
| `422 VALIDATION_FAILED` | A field is invalid (`details.errors[].loc` names it). | Fix the field named. |
| `413 UPLOAD_TOO_LARGE`, `415 UNSUPPORTED_MEDIA_TYPE` | The photo is over the size limit, or is not JPEG, PNG, WebP or HEIC. | Use a smaller photo or another format. |
| `409 IDEMPOTENCY_MISMATCH` | A client reused one `Idempotency-Key` for a different request. | Use a fresh key (a bug in a script; the web app never does this). |

**Providers and AI**

| You see | It means | What to do |
|---|---|---|
| `503 PROVIDER_UNAVAILABLE`, `none_enabled` | No metadata provider is switched on. | Settings → Metadata sources. Manual entry and local lookup still work. |
| `503 PROVIDER_UNAVAILABLE`, `all_failed` | Open Library or TMDB did not answer, or the key is wrong. | Retry later; check the TMDB key in Settings → Metadata sources (paste a new one there), or `TMDB_API_KEY` if it is set in the environment. Manual entry is unaffected. |
| `503 AI_UNAVAILABLE` (`disabled`, `not_configured`, `key_file_unreadable`) | AI-assisted intake is off or misconfigured. | §2c; `GET /api/v1/ai/status` says exactly why. A key file must be readable by the container user. |
| An analysis fails with `ai_unreachable`, `ai_timeout`, `ai_auth_failed`, `ai_output_invalid` | The model server is down, slow, rejected the key, or returned something unusable. | Check the endpoint and key; raise `AI_TIMEOUT_SECONDS`; try `AI_RESPONSE_FORMAT=json_object` for servers without structured output. Enter the item by hand meanwhile. |
| Settings shows `AI_PLAIN_HTTP_ENDPOINT` | The model endpoint is plain `http://` on your LAN. | Expected for a LAN model server; photos cross the LAN unencrypted. Prefer HTTPS or Tailscale. |

**Server, storage and backups**

| You see | It means | What to do |
|---|---|---|
| `503 SCHEMA_NOT_READY` / `/readyz` 503 | Migrations are pending (`AUTO_MIGRATE=false`) or the last one failed (the database is untouched). | Stop the app, run `accession-admin migrate` in a one-off container, start it (§5 step 5); or §5 for a failed migration. |
| `503 STORAGE_UNAVAILABLE`, `reason: disk_full` | The data volume is full; nothing was stored. | Free space (`df -h ~/accession`), then retry; a retry with the same `Idempotency-Key` never duplicates. |
| `503 STORAGE_UNAVAILABLE` with a path | `/data` is not writable by the container user. | The `chown` command in the log (§8 table above). |
| `503 STORAGE_UNAVAILABLE`, `reason: database_busy` | Another process (usually a long `accession-admin` command) held the database write lock for more than 5 s. Nothing was stored. | The web app retries the change once after `Retry-After: 1`; otherwise retry yourself. A retry with the same `Idempotency-Key` never duplicates. If it repeats, find the other process (`docker compose exec accession ps`) and let it finish. |
| `503 MAINTENANCE_IN_PROGRESS` | A backup snapshot is holding writes for a moment (usually under a second). Nothing was stored. | The web app retries the change once after `Retry-After` and shows this message only if that fails too. `accessionctl` does not retry: it shows the message. Retry in a few seconds; the same `Idempotency-Key` never duplicates. |
| `500 INTERNAL_ERROR` | Unexpected; the change was rolled back. | Retry once; if it repeats, send the `request_id` and `docker compose logs accession` around that time. |
| Settings → Backups warns `BACKUP_SHARES_DATA_DISK` | `/backups` is on the same disk as `/data`. | Mount a different disk or NAS at `/backups`, or copy archives off the host (§6). |
| Settings → Backups warns `BACKUP_PRUNE_FAILED` | Read the reason Settings shows under it. **"retention pruning failed"**: deleting old archives failed (often permissions on a NAS share). **"retention pruning skipped" naming `instance-id`**: `/data/instance-id` is corrupt or unreadable; the backup itself is fine. | For the first: let the container user delete files in `/backups`; the next backup prunes again. For the second: pruning **never runs until it is fixed** (archives pile up, nothing is deleted); `accession-admin doctor` names the file; stop the app and repair its owner and mode (container user, `0600`) or delete it (§6, including when deleting it is unsafe). Nothing is lost either way. |
| Settings → Backups warns `BACKUP_IMAGE_PROBLEMS` | The last backup found a photo record whose file is missing or damaged. | Treat the archive as incomplete for those photos: `accession-admin doctor`, re-upload the photo, take a new backup. |
| A backup fails with `disk_full` | The backup destination is full. | Free space or lower `BACKUP_RETENTION`; no partial archive is left. |
| `restore` exits `75`: "another Accession server or a restore is using the catalog" | The app (or another restore) is running on the catalog. | `docker compose stop accession`, then run the restore again; section 8, "One server per catalog". |

## 9. Reference deployment (garage-agent)

The maintainer's host, `garage-agent`, runs Accession next to a local Hermes agent called
"Malcador". Its install is [guides/garage-agent-hermes.md](guides/garage-agent-hermes.md): the
ordinary installer run (published image, pinned tag, no source build) plus the host-specific
layers: a port other than 8080, Tailscale for phones, the agent's own Unix account and scoped
token, and a NAS for backup copies. The maintainer's release rehearsal on the same host (a lab
instance, the phone and agent checks, the restore drill, the load test) is
[guides/release-verification.md](guides/release-verification.md); it records the checks listed
in [verification-pending.md](verification-pending.md). Nothing in this document depends on either.

## 10. Privacy and security

Accession is for a household on a private network. This is what that means in practice; the
reasoning and the threat model are in [security.md](security.md).

**What leaves your network.** Nothing by default: no telemetry, no update check, no analytics, no
fonts or scripts from a CDN. Outbound traffic exists only when you switch it on:

| Feature | Sends | To | Off by default |
|---|---|---|---|
| Open Library lookup | a barcode or search text, plus your contact string | `openlibrary.org` (and its cover hosts) | yes; the setup form offers it, ticked, and you can untick it (§2d) |
| TMDB lookup | a title search, with your key | `api.themoviedb.org`, `image.tmdb.org` | yes (§2d) |
| AI-assisted intake | one photo or description per explicit action, after a notice | the single endpoint you configure | yes (§2c) |

Requests go through one outbound client with a host allowlist, DNS pinning and a refusal of
private and link-local addresses, so a hostile response cannot aim the server at your LAN.
`PROVIDERS_OFFLINE=true` turns all provider traffic off at once.

**What is stored, and where.** Everything is under `/data` (SQLite database, photos, caches). Photos
have their EXIF and GPS data removed on upload. Passwords are Argon2id hashes. Agent token secrets
are stored only as hashes. Provider and AI keys live in `.env` (mode 0600), a key file you mount,
or, for a TMDB key pasted in Settings, `/data/secrets/` (mode 0600, left out of backups); never in
the database, the API or the logs. Reading and viewing history is personal: a person sees
their own, and shares or grants it explicitly.

**Who can do what.** Admins manage people, tokens and settings. Everyone else is a viewer or editor
of the catalog, with per-person access to reading history. An agent token acts as a named,
audited agent under a sponsor and can never exceed the sponsor; it cannot be an admin and cannot
approve proposals. Everything an agent changes is audited (Settings → Agents shows each token's
history) and anything uncertain goes through human review.

**What you must do.**

- Do not expose Accession to the internet. By default it answers on your home network (the
  plain and built-in HTTPS ports on every interface of the host); keep that network trusted, or
  answer on the host only (`--local-only`, `ACCESSION_BIND=127.0.0.1`) behind a proxy or
  Tailscale (tailnet only, not Funnel). Never forward the port from your router.
- Use HTTPS for phones and for any agent on another machine (§3, §4).
- Run agents under their own unprivileged account: not in the `docker` group, no read access to
  `/data`, no `accession-admin`. Anyone who can use the Docker socket or read the data directory
  bypasses every safeguard the application has.
- Treat backup archives like the data directory: they contain password hashes and personal history.
  Encrypt off-host copies (§6).
- Keep `.env` mode 0600 and out of version control; never put a secret on a command line.
- Keep two administrator accounts (§6, "Locked out").
- Update (§5) when a release announces a security fix, and report vulnerabilities privately
  ([SECURITY.md](../SECURITY.md)).

