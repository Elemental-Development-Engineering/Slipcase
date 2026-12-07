# Slipcase

**Every copy, accounted for.**

Slipcase is a self-hosted, open-source catalog for the books, films and TV series a household
owns — physical and digital — and for what each person has read or watched.

> **Status: release in preparation (1.0.0).** The commands below are the published-image install.
> They work once `v1.0.0` is released (see [docs/release.md](docs/release.md)); a clean-host test of
> exactly these lines is verification item V-06 in
> [docs/verification-pending.md](docs/verification-pending.md).

## Why "Slipcase"?

Collector books, 4K and Blu-ray editions, and TV box sets all come in slipcases. The name reflects
how Slipcase catalogs a collection, from the title to the edition to each copy you own.

| Level | What it is | Example |
|---|---|---|
| **Work** | The creative title | *Without Remorse* (novel) |
| **Release** | A published edition / package | the 2011 hardcover (its own ISBN), a 4K + Blu-ray combo pack |
| **Holding** | One owned copy or entitlement | the hardcover on Shelf A; a storefront license |

A Release can contain several discs or seasons, and every owned copy gets its own Holding.
Reading and viewing history belong to people and Works, independent of ownership.

## Highlights

- Phone-browser barcode scanning (ISBN/EAN/UPC), with photo-capture and typed fallbacks that work over plain HTTP
- Open Library and TMDB lookups that *suggest*, never invent an edition or disc pressing; off until you turn them on (setup offers Open Library)
- Per-person reading and viewing history, rereads, unowned titles
- REST/OpenAPI, the `slipcasectl` CLI and an MCP endpoint, so AI agents use the same catalog with scoped, audited tokens; anything uncertain becomes a proposal a person reviews
- Optional AI-assisted intake from a cover photo, with your own model endpoint, off by default
- Full backups (database, photos, manifest, export) on a schedule, a verified restore, and a JSON/CSV export
- One container, one data volume, SQLite. No telemetry, no required external services

## Quick start

On Linux or macOS (amd64 or arm64), use a local Docker daemon and Docker Compose 2.24 or
newer. Run the installer as your own Docker-enabled user.

```sh
curl -fSLo install.sh --proto '=https' --proto-redir '=https' \
  https://github.com/Elemental-Development-Engineering/Slipcase/releases/latest/download/install.sh
sh install.sh
```

Open the one-time setup link to create your account. For an unpublished release candidate,
use a [side-loaded bundle](docs/guides/garage-agent-rc-sideload.md). For installation options
and setup details, see [the install guide](docs/install.md).

When the release or bundle includes a binary for your host, the installer verifies it and
installs the optional `slipcase` Rust host CLI at `~/slipcase/slipcase`. Try
`~/slipcase/slipcase status` or `~/slipcase/slipcase backup`. The helper also handles updates,
restores, diagnostics, and uninstall. [Host CLI and Compose commands](docs/install.md#operate-the-instance)

The Docker Compose commands work with any install. Run them from your install directory.

```sh
cd ~/slipcase
docker compose ps
docker compose logs slipcase
docker compose exec slipcase slipcase-admin backup
docker compose exec slipcase slipcase-admin doctor
```

To upgrade, back up first and rerun the installer with the new release tag or bundle.
For a second instance, choose a different directory, Compose project and port. To connect
an isolated agent, create a scoped token in Settings → Agents. [Agent guide](docs/agent-guide.md)

Phones can use the live scanner over HTTPS through a reverse proxy, Tailscale Serve, or
operator-provided TLS. Over plain HTTP, photograph the barcode or type its digits.
[docs/deployment.md](docs/deployment.md) covers network profiles, HTTPS for phones, upgrades,
backup and restore, and troubleshooting. To run from
source instead (contributors): `make help`, and `docker compose -f compose.dev.yaml up --build`.

Dev note: `compose.dev.yaml` bind-mounts `./.dev-data`. On Docker Desktop (macOS/Windows) that is
fine for looking around, but do not mix the server with `docker exec slipcase-admin` writes on it:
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

See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md). Slipcase is released
under the [MIT License](LICENSE). Published images also contain third-party components under
their own licenses (`THIRD_PARTY_NOTICES.md`, generated at release).
