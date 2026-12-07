# Accession

**Every copy, accounted for.**

Accession is a self-hosted, open-source catalog for the books, films and TV series a household
owns — physical and digital — and for what each person has read or watched.

> **Status: release in preparation (1.0.0).** The commands below are the published-image install.
> They work once `v1.0.0` is released (see [docs/release.md](docs/release.md)); a clean-host test of
> exactly these lines is verification item V-06 in
> [docs/verification-pending.md](docs/verification-pending.md).

## Why "Accession"?

In libraries and museums, *accessioning* formally enters one specific item into a collection and
gives that copy its own number: the copy, not the title. Accession models exactly that:

| Level | What it is | Example |
|---|---|---|
| **Work** | The creative title | *Without Remorse* (novel) |
| **Release** | A published edition / package | the 2011 hardcover (its own ISBN), a 4K + Blu-ray combo pack |
| **Holding** | One owned copy or entitlement | the hardcover on Shelf A; a storefront license |

A barcode identifies a retail package, not your copy, so duplicate copies, box sets, combo packs
and multi-season TV boxes are all modeled honestly. Reading and viewing history belong to people
and Works, independent of ownership.

## Highlights

- Phone-browser barcode scanning (ISBN/EAN/UPC), with photo-capture and typed fallbacks that work over plain HTTP
- Open Library and TMDB lookups that *suggest*, never invent an edition or disc pressing; off until you turn them on (setup offers Open Library)
- Per-person reading and viewing history, rereads, unowned titles
- REST/OpenAPI, the `accessionctl` CLI and an MCP endpoint, so AI agents use the same catalog with scoped, audited tokens; anything uncertain becomes a proposal a person reviews
- Optional AI-assisted intake from a cover photo, with your own model endpoint, off by default
- Full backups (database, photos, manifest, export) on a schedule, a verified restore, and a JSON/CSV export
- One container, one data volume, SQLite. No telemetry, no required external services

## Quick start

On a Linux or macOS computer with Docker (amd64 or arm64), run this as yourself, not with sudo.
(Before v1.0 there is no published release, so this line does not work yet: install a release
candidate from its bundle, [docs/guides/garage-agent-rc-sideload.md](docs/guides/garage-agent-rc-sideload.md).)

```bash
curl -fsSL https://github.com/Elemental-Development-Engineering/Accession/releases/latest/download/install.sh | sh
```

It ends with a setup link (and a QR code of it for your phone): open it and create your account.
[docs/install.md](docs/install.md) is the one-screen guide: what you need, what you will see, and
phones, agents, updates, backups and removal.

Afterwards `~/accession/accession` does the rest: `status`, `setup-link`, `update` (it backs up
first; `rollback` undoes it), `backup`, `logs`, `https`, `doctor`, `uninstall`
(`~/accession/accession help`). Running the installer again also updates, and never touches your
data. A second install on the same computer needs its own directory and name
(`--dir ~/accession-lab --name accession-lab`). Options: `sh install.sh --help`. To connect an AI
agent that runs on the same computer under its own account, in one step:
`~/accession/accession agent add malcador --user hermes` ([agent guide](docs/agent-guide.md)).

**No `curl | sh`, thanks.** Download the script, read it, then run it:

```bash
curl -fsSLO https://github.com/Elemental-Development-Engineering/Accession/releases/latest/download/install.sh
less install.sh
sh install.sh
```

**By hand.** The installer only writes files you could write yourself: `compose.yaml` works on its
own in a directory with `data/` and `backups/`, with optional settings in `.env`. The manual steps,
Docker Desktop's named volume for `/data`, and every network profile are in
[docs/deployment.md](docs/deployment.md) §2 and §3.

Phones scan with the live camera on the app's built-in secure address (after one certificate
warning) or a Tailscale address; over plain HTTP the scanner falls back to photo capture.
[docs/deployment.md](docs/deployment.md) covers network profiles, HTTPS for phones, upgrades,
backup and restore, and troubleshooting. To run from
source instead (contributors): `make help`, and `docker compose -f compose.dev.yaml up --build`.

Dev note: `compose.dev.yaml` bind-mounts `./.dev-data`. On Docker Desktop (macOS/Windows) that is
fine for looking around, but do not mix the server with `docker exec accession-admin` writes on it:
use a named volume for `/data` (see the override in docs/deployment.md, step 1a) or run
`make dev` / `make migrate`, which use the host filesystem directly.

## Documentation

Start at the [documentation index](docs/README.md). The most used pages:

- [Install](docs/install.md): one command, one link
- [Deployment guide](docs/deployment.md): the installer in detail, manual install, HTTPS for phones, agents and CLI, upgrades, backup and disaster recovery, configuration, troubleshooting and common errors
- [Security model](docs/security.md) and [`SECURITY.md`](SECURITY.md) (reporting a vulnerability)
- [Agent guide](docs/agent-guide.md) for AI agents and the people who connect them
- [Product specification](docs/spec.md), [implementation plan](docs/implementation-plan.md) and [ADRs](docs/adr/)
- [Changelog](CHANGELOG.md)

## Contributing and license

See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md). Accession is released
under the [MIT License](LICENSE). Published images also contain third-party components under
their own licenses (`THIRD_PARTY_NOTICES.md`, generated at release).
