# Install a side-loaded release candidate on garage-agent

Use a bundle from the candidate commit while the repository and registry are private or
the target has no registry access. Choose the image architecture for the host.

| Required file | Purpose |
|---|---|
| `install.sh` | The bootstrap script |
| `compose.yaml` | Release Compose configuration referencing the bundled image tag |
| `image.tar.gz` or `image.tar` | Docker image archive |
| `SHA256SUMS` | SHA-256 entries for the Compose file and image archive |

The bundle may also contain `.env.example`, a CLI wheel and the source archive.

## Install and claim

Copy the bundle to the host and run it as your own Docker-enabled user:

```sh
BUNDLE="$HOME/slipcase-1.0.0-rc.3-amd64"
sh "$BUNDLE/install.sh" --bundle "$BUNDLE" --port 8090 --local-only
```

The installer verifies the Compose file and archive, loads the image and starts Compose
with image pulls disabled. Open the setup link. For the tailnet route, phones and Hermes
configuration, follow the [garage-agent guide](garage-agent-hermes.md).

Give the lab a separate directory, project name and port:

```sh
sh "$BUNDLE/install.sh" --bundle "$BUNDLE" --dir "$HOME/slipcase-lab" \
  --name slipcase-lab --port 18100
```

For the load test, unpack the bundle's source archive into a separate checkout directory.

## Upgrade and roll back

First take a backup with `slipcase-admin backup --keep pre-update` and save the current
Compose file, following the [upgrade and rollback procedure](../deployment.md#5-upgrades).
Then run the bootstrapper from the next bundle:

```sh
NEXT_BUNDLE="$HOME/slipcase-1.0.0-rc.4-amd64"
sh "$NEXT_BUNDLE/install.sh" --dir "$HOME/slipcase" --bundle "$NEXT_BUNDLE"
```

Keep the older image locally for rollback. If it was pruned, verify and load it from the
older bundle before returning to the earlier Compose file and its matching backup.

A side-load verifies the release files and image on the target. Record the local image ID
for V-05. Leave the registry pull, attestation, public clean-host install and PyPI checks
for the published release. [Release verification](release-verification.md)
