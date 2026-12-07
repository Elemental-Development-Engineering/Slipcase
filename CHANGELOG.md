# Changelog

All notable changes to Accession are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow
[Semantic Versioning](https://semver.org/). Upgrade notes for each release are in
[docs/deployment.md](docs/deployment.md) §5; the release procedure is in [docs/release.md](docs/release.md).

## [Unreleased]

An easier install: one command, one link, and phones that scan without setting up a proxy.

### Added
- **One server per catalog, enforced by the app.** A second Accession server started on a
  catalog that is already in use (a leftover container, a newer version, a hand-written compose
  file) no longer starts: it says "another Accession server or a restore is using the catalog in
  /data", names what to do (stop the other one; `docker ps` finds it), waits 5 seconds and exits
  with status `75`. `accession-admin restore`, `restore-snapshot` and `migrate` refuse the same
  way while a server runs, and a server refuses while a restore runs. It is a lock file in
  `/data/locks/` that the system releases when the process ends, so there is never anything to
  clean up. `migrate` (only needed with `AUTO_MIGRATE=false`) now runs with the app stopped.
- **A restore result you can trust.** `accession-admin restore` exits `0` when it completed
  (photos the backup itself recorded as missing are warnings, no longer exit `1`), `75` when the
  catalog is in use, `76` when it was refused and changed nothing, and `77` when it began
  replacing the catalog and did not finish. `--json` prints one object (`result`, `touched`,
  `warnings`, `reason` …) on stdout. A restore journal (`/data/locks/restore-journal.json`,
  `restore --status`) brackets the replacement, which is now only a few renames: every check,
  the migration and the search index run on the staged copy first. While it says `started`, the
  app refuses to start (exit `77`) and `backup` refuses (exit `76`); running the restore again,
  or restoring another backup, is the way out. `--op TOKEN` makes a repeated restore, and a
  repeated `backup --keep KIND --op TOKEN`, a no-op. `restore-snapshot` now also says `75` before
  "a database exists", and `76` for its refusals.
  Ctrl-C (or SIGTERM, SIGHUP) cannot leave a restore half done: while it checks, it stops,
  cleans up and exits `76` (`cancelled`), even while the command is still loading and when it is
  the container's first process; once it has begun replacing the catalog it finishes first
  (`0`). The `--json` layout (two-space indent, sorted keys, one key a line, UTF-8) is now a
  documented contract the installer relies on, and every message on stderr is one line.
- **A half-done restore is never made worse.** While the restore journal says `started`, every
  `accession-admin` command that would open the catalog refuses (`76`, `code:
  restore_unfinished` in `--json`, `backup` included): `migrate` no longer makes an empty catalog
  inside a part-restored one and `restore-snapshot` no longer puts back only the database.
  `doctor` and the start-up warning give only the journal's way out (run the restore again, or
  restore another backup) and say not to delete `.restore-previous-*`, which holds the catalog
  as it was; they no longer offer to delete it or move files back by hand. Another restore over
  an unfinished one needs `--force`; the same `--op` recognises its archive by content. A reader
  of the output that has gone no longer turns a completed restore into exit `1`. Kept archives
  are full copies that nothing removes and Settings does not list: deployment.md §6 says how to
  list and delete them.
