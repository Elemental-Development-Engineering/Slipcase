# Deploying Slipcase

Start with [the install guide](install.md). This reference covers manual installs, proxy setup,
restore, configuration and troubleshooting.

Slipcase runs as one container with one data directory and SQLite. This guide covers the
installer and the manual install, agent tokens and the CLI, MCP, optional AI, metadata provider
keys, the network profiles, HTTPS for phones, upgrades, backup, restore and disaster recovery,
privacy and security, configuration, and troubleshooting (with the common error codes). Design
background: plan §13, ADR-0010 and `docs/security.md` §5.

| I want to… | Go to |
|---|---|
| Install | [install.md](install.md); the details are §1 and §2, other network set-ups §3 and §4 |
| Update | [§5](#5-upgrades) |
| Connect an agent or use the CLI | §2a tokens and `slipcasectl`, §2b MCP |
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
> can be invisible to `docker exec ... slipcase-admin` (and the other way round). The production
> default below (a bind mount on a Linux local disk) is correct for Linux hosts only. The installer
> sets up the named volume for you on Docker Desktop; by hand, apply the override in section 2,
> step 1a before you start the app.

## 1. Requirements

- A local Docker daemon on Linux or macOS (amd64 or arm64) and Docker Compose **2.24 or newer**.
  Registry installs require `curl` or GNU `wget`. SHA-256 verification uses `sha256sum` or `shasum`.
- A **local disk** for `data/` (not NFS/SMB/FUSE: SQLite WAL needs real file locking).
  `/backups` may be a NAS mount.
- Live camera scanning requires HTTPS on household phones. Use Tailscale Serve, a reverse proxy
  or operator TLS (sections 3 and 4). Photo capture and manual entry work over HTTP.

## 2. Install from the published image

### 0. The installer

Download and run the installer as shown in [install.md](install.md). It fetches the release
`compose.yaml` and `SHA256SUMS` over HTTPS. The release Compose file pins the image by tag and
digest. The installer verifies the file before placing it in the install directory and starting
Compose. When `SHA256SUMS` lists a host CLI for the current OS and architecture, the installer
verifies it and installs it as `slipcase` in the install directory. For a bundle, it also verifies
and loads the image tar and starts with image pulls disabled.

| Option | Effect |
|---|---|
| `--dir PATH` | Install directory (default `~/slipcase`) |
| `--name NAME` | Compose project name for a new install (default `slipcase`) |
| `--port PORT` | Published port (default `8080`) |
| `--bind ADDR` | Published address (default `0.0.0.0`) |
| `--local-only` | Publish to `127.0.0.1` |
| `--version TAG` | Select a release tag, with or without the initial `v` |
| `--bundle DIR` | Use local `compose.yaml`, `SHA256SUMS` and `image.tar.gz` or `image.tar` |
| `--yes` | Skip the confirmation prompt |
| `--help` | Show options |

A fresh install creates the install directory and `data/` with mode `0700`, `backups/` with mode
`0750`, and `.env` with mode `0600`. On standard Linux Docker, the app uses your UID and primary
GID. New rootless and Docker Desktop installs use `65532:65532`. Rootless Docker maps those IDs
to subordinate host IDs on newly created bind mounts. Docker Desktop uses the named volume in
step 1a for the live catalog.

Repeat the install with the same `--dir` to replace `compose.yaml` with a verified release file.
The existing `.env` sets the project name, port and bind address. Edit it to change settings.
Keep local Compose customizations in `compose.override.yaml`. The optional Rust host CLI wraps
Compose and `slipcase-admin` for operations such as `status`, `backup`, `doctor`, and `uninstall`.
Run `~/slipcase/slipcase --help` for options and pass `--dir PATH` for a custom install directory.
The Compose commands in this guide work with any install. See the [command equivalents](install.md#operate-the-instance)
and [upgrade procedure](#5-upgrades).

### 1. By hand: the compose file

`compose.yaml` runs as-is in a directory that holds it plus `data/` and `backups/` owned by the
user the container runs as (`PUID`:`PGID`, default 65532:65532). Every host-specific value has a
default and can be set in an optional `.env` beside it (`.env.example` lists them in its first
block): `PUID`, `PGID`, `SLIPCASE_BIND` (0.0.0.0, or 127.0.0.1 for this host only),
and `SLIPCASE_HTTP_PORT` (8080). Override `PUID` and `PGID` to match bind-mount ownership.

```sh
umask 077
mkdir -p ~/slipcase && cd ~/slipcase
mkdir -m 0700 data
mkdir -m 0750 backups
BASE=https://github.com/Elemental-Development-Engineering/Slipcase/releases/download/v1.0.0
curl -fSLO --proto '=https' --proto-redir '=https' "$BASE/compose.yaml"
curl -fSLO --proto '=https' --proto-redir '=https' "$BASE/SHA256SUMS"
grep -E '^[0-9a-f]{64}  compose\.yaml$' SHA256SUMS | shasum -a 256 -c -
printf 'PUID=%s\nPGID=%s\n' "$(id -u)" "$(id -g)" > .env
```

On Linux you can use `sha256sum -c -` in place of `shasum -a 256 -c -`. Stop if verification
fails. Both mount sources must exist before `up`. Compose uses `create_host_path: false` so a
missing bind mount blocks startup. For a bind-mounted catalog, set the owner of `data/` to the
container UID and keep the directory at mode `0700`. Verify ownership with `ls -ln`.

#### 1a. Docker Desktop only: named volume instead of the bind mount

On Docker Desktop, add this `compose.override.yaml` before the first start. Compose replaces
the bind mount for `/data` with a named volume initialized from the image, owned by `65532:65532`.

```yaml
services:
  slipcase:
    user: "65532:65532"
    volumes:
      - slipcase-data:/data
volumes:
  slipcase-data: {}
```

Set `PUID=65532` and `PGID=65532` in `.env`. For an existing catalog on a bind mount, back up the
catalog and [restore into a fresh named volume](#restore). The standard volume name is
`<project>_slipcase-data`. `docker compose down` keeps it. `docker compose down --volumes` deletes it.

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

The installer starts the app and waits for `/readyz`. For a manual start, run these from the
install directory (substitute your port if it differs from 8080).

```sh
docker compose up -d
docker compose ps
curl -fs --retry 60 --retry-delay 1 --retry-all-errors http://127.0.0.1:8080/readyz || echo "not ready after a minute: see docker compose logs slipcase"   # waits for start-up; 503 after that names what is missing
docker compose logs slipcase | grep "SLIPCASE SETUP CODE"
```

"healthy" in `docker compose ps` only means the process answers `/healthz`. The check that
matters is `/readyz` (database, migrations and storage). If the data directory is not writable by
the container UID the app exits non-zero at startup with a log line naming the path, the UID:GID
it runs as and the `chown` command that fixes it (`docker compose logs slipcase`); the container
then restarts in a loop until the ownership is corrected. If storage fails later, `/readyz`
returns 503 with a storage-specific error code in the body.

### 4. Claim the instance

While no user exists, each boot makes a one-time setup code. The installer prints the setup link
with the code in it. You can also read the code and link template from the log.

```sh
docker compose logs slipcase | grep "SLIPCASE SETUP CODE"
# ==== SLIPCASE SETUP CODE: 7KQ2-M9XA-4VTD ==== ... or open <address>/setup#code=7KQ2-M9XA-4VTD ...
```

Replace `<address>` with the address you open Slipcase at, for example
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
docker compose exec slipcase slipcase-admin create-admin --base-url https://slipcase.example.net
```

Without `--base-url` the base URL is derived from the first administrator login made from a
non-loopback address, or can be set later (section 8, `set-base-url`).

### 5. After setup

1. On a phone, open Scan over HTTPS for the live camera or use photo capture on HTTP.
2. Optionally paste a TMDB key in Settings → Metadata sources (section 2d), then create person
   profiles, locations and formats.
3. Optionally enable agent access (section 2a below): issue a token with `catalog:read` first
   and widen scopes after acceptance tests.
4. Take and verify an initial backup (section 6) before serious inventory entry.

### 2a. Agent tokens and `slipcasectl`

An **agent token** lets a script, the CLI or an AI agent use the catalog with limited rights. It is
named, has scopes (`catalog:read`, `catalog:write`, `proposals:write`, `activity:read`,
`activity:write`, `images:write`), belongs to a **sponsor** (an existing user: the token can never
exceed the sponsor's own permissions) and may be limited to named people (**grants**). A token can
never be `admin` and can never approve proposals. Start with `catalog:read` and widen it once
that works; `docs/agent-guide.md` says what each scope allows.

**In the browser (admins):** Settings → Agents → create the token. The secret (`slp_...`) is shown
**once**; the page then offers ready-made connection snippets for Hermes, generic MCP clients and
the CLI, built from your base URL, and rotate and revoke buttons.

**On the host** the same with `slipcase-admin` (run inside the container, as the app's user):

```sh
docker compose exec slipcase slipcase-admin tokens create --help
docker compose exec slipcase slipcase-admin tokens list
docker compose exec slipcase slipcase-admin tokens revoke malcador
```

`--sponsor` is an existing username (default: the only active administrator). `--scope` is
repeatable and required. Optional: `--grant PERSON[:view|edit]`, `--default-person`,
`--expires-in-days N` or `--expires-at ISO8601`, `--description`, `--json`, `--token-only` (only
the secret on stdout, for a pipe; the summary goes to stderr), and `--dry-run` to validate only. Check the options for your version with
`docker compose exec slipcase slipcase-admin tokens create --help`.

**Rotate, change scopes, print the connection config.** These run the same commands as the
Settings → Agents buttons and the REST routes, and are audited as `system:admin-cli`. A token is
named by its name, id or public id.

```sh
# New secret; the old one stops working on its next request. Straight into a 0600 file:
docker compose exec -T slipcase slipcase-admin tokens rotate malcador --token-only \
  | install -m 0600 /dev/stdin ~/.config/slipcase/token

# Show, replace, widen or narrow the scopes (same rules as the API: never admin, never
# proposals:approve, nothing the sponsor does not hold; the secret is unchanged)
docker compose exec slipcase slipcase-admin tokens scopes malcador
docker compose exec slipcase slipcase-admin tokens scopes malcador --set catalog:read,catalog:write
docker compose exec slipcase slipcase-admin tokens scopes malcador --add activity:read
docker compose exec slipcase slipcase-admin tokens scopes malcador --remove catalog:write

# The Hermes config entries (url, headers, tools.include) for the token's scopes; never the secret
docker compose exec slipcase slipcase-admin tokens snippet malcador
docker compose exec slipcase slipcase-admin tokens snippet malcador --format json   # as the endpoint
# Only the HTTP entry, for the address the agent really uses (wins over the base URL)
docker compose exec slipcase slipcase-admin tokens snippet malcador --agent-url http://127.0.0.1:8080 --format hermes-http

# MCP on or off without the browser (the Settings switch; MCP_ENABLED in .env wins over it)
docker compose exec slipcase slipcase-admin mcp status
docker compose exec slipcase slipcase-admin mcp on

# The slipcasectl wheel, its dependency wheels (for the image's Python 3.12 and CPU) and the
# agent skill, shipped in the image: unpack them anywhere, no PyPI or GitHub needed
mkdir -p ~/slipcase-clients && docker compose exec -T slipcase slipcase-admin clients export \
  | tar -x -C ~/slipcase-clients
```

`snippet` prints exactly what Settings → Agents shows: `tools.include` is built from the token's
current scopes, and the token is only the `${SLIPCASE_TOKEN}` placeholder. It needs a base URL
(`slipcase-admin set-base-url`, or `--base-url URL` for one run). `create` and `rotate` also take
`--out FILE` (a **new** file, mode `0600`; an existing file is never overwritten), but the file is
written inside the container, so use it only with a path on a mounted volume; the pipe above is
the usual way.

**Keep the secret out of shell history, process lists and repositories.** Only its hash is stored,
so it cannot be shown again; if you lose it, `tokens rotate`. Write it straight into a `0600` file instead
of copying it around, by piping the command into the file:

```sh
install -d -m 0700 ~/.config/slipcase
docker compose exec -T slipcase slipcase-admin tokens create --name ci --sponsor <your-username> \
  --scope catalog:read --token-only | install -m 0600 /dev/stdin ~/.config/slipcase/token
```

**The CLI.** `slipcasectl` talks to the REST API with a token; it never opens the database. Install
it on any machine that can reach the server, from the release tag you run (or from PyPI, once
V-07 is done: `uv tool install slipcasectl==1.0.0`):

```sh
uv tool install "git+https://github.com/Elemental-Development-Engineering/Slipcase@v1.0.0#subdirectory=clients/slipcasectl"
export SLIPCASE_URL=https://slipcase.example.net
slipcasectl auth check --token-file ~/.config/slipcase/token    # or SLIPCASE_TOKEN in the environment
slipcasectl search "some title" --token-file ~/.config/slipcase/token
slipcasectl --help                                               # every command and the exit codes
```

The token comes from `SLIPCASE_TOKEN` or `--token-file PATH`, never from a flag value. Exit codes:
0 success, 2 usage, 3 auth (401/403), 4 not found, 5 conflict, 6 validation, 7 review required,
8 server error or unreachable, 9 rate limited. From a checkout, `cd clients/slipcasectl && uv run
slipcasectl --help` also works.

### 2b. Connecting an MCP agent (HTTP or stdio)

Enable MCP in Settings → Agents, or set `MCP_ENABLED=true`. Give the agent a token issued
for its task. Run it in a separate unprivileged account or on another machine. Give that
runtime access to the server URL and its token. Keep the Docker socket, host install
directory and admin commands outside its permissions. Store the token in the runtime's
secret store or in a mode `0600` file it owns. For Hermes, use `~/.hermes/.env` for
`SLIPCASE_TOKEN` and merge the generated snippet into `~/.hermes/config.yaml`.

**HTTP (preferred).** The agent connects straight to `/mcp`. Same host: use loopback
(`http://127.0.0.1:8080/mcp`); from elsewhere, HTTPS only. Hermes (`~/.hermes/config.yaml`; Hermes
fills `${SLIPCASE_TOKEN}` from its env file when it connects). The `tools.include` allowlist depends on the token's scopes
(write and proposal tools appear only for tokens that hold those scopes; `docs/agent-guide.md`
has the scope-to-tool table), so take it from the token's generated snippet
(`slipcase-admin tokens snippet <name>`, or Settings -> Agents):

```yaml
mcp_servers:
  slipcase:
    url: "http://127.0.0.1:8080/mcp"
    headers:
      Authorization: "Bearer ${SLIPCASE_TOKEN}"
    tools:
      # The tools this token's scopes allow; copy the list from Settings -> Agents -> Snippets.
      # A catalog:read + activity:read token gets these seven:
      include: [catalog_search, catalog_get_work, catalog_get_release, catalog_get_holding, catalog_get_reference_data, catalog_query_activity, catalog_resolve_barcode]
```

**stdio (for clients that can only launch a command).** `slipcasectl mcp` is a local MCP server
that forwards every request to `<SLIPCASE_URL>/mcp` with the token, so the agent sees exactly
the server's tools and the server enforces every rule. Install `slipcasectl` (2a) **as the
agent's account** (`uv tool install` puts it in `~/.local/bin`), then point the client at it.
The token comes from the environment or a token file, never from `args`. Hermes:

```yaml
mcp_servers:
  slipcase:
    command: "/home/malcador/.local/bin/slipcasectl"
    args: ["mcp"]
    env:
      SLIPCASE_URL: "http://127.0.0.1:8080"
      SLIPCASE_TOKEN: "${SLIPCASE_TOKEN}"
    tools:
      # The tools this token's scopes allow; copy the list from Settings -> Agents -> Snippets.
      # A catalog:read + activity:read token gets these seven:
      include: [catalog_search, catalog_get_work, catalog_get_release, catalog_get_holding, catalog_get_reference_data, catalog_query_activity, catalog_resolve_barcode]
```

To keep the token out of the client's config entirely, use a token file instead of the `env`
token: `args: ["mcp", "--token-file", "/home/malcador/.config/slipcase/token"]` (one line, the
token only, `chmod 600`). A generic MCP JSON client takes the same values:

```json
{ "mcpServers": { "slipcase": {
    "command": "/home/malcador/.local/bin/slipcasectl",
    "args": ["mcp", "--token-file", "/home/malcador/.config/slipcase/token"],
    "env": { "SLIPCASE_URL": "http://127.0.0.1:8080" } } } }
```

Check the bridge by hand, as the agent's account: `SLIPCASE_URL=... slipcasectl mcp
--token-file ~/.config/slipcase/token </dev/null` exits at once with `0` when it connected, or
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

Slipcase looks up book and film data only when an admin switches a provider on, and only to
suggest: it never invents an edition or a disc pressing. Nothing is sent to a provider until you
enable it. The setup form (section 2 step 4) offers Open Library, ticked by default; everything
else is switched on in Settings → Metadata sources.

| Provider | Covers | Key | Enable |
|---|---|---|---|
| Open Library | books (ISBN lookup, covers) | none | The setup form, Settings → Metadata sources, or `PROVIDERS_ENABLED=openlibrary`. Set `OPENLIBRARY_CONTACT` (an email or URL) so Open Library can reach you if your install misbehaves. |
| TMDB | films and TV (Work-level data and artwork) | **your own** (none ships with Slipcase) | Create a free account at themoviedb.org, then its Settings → API page (https://www.themoviedb.org/settings/api): copy the "API Read Access Token" (starts `eyJ`) or the v3 "API Key". Paste it into Slipcase's Settings → Metadata sources → "TMDB API key": saving tries the key with TMDB (a refused key is not stored) and switches TMDB on. No `.env` edit and no restart: the next lookup uses it. |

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
  file copied by hand (`current/db/catalog.sqlite3`) does not contain it either.
- TMDB's terms require crediting TMDB; Slipcase shows the credit under "About data sources".
- `PROVIDERS_OFFLINE=true` is a kill switch: no outbound provider request at all; answers come
  from the local cache. A provider outage never blocks manual entry (`docs/resilience.md`).
- Setting `PROVIDERS_ENABLED` locks the on/off switches in Settings; leave it unset to manage them
  in the UI.
- A TMDB lookup by a DVD or Blu-ray barcode is expected to give "No match": TMDB describes
  titles, not disc pressings. Search by title instead, and confirm the format yourself.

## 3. Network profiles

Slipcase never requests certificates from anywhere, opens no ports on your router, and must
not be exposed broadly to the internet. Inside the container it listens on HTTP `PORT` (8080)
unless you configure operator TLS. Compose publishes that port on the home network. Set
`SLIPCASE_BIND=127.0.0.1` to restrict access to the host for Tailscale Serve or a host proxy.

### Profile 1: reverse proxy container on the same Docker network

Caddy, Traefik, Nginx Proxy Manager and similar. Keep `compose.yaml` as shipped. Set
`SLIPCASE_BIND=127.0.0.1` in `.env` so the published ports answer on the host only (the proxy is
then the way in from the network), attach the service to the proxy's network in
`compose.override.yaml`, and point the proxy at `slipcase:8080`:

```yaml
services:
  slipcase:
    networks: [default, proxy]
networks:
  proxy:
    external: true
```

Caddy example: `slipcase.example.net { reverse_proxy slipcase:8080 }`.

- Preserve the browser's Host including its port (nginx: `proxy_set_header Host $http_host;`).
- Pin the proxy container's exact IP, for example `TRUSTED_PROXIES=172.18.0.2`, and configure
  the proxy to overwrite forwarded headers. Slipcase then uses valid forwarded client IPs and
  the forwarded scheme. Enable `TRUST_FORWARDED_HOST=true` only if the proxy overwrites
  `X-Forwarded-Host` with the validated original authority.
- Open the setup link through the proxy's address, so that becomes the base URL. If you set up
  at another address first, add the proxy's name under **Settings → Other addresses** (or make it
  the address in **Settings → Address**, or set `BASE_URL=https://slipcase.example.net`).

### Profile 2: host proxy or Tailscale Serve

A proxy running on the host (or `tailscale serve`) forwards to `http://127.0.0.1:<http port>`.
Set `SLIPCASE_BIND=127.0.0.1` in `.env` (installer: `--local-only`) if the app should answer
only through the proxy; leave it to keep the HTTP address on your home network
too.

When Tailscale HTTPS certificates are enabled for your tailnet, run the following with the
port from your install:

```sh
tailscale serve --bg http://127.0.0.1:8080
tailscale serve status
```

For an already claimed instance, add the reported host in Settings → Other addresses or
via `docker compose exec slipcase slipcase-admin hosts add NAME`. To take the route down,
run `tailscale serve --https=443 off`.

Set the effective base URL to the external HTTPS origin, including any non-default port,
so requests with that Host receive secure session cookies. To use the forwarded client IP
and scheme, pin the proxy's exact peer IP. Trust the Docker gateway only when publishing to
loopback: Docker can present other clients with that same source IP.

Host proxies reach the container from the Docker bridge gateway of the install's Compose project
(`<project>_default`; `slipcase_default` for `~/slipcase`), not from `127.0.0.1`. To trust it:

```sh
docker network inspect slipcase_default --format '{{(index .IPAM.Config 0).Gateway}}'
# e.g. 172.18.0.1  ->  TRUSTED_PROXIES=172.18.0.1 in .env, then: docker compose up -d
```

Open the setup link at the `ts.net` address; if Slipcase is already set up, add that name under
Settings → Other addresses (or `slipcase-admin hosts add`, below).

### Profile 3: LAN with built-in TLS (your own certificate)

For a household LAN with no proxy and a certificate you already have. Supply your own certificate
and key (section 4), mount them read-only, and publish on the LAN address only. With these set,
`PORT` itself speaks HTTPS with the supplied certificate:

```yaml
services:
  slipcase:
    ports: !override
      - "192.168.1.10:8080:8080"      # your LAN IP; not 0.0.0.0
    volumes:
      - ./data:/data
      - ./backups:/backups
      - ./certs:/certs:ro
```

```ini
PORT=8080
TLS_CERT_FILE=/certs/slipcase.crt
TLS_KEY_FILE=/certs/slipcase.key
BASE_URL=https://slipcase.lan:8080
```

The key must be readable by the container UID. Restrict access with the host firewall to the LAN
or Tailscale interface. **Never forward the port from your router.**

### Host allowlist and `BASE_URL`

Once the first account exists (or a base URL is configured), Slipcase answers to these
addresses, each on any port, with no other configuration:

- the host of the base URL, if one is configured;
- `localhost`, `127.0.0.1` and `[::1]`;
- any private IP address typed as numbers: home LAN addresses (`192.168.x.x`, `10.x.x.x`,
  `172.16.x.x` to `172.31.x.x`), Tailscale `100.x.y.z` and IPv6 `fd…`/`fe80…` addresses. So
  `http://192.168.1.20:8090` keeps working beside an `https://…ts.net` base URL;
- every name under **Settings → Other addresses** (admin only, applies from the next request,
  no restart) and in `ALLOWED_HOSTS` (shown read-only in that list).

Any other name, for example a proxy name that is not the base URL, needs adding under Settings
→ Other addresses, or from the host with
`docker compose exec slipcase slipcase-admin hosts add NAME` (also `hosts list` and
`hosts remove NAME`; same checks and audit as Settings). The installer does this for the
Tailscale name it sets up. Signing in and saving work from every one of these addresses:
the app checks that a change comes from the page on the address the browser is using. A session
started on a plain `http://` address works there, and also on the `https://` address of the same
host (cookies are not separated by port). A session started on an `https://` address uses its own
cookie, `__Host-slipcase_session`, marked `Secure`, so it never reaches a plain-HTTP page and
never stops you signing in over `http://` in the same browser. Signing out on the `https://`
address signs that browser out of both.

A browser that opens a blocked address sees a short page saying so (status 400); scripts get the
`400 HOST_NOT_ALLOWED` JSON error. Until the first account exists, the check is relaxed so the
wizard works through any proxy hostname or LAN IP, and `slipcase-admin doctor` warns while that
lasts; it ends with the claim even when setup stored no base URL (for example a setup on
`http://localhost`). A wrong or lost value is recoverable with `slipcase-admin set-base-url URL` or the
`BASE_URL` env var. Setting `BASE_URL` (or **Settings → Address**) is also recommended when an agent connects locally on `127.0.0.1` for a household using LAN or Tailscale HTTPS, so agent `ui_url` links use the household's external origin rather than `127.0.0.1` (localhost links will not work for remote humans receiving links via Discord or other agent interfaces).

## 4. HTTPS on phones

Browsers expose the camera only in a secure context. Plain `http://192.168.x.x` does **not**
qualify, so live scanning needs one of:

| Option | How |
|---|---|
| Existing reverse proxy | Profile 1 with a real or internal-CA certificate |
| Tailscale Serve | Profile 2; certificates are automatic on `*.ts.net` |
| Built-in TLS | Profile 3 with `tailscale cert <host>.<tailnet>.ts.net`, an internal CA such as step-ca, or mkcert with its root CA installed on every phone |

Open the HTTPS address on each phone, sign in, and allow camera access. Agents on other
machines should also use the trusted HTTPS address.

**Plain-HTTP fallback.** Over `http://` on the LAN the scanner screen offers photo capture: the
phone's camera app takes a picture of the barcode and it is decoded on the device. Typing the
number always works. Over plain HTTP the session cookie (`slipcase_session`) lacks `Secure` (a
browser would refuse it), and `doctor` and the diagnostics page warn. Keep it to a trusted LAN.

## 5. Upgrades

With the host CLI, run `~/slipcase/slipcase update --version v1.0.1` or
`~/slipcase/slipcase update --bundle /path/to/bundle`. It verifies the target release files,
takes a pre-update backup, saves the previous Compose file, and checks readiness after starting.
Rerun `install.sh` from the target release to refresh the host CLI itself.

Read the [changelog](../CHANGELOG.md) for the target release. From the install directory,
keep the currently pinned Compose file and take a full archive before upgrading with Compose.

```sh
cd ~/slipcase
cp compose.yaml compose.yaml.before-update
docker compose exec slipcase slipcase-admin backup --keep pre-update
```

Record the archive path and SHA-256 printed by the command. Copy the archive off-host.
Download the new release's installer and run `sh install.sh --dir "$HOME/slipcase" --version v1.0.1`
from the directory where you downloaded it. For a side-loaded update use `--bundle /path/to/bundle`.
The installer verifies and replaces the release Compose file, uses the saved `.env` and override,
runs `docker compose up -d` and checks `/readyz`.

For a manual upgrade, verify the target release's Compose file as in section 2, replace
`compose.yaml`, then run:

```sh
docker compose pull
docker compose up -d
docker compose ps
docker compose logs --tail 50 slipcase
docker compose exec slipcase slipcase-admin doctor
```

With `AUTO_MIGRATE=true` (the default), the app takes a pre-migration database snapshot and
migrates on start. With `AUTO_MIGRATE=false`, stop the service and run `docker compose run
--rm slipcase slipcase-admin migrate` before starting it. Check `/readyz` and
`/api/v1/version` at your published address. Then open a Work with photos and check your agent
connection. If using the stdio bridge, update `slipcasectl` and compare its tool allowlist
with Settings → Agents.

A failed migration leaves the database at its previous schema. See the migration error in the
Compose logs. To roll back after a successful upgrade, use the previous Compose file with the
matching pre-update backup. Set `ARCHIVE` to the archive's path inside the container and `SHA`
to the recorded checksum.

```sh
docker compose stop slipcase
cp compose.yaml.before-update compose.yaml
docker compose run --rm slipcase slipcase-admin restore "$ARCHIVE" --verify-only --expect-sha256 "$SHA"
docker compose run --rm slipcase slipcase-admin restore "$ARCHIVE" --force --no-migrate --expect-sha256 "$SHA"
docker compose up -d
```

Restoring the pre-update archive replaces catalog changes made since the backup. Make a
safety archive of the current catalog before rolling back if you need those changes.
Rotate agent tokens after the restore. [Restore instructions](#restore)

## 6. Backup, restore and export

Slipcase writes **full backup archives**: one zip per backup holding a consistent database
snapshot, every photo the catalog references, a `manifest.json` with a SHA-256 for every file,
and a JSON plus CSV export of the same data (api-contract §15.3). Archives are written atomically
to `/backups` (`BACKUP_DIR`) and named `slipcase-backup-<YYYYMMDDTHHMMSSZ>-<id>.zip`. If
`/backups` is not mounted or not writable, they go to `/data/backups` and Settings warns.

**What is not in an archive:** `/data/secrets/`, operator TLS files,
photos staged for AI analysis, temporary files,
sessions, and the agent tokens' secret hashes (section "Accounts, sessions and tokens" below).
**What is in it:** password hashes and personal reading and viewing history. Treat an archive as
being as private as the data directory: it is written `0600`, and off-host copies should be encrypted.

**Record each archive's SHA-256 off the host.** The checksums inside an archive detect damage
(a bad disk, a truncated copy), not tampering: anyone who can write `/backups` can change an
archive and its manifest together. `slipcase-admin backup` prints the whole file's SHA-256, and
Settings → Backups shows it with a **Copy** button. Keep it somewhere the backup location's users
cannot write (a password manager entry, a note on another machine), and restore with
`--expect-sha256 <that hash>` (section "Restore"). This matters most when `/backups` is a shared
or writable NAS folder.

### Backups on demand

- **Settings → Backups → Back up now** (admins). The page shows the last backup, its size, time
  and SHA-256, any failure, the destination, the schedule and the archives present.
- **CLI**, safe while the app runs: run from the install directory.

  ```sh
  docker compose exec slipcase slipcase-admin backup            # writes one archive, prints a summary
  docker compose exec slipcase slipcase-admin backup --dry-run  # size estimate and what retention would prune
  docker compose exec slipcase slipcase-admin backup --keep before-move   # a kept archive (below)
  docker compose exec slipcase slipcase-admin backup --list-kept          # kept archives, size and date
  docker compose exec slipcase slipcase-admin backup --mark-kept NAME.zip --keep KIND
  ```

  A **kept archive** (`slipcase-backup-…-kept-KIND.zip`, KIND like `pre-update`: lowercase
  letters, digits and `-`) is never counted or pruned by retention, and writing one prunes nothing;
  it stays until you delete it. `--mark-kept` keeps an existing archive of this instance (a rename
  next to it; another instance's archive in a shared backup directory is refused). `--mark-kept`
  and `--list-kept` work without the database (`--json` for a machine-readable answer).

  **Kept archives are full copies of the catalog, every photo included, and nothing ever
  removes them**: retention does not count or prune them, and **Settings → Backups does not show
  them**, so they can quietly fill the backup disk. List them, with their sizes, and delete the
  ones you no longer need:

  ```sh
  docker compose exec slipcase slipcase-admin backup --list-kept   # name, kind, date, size
  docker compose run --rm --no-deps --entrypoint sh slipcase -c 'rm "/backups/$1"' sh slipcase-backup-<time>-<id>-kept-<kind>.zip
  ```

  The default mount maps `/backups` to `~/slipcase/backups` on the host. Keep the latest
  pre-update archive until you are ready to retire the previous release.

- **API:** `POST /api/v1/admin/backups` (admin; `?dry_run=true` for the plan), then poll the
  returned job. `GET /api/v1/admin/backups` gives the status.

While the snapshot is taken (usually well under a second), a new write never waits: it gets an
immediate `503 MAINTENANCE_IN_PROGRESS` with `Retry-After`, and nothing is stored. (Writes that
were already running finish first; the backup waits for them.) Reads continue. The web app
retries such a change once by itself after `Retry-After`; `slipcasectl` and other API clients
show the message, so retry the write after a few seconds (the same `Idempotency-Key` never
duplicates it).

### Schedule and retention

| Variable | Default | Meaning |
|---|---|---|
| `BACKUP_SCHEDULE` | `daily` | `off`, `hourly`, `daily` or `weekly`. A backup is queued once the newest backup (of any kind, manual included) is that old. Runs in the background job worker (`JOBS_ENABLED=true`). |
| `BACKUP_RETENTION` | `7` | Archives to keep (1–1000). After each backup, older archives beyond this count are deleted. |

Both are environment settings, shown read-only in Settings. **Retention deletes only this
instance's archives:** a file is removed only if its name matches `slipcase-backup-*.zip` and its
manifest confirms that this installation (its `/data/instance-id`) wrote it under that name.
Anything else in `/backups` is never touched, including your own copies, renamed archives,
archives of another Slipcase instance sharing the folder (a restore drill, a second household)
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
with the reason, `slipcase-admin backup` prints it as a warning, `backup --dry-run` (and the
dry-run API) reports it as a warning, and `slipcase-admin doctor` prints an `instance_id` line that
names the file. An archive without an id is never pruned, so nothing is lost, but the archives pile up
until you fix it. To fix it, stop the app, then either repair the file's owner and mode (the
container user, `0600`) or **delete it**; the next backup makes a new id. `data/` is private to the
container's user, so do either inside the container, for example
`docker compose run --rm --no-deps --entrypoint sh slipcase -c 'rm /data/instance-id'`. Delete it only if no
other Slipcase instance shares `/backups`: the archives the old id wrote are then no longer this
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
  rsync -a --ignore-existing ~/slipcase/backups/slipcase-backup-*.zip nas:/volume1/slipcase/
  ```

  Encrypt the copy if it leaves your network (`restic`, `borg` or `age` all work; the archive is a
  plain zip).

### Restore

Make a final backup if you need to keep changes made since the archive. Set `ARCHIVE` to the
archive path inside the container and `SHA` to the digest you recorded off-host.

With the host CLI, verify with `~/slipcase/slipcase restore "$ARCHIVE" --verify-only --expect-sha256 "$SHA"`.
Apply with `~/slipcase/slipcase restore "$ARCHIVE" --force --expect-sha256 "$SHA"`. The helper stops
the service for an applied restore and starts it after success. For Compose, run the steps below
from the install directory.

```sh
docker compose exec slipcase slipcase-admin backup
docker compose stop slipcase
docker compose run --rm slipcase slipcase-admin restore "$ARCHIVE" --verify-only --expect-sha256 "$SHA"
docker compose run --rm slipcase slipcase-admin restore "$ARCHIVE" --force --expect-sha256 "$SHA"
docker compose up -d
```

Both restore and verification take the target's catalog lock. To verify while the server runs,
supply a separate scratch directory with `--data-dir`. Allow disk space for a private copy of the
archive, the extracted files and migration work. Verification checks file sizes and hashes,
SQLite integrity, foreign keys, row counts and image references. The report includes image
problems already declared by the backup. Use `--no-migrate` to preserve the archived schema.

Restore publishes a verified database and its images together by replacing the relative symlink
`/data/current`. Exit 75 means the target is in use. Exit 76 means the restore was refused
before publication. Exit 77 reports a problem finalizing a published catalog. A failure removing
the previous generation appears as a warning. After a process or host interruption, inspect
`readlink /data/current` inside the container. Startup and offline `slipcase-admin doctor`
remove abandoned staging directories. The server can open the selected generation immediately.

`slipcase-admin restore --status --json` reads `locks/restore-record.json` and reports
`none`, `completed` or `unreadable`. The completion record includes the archive SHA-256,
generation, completion time and warnings. People sign in again after a restore. Rotate the
restored agent tokens before reconnecting agents.

### Test a restore on a scratch instance

A backup you have never restored is a hope, not a backup. Restore an archive into a second,
throwaway install now and then. The drill has its own data **and its own backups directory**: the
live `~/slipcase/backups` is never mounted into it, so nothing the drill does can write to,
or prune, the live archives. These steps assume the installer's layout (`~/slipcase`, owned by
you); on a hand-made install use your own directory.

1. **Make the drill's directories and configuration, before any `run` or `up`.** Its `.env` is the
   live one without the public address (`BASE_URL`, `TRUSTED_PROXIES`), the listening port and TLS
   files (`PORT`, `TLS_*`), the AI settings (`AI_*`), every `BACKUP_*` line, and what the installer
   wrote for the live install (`COMPOSE_PROJECT_NAME`, the `SLIPCASE_*` bind and port settings, and
   forwarded Host trust), with the background jobs, the schedule and MCP switched off,
   and `BACKUP_DIR` pointing at the drill's own `./backups` mount. The release rehearsal's drill
   ([guides/release-verification.md](guides/release-verification.md) 7.3) strips the same list.
   Its `compose.yaml` is the live one unchanged; the last lines of its `.env` give it its own
   project name (so its own container, `slipcase-drill`) and its own loopback ports. `PUID` and
   `PGID` carry over. On Docker Desktop, create the named-volume override from step 1a with
   the drill's own project name. Leave live override settings such as NAS mounts out of the drill.

   ```sh
   mkdir -p ~/slipcase-drill/backups && mkdir -m 0700 ~/slipcase-drill/data
   cd ~/slipcase-drill
   install -m 0600 /dev/null .env
   grep -vE '^(BASE_URL=|TRUSTED_PROXIES=|PORT=|TLS_|BACKUP_|AI_|MCP_ENABLED=|JOBS_ENABLED=|COMPOSE_PROJECT_NAME=|SLIPCASE_|TRUST_FORWARDED_HOST=)' ~/slipcase/.env >> .env
   printf '%s\n' JOBS_ENABLED=false BACKUP_SCHEDULE=off BACKUP_DIR=/backups MCP_ENABLED=false >> .env
   printf '%s\n' COMPOSE_PROJECT_NAME=slipcase-drill SLIPCASE_BIND=127.0.0.1 SLIPCASE_HTTP_PORT=8081 >> .env
   cp ~/slipcase/compose.yaml compose.yaml
   docker compose config | grep -E 'container_name|published|/backups'   # slipcase-drill, 8081, ./backups
   grep -E '^(JOBS_ENABLED|BACKUP_SCHEDULE|BACKUP_DIR|MCP_ENABLED)=' .env
   ```

2. **Copy the one archive you want to test** into the drill's backups directory (a copy, so the
   live archives stay out of the drill), then restore and start:

   ```sh
   install -m 0600 ~/slipcase/backups/slipcase-backup-<time>-<id>.zip backups/
   SHA=<the SHA-256 recorded when the backup was made>
   docker compose run --rm slipcase slipcase-admin restore /backups/slipcase-backup-<time>-<id>.zip --expect-sha256 "$SHA" --json
   docker compose up -d
   curl -fs --retry 60 --retry-delay 1 --retry-all-errors http://127.0.0.1:8081/readyz || echo "not ready after a minute: see docker compose logs slipcase"
   ```

   If you would rather not copy a large archive, mount the live directory **read-only** instead:
   put `- ~/slipcase/backups:/live-backups:ro` under `volumes:` in the drill's `compose.yaml`
   and restore `/live-backups/slipcase-backup-<time>-<id>.zip`. Never mount it read-write.

Sign in on `http://127.0.0.1:8081` (an SSH tunnel works from a laptop), search for a title, and
open a photo. Then remove the drill instance:

```sh
cd ~/slipcase-drill && docker compose down
rm -rf ~/slipcase-drill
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
- **CLI:** `docker compose exec slipcase slipcase-admin export --format csv --out /backups/catalog.csv.zip`.

Every backup archive also contains both exports (`export/`), so an archive can be read without
Slipcase. There is no import in this version (api-contract §15 B11).

### Disaster recovery runbook

Pick the row that matches what happened. Every recovery starts from an archive, so the three
habits that make it work are the schedule (section "Schedule and retention"), an off-host copy
(section "Off-host copies") and one restore drill you have actually done.

| What happened | Recovery |
|---|---|
| A bad edit or a deleted record you want back | Restore the newest archive from before it into a **scratch instance** ("Test a restore on a scratch instance"), find the record there, re-enter it in the live instance. Do not restore over the live catalog for one record. The export (CSV or JSON, inside every archive) is the readable way to look. |
| The container will not start after an upgrade | Section 5: a failed migration leaves the database untouched, so put the previous `compose.yaml` back. Otherwise restore the pre-upgrade archive with `--no-migrate`. |
| The database is corrupt or `/data` is gone, host still fine | Install directory and `.env` are intact. `docker compose stop slipcase`, restore the newest archive into an empty `data/` (steps below), start, rotate agent tokens. |
| The disk or the whole host is lost | Install the same release on a new host (the installer with `--version`, or section 2 by hand; bring your saved `.env` if you have it), copy the newest archive onto it, stop the app, `restore` (with `--force` if the new install has already started and made an empty catalog), start. Re-do HTTPS (section 3) and set the same base URL (`slipcase-admin set-base-url`). Rotate every agent token and put the new secrets in the agents' configuration. People sign in with their old passwords. |
| You lost your only copy of `.env` | Everything in it is configuration, not data: run the installer again in the same directory (it writes a new `.env` and keeps `data/`), or recreate it from `.env.example`. Provider and AI keys are issued by those services, so re-enter them. |
| An archive will not verify (`restore --verify-only` reports a checksum or manifest problem) | Do not restore it. Try the next older archive; keep your off-host copies for this reason. If the copy was damaged in transit, compare its SHA-256 with the one `slipcase-admin backup` printed (`--verify-only --expect-sha256 <hex>` does both checks). |
| `--expect-sha256` refuses an archive that otherwise verifies | The file is not the one you recorded: it was replaced or changed after the backup. | Do not restore it. Use an off-host copy whose hash matches, and find out who can write `/backups`. |

Restore onto an empty directory:

```sh
cd ~/slipcase
docker compose stop slipcase
mkdir -m 0700 data                                            # empty, owned by you, the PUID in .env (move a bad data/ aside first)
cp /path/to/slipcase-backup-<time>-<id>.zip backups/
SHA=<the SHA-256 recorded when the backup was made>
docker compose run --rm slipcase slipcase-admin restore /backups/slipcase-backup-<time>-<id>.zip --expect-sha256 "$SHA" --json
docker compose up -d
curl -fs --retry 60 --retry-delay 1 --retry-all-errors http://127.0.0.1:8080/readyz || echo "not ready after a minute: see docker compose logs slipcase"
```

Afterwards check the restore report (`integrity_check: ok`, `counts_match_manifest: true`,
`image_problems: []`), open a photo, and rotate the tokens it lists in `agent_tokens_to_rotate`.

**Locked out.** `slipcase-admin reset-password <username>` sets a new password for any user
from the host, so a sole administrator who lost theirs recovers without a restore (section 8,
"Lost the admin password"). Keeping **two** administrator accounts and a password manager is
still the better habit.

### Never

Never `cp` a live SQLite file (it ignores the `-wal` sidecar), and never delete the Docker volume
or `~/slipcase/data` without a verified, off-host archive.

## 7. Configuration reference

All variables are optional and unprefixed (ADR-0010). A variable that is set overrides the UI
setting, which then shows as read-only (env-locked), so `.env.example` ships with every line
commented out: uncomment only what you want to lock. The defaults below apply when a variable is
unset. See `.env.example` for comments.

| Variable | Default | Purpose |
|---|---|---|
| `BASE_URL` | unset (wizard asks) | Public URL for links and agent snippets. An HTTPS base URL marks requests with a matching Host and port as HTTPS. A Host header without a port matches an HTTPS base URL on port 443. Preserve the external Host when proxying |
| `PORT` | `8080` | Listen port inside the container |
| `TZ` | `UTC` | Household timezone |
| `DATA_DIR` / `BACKUP_DIR` | `/data` / `/backups` | In-container paths |
| `TLS_CERT_FILE` / `TLS_KEY_FILE` | unset | Built-in HTTPS with your own certificate on `PORT` (set both, Profile 3) |
| `TRUST_FORWARDED_HOST` | `false` | Accept forwarded Host from a trusted proxy that overwrites the header |
| `TRUSTED_PROXIES` | unset | Pin the exact IP of each trusted proxy. Forwarded client IP and scheme are honoured |
| `ALLOWED_HOSTS` | unset | Extra host names, merged with Settings → Other addresses and `slipcase-admin hosts` (private IP addresses, localhost, and the base URL host never need listing). Once the first account exists, any other name gets "Slipcase does not answer to this address" |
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
| `BACKUP_RETENTION` | `7` | Archives kept, 1–1000; retention deletes only Slipcase's own archives (section 6) |
| `LOG_LEVEL` | `info` | Log verbosity |
| `AUTO_MIGRATE` | `true` | Migrate (after a snapshot) at start |

The active files are `current/db/catalog.sqlite3` and `current/images/{originals,variants}/`.
`current` points to `catalogs/<generation>`. First open promotes the legacy top-level `db/`
and `images/` into `catalogs/initial/`. If the old version recorded an unfinished restore,
finish recovery with that version before upgrading. Locks, secrets, TLS files, backup work in `tmp/`,
AI uploads in `ai-staging/`, and the installation's `instance-id` live outside the generation.

## 8. Troubleshooting

Run `docker compose exec slipcase slipcase-admin doctor` from the install directory. It checks data-directory permissions,
network/FUSE filesystems, backups sharing the data disk, the certificate, and a missing base URL.

| Symptom | Cause and fix |
|---|---|
| Container exits and restarts; log says the data directory is not writable (path, UID:GID, `chown` command) | Host dir not owned by the `user:` UID. Run the `chown` the log prints (`sudo chown -R UID:GID data backups`); check `ls -ln`. `docker compose ps` shows it as restarting/starting (never healthy), so read the log. If storage breaks while running, `/readyz` returns 503 with a storage error code. |
| Container exits (status `75`) and restarts every few seconds; it says "another Slipcase server or a restore is using the catalog in /data" | Two copies of Slipcase were pointed at the same catalog, or a restore or `migrate` is still running. See "One server per catalog" below. |
| `read-only file system` errors | Something writes outside `/data`, `/backups`, `/tmp`. Report it; do not drop `read_only`. |
| Lost the setup link, or no setup code in the log | Run `docker compose logs slipcase` to find the code. If it rotated away while setup is pending, restart with `docker compose restart slipcase` to generate a new code. After setup, sign in. |
| `400 HOST_NOT_ALLOWED`, or a page saying Slipcase does not answer to this address | The name in the address bar is not the base URL host, not a private IP address and not in the allowlist. Open Slipcase at its usual address (or by its LAN IP) and add the name under Settings → Other addresses, with `docker compose exec slipcase slipcase-admin hosts add NAME`, or in `ALLOWED_HOSTS`; make the proxy preserve `Host`. `doctor` warns about a certificate name the app would refuse. Recover with `slipcase-admin set-base-url URL`. |
| `403 CSRF_FAILED` on login or setup | The browser's `Origin` does not match the address the app sees: a proxy rewriting `Host` (or adding its own port), or plain `http://` on the base URL's `https` name. |
| Wrong client IP, or session cookie lacks `Secure` behind a proxy | `TRUSTED_PROXIES` is not set (optional for a host proxy or Tailscale: §3 Profile 2 has the trade-off) or wrong; use the address the app sees (the bridge gateway for host proxies). |
| `Compose project … is already used in another directory` or `Conflict. The container name … is already in use` | Choose a distinct Compose project name for the second install. See "Two installs on one computer" below. |
| Camera button missing or "permission denied" on phone | Not a secure context. Use HTTPS (section 4): set up a reverse proxy or Tailscale Serve, or use photo capture. |
| Safari: no "visit this website" link, only "Go Back" | Not expected for this certificate; note the iOS version and the exact text and report it (`docs/verification-pending.md` V-19). Meanwhile use photo capture or a Profile 1-3 certificate. |
| `/readyz` 503 after upgrade | `AUTO_MIGRATE=false` and migrations pending: stop the app, `docker compose run --rm slipcase slipcase-admin migrate`, start it (§5). |
| Pull fails with `unauthorized` / `denied` / `manifest unknown` | The image tag does not exist: check the `image:` line in `compose.yaml` against the release you downloaded it from (`grep image: compose.yaml`), and that you did not edit it. The package is public and needs no login. |
| Unhealthy but serving | Wrong `PORT` or TLS settings versus the healthcheck; `docker compose exec slipcase python -m slipcase.healthcheck`. |
| Writes by the server invisible to `slipcase-admin` (or the reverse), or odd SQLite locking, on macOS/Windows | Docker Desktop bind mount. Use a named volume for `/data` (section 2, step 1a). |
| Slow or corrupt DB on a NAS path | `data/` must be on local disk. Move it; restore from a snapshot if needed. |

### One server per catalog

Only one Slipcase server may use a catalog at a time, and never while a restore (or
`slipcase-admin migrate`) is running on it; two at once could damage it, for example when a
newer version updates the database under an older one. The app makes sure of this itself, with a
lock file (`/data/locks/catalog.lock`) that the computer releases on its own when the process
stops, so there is nothing to clean up by hand. If a second server is started on the same
catalog, it does not start: it prints ``Slipcase did not start: another Slipcase server or a
restore is using the catalog in /data. Stop the other one first (find it with `docker ps`), then
try again.`` and waits 5 seconds, then exits with status `75` (a container with `restart:
unless-stopped` keeps retrying, slowly, until the other one is gone). `slipcase-admin restore`,
`restore-snapshot` and `migrate` refuse the same way, with `error:` and the same sentence, and
exit `75` at once. To fix it, run `docker ps` and stop the other container that uses this
catalog (often a leftover from an earlier install, update or hand-written compose file), or wait
for the restore to finish. On a filesystem that cannot lock files (some network shares), this
check logs one warning instead of refusing; keep `data/` on local disk, which SQLite and the
backup locks need anyway.

### Two installs on one computer

Give each Compose project its own directory, name and port. On Docker Desktop the project name
also scopes its catalog volume.

```sh
sh install.sh --dir ~/slipcase-lab --name slipcase-lab --port 18100 --local-only
cd ~/slipcase-lab
docker compose ps
```

Run maintenance commands from the intended install directory. If moving a catalog to a
different host, project or mount type, take a verified backup and restore it into the target
project. Use separate tokens and client configurations for agents connected to each instance.

### Lost the admin password

You do not need a restore. On the host, as the operator (anyone who can run `docker exec` already
owns the data, so this needs no old password):

```sh
cd ~/slipcase                                                     # the install directory
install -m 0600 /dev/null ~/newpw && ${EDITOR:-nano} ~/newpw      # one line: the new password, 12+ characters
docker compose exec -T slipcase slipcase-admin reset-password <username> --password-stdin < ~/newpw
shred -u ~/newpw 2>/dev/null || rm -f ~/newpw                     # do not leave it lying around
```

The container's filesystem is read-only, so the password goes in on standard input (`-T`, no
terminal) rather than as a copied file. Only the first line is read; its trailing newline is
dropped. `--password-stdin` and `--password-file` cannot be combined.

Or interactively (twice, no echo): `docker compose exec -it slipcase slipcase-admin reset-password <username>`.
The user's sessions are all revoked, so they sign in again with the new password; the reset is in
the audit log as `user.password_reset` (never the password). It works for any role. If sign-in
still says `429 RATE_LIMITED`, wait out `retry_after_seconds` or `docker compose restart slipcase`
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
| Asked to sign in after switching to HTTPS | Sign in at the HTTPS address to establish a secure session. |
| `401 UNAUTHENTICATED`, `invalid_setup_code` | A wrong or stale setup code. | Find the current code with `docker compose logs slipcase \| grep "SLIPCASE SETUP CODE"`. A restart generates a fresh code while setup is pending. |
| `409 SETUP_ALREADY_COMPLETE` | The instance already has an admin. | Sign in instead. |
| `400 HOST_NOT_ALLOWED` | The name you used is not one Slipcase answers to. Private IP addresses (LAN, Tailscale) always work. | Use the usual address or the LAN IP, then add the name under Settings → Other addresses (or `slipcase-admin hosts add`, or `ALLOWED_HOSTS`); make the proxy keep the `Host` header. Recover with `slipcase-admin set-base-url`. |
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
| `503 SCHEMA_NOT_READY` / `/readyz` 503 | Migrations are pending (`AUTO_MIGRATE=false`) or the last one failed (the database is untouched). | Stop the app, run `slipcase-admin migrate` in a one-off container, start it (§5); or §5 for a failed migration. |
| `503 STORAGE_UNAVAILABLE`, `reason: disk_full` | The data volume is full; nothing was stored. | Free space (`df -h ~/slipcase`), then retry; a retry with the same `Idempotency-Key` never duplicates. |
| `503 STORAGE_UNAVAILABLE` with a path | `/data` is not writable by the container user. | The `chown` command in the log (§8 table above). |
| `503 STORAGE_UNAVAILABLE`, `reason: database_busy` | Another process (usually a long `slipcase-admin` command) held the database write lock for more than 5 s. Nothing was stored. | The web app retries the change once after `Retry-After: 1`; otherwise retry yourself. A retry with the same `Idempotency-Key` never duplicates. If it repeats, find the other process (`docker compose exec slipcase ps`) and let it finish. |
| `503 MAINTENANCE_IN_PROGRESS` | A backup snapshot is holding writes for a moment (usually under a second). Nothing was stored. | The web app retries the change once after `Retry-After` and shows this message only if that fails too. `slipcasectl` does not retry: it shows the message. Retry in a few seconds; the same `Idempotency-Key` never duplicates. |
| `500 INTERNAL_ERROR` | Unexpected; the change was rolled back. | Retry once; if it repeats, send the `request_id` and `docker compose logs slipcase` around that time. |
| Settings → Backups warns `BACKUP_SHARES_DATA_DISK` | `/backups` is on the same disk as `/data`. | Mount a different disk or NAS at `/backups`, or copy archives off the host (§6). |
| Settings → Backups warns `BACKUP_PRUNE_FAILED` | Read the reason Settings shows under it. **"retention pruning failed"**: deleting old archives failed (often permissions on a NAS share). **"retention pruning skipped" naming `instance-id`**: `/data/instance-id` is corrupt or unreadable; the backup itself is fine. | For the first: let the container user delete files in `/backups`; the next backup prunes again. For the second: pruning **never runs until it is fixed** (archives pile up, nothing is deleted); `slipcase-admin doctor` names the file; stop the app and repair its owner and mode (container user, `0600`) or delete it (§6, including when deleting it is unsafe). Nothing is lost either way. |
| Settings → Backups warns `BACKUP_IMAGE_PROBLEMS` | The last backup found a photo record whose file is missing or damaged. | Treat the archive as incomplete for those photos: `slipcase-admin doctor`, re-upload the photo, take a new backup. |
| A backup fails with `disk_full` | The backup destination is full. | Free space or lower `BACKUP_RETENTION`; no partial archive is left. |
| `restore` exits `75`: "another Slipcase server or a restore is using the catalog" | The app (or another restore) is running on the catalog. | `docker compose stop slipcase`, then run the restore again; section 8, "One server per catalog". |

## 9. Reference deployment (garage-agent)

The maintainer's host, `garage-agent`, runs Slipcase next to a local Hermes agent called
"Malcador". Its install is [guides/garage-agent-hermes.md](guides/garage-agent-hermes.md): the
ordinary installer run (published image, pinned tag, no source build) plus the host-specific
layers: a port other than 8080, Tailscale for phones, the agent's own Unix account and scoped
token, and a NAS for backup copies. The maintainer's release rehearsal on the same host (a lab
instance, the phone and agent checks, the restore drill, the load test) is
[guides/release-verification.md](guides/release-verification.md); it records the checks listed
in [verification-pending.md](verification-pending.md). Nothing in this document depends on either.

## 10. Privacy and security

Slipcase is for a household on a private network. This is what that means in practice; the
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

- Do not expose Slipcase to the internet. By default it answers on your home network (the
  application port on every interface of the host); keep that network trusted, or
  answer on the host only (`--local-only`, `SLIPCASE_BIND=127.0.0.1`) behind a proxy or
  Tailscale (tailnet only, not Funnel). Never forward the port from your router.
- Use HTTPS for phones and for any agent on another machine (§3, §4).
- Run agents under their own unprivileged account: not in the `docker` group, no read access to
  `/data`, no `slipcase-admin`. Anyone who can use the Docker socket or read the data directory
  bypasses every safeguard the application has.
- Treat backup archives like the data directory: they contain password hashes and personal history.
  Encrypt off-host copies (§6).
- Keep `.env` mode 0600 and out of version control; never put a secret on a command line.
- Keep two administrator accounts (§6, "Locked out").
- Update (§5) when a release announces a security fix, and report vulnerabilities privately
  ([SECURITY.md](../SECURITY.md)).

