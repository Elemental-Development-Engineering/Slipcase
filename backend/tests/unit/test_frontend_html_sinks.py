"""T3/T9 guard (M8-05): the SPA never turns text into markup.

Provider, AI and user text reaches the UI as data and is rendered by React, which escapes it.
That holds only while no component hands a string to a raw HTML sink, so any such sink in
``frontend/src`` fails here and needs a security review first (security.md §5, T3).
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SRC = REPO / "frontend" / "src"
SINKS = re.compile(
    r"dangerouslySetInnerHTML|\.innerHTML\b|\.outerHTML\b|insertAdjacentHTML|document\.write"
    r"|\beval\s*\(|new\s+Function\s*\(|DOMParser|createContextualFragment"
)
#: Generated declarations (OpenAPI types) may mention words but never run code.
SKIP = {"schema.d.ts"}


def test_no_raw_html_sinks_in_the_spa() -> None:
    files = [
        p
        for p in SRC.rglob("*")
        if p.suffix in {".ts", ".tsx", ".js", ".jsx"} and p.name not in SKIP
    ]
    assert files, "frontend/src not found"
    hits = [
        f"{p.relative_to(REPO)}:{n}: {line.strip()}"
        for p in files
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        if SINKS.search(line)
    ]
    assert hits == [], "raw HTML sinks need a security review:\n" + "\n".join(hits)
