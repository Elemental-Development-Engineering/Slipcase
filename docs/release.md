# Releasing Slipcase

How a version gets from the repository to a household's `docker compose up -d`, and the one-time
checklist for the first public release (v1.0.0). Maintainer-facing. Users want
[deployment.md](deployment.md).

## How a release works

Everything is driven by a git tag. `.github/workflows/release.yml` runs on `v*` tags only (never on
a branch push or pull request). After the tag gate, the host CLI and container build run in parallel.

1. **gate**: the tag is semver; a stable tag is reachable from the repository's default branch and
   `compose.yaml` pins exactly that version; a pre-release (`vX.Y.Z-rc.N`) must be on some remote
   branch.
2. **build**: one multi-arch build (`linux/amd64`, `linux/arm64`) pushed to ghcr **by digest, with
   no tag**, carrying an SBOM and a max-mode provenance attestation for each platform.
3. **verify**: on a runner of each architecture, pull the *pushed* per-platform digest (no local
   rebuild), run `scripts/install_smoke.sh` against it, check that it runs as UID 65532, and scan it
   with Trivy (fails on fixable CRITICAL or HIGH). Either platform failing stops the release. What
   remains in ghcr is an untagged digest nobody can reach by name.
4. **host-cli** builds the zero-dependency Rust `slipcase` binary on native runners and runs each
   binary with `--version`. The four assets are `slipcase-linux-amd64`, `slipcase-linux-arm64`,
   `slipcase-darwin-arm64`, and `slipcase-darwin-amd64`. Linux builds use static musl targets.
5. **publish** tags the verified digest after image verification and the host CLI builds. A stable
   release gets `X.Y.Z`, `X.Y` and `X`. A pre-release gets its full version tag. The job attaches
   the GitHub build-provenance attestation to the tagged digest.
6. **assets**: create the GitHub release and attach `compose.yaml` (its image pinned to the tag and
   verified digest), `.env.example` (stamped with the release), `install.sh`, the four host CLI
   binaries, and `SHA256SUMS` covering all seven files. The README's
   `…/releases/latest/download/install.sh` URL serves the newest stable release's copy. The script
   verifies the Compose file and matching binary against that release's `SHA256SUMS`.

The installer verifies and installs the matching host binary when one is listed. To include the
helper in an offline bundle, copy the matching binary into the bundle and list its SHA-256 in
the bundle manifest. Manual deployment with `docker compose up -d` and `slipcase-admin` uses the
verified Compose file. [Deployment guide](deployment.md)

Pre-release tags are for dry runs. The maintainer decided (2026-11-07) that no pre-release image is
published for interim testing, so the first run of this workflow is the real `v1.0.0` unless you
decide to cut `v1.0.0-rc.1` first (step 7 below recommends it).

## Going public / v1.0 release checklist

Do these in order. Nothing here has been done yet; the repository and the ghcr package are private.
Tick them off in the release PR or issue.

### 1. Make the tree releasable

- [ ] Every M8 branch is merged into the default branch (`mvp` at the time of writing, check
  GitHub → Settings → Branches), and `git status` is clean.
- [ ] `docs/verification-pending.md` has a result for every V-item except the ones this checklist
  closes (V-06, V-07) or that you consciously defer with a note in the changelog. The batch is run by
  [guides/release-verification.md](guides/release-verification.md) on the reference host; it
  installs a pinned tag, so run it against the release candidate (step 7) and fix what it finds
  before the final tag.
- [ ] `make ci` passes locally (lint, tests, e2e, schema check, licenses, notices, audit, build,
  smoke, image scan, gate demo). Run `make ci-full` once to prove the multi-arch build.