- **A restore that takes over an unfinished one never deletes the catalog from before it.**
  Restoring another backup over a restore that was cut off (or over a restore journal that
  cannot be read) used to delete the folder holding the catalog as it was before, which could
  be the only copy. It is now left in place as `/data/.restore-kept-<id>`, however many restores
  were cut off in a row, and reported: in the restore's answer (`kept_aside` in `--json`, a
  `kept:` line in the text), by `restore --status` and by `doctor` (a warning saying what it
  is, that nothing uses it, and the command that deletes it). Running the same restore again
  (the same `--op`) still finishes it as before. The scratch directories of every interrupted
  run are now removed by the restore that completes, and `doctor` reports one a killed restore
  left without waiting an hour, and a `.restore-done-*` folder a kill left. `clients export |
  head` no longer prints a traceback. A takeover cut off between two of its renames (or whose
  rollback put back only part), then run again with its own `--op`, now keeps all of what it
  had set aside, not only the first part. The same `--op` with another archive is refused
  (`op_mismatch`) while that restore is unfinished, as after it completed. Each kept folder now
  says which restore set it aside (its archive, its `--op` or "run by hand", when) and whether
  it was the catalog from before or what an unfinished restore had left (`origin`,
  `set_aside_by_op`, `set_aside_by_archive`, `set_aside_at` in `kept_aside`), or that this is
  not recorded. The copy-out command `doctor` prints refuses when run a second time instead of
  nesting a copy. A restore that finds a set-aside catalog (`.restore-previous-*`) with no
  unfinished restore recorded (the journal removed, say) now keeps it, and the catalog in place,
  instead of deleting the original photos: following the printed advice over a journal path
  that is a directory (or a `locks` that is a file) no longer loses them, and both `doctor` and
  the restore's refusal now give the command that removes what is in the journal's way. Every
  admin command the messages give is now runnable as printed on the host (`docker compose run
  --rm --no-deps accession accession-admin …`), every `/backups/NAME` comes with the command that
  lists the names, and `doctor` says each thing once.
