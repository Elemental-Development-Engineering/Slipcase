"""The restore drill strips the same settings from the live ``.env`` in both documents (M8 R2-09).

``docs/deployment.md`` §6 and the release-verification guide (7.3) each copy the live
``~/slipcase/.env`` into the drill and remove what must not carry over: the public address and
proxy trust, the port and TLS files, AI, backup and job settings, and (since the installer writes
them) the Compose project name, the host ports, bind address and Tailscale bookkeeping
(``SLIPCASE_*``) and forwarded Host trust. A drill that kept ``COMPOSE_PROJECT_NAME`` would take
the live container's name. Two lists drift; this pins them to one.
"""

from __future__ import annotations

import re
from pathlib import Path

DOCS = Path(__file__).resolve().parents[3] / "docs"
EXPECTED = {
    "BASE_URL=",
    "TRUSTED_PROXIES=",
    "PORT=",
    "TLS_",
    "BACKUP_",
    "AI_",
    "MCP_ENABLED=",
    "JOBS_ENABLED=",
    "COMPOSE_PROJECT_NAME=",
    "SLIPCASE_",
    "TRUST_FORWARDED_HOST=",
}
GREP = re.compile(r"grep -vE '\^\(([^)]*)\)'")


def strip_list(path: Path) -> set[str]:
    text = path.read_text(encoding="utf-8")
    (line,) = [ln for ln in text.splitlines() if "grep -vE '^(BASE_URL=" in ln]
    match = GREP.search(line)
    assert match is not None
    return set(match[1].split("|"))


def guide_list() -> set[str]:
    return strip_list(DOCS / "guides" / "release-verification.md")


def deployment_list() -> set[str]:
    return strip_list(DOCS / "deployment.md")


def test_both_drills_strip_the_same_settings() -> None:
    assert guide_list() == deployment_list() == EXPECTED


def test_both_drills_give_the_copy_its_own_project_ports_and_switches() -> None:
    for path in (DOCS / "deployment.md", DOCS / "guides" / "release-verification.md"):
        text = path.read_text(encoding="utf-8")
        assert "COMPOSE_PROJECT_NAME=slipcase-drill SLIPCASE_BIND=127.0.0.1" in text, path.name
        switches = "JOBS_ENABLED=false BACKUP_SCHEDULE=off BACKUP_DIR=/backups MCP_ENABLED=false"
        assert switches in text, path.name
