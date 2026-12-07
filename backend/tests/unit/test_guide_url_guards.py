"""The release-verification guide's URL guards require a host (M8 R2-08).

``case "$LAB_URL" in https://?*)`` accepted ``https://:8443`` and ``test -n "$PUBLIC_URL"``
accepted ``https://``. Every guard in the guide is extracted from the text and run in ``bash``
with the values a mis-typed step can leave behind. (The guards moved with the release rehearsal
from ``garage-agent-hermes.md``, which is now the short owner's install, to
``release-verification.md``.)
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

GUIDES = Path(__file__).resolve().parents[3] / "docs" / "guides"
GUIDE = GUIDES / "release-verification.md"
GUARD = re.compile(r'(case "\$(?P<var>PUBLIC_URL|LAB_URL)" in .*? esac)')

NO_HOST = ["", "https://", "https://:8443", "https:///readyz", "https://.", "http://host", "host"]
WITH_HOST = [
    "https://garage-agent.tail1234.ts.net",
    "https://garage-agent.tail1234.ts.net:8443",
    "https://10.0.0.5:8443",
    "https://accession.example.org",
]

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def guards() -> list[tuple[int, str, str]]:
    found = []
    for number, line in enumerate(GUIDE.read_text(encoding="utf-8").splitlines(), start=1):
        match = GUARD.search(line)
        if match:
            found.append((number, match["var"], match[1]))
    return found


def run_guard(var: str, snippet: str, value: str) -> subprocess.CompletedProcess[str]:
    # The guide wraps a guard in a subshell so its `exit` cannot close the reader's terminal.
    script = f'( {var}="$1"; {snippet}; echo passed )'
    return subprocess.run(
        ["bash", "-c", script, "guard", value], capture_output=True, text=True, check=False
    )


def test_the_guide_has_the_guards_and_no_weaker_ones() -> None:
    assert len(guards()) >= 4  # the pattern, 1.1, the lab's tailnet block (3.2), the upgrade check
    assert {var for _, var, _ in guards()} == {"PUBLIC_URL", "LAB_URL"}
    for guide in GUIDES.glob("*.md"):  # no guide brings a weaker form back
        other = guide.read_text(encoding="utf-8")
        assert 'test -n "$PUBLIC_URL"' not in other, guide.name
        assert 'test -n "$LAB_URL"' not in other, guide.name
        assert "https://?*" not in other, guide.name


@pytest.mark.parametrize("value", NO_HOST)
def test_every_guard_stops_when_there_is_no_host(value: str) -> None:
    for number, var, snippet in guards():
        done = run_guard(var, snippet, value)
        assert done.returncode == 1 and "passed" not in done.stdout, (number, value)
        assert var in done.stdout and "host" in done.stdout, (number, value)


@pytest.mark.parametrize("value", WITH_HOST)
def test_every_guard_accepts_an_address_with_a_host(value: str) -> None:
    for number, var, snippet in guards():
        done = run_guard(var, snippet, value)
        assert done.returncode == 0 and done.stdout.strip() == "passed", (number, value)