- **A restore journal that cannot be read is no longer taken for a restore cut off.** The app
  still refuses to start and to back up (it cannot tell), but every message now says "cannot read
  the restore journal" and what to do: for a permission problem (the usual cause) the `chown`
  that fixes it, for a damaged file the command that removes it. `restore --status --json` says
  `readable` and `unreadable_kind` (`permission`, `damaged`, `obstructed`). A permission problem
  under `/data` no longer gives a traceback in `doctor` or any admin command: one line names the
  path and the fix. With a set-aside catalog there, `doctor` no longer says the journal "says
  started": it gives the way forward in order (the `chown` and check again; then the copy-out
  and the restore that keeps it), and says the journal's paragraph once, not once per folder. A
  damaged database is no longer called a permission problem: it says it is damaged and to
  restore a backup; other database errors are printed as they are.
  The helper recognises that status: a start or update says at once that another server uses
  the catalog (with the app's message), and a rollback or restore refused this way restores
  nothing and keeps its `--finish`/`--undo`.
- **A one-command installer.** `curl -fsSL …/install.sh | sh` checks Docker, creates
  `~/accession` owned by you (no `sudo`), picks free ports, starts the app and prints its
  addresses, a setup link with the code in it, and a QR code of that link. On a host with
  Tailscale it offers a tailnet-only HTTPS address for phones. The new
  [docs/install.md](docs/install.md) is the one-screen guide.
- **The `~/accession/accession` helper** for everything afterwards: `status`, `setup-link`,
  `update`, `rollback`, `backup`, `logs`, `start`, `stop`, `restart`, `https`,
  `hosts list|add|remove`, `doctor`, `uninstall`, and
  `agent add|list|check|access|rotate|remove`, which connects an AI agent running under its own
  account on the same computer in one command (isolation checks, token hand-over, skill and
  `accessionctl`, connection check).
- **Built-in HTTPS.** The app also serves HTTPS on port 8443 with a certificate it makes itself,
  so a phone can use the live camera after accepting one warning. **Switch to the secure address**
  on the Scan screen takes you there; `doctor` shows the certificate's fingerprint.
- **Every household address works.** Any private IP address (LAN, Tailscale `100.x`) is
  accepted with no configuration, and so is every name in `HTTPS_HOSTS` (the installer fills it
  in). Admins add other names under **Settings → Other addresses**, or from the host with
  `accession-admin hosts list|add|remove`; the installer registers the Tailscale name it sets up
  (`accession https`) and removes it on `https off`. The page lists the `HTTPS_HOSTS` names
  read-only, asks before removing the address you are using when nothing else lets it in, and
  any page refused for its address says how to get back instead of failing to load.
- **A shorter first run.** The setup link fills in the code; the form asks only for a name, a
  username and a password (base URL and time zone are under Advanced, the time zone comes from the
  browser), and offers Open Library lookups, ticked.
- **The TMDB key can be pasted in Settings → Metadata sources**, with no `.env` edit and no
  restart. It is stored in `data/secrets/`, which backups leave out. Saving tries the key with
  TMDB first (a refused key is not stored; if TMDB cannot be reached it is stored and the page
  says it was not checked), and the first key switches TMDB on.
- **A refused key is named as such.** When TMDB answers 401 to a request that carried the key,
  scans, searches and "Find metadata" say "TMDB refused the API key" with a link to Settings,
  instead of "the provider did not answer"; the lookup job stops instead of retrying. A 403 (a
  CDN or regional block), or any refusal from Open Library, which takes no key, is an outage: the
  job retries later.
- A scan with no match says when no metadata provider could answer (`PROVIDERS_OFF`), and a disc
  barcode explains that it identifies a package, not a film.
- **Updates you can undo.** `update` (and re-running the installer) takes a full backup first and
  says where, also when the app is stopped (a one-off container of the old version makes it;
  before setup there is nothing to back up, and it says so; `--no-backup` skips it knowingly),
  keeps the old `compose.yaml` as `compose.yaml.before-<version>`, says "Already on X" for the same
  version and refuses an older one without `--force` (pre-releases ordered by semantic-version
  rules: `alpha` < `beta` < `rc`, `rc.9` < `rc.10`). `rollback` puts the previous version and that
  backup back: it checks that the backup is still there and whole, says what is lost and how old
  the backup is, and asks; then it stops the app and only then makes a safety copy of the catalog
  as it is (so what was added while it asked is in it), restores, and prints how to return to the
  safety copy (`accession restore NAME`, the same guarded restore for any kept backup). Every way
  out of an unfinished rollback or restore that restores again (`--finish`, `--undo`, `update
  --undo`) keeps a copy of the catalog as it is first, when there is one to keep: a catalog that
  a restore left half done cannot be backed up (the app refuses), so undoing that keeps no copy
  of it. The backup from before the update and the safety copy are archives the app
  keeps (`accession-admin backup --keep KIND`, below): retention never prunes them and the helper
  never deletes, moves or prunes an archive; `status` lists them with their sizes and the command
  that removes each. A rollback or restore runs on the app's restore contract: one operation
  token, the restore in the foreground (`restore ARCHIVE --force --op TOKEN --json`), its result
  read from its exit status and, when that is not one the contract names, from the app's restore
  journal (`restore --status`), never guessed; the archive's own problems are shown as warnings;
  a restore the app refused before touching anything (`76`) puts the version you had back and
  starts it; a backup written by a newer Accession is refused (`--verify-only --json`,
  `schema_known`) before anything stops; the app refuses to start or back up a part-restored
  catalog, and the helper shows the app's own line at once. An update or rollback that did not
  finish (killed, the restore failed, Docker or the computer restarted) is recorded step by step:
  every command that changes the install refuses until `update --finish|--undo` or
  `rollback --finish|--undo`, which `status` and `doctor` print with the backup's date and what
  each loses.
- **The installer acts only on what it made.** `accession.record` in the install directory lists
  the Compose project, the container's ID, the catalog, the network, the files and copies it wrote
  and the backups it asked the app to keep; every removal, overwrite, recreation, stop or change of
  owner is tied to it and checked against Docker first. Every `docker compose` call is pinned
  (`-p`, `-f`, `--project-directory`, `COMPOSE_*` ignored). A container that is not the recorded
  one but uses the install (made from its directory, mounting its data, holding its name, in its
  Compose project) stops the run with the exact commands. An install made by hand is no longer
  taken over (docs/deployment.md §2, step 0a moves one by a backup and a restore), nor is one
  made by a pre-release installer (no record): it is refused, with the same pointer. A Docker
  question that gets no answer is never taken for "not there", and `.env` and the record are
  replaced only by a complete, checked new file.
- **Kept backups.** `accession-admin backup --keep KIND` writes an archive retention never prunes
  (`…-kept-KIND.zip`); `--mark-kept ARCHIVE --keep KIND` keeps an existing one of this instance;
  `--list-kept` lists them with size and date. Two instances sharing a backup directory each keep
  only their own. Kept archives are listed by `accession status` and `--list-kept`, not on the
  Settings → Backups page (which lists the app's own scheduled and manual backups).
- **Two installs on one computer.** `--name NAME` gives an install its own Compose project and
  container; an install whose name another one already uses stops with the choices instead of
  taking over its container ([deployment.md §8](docs/deployment.md#two-installs-on-one-computer)).
  A new install never replaces, recreates or removes a container it did not make, whatever made it
  and whether or not its directory is still there: it names it and prints the `docker rm` line.
  Two installer or helper runs on one install at once are refused.
  The install record names the Docker engine and the directory it was made with: a command that
  changes the install stops on another engine (`accept-engine` takes the new one, typed) or in a
  copy of the install; a moved install says how to carry on from the new place or move it back.
  A symlinked path to the install directory, or one spelt in another case on macOS, is the same
  install.
- `accession-admin qr`, `qr -` (the text on standard input), `mcp on|off|status`, `clients export|info`, `tokens create --token-only`
  (with a default sponsor), and `tokens snippet --agent-url … --format hermes-http`.

### Changed
- `backup --mark-kept` refuses a path whose folders are not the backup directory (it used to
  ignore them), a file that only has a kept archive's name, and a kept archive of another kind;
  its `--json` `destination` is the resolved directory. `--list-kept --json` shows each archive's
  `op`.
- `accession-admin restore` ends with a line naming the other addresses that came from the
  backup, and how to add this host's names (`accession-admin hosts add NAME`). The "does not
  answer to this address" page gives the same command, and no longer says numbered addresses
  always work, which is not true of a `--local-only` install.
- **The app now answers on your home network by default.** `compose.yaml` publishes the HTTP and
  HTTPS ports on every interface (`ACCESSION_BIND=0.0.0.0`), where it used to publish
  `127.0.0.1:8080` only. An existing install that `accession update` or the installer updates
  keeps answering on loopback only. **Updating by hand:** add `ACCESSION_BIND=127.0.0.1` to `.env`
  before you replace `compose.yaml` if you want to keep that; on a new install, use
  `--local-only`. Nothing is reachable from the internet unless your router forwards a port.
- `compose.yaml` runs with no `.env` and no edits, and takes the user, ports and bind address
  from `.env` (`PUID`, `PGID`, `ACCESSION_HTTP_PORT`, `ACCESSION_HTTPS_PORT`, `ACCESSION_BIND`).
  If you edited `compose.yaml`, move those edits into `.env` or `compose.override.yaml` before
  updating. Its `data/` and `backups/` mounts say `create_host_path: false`: when `data/` is
  missing (a disk not mounted) the container does not start, where Docker used to make an empty
  directory and the app started with an empty catalog.
- **Session cookie over HTTPS:** a session started on an `https://` address uses the cookie
  `__Host-accession_session` (marked `Secure`); plain-HTTP sessions keep `accession_session`.
  Scripts that read the session cookie by name need to accept both. Agent tokens are unaffected.
- On Docker Desktop, an install whose `data/` already holds a catalog keeps it there; a new
  install keeps its catalog in the Docker volume `<name>_accession-data`, and every message names
  it. `uninstall --delete-data` lists what it deletes and deletes only what the installer made; a
  directory holding another app's `compose.yaml` is refused.
- **A failed or interrupted install never deletes a catalog it did not make.** It removes only
  the files, container, network and volume that run created (a fresh install goes only into a new
  or empty directory, so nothing of yours was there); an install killed part-way is removed the
  same way by the next installer run, which then installs anew. On Docker Desktop a catalog volume left by an earlier install of the same name stops a
  new install with the choices (`--use-existing-data`, another `--name`). Using it backs that
  catalog up first and refuses one written by a newer Accession, leaving the volume as it was
  (`accession-admin restore --verify-only` now says when an archive's schema is unknown to this
  version, and `--json` gives `schema_known`).
- The installer never changes the owner of existing data: a root-owned or unwritable `data/` stops
  the run before anything changes, with the one `sudo chown` line; a `backups/` the app cannot
  write to is a note; `PUID=0` in `.env` outside rootless Docker stays, with a note in the summary
  and in `doctor`. `uninstall --delete-data` deletes only what the record lists, and leaves alone a
  mount point, anything with a mount below it, a link, and a `backups/` another container uses.
- The installer no longer sets `TRUSTED_PROXIES` for Tailscale (it registers the tailnet name
  instead), and removes the entry an earlier version of it wrote. Setting it is optional;
  [deployment.md §3 Profile 2](docs/deployment.md) has the trade-off.
- The release's `compose.yaml` pins the image by tag and digest (`…:X@sha256:…`).
- The guide for the maintainer's own host is now a short install
  ([docs/guides/garage-agent-hermes.md](docs/guides/garage-agent-hermes.md)); the release
  rehearsal moved to [docs/guides/release-verification.md](docs/guides/release-verification.md).
- The restore drill in [docs/deployment.md](docs/deployment.md) §6 now also strips
  `COMPOSE_PROJECT_NAME`, the `ACCESSION_*` lines and `HTTPS_HOSTS` from the copied `.env` and
  gives the drill its own project name, so it no longer collides with the live container.

### Security
- Automatic HTTPS is trust on first use: the first visit (or one after the certificate changes)
  shows a warning that an attacker on the LAN could imitate. Compare the fingerprint in `doctor`,
  or use a trusted certificate (Tailscale, a reverse proxy) to avoid it. See
  [docs/security.md](docs/security.md) §5.
- `doctor` warns when `data/secrets/` is wider than `0700` or a file in it wider than `0600`.
- The installer never runs the app as root to cope with a root-owned `data/`: it gives the
  directory back to you with a throwaway container or prints the `sudo chown` line (rootless
  Docker runs as the container's root, which is you). The setup link reaches the QR code on
  standard input, never in a command line other users can see. Downloads follow `https://`
  redirects only.
- The first-run Host exemption now ends when the first account exists, even when setup stored no
  base URL (a setup on `localhost`): from then on a name that is not allowed gets "Accession does
  not answer to this address". Add names under Settings → Other addresses or with
  `accession-admin hosts add`; `doctor` warns about a certificate name the app would refuse.
- On an HTTPS request a plain-`http` Origin is never accepted, the base URL and `localhost`
  included; signing out ends every session cookie the browser sent, also a plain-HTTP one beside a
  stale HTTPS one. Accepted residual risks are listed in [docs/security.md](docs/security.md) §5.

## [1.0.0] - unreleased

The first release. Everything below is new. It was built in nine milestones (M0 to M8); each one
went through independent multi-round review, recorded in [`docs/reviews/`](docs/reviews/).

### Added

**The catalog**
- A catalog of what a household owns, modelled honestly at three levels: a **Work** (the title),
  a **Release** (an edition or package with its own barcode) and a **Holding** (one owned copy or
  entitlement). Duplicate copies, box sets, combo packs (a DVD plus Blu-ray in one case) and
  multi-season TV boxes each have a correct representation.
- Books, films and TV series; physical copies, owned files and storefront licenses; shelf
  locations in a hierarchy; custom formats beyond the built-in ones.
- ISBN-10/13, UPC-A/E, EAN-13 and GTIN-14 handling with check-digit validation and canonical
  storage; a barcode is never treated as proof of a particular pressing.
- Search across titles, creators, series and identifiers, with filters such as "films I own only on
  DVD". Possible duplicates are flagged, never merged silently. Every change is revision-checked so
  two people editing at once never overwrite each other.
- First-run setup with a one-time code printed to the log, then an administrator account; extra
  people are profiles with their own sign-in and per-person permissions.

**Scanning and photos**
- Phone-browser barcode scanning (rear camera, torch, continuous scan session) over HTTPS, and a
  photo-of-the-barcode fallback that works over plain HTTP on your LAN. Typed entry always works.
  Mass-market UPC covers and 5-digit price add-ons are handled.
- Cover, spine, back and condition photos, from the phone camera or library (JPEG, PNG, WebP and
  iPhone HEIC). Location and camera data are stripped from every stored photo; 320 px and 1200 px
  versions are made for you.

**Metadata and history**
- Optional lookups: Open Library for books and TMDB (with your own API key) for films and TV. They
  suggest and never invent an edition or disc pressing; nothing is fetched until an admin turns a
  provider on, and a kill switch makes the app answer only from its local cache.
- Reading and viewing history per person: currently reading, completed, paused, did-not-finish,
  rereads, and unowned titles. Dates are never invented.
- Optional AI-assisted intake (off by default): send a photo of a cover or a description to an
  OpenAI-compatible model you configure, hosted or on your own network, and review the suggestion
  before anything is saved. Suggestions are never marked verified, nothing is sent without an
  explicit action, and agents cannot send photos.

**Agents**
- A REST API (OpenAPI), the `accessionctl` command-line client, and an MCP endpoint at `/mcp`
  (HTTP, plus a stdio bridge with `accessionctl mcp`) so AI agents use the same catalog as people.
- Agent tokens are named, scoped, expire if you say so, and are limited by the person who sponsors
  them and by per-person grants. They can never be admin and can never approve their own proposals.
  Issue, rotate and revoke them in Settings → Agents (or with `accession-admin tokens`), with
  copy-paste connection snippets for Hermes and generic MCP clients.
- Writes an agent is unsure about become **proposals** that a person approves, rejects or edits in
  the Review screen. Everything an agent does is audited, and a change feed shows what changed.
- A published agent guide (`GET /api/v1/agent-guide`, `docs/agent-guide.md`) and an agent skill
  (`clients/agent-skill/accession`).

**Running it**
- One container, one data volume, SQLite. Runs as an unprivileged user (`65532`, or any `user:`
  you choose), read-only root filesystem, all capabilities dropped. No telemetry and no required
  external services.
- Multi-arch images (amd64 and arm64) on ghcr.io with SBOM and provenance attestations, semver tags
  only (no `latest`), and a versioned `compose.yaml` and `.env.example` attached to each release.
- **Backups:** a full archive (consistent database snapshot, every referenced photo, a checksum
  manifest and a JSON plus CSV export) on demand from Settings or `accession-admin backup`, on a
  schedule (`BACKUP_SCHEDULE`, default daily) with retention that only ever deletes its own files.
  Writes pause for a fraction of a second during the snapshot.
- **Restore:** `accession-admin restore` verifies every checksum first, rebuilds the search index
  and checks every photo. Accounts keep their passwords; sessions do not survive; agent tokens come
  back without secrets and must be rotated. Upgrades take a pre-migration snapshot; a failed
  migration leaves the database untouched.
- **Export:** the catalog as JSON or CSV at any time, readable without Accession.
- `accession-admin doctor` checks permissions, filesystem type, backup placement and base URL.
- Documentation: install, HTTPS for phones, upgrades, backup and disaster recovery, agents, common
  errors, privacy and security (see [docs/README.md](docs/README.md)), and the maintainer's
  own install on a home server with an AI agent
  ([docs/guides/garage-agent-hermes.md](docs/guides/garage-agent-hermes.md)).

### Security
- Sign-in with Argon2id password hashes, cookie sessions with CSRF protection, login throttling,
  and Host/Origin checks on every route including `/mcp`.
- Outbound requests (metadata providers, covers, the optional AI endpoint) go through one client
  with an allowlist of hosts, DNS pinning and private-address refusal (re-checked on every
  redirect hop), so a hostile response cannot point the server at your network.
- Image uploads are decoded and re-encoded with size and pixel limits; the SPA has no raw-HTML
  sinks; the dependency tree is license-checked and audited; GitHub Actions and base images are
  pinned by digest.
- An agent permission test suite exercises every REST route, MCP tool and CLI command with
  insufficient scopes, wrong people and revoked tokens ([docs/security-test-matrix.md](docs/security-test-matrix.md)).
- A full disk, a busy database, an interrupted upload, a killed job or a revoked token mid-flow
  never corrupts data or creates a duplicate copy ([docs/resilience.md](docs/resilience.md)).

### Known limitations
- Live camera scanning needs HTTPS; plain HTTP offers photo capture. Real-device results for
  iPhone Safari and Android Chrome are recorded from the first home-server install
  ([docs/verification-pending.md](docs/verification-pending.md)).
- There is no import from an export in this version, and no schema downgrade: rollback is a
  restore of the pre-upgrade archive with the previous image tag.
- `accession-admin` and Docker access are for the human operator only; agents have no database
  or filesystem access by design.

[Unreleased]: https://github.com/Elemental-Development-Engineering/Accession/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/Elemental-Development-Engineering/Accession/releases/tag/v1.0.0
