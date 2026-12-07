# Install Slipcase

Use a Linux or macOS computer (amd64 or arm64) with a local Docker daemon and Docker
Compose 2.24 or newer. Run the installer as your own Docker-enabled user. Keep the Linux
catalog on a local disk for SQLite WAL. On Docker Desktop, the installer uses a named
volume for the catalog.

## Download and run

```sh
curl -fSLo install.sh --proto '=https' --proto-redir '=https' \
  https://github.com/Elemental-Development-Engineering/Slipcase/releases/latest/download/install.sh
sh install.sh
```

For a versioned release, download from `releases/download/v1.0.0/install.sh` and run
`sh install.sh --version v1.0.0`. For an offline release candidate, use the installer
from its bundle. [Offline bundle guide](guides/garage-agent-rc-sideload.md)

```sh
sh /path/to/bundle/install.sh --bundle /path/to/bundle --yes
```

The installer verifies the release's Compose file against `SHA256SUMS` before installing
it. When the manifest lists a `slipcase-<os>-<arch>` binary for your host, the installer
verifies it and installs the optional Rust host CLI as `slipcase` in the install directory.
With an offline bundle it also verifies and loads the image archive. The default
install directory is `~/slipcase`, and the app listens on port `8080`. To use a different
directory, project name and port, or to listen only on loopback:

```sh
sh install.sh --dir ~/slipcase-lab --name slipcase-lab --port 18090 --local-only
```

Run `sh install.sh --help` for all options. Reruns use the existing `.env` settings.

## Open the setup link

Open the one-time link the installer prints and create your first account. From another
device on the same network, use the host's LAN IP in place of `127.0.0.1` if you installed
with the default bind address. While setup is pending, you can retrieve the code from
`docker compose logs slipcase`. Restart the container if you need a new code.

For camera scanning on your phone, serve the app over HTTPS on your tailnet or through
a reverse proxy. With Tailscale HTTPS enabled, forward to Slipcase's loopback port:

```sh
tailscale serve --bg http://127.0.0.1:8080
```

Add the resulting name in Settings → Other addresses if you've already claimed the
instance. [Network profiles](deployment.md#3-network-profiles)

## Operate the instance

The examples use the default install directory. For a custom directory, run its `slipcase`
binary with `--dir PATH` and run Compose commands from that directory.

| Operation | Host CLI | Docker Compose |
| --- | --- | --- |
| Check status | `~/slipcase/slipcase status` | `docker compose ps` |
| Read logs | `~/slipcase/slipcase logs` | `docker compose logs slipcase` |
| Back up | `~/slipcase/slipcase backup` | `docker compose exec slipcase slipcase-admin backup` |
| Diagnose | `~/slipcase/slipcase doctor` | `docker compose exec slipcase slipcase-admin doctor` |
| Remove containers and keep data | `~/slipcase/slipcase uninstall --yes` | `docker compose down` |

Run `~/slipcase/slipcase update --version TAG` or `~/slipcase/slipcase update --bundle DIR`
to back up the catalog and switch to the verified release. To verify a backup archive, run
`~/slipcase/slipcase restore ARCHIVE.zip --verify-only`. Use `~/slipcase/slipcase --help` for
all options. [Upgrade and recovery procedures](deployment.md#5-upgrades)

For a Compose-based upgrade, make a backup and save the current Compose file, then rerun
the installer with the target `--version` or `--bundle`. Use `docker compose pull && docker
compose up -d` to pull and run the image selected by the current Compose file.
[Compose restore procedure](deployment.md#restore)

To connect an isolated agent, enable MCP and create a `catalog:read` token in Settings →
Agents. Copy the client configuration to the agent, storing the token in that runtime's
secret store or a private file. [Agent guide](agent-guide.md)

For startup or connection failures, see [troubleshooting](deployment.md#8-troubleshooting).
