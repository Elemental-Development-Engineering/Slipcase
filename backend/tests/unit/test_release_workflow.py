"""The release workflow's guarantees (M8-11, carried item R2-04), checked statically.

The workflow cannot run in a test. These checks pin the properties docs/release.md relies on, so
an edit that weakens one fails here: the trigger, two platforms, SBOM and provenance, no `latest`,
verification of the *pushed* per-platform digests before any tag exists, and the pinned release
assets. Action SHA pinning itself is test_supply_chain_pins.py.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[3]
RELEASE = REPO / ".github" / "workflows" / "release.yml"
CI = REPO / ".github" / "workflows" / "ci.yml"


@pytest.fixture(scope="module")
def wf() -> dict[str, Any]:
    return yaml.safe_load(RELEASE.read_text(encoding="utf-8"))


def _steps(job: dict[str, Any]) -> list[dict[str, Any]]:
    return list(job["steps"])


def _with(job: dict[str, Any], uses_prefix: str) -> dict[str, Any]:
    for step in _steps(job):
        if str(step.get("uses", "")).startswith(uses_prefix):
            return dict(step.get("with", {}))
    raise AssertionError(f"no step uses {uses_prefix}")


def _run_text(job: dict[str, Any]) -> str:
    return "\n".join(str(s.get("run", "")) for s in _steps(job))


def test_triggers_are_version_tags_only(wf: dict[str, Any]) -> None:
    on = wf.get("on", wf.get(True))  # PyYAML reads the bare key `on` as True
    assert set(on) == {"push"}
    assert on["push"] == {"tags": ["v*"]}


def test_ci_workflow_runs_on_main_branch_pushes_pull_requests_and_manual_dispatch() -> None:
    ci = yaml.safe_load(CI.read_text(encoding="utf-8"))
    on = ci.get("on", ci.get(True))
    assert on == {
        "push": {"branches": ["master", "main"]},
        "pull_request": None,
        "workflow_dispatch": None,
    }


def test_ci_checks_and_builds_the_host_cli() -> None:
    ci = yaml.safe_load(CI.read_text(encoding="utf-8"))
    host_cli = ci["jobs"]["host-cli"]
    assert host_cli["runs-on"] == "ubuntu-latest"
    assert host_cli["defaults"]["run"]["working-directory"] == "ops/slipcase"
    assert set(_run_text(host_cli).splitlines()) >= {
        "cargo fmt --check",
        "cargo clippy --all-targets -- -D warnings",
        "cargo test",
        "cargo build --release",
    }


def test_build_pushes_both_platforms_by_digest_with_attestations(wf: dict[str, Any]) -> None:
    build = _with(wf["jobs"]["build"], "docker/build-push-action")
    assert build["platforms"] == "linux/amd64,linux/arm64"
    assert "push-by-digest=true" in build["outputs"] and "push=true" in build["outputs"]
    assert "tags" not in build, "the build must not tag; tagging is the publish job's decision"
    assert build["sbom"] is True
    assert build["provenance"] == "mode=max"
    assert "load" not in build, "no separate local build"


def test_the_pushed_per_platform_digests_are_smoked_and_scanned(wf: dict[str, Any]) -> None:
    verify = wf["jobs"]["verify"]
    assert wf["jobs"]["build"]["outputs"]["digest"]
    assert {m["arch"] for m in verify["strategy"]["matrix"]["include"]} == {"amd64", "arm64"}
    assert "build" in verify["needs"]
    # Nothing in verify builds an image: it pulls and tests what build pushed.
    assert not any(
        str(s.get("uses", "")).startswith("docker/build-push-action") for s in _steps(verify)
    )
    text = _run_text(verify)
    assert "docker pull" in text and "steps.platform.outputs.digest" in text
    assert "install_smoke.sh" in text and "SMOKE_IMAGE" in text
    assert "65532" in text
    trivy = _with(verify, "aquasecurity/trivy-action")
    assert "@${{ steps.platform.outputs.digest }}" in trivy["image-ref"]
    assert trivy["exit-code"] == "1" and trivy["severity"] == "CRITICAL,HIGH"
    assert "attestation-manifest" in text, "each platform must carry its attestations"


def test_publish_tags_only_after_verify_and_never_latest(wf: dict[str, Any]) -> None:
    publish = wf["jobs"]["publish"]
    assert {"build", "verify"} <= set(publish["needs"])
    meta = _with(publish, "docker/metadata-action")
    assert meta["flavor"] == "latest=false"
    assert "type=semver,pattern={{version}}" in meta["tags"]
    assert "latest" not in meta["tags"].replace("latest=false", "")
    text = _run_text(publish)
    assert "imagetools create" in text, "tags the verified digest instead of rebuilding"
    assert "refusing to publish a latest tag" in text
    assert not any(
        str(s.get("uses", "")).startswith("docker/build-push-action") for s in _steps(publish)
    )
    perms = publish["permissions"]
    assert perms["attestations"] == "write" and perms["id-token"] == "write"
    attest = _with(publish, "actions/attest-build-provenance")
    assert attest["push-to-registry"] is True


def test_prereleases_get_no_floating_tags(wf: dict[str, Any]) -> None:
    tags = _with(wf["jobs"]["publish"], "docker/metadata-action")["tags"]
    for line in tags.splitlines():
        if "{{major}}" in line:
            assert "needs.gate.outputs.prerelease == 'false'" in line, line


def test_release_assets_are_pinned_to_the_tag(wf: dict[str, Any]) -> None:
    assets = wf["jobs"]["assets"]
    assert "publish" in assets["needs"]
    assert assets["permissions"] == {"contents": "write"}
    text = _run_text(assets)
    for name in ("compose.yaml", ".env.example", "SHA256SUMS", "install.sh"):
        assert name in text
    assert "gh release create" in text and "--verify-tag" in text
    # The installer checks what it downloads against SHA256SUMS, so every asset is listed there,
    # install.sh included, and install.sh is attached to the release.
    assert (
        "sha256sum compose.yaml .env.example install.sh "
        "slipcase-{linux,darwin}-{amd64,arm64} > SHA256SUMS"
    ) in text
    assert "release-assets/install.sh" in _run_text_of_step(assets, "Create the GitHub release")
    assert "GITHUB_REF_NAME#v" in text, "the image line is rewritten to the release version"
    # ... and pinned to the index digest that passed verify; the installer parses repo:X@sha256.
    assert "build" in assets["needs"]
    assert assets["env"]["INDEX_DIGEST"] == "${{ needs.build.outputs.digest }}"
    pin = _run_text_of_step(assets, "Pin the install files")
    assert "${version}@${INDEX_DIGEST}" in pin
    assert 'grep -Eq "^[[:space:]]*image:[[:space:]]*${IMAGE}:${version}@${INDEX_DIGEST}' in pin


def test_host_cli_builds_are_required_and_attached_to_the_release(wf: dict[str, Any]) -> None:
    host_cli = wf["jobs"]["host-cli"]
    matrix = host_cli["strategy"]["matrix"]["include"]
    assert len(matrix) == 4
    assert {entry["asset"]: entry["target"] for entry in matrix} == {
        "slipcase-linux-amd64": "x86_64-unknown-linux-musl",
        "slipcase-linux-arm64": "aarch64-unknown-linux-musl",
        "slipcase-darwin-arm64": "aarch64-apple-darwin",
        "slipcase-darwin-amd64": "x86_64-apple-darwin",
    }
    build = _step(host_cli, "Build and smoke-test")
    assert build["env"] == {"TARGET": "${{ matrix.target }}", "ASSET": "${{ matrix.asset }}"}
    assert 'cargo build --locked --release --target "$TARGET"' in build["run"]
    assert 'cp "target/$TARGET/release/slipcase" "$ASSET"' in build["run"]
    assert _with(host_cli, "actions/upload-artifact") == {
        "name": "${{ matrix.asset }}",
        "path": "ops/slipcase/${{ matrix.asset }}",
        "if-no-files-found": "error",
        "overwrite": True,
    }

    assets = wf["jobs"]["assets"]
    assert "host-cli" in _needs(wf["jobs"]["publish"])
    assert "host-cli" in _needs(assets)
    assert _with(assets, "actions/download-artifact") == {
        "pattern": "slipcase-*",
        "path": "release-assets",
        "merge-multiple": True,
    }
    checksum = _step(assets, "Checksum the release assets")
    assert checksum["working-directory"] == "release-assets"
    publish = _step(assets, "Create the GitHub release")
    assert "release-assets/slipcase-{linux,darwin}-{amd64,arm64}" in publish["run"]


def _run_text_of_step(job: dict[str, Any], name_part: str) -> str:
    return "\n".join(
        str(s.get("run", "")) for s in _steps(job) if name_part in str(s.get("name", ""))
    )


def test_only_the_assets_job_can_write_contents(wf: dict[str, Any]) -> None:
    for name, job in wf["jobs"].items():
        contents = job.get("permissions", wf["permissions"]).get("contents")
        assert contents == ("write" if name == "assets" else "read"), name


# --------------------------------------------------------------------------- M8 R1B-10


def _needs(job: dict[str, Any]) -> set[str]:
    needs = job.get("needs", [])
    return {needs} if isinstance(needs, str) else set(needs)


def _step(job: dict[str, Any], name_part: str) -> dict[str, Any]:
    found = [s for s in _steps(job) if name_part in str(s.get("name", ""))]
    assert len(found) == 1, f"expected exactly one step named like {name_part!r}: {found}"
    return found[0]


def test_every_job_after_the_gate_needs_it(wf: dict[str, Any]) -> None:
    """Nothing builds, verifies, tags or attaches assets for a tag the gate has not passed."""
    assert "needs" not in wf["jobs"]["gate"]
    for name in ("build", "verify", "publish", "assets", "host-cli"):
        assert "gate" in _needs(wf["jobs"][name]), name
    assert set(wf["jobs"]) == {"gate", "build", "verify", "publish", "assets", "host-cli"}


def test_the_gate_checks_semver_default_branch_reachability_and_the_compose_pin(
    wf: dict[str, Any],
) -> None:
    gate = wf["jobs"]["gate"]
    assert gate["env"]["DEFAULT_BRANCH"] == "${{ github.event.repository.default_branch }}"
    kind = _step(gate, "Tag is semver")
    assert kind["id"] == "kind"
    run = kind["run"]
    assert r"'^v[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?$'" in run
    assert "grep -Eq" in run and "exit 1" in run and "$GITHUB_REF_NAME" in run
    assert 'echo "prerelease=true"' in run and 'echo "prerelease=false"' in run

    stable_only = "steps.kind.outputs.prerelease == 'false'"
    branch = _step(gate, "Stable tag is on the default branch")
    assert branch["if"] == stable_only
    assert 'git fetch --no-tags origin "$DEFAULT_BRANCH"' in branch["run"]
    assert 'git merge-base --is-ancestor "$GITHUB_SHA" "origin/$DEFAULT_BRANCH"' in branch["run"]
    assert 'test -n "$DEFAULT_BRANCH"' in branch["run"] and "exit 1" in branch["run"]

    pin = _step(gate, "Stable tag matches the version pinned in compose.yaml")
    assert pin["if"] == stable_only
    assert 'version="${GITHUB_REF_NAME#v}"' in pin["run"]
    assert "image:" in pin["run"] and "${IMAGE}:${version}" in pin["run"]
    assert "compose.yaml" in pin["run"] and "exit 1" in pin["run"]

    pre = _step(gate, "Pre-release tag is reachable from a remote branch")
    assert pre["if"] == "steps.kind.outputs.prerelease == 'true'"
    assert 'git branch -r --contains "$GITHUB_SHA"' in pre["run"]


def test_publish_proves_the_version_tag_resolves_to_the_verified_index_digest(
    wf: dict[str, Any],
) -> None:
    publish = wf["jobs"]["publish"]
    assert publish["env"]["INDEX_DIGEST"] == "${{ needs.build.outputs.digest }}"
    names = [str(s.get("name", s.get("uses", ""))) for s in _steps(publish)]
    tag_at = next(i for i, n in enumerate(names) if n.startswith("Tag the digest"))
    check_at = next(i for i, n in enumerate(names) if n.startswith("The version tag resolves"))
    attest_at = next(i for i, n in enumerate(names) if n.startswith("actions/attest-build"))
    assert tag_at < check_at < attest_at, "tag, then prove the tag, then attest"
    run = _step(publish, "The version tag resolves")["run"]
    assert 'docker buildx imagetools inspect "${IMAGE}:${version}"' in run
    assert 'test "$got" = "$INDEX_DIGEST"' in run and "exit 1" in run
    # The attestation is of that same digest, not of whatever a tag points at later.
    assert _with(publish, "actions/attest-build-provenance")["subject-digest"] == (
        "${{ env.INDEX_DIGEST }}"
    )


#: The only expressions a ``run:`` script may contain. Each is a value no tag name or caller can
#: choose: a fixed matrix entry, the digest the pipeline resolved (``sha256:`` plus hex, checked
#: by the step that produces it), and the version the gate has already matched to a strict semver.
_RUN_EXPRESSIONS = {
    "matrix.arch",
    "steps.platform.outputs.digest",
    "steps.meta.outputs.version",
}
_EXPRESSION = re.compile(r"\$\{\{(.*?)\}\}", re.S)
_UNTRUSTED = re.compile(r"(github|inputs)\b")


def test_no_run_script_interpolates_github_or_inputs_contexts() -> None:
    """Script injection: ``${{ github.ref_name }}`` or ``${{ inputs.x }}`` pasted into ``run:``
    lets a branch, tag or dispatch input become shell code. Untrusted values travel through
    ``env:`` and are read as ``"$VAR"``."""
    for path in (RELEASE, CI):
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        for job_name, job in doc["jobs"].items():
            for step in job.get("steps", []):
                for expr in _EXPRESSION.findall(str(step.get("run", ""))):
                    where = f"{path.name} {job_name}: {expr.strip()}"
                    assert not _UNTRUSTED.match(expr.strip()), where
                    if path is RELEASE:
                        assert expr.strip() in _RUN_EXPRESSIONS, where


def test_the_scanner_sees_the_shapes_of_the_real_hole() -> None:
    """The rule above is only as good as its pattern."""
    bad = 'echo "${{ github.ref_name }}" && echo ${{inputs.tag}} && echo "${{ github.head_ref }}"'
    found = [e.strip() for e in _EXPRESSION.findall(bad)]
    assert found == ["github.ref_name", "inputs.tag", "github.head_ref"]
    assert all(_UNTRUSTED.match(e) for e in found)
    assert not _UNTRUSTED.match("matrix.arch") and not _UNTRUSTED.match("steps.github.outputs.x")
