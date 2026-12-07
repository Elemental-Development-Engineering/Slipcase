"""Every relative link in the Markdown docs resolves (M8-09).

Covers README.md, the other top-level Markdown files, and docs/**/*.md. For each inline link or
image `[text](target)` whose target is a relative path, the file (or directory) must exist, and
when the target carries a `#fragment` pointing at a Markdown file, a heading in that file must
produce that anchor (GitHub's slug rules). External links (`http:`, `https:`, `mailto:`) are not
fetched: this suite makes no network calls. Links inside fenced code blocks and inline code are
examples and are ignored.
"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import unquote

import pytest

REPO = Path(__file__).resolve().parents[3]

TOP_LEVEL = [
    "README.md",
    "CHANGELOG.md",
    "CONTRIBUTING.md",
    "SECURITY.md",
    "THIRD_PARTY_NOTICES.md",
]
DOCS = sorted(
    [REPO / n for n in TOP_LEVEL if (REPO / n).exists()]
    + list((REPO / "docs").rglob("*.md"))
    + list((REPO / "clients").rglob("*.md"))
)
# Tool-installed trees hold Markdown too (a CLI venv appears after `make lint` or `make test-cli`);
# they are not this project's docs, and would make the number of collected tests depend on them.
DOCS = [d for d in DOCS if not {".venv", "node_modules"} & set(d.relative_to(REPO).parts)]

FENCE = re.compile(r"^(\s*)(`{3,}|~{3,})")
INLINE_CODE = re.compile(r"`[^`\n]*`")
LINK = re.compile(r"!?\[(?:[^\]\\]|\\.)*\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
REFERENCE_DEF = re.compile(r"^\s{0,3}\[[^\]]+\]:\s*<?(\S+?)>?(?:\s+.*)?$")
HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
EXTERNAL = re.compile(r"^(?:[a-zA-Z][a-zA-Z0-9+.-]*:|//)")


def _prose_lines(text: str) -> list[tuple[int, str]]:
    """(line number, line) for every line outside fenced code blocks."""
    out: list[tuple[int, str]] = []
    fence: str | None = None
    for number, line in enumerate(text.splitlines(), 1):
        match = FENCE.match(line)
        if match:
            marker = match.group(2)[0]
            if fence is None:
                fence = marker
            elif fence == marker:
                fence = None
            continue
        if fence is None:
            out.append((number, line))
    return out


def _slug(heading: str) -> str:
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", heading)  # links keep their text
    text = text.replace("`", "")
    text = text.strip().lower()
    text = re.sub(r"[^\w\- ]", "", text, flags=re.UNICODE)
    return text.replace(" ", "-")


def _anchors(path: Path) -> set[str]:
    seen: dict[str, int] = {}
    anchors: set[str] = set()
    for _, line in _prose_lines(path.read_text(encoding="utf-8")):
        match = HEADING.match(line)
        if not match:
            continue
        slug = _slug(match.group(2))
        count = seen.get(slug, 0)
        seen[slug] = count + 1
        anchors.add(slug if count == 0 else f"{slug}-{count}")
    return anchors


def _targets(path: Path) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    for number, line in _prose_lines(path.read_text(encoding="utf-8")):
        stripped = INLINE_CODE.sub("", line)
        found += [(number, m.group(1)) for m in LINK.finditer(stripped)]
        ref = REFERENCE_DEF.match(stripped)
        if ref:
            found.append((number, ref.group(1)))
    return found


def test_there_are_docs_to_check() -> None:
    names = {p.name for p in DOCS}
    assert {
        "README.md",
        "install.md",
        "deployment.md",
        "release.md",
        "garage-agent-hermes.md",
        "release-verification.md",
    } <= names


def test_the_link_extractor_understands_markdown(tmp_path: Path) -> None:
    sample = (
        'see [a](b.md#c) and ![i](img/x.png "t") and `[no](code.md)`\n```\n[no](fence.md)\n```\n'
    )
    path = tmp_path / "sample.md"
    path.write_text(sample, encoding="utf-8")
    assert [t for _, t in _targets(path)] == ["b.md#c", "img/x.png"]
    assert (
        _slug("2b. Connecting an MCP agent (HTTP or stdio)")
        == "2b-connecting-an-mcp-agent-http-or-stdio"
    )
    assert _slug("`accessionctl` and the CLI") == "accessionctl-and-the-cli"


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: str(p.relative_to(REPO)))
def test_relative_links_resolve(doc: Path) -> None:
    problems: list[str] = []
    for number, target in _targets(doc):
        if EXTERNAL.match(target):
            continue
        raw_path, _, fragment = target.partition("#")
        if raw_path == "":
            dest = doc  # an in-page anchor
        else:
            dest = (doc.parent / unquote(raw_path.split("?")[0])).resolve()
            if not dest.exists():
                problems.append(f"{doc.relative_to(REPO)}:{number} -> {target} (no such file)")
                continue
            if REPO not in dest.parents and dest != REPO:
                problems.append(
                    f"{doc.relative_to(REPO)}:{number} -> {target} (outside the repository)"
                )
                continue
        has_anchor = fragment and dest.suffix == ".md" and dest.is_file()
        if has_anchor and unquote(fragment).lower() not in _anchors(dest):
            problems.append(f"{doc.relative_to(REPO)}:{number} -> {target} (no such heading)")
    assert not problems, "\n".join(problems)


def test_the_docs_index_lists_every_document() -> None:
    docs = REPO / "docs"
    index = (docs / "README.md").read_text(encoding="utf-8")
    missing = []
    for path in sorted(docs.rglob("*")):
        rel = path.relative_to(docs)
        if path.suffix not in {".md", ".json"} or path.name == "README.md":
            continue
        if rel.parts[0] in {"adr", "reviews"}:  # indexed as folders
            continue
        if rel.as_posix() not in index:
            missing.append(rel.as_posix())
    assert not missing, f"docs/README.md does not link: {missing}"
