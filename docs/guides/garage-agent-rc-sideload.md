# Installing a side-loaded release candidate on garage-agent

Before v1.0 the repository and the ghcr package are private, so nothing can be downloaded from a
release. The maintainer gets a **bundle** built from the candidate commit instead and installs it
with the installer inside it. Everything else in [garage-agent-hermes.md](garage-agent-hermes.md)
and [release-verification.md](release-verification.md) then runs as written.

## The bundle

A directory `accession-<version>-amd64/`, for example `accession-1.0.0-rc.3-amd64/`:

| File | What it is |
|---|---|
| `install.sh` | the release's installer and `accession` helper |
| `image.tar.gz` | the image `ghcr.io/elemental-development-engineering/accession:<version>` (linux/amd64), for `docker load` |
| `compose.yaml`, `.env.example` | the release assets (the image line pins `<version>`) |
| `accessionctl-<pep440 version>-py3-none-any.whl` | the CLI wheel (the image also ships it; `agent add` installs from the image) |
| `source.tar.gz` | the tag's source, for the load test (V-17) and the changelog |
| `SHA256SUMS` | the checksums of every file above |

## Install it

Copy the bundle to your home directory on `garage-agent`, then run the installer inside it as
yourself (no `sudo`):

```sh
# laptop
rsync -a accession-1.0.0-rc.3-amd64 garage-agent:
# garage-agent
sh ~/accession-1.0.0-rc.3-amd64/install.sh --port 8090
```

Because `image.tar.gz` sits next to it, the installer works in bundle mode (`--bundle DIR` says
so explicitly): it checks every file listed in the bundle's `SHA256SUMS` and refuses a mismatch,
loads the image with `docker load`, and uses the bundle's `compose.yaml`, so it needs no network
for the release. The rest is the ordinary install: free ports, the Tailscale offer, the summary,
the setup link and its QR code.

Where [release-verification.md](release-verification.md) installs the lab with `curl … | sh`, use
`sh ~/accession-<version>-amd64/install.sh --dir ~/accession-lab --name accession-lab --no-tailscale`. For the load
test, unpack the source instead of cloning:
`mkdir -p ~/accession-perf && tar -xz --strip-components=1 -C ~/accession-perf < ~/accession-<version>-amd64/source.tar.gz`.

## What a side-loaded candidate cannot prove

Record these as open in their V-rows until the real release:

- **V-05, the published-image half:** the image is loaded, not pulled from ghcr.io, so there is
  no registry digest (note `docker image inspect --format '{{.Id}}' <image>` instead) and no
  `gh attestation verify`.
- **V-06:** the clean-host install from the public release.
- **V-07:** `accessionctl` from PyPI.

## Upgrade and rollback with a second bundle

The upgrade and the rollback rehearsal ([release-verification.md](release-verification.md)
Part 10) need a second version: ask for the next candidate's bundle (`rc.4`). Copy it over as
above, read its changelog
(`tar -xzO --wildcards '*/CHANGELOG.md' < ~/accession-1.0.0-rc.4-amd64/source.tar.gz | less`),
and wherever Part 10 says `update --version <version>`, use:

```sh
~/accession/accession update --bundle ~/accession-1.0.0-rc.4-amd64                 # the live instance
~/accession-drill/accession update --bundle ~/accession-1.0.0-rc.4-amd64           # the 10.1 drill
```

The 10.1 drill must be made by the installer (with `--bundle ~/accession-1.0.0-rc.3-amd64`, as
Part 10.1 shows): a drill made by hand as in Part 7.3 has no `accession.record`, and the helper
refuses it ([../deployment.md](../deployment.md) step 0a says why and how such an install moves).

An install made by an earlier pre-release installer (no `accession.record`) is refused by this
installer, and its helper changes nothing there. Move it with a backup and a restore into a new
install, as [../deployment.md](../deployment.md) §2 step 0a says; do not install over it.

The rollback loads nothing new: the previous image is still on the host. Delete the bundles once
the rehearsal is recorded (`rm -rf ~/accession-*-amd64`). After the real release, update with
`~/accession/accession update` once to close the published-image half of V-05.
