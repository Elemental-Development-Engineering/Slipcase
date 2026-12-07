"""``docs/security-test-matrix.md`` names only tests that exist (M8-05; the M8-10 evidence index).

Each ``file::name`` reference must point at a file under ``backend/tests`` (or ``clients/``)
that defines ``name``. A bare ``::name`` or ``…::name`` continues the last file named in the
same section (the last file named above it), and helpers such as ``_drive`` count when that
file defines them.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
MATRIX = REPO / "docs" / "security-test-matrix.md"
TESTS = REPO / "backend" / "tests"
REF = re.compile(r"`(?P<file>(?:[\w./-]+\.py)|…)?::(?P<name>\w+)")


def _resolve(file: str) -> Path:
    return REPO / file if file.startswith("clients/") else TESTS / file


def test_every_referenced_test_exists() -> None:
    checked = 0
    missing: list[str] = []
    current: str | None = None
    for line in MATRIX.read_text(encoding="utf-8").splitlines():
        if line.startswith("#"):
            current = None
        if not line.startswith("|"):
            continue
        for match in REF.finditer(line):
            file = match.group("file")
            if file and file != "…":
                current = file
            assert current is not None, f"no file for ::{match.group('name')} in: {line}"
            path = _resolve(current)
            name = match.group("name")
            if not path.is_file():
                missing.append(f"{current} (file)")
                continue
            source = path.read_text(encoding="utf-8")
            if not re.search(rf"^(?:async )?def {name}\b", source, re.MULTILINE):
                missing.append(f"{current}::{name}")
            checked += 1
    assert not missing, "security-test-matrix.md names tests that do not exist:\n" + "\n".join(
        missing
    )
    assert checked >= 100