- [ ] M8-10 release verification is recorded: the eighteen acceptance scenarios, the security and
  privacy review, known deviations (the plan's M8 gate).
- [ ] `SECURITY.md` names a working private reporting route (GitHub private vulnerability
  reporting is enabled in the repository settings once it is public).

### 2. Version bump commit

The workflow refuses a stable tag whose `compose.yaml` does not pin that version. Set `1.0.0`
(or `1.0.0-rc.1` for a candidate) in one commit:

- [ ] `compose.yaml`: the `image:` line (the only thing that changes; the release assets pin it
  again from the tag).
- [ ] `backend/pyproject.toml`, `backend/slipcase/__init__.py`,
  `clients/slipcasectl/pyproject.toml`, `clients/slipcasectl/slipcasectl/__init__.py`,
  `frontend/package.json`, `Makefile` (`VERSION`), `compose.dev.yaml` (`VERSION`),
  `ops/slipcase/Cargo.toml` (regenerate `Cargo.lock` with `cargo generate-lockfile` in that directory).
- [ ] Regenerate what embeds the version: `cd backend && uv lock && cd ../clients/slipcasectl && uv lock`,
  then `make api-schema` (updates `backend/openapi.json` and the frontend schema types).
- [ ] `CHANGELOG.md`: rename `[Unreleased]` content to `[1.0.0] - <date>`, add a fresh empty
  `[Unreleased]`, and fix the comparison links at the bottom.
- [ ] README and docs: search for the old example version (`git grep -n "0\.1\.0"`) and update
  examples that name a version. [deployment.md](deployment.md) uses `TAG=v1.0.0`.
- [ ] `make ci` again. Commit as `Release 1.0.0`.

### 3. Verify CI

CI runs on pushes to `master` and `main`, on pull requests, and on manual dispatch.
`backend/tests/unit/test_release_workflow.py` checks those triggers and the release workflow's
version-tag trigger.

- [ ] Verify that a CI run passes before going public.

### 4. Make the repository public

- [ ] Re-read the tree and the history for secrets, personal data, hostnames you do not want public
  (`git log -p | grep -iE "token|secret|password|tailnet"` is a start; the fixtures are fictional).
- [ ] GitHub → Settings → General → Danger Zone → Change visibility → Public.
- [ ] Enable private vulnerability reporting (Settings → Code security).
- [ ] Optional: branch protection on the default branch (require the CI check).

Why first: the raw-URL and `uv tool install git+https://...` instructions in
[deployment.md](deployment.md) need a public repository, and the arm64 verify runner is free only
for public repositories.

### 5. Reserve the PyPI name (V-07)

- [ ] Confirm that `slipcasectl` is available on PyPI.
- [ ] Do the basic trademark search for "Slipcase" before publishing the name anywhere.
- [ ] Create a PyPI account with 2FA and an API token scoped to the new project, saved in a `0600`
  file (never on a command line).
- [ ] Build and upload from `clients/slipcasectl`:

  ```sh
  cd clients/slipcasectl
  uv build
  UV_PUBLISH_TOKEN="$(cat ~/.config/pypi/token)" uv publish
  ```

  Publishing the current `0.1.0.dev0` is enough to hold the name (a pre-release that `pip` and `uv`
  will not pick by default); the real `1.0.0` goes up after the tag (step 9). Test with
  `uv publish --publish-url https://test.pypi.org/legacy/` first if you like.
- [ ] Update [deployment.md](deployment.md) §2a to offer `uv tool install slipcasectl==1.0.0`
  alongside the git-tag install once `1.0.0` is on PyPI, and record the date in V-07.

### 6. Make the ghcr package public

The package does not exist until the first release run creates it, and it is created **private**
and linked to the repository.

- [ ] After the first run, open GitHub → your organisation → Packages → `slipcase` → Package
  settings → Change visibility → Public. Confirm "Inherit access from source repository" is
  consistent with the repository being public.
- [ ] Verify from a machine that is **not** logged in to ghcr:
  `docker logout ghcr.io; docker pull ghcr.io/elemental-development-engineering/slipcase:1.0.0`.
- [ ] The README and deployment guide already assume a public package (no `docker login`). If that
  unauthenticated pull fails, fix the package visibility, not the docs.

If the release run's verify job fails for lack of package access on a first run, it is because the
package is new and private: the workflow's `GITHUB_TOKEN` can push and pull it, so this should not
happen; if it does, check the package's "Manage Actions access" setting.

### 7. Dry run with a release candidate (recommended)

- [ ] `git tag -a v1.0.0-rc.1 -m "Slipcase 1.0.0-rc.1"` on the version-bump commit (with
  `compose.yaml` still allowed to pin anything: pre-release tags are not checked against it), then
  `git push origin v1.0.0-rc.1`. This is the only way to see the workflow run before the real tag,
  and it publishes only `1.0.0-rc.1` (no floating tags, a GitHub prerelease).
- [ ] Watch all five jobs. Fix what breaks on a new commit and tag `rc.2`.
- [ ] Verify the attestations (step 10) against the candidate.
- [ ] Do the release rehearsal ([guides/release-verification.md](guides/release-verification.md))
  and the clean-host test against the candidate (its `TAG=` line takes the candidate version, and
  the installer `--version` with it, for this dry run).

Delete a bad candidate's package version in the GitHub UI if you do not want it listed.

### 8. Tag v1.0.0

- [ ] The version-bump commit is on the default branch and the working tree is clean.
- [ ] `git tag -a v1.0.0 -m "Slipcase 1.0.0"` then `git push origin v1.0.0`. An annotated tag, on a
  commit already on the default branch (the gate checks this).
- [ ] Never move or delete a pushed release tag. A fix is a new patch version.

### 9. The release run

- [ ] Watch Actions → Release: gate, build, verify (amd64 and arm64), publish, assets.
- [ ] If **verify** fails, nothing was tagged. Fix, delete nothing, and release the next patch (or
  rc) tag; the untagged digest is harmless.
- [ ] If **publish** or **assets** fails after verify passed, re-run the failed job from the Actions
  UI (they are safe to repeat: tagging the same digest again is a no-op; `gh release create` fails if
  the release exists, in which case upload the four files with `gh release upload`).
- [ ] Publish `slipcasectl` 1.0.0 to PyPI as in step 5, from the tagged commit.
- [ ] Set the ghcr package public (step 6) if you have not.

### 10. Verify the attestations

Run on any machine with Docker and the GitHub CLI. Substitute the version.

```sh
IMAGE=ghcr.io/elemental-development-engineering/slipcase
VERSION=1.0.0

# Which digest does the tag point at, and does it have both platforms?
docker buildx imagetools inspect "$IMAGE:$VERSION"
#   Platforms: linux/amd64, linux/arm64 (and two "unknown/unknown" attestation manifests)

# GitHub build-provenance attestation (signed, ties the image to this repository, workflow and commit)
DIGEST="$(docker buildx imagetools inspect "$IMAGE:$VERSION" --format '{{json .Manifest}}' | jq -r .digest)"
gh attestation verify "oci://$IMAGE@$DIGEST" --repo Elemental-Development-Engineering/Slipcase

# BuildKit SBOM and provenance attestations attached to the image itself
docker buildx imagetools inspect "$IMAGE:$VERSION" --format '{{json .SBOM}}'       | jq '."linux/amd64".SPDX.packages | length'
docker buildx imagetools inspect "$IMAGE:$VERSION" --format '{{json .Provenance}}' | jq '."linux/amd64".SLSA.buildType'

# The default tag must not exist
docker pull "$IMAGE:latest"    # expected: manifest unknown
```

- [ ] `gh attestation verify` succeeds; the SBOM lists packages for both platforms; `:latest` does
  not exist; `:1`, `:1.0` and `:1.0.0` all resolve to the same digest.
- [ ] Download the release assets and run `sha256sum -c SHA256SUMS`. Check that all seven files
  pass, including the four host binaries, and that `compose.yaml` pins `1.0.0` and the verified digest.
- [ ] `curl -fsSL https://github.com/Elemental-Development-Engineering/Slipcase/releases/latest/download/install.sh | sh -s -- --help`
  prints the installer's options (the `latest/download` URL resolves to this release).
- [ ] Record the digest in `docs/verification-pending.md` (V-06) and the release notes.

### 11. Clean-host install test (V-06, scenario 16)

By someone who did not write the docs (plan M8-11), on **amd64 and arm64**, using only the public
instructions: the README quick start and the install page it links ([install.md](install.md)),
with `docker logout ghcr.io` first so a hidden login cannot help.

- [ ] A clean VM or fresh user with only Docker installed. Follow the README quick start and
  [install.md](install.md). Note every
  question the tester has to ask; each one is a documentation bug.
- [ ] The installer prints a setup link and QR code; the admin is created from that link (and once
  from the phone scanning the QR), one item is added, `~/slipcase/slipcase restart` keeps the
  item, and `~/slipcase/slipcase backup` writes an archive. Also run `make install-e2e` on each
  architecture before the tag (it covers bundle mode, claim, update and uninstall).
- [ ] Both architectures pass. Record dates, hosts, tester and gaps in V-06, then fix the docs for
  every gap.

### 12. After the release

- [ ] Create the GitHub release notes from the `1.0.0` section of `CHANGELOG.md` if you want more
  than the generated line.
- [ ] Remove the "Status: release in preparation" note from README.md, and the repository-is-private
  sentence from CONTRIBUTING.md. Mark each V-row's result in `docs/verification-pending.md`.
- [ ] Start the next `[Unreleased]` entry. Install the release on `garage-agent` the way every user
  does: `~/slipcase/slipcase update` ([guides/release-verification.md](guides/release-verification.md)
  10.2 has the checks).

## Patch and minor releases

1. Changelog entry, version bump (step 2's file list), `make ci`.
2. Tag `vX.Y.Z` on a commit that is on the default branch; the workflow does the rest.
3. Check the attestations (step 10) and that `:X.Y` and `:X` moved to the new digest.
4. A security fix: describe it in the changelog without a working exploit, and publish a GitHub
   security advisory. Only the latest minor release is supported after 1.0 (`SECURITY.md`).

## Rolling back a bad release

Tags are immutable by policy. If `X.Y.Z` is bad, release `X.Y.(Z+1)`. Floating tags `X.Y` and `X`
move forward to it. Users who pinned `X.Y.Z` stay on it until they upgrade, and can go back with
the restore procedure in [deployment.md](deployment.md) §5.
