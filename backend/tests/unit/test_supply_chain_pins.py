"""Supply-chain pins (M8-05, M1 review R1-23; security.md T19).

Every GitHub Action is referenced by a full commit SHA with its version in a comment, and every
container image the build or the scan pulls is referenced by digest, so a moved tag cannot
change what runs. A new unpinned ``uses:`` or ``FROM`` fails here.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
WORKFLOWS = sorted((REPO / ".github" / "workflows").glob("*.yml"))
USES = re.compile(r"^\s*(?:-\s+)?uses:\s*(?P<ref>\S+)(?P<rest>.*)$")
PINNED_ACTION = re.compile(r"^[\w.-]+/[\w./-]+@[0-9a-f]{40}$")
VERSION_COMMENT = re.compile(r"^\s+#\s+v\d+\.\d+\.\d+\s*$")
DIGEST = re.compile(r"@sha256:[0-9a-f]{64}\b")


def test_there_are_workflows_to_check() -> None:
    assert {p.name for p in WORKFLOWS} >= {"ci.yml", "release.yml"}


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda p: p.name)
def test_every_action_is_pinned_to_a_commit_sha_with_its_version(workflow: Path) -> None:
    found = 0
    for number, line in enumerate(workflow.read_text(encoding="utf-8").splitlines(), 1):
        match = USES.match(line)
        if match is None:
            continue
        found += 1
        ref = match.group("ref")
        if ref.startswith("./"):
            continue  # a local action lives in this repository
        assert PINNED_ACTION.match(ref), f"{workflow.name}:{number} not pinned to a SHA: {ref}"
        assert VERSION_COMMENT.match(match.group("rest")), (
            f"{workflow.name}:{number} needs a '# vX.Y.Z' comment: {line.strip()}"
        )
    assert found


def test_every_dockerfile_base_image_is_pinned_by_digest() -> None:
    lines = (REPO / "Dockerfile").read_text(encoding="utf-8").splitlines()
    assert lines[0].startswith("# syntax=") and DIGEST.search(lines[0]), lines[0]
    stages: set[str] = set()
    for line in lines:
        match = re.match(
            r"^FROM\s+(?:--platform=\S+\s+)?(?P<image>\S+)(?:\s+AS\s+(?P<as>\S+))?", line
        )
        if match is None:
            continue
        image = match.group("image")
        if image not in stages:  # FROM <earlier stage> needs no digest
            assert DIGEST.search(image), f"base image not pinned by digest: {line}"
            assert "${" not in image, f"a build arg must not choose the base image: {line}"
        if match.group("as"):
            stages.add(match.group("as"))
    assert len(stages) >= 3


def test_tool_images_run_by_make_are_pinned_by_digest() -> None:
    makefile = (REPO / "Makefile").read_text(encoding="utf-8")
    runs = [
        token
        for line in makefile.splitlines()
        if "docker run " in line
        for token in line.split()
        if ":" in token and not token.startswith(("-", "/", "$"))
    ]
    assert runs, "expected the Trivy image-scan target"
    for image in runs:
        assert DIGEST.search(image), f"Makefile runs an image without a digest: {image}"


#: ``uvx <tool>`` runs whatever PyPI serves today, with this repository's lockfiles as input:
#: an unpinned auditor can change (or be replaced) between two runs. Every invocation names
#: an exact version, as ``uvx pip-audit==2.10.1`` (M8 R1B-11).
UVX = re.compile(r"""\buvx\s+(?:-\S+\s+)*(?P<tool>[^\s"'-]\S*)""")
PINNED_TOOL = re.compile(r"^[A-Za-z0-9][\w.-]*==\d+(?:\.\d+)+$")


def _uvx_tools() -> list[tuple[str, str]]:
    files = [REPO / "Makefile", *WORKFLOWS, *sorted((REPO / "scripts").glob("*.sh"))]
    found = []
    for path in files:
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if line.lstrip().startswith("#") or "@#" in line:
                continue
            for match in UVX.finditer(line):
                found.append((f"{path.relative_to(REPO)}:{number}", match.group("tool")))
    return found


def test_the_audit_tools_run_through_uvx_were_found() -> None:
    tools = {tool.split("==")[0] for _where, tool in _uvx_tools()}
    assert {"pip-audit", "pip-licenses"} <= tools


def test_every_uvx_tool_is_pinned_to_an_exact_version() -> None:
    for where, tool in _uvx_tools():
        assert PINNED_TOOL.match(tool), f"{where}: `uvx {tool}` must be pinned (`{tool}==X.Y.Z`)"


def test_uvx_pin_pattern_rejects_ranges_and_bare_names() -> None:
    for bad in ("pip-audit", "pip-audit>=2", "pip-audit~=2.10", "pip-audit==2", "pip-audit==2.*"):
        assert not PINNED_TOOL.match(bad), bad
    assert PINNED_TOOL.match("pip-audit==2.10.1")
    assert UVX.search("uvx --quiet pip-audit --strict").group("tool") == "pip-audit"
