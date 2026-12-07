"""``docs/acceptance.md`` covers every spec §12 scenario and names only tests that exist (M8-10).

The pattern of ``test_security_test_matrix.py``, extended to every suite the record cites:

* ``path.py::name`` must be a file under ``backend/tests`` (or the repository, for ``clients/``)
  that defines ``name``. A bare ``::name`` continues the last file named in the same paragraph
  or list item (the last file named before it on that line or in that block).
* ``frontend/…/x.spec.ts::"title"`` (Playwright) and ``frontend/…/x.test.tsx::"title"`` (Vitest)
  must be a file whose source contains that exact title in a ``test(``/``it(`` call.
* ``scripts/…`` must be a file.
* A cited test must **run**: a static check rejects ``@pytest.mark.skip`` / ``@pytest.mark.xfail``
  on the cited function (or its class, or a module-level ``pytestmark``), and ``test.skip`` /
  ``test.fixme`` / ``it.skip`` (and ``describe.skip``) around a cited Playwright or Vitest title.
  A skipped or expected-to-fail test proves nothing, so it cannot be evidence. Conditional
  ``skipif`` (for example "not on Windows") is allowed: it is not a mark on the test itself.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
DOC = REPO / "docs" / "acceptance.md"
TESTS = REPO / "backend" / "tests"
SCENARIOS = range(1, 19)

SECTION = re.compile(r"^## Scenario (\d+) — \S", re.MULTILINE)
REF = re.compile(r"`(?P<file>[\w./-]+\.(?:py|ts|tsx))?::(?:\"(?P<title>[^\"]+)\"|(?P<name>\w+))`?")
SCRIPT = re.compile(r"`(?P<script>scripts/[\w./-]+\.(?:sh|py))`")


def _resolve(file: str) -> Path:
    if file.startswith(("clients/", "frontend/")):
        return REPO / file
    return TESTS / file


def _defines(path: Path, name: str) -> bool:
    return bool(
        re.search(rf"^(?:async )?def {name}\b", path.read_text(encoding="utf-8"), re.MULTILINE)
    )


def _has_title(path: Path, title: str) -> bool:
    source = path.read_text(encoding="utf-8")
    return any(
        f"{call}({quote}{title}{quote}" in source for call in ("test", "it") for quote in "\"'`"
    )


DISABLING_MARKS = ("skip", "xfail")
TS_DISABLED = re.compile(r"\b(?:test|it|describe)(?:\.describe)?\.(?:skip|fixme|todo|fails)\b")


def _is_disabling(node: ast.expr, aliases: frozenset[str] = frozenset()) -> bool:
    """``pytest.mark.skip``/``xfail`` as a decorator or mark expression, called or bare, or a
    module-level name bound to one (``STALE = pytest.mark.xfail(...)`` then ``@STALE``)."""
    target = node.func if isinstance(node, ast.Call) else node
    if isinstance(target, ast.Name):
        return target.id in aliases
    return (
        isinstance(target, ast.Attribute)
        and target.attr in DISABLING_MARKS
        and isinstance(target.value, ast.Attribute)
        and target.value.attr == "mark"
    )


def _disabled_python(source: str, name: str) -> str | None:
    """Why the test function ``name`` would not run as evidence, or ``None``."""
    tree = ast.parse(source)
    aliases: set[str] = set()
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        marks = node.value.elts if isinstance(node.value, ast.List | ast.Tuple) else [node.value]
        if not any(_is_disabling(m) for m in marks):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id == "pytestmark":
                return "module-level pytestmark skips or xfails every test"
            if isinstance(target, ast.Name):
                aliases.add(target.id)
    frozen = frozenset(aliases)

    def visit(body: list[ast.stmt], inherited: str | None) -> str | None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                reason = inherited
                if any(_is_disabling(d, frozen) for d in node.decorator_list):
                    reason = f"class {node.name} is marked skip/xfail"
                found = visit(node.body, reason)
                if found is not None:
                    return found
            elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == name:
                if any(_is_disabling(d, frozen) for d in node.decorator_list):
                    return "the function is marked skip/xfail"
                return inherited
        return None

    return visit(tree.body, None)


def _disabled_ts(source: str, title: str) -> str | None:
    """Why the Playwright/Vitest test titled ``title`` would not run, or ``None``."""
    for call, quote in ((c, q) for c in ("test", "it") for q in "\"'`"):
        direct = re.compile(
            rf"\b{call}\.(?:skip|fixme|todo|fails)\(\s*{quote}{re.escape(title)}{quote}"
        )
        if direct.search(source):
            return f"{call}.skip/fixme/todo/fails on this title"
    if re.search(r"\b(?:describe|test\.describe)\.(?:skip|fixme)\b", source):
        return "the file has a skipped describe block"
    return None


def test_every_scenario_has_a_section() -> None:
    text = DOC.read_text(encoding="utf-8")
    numbers = [int(n) for n in SECTION.findall(text)]
    assert numbers == list(SCENARIOS), f"scenario sections out of order or missing: {numbers}"
    for number in SCENARIOS:
        body = text.split(f"## Scenario {number} — ", 1)[1].split("\n## ", 1)[0]
        assert "**Status:**" in body, f"scenario {number} has no status"
        assert "**Automated evidence**" in body, f"scenario {number} has no automated evidence"
        status = body.split("**Status:**", 1)[1].splitlines()[0]
        assert re.match(r" (PASS \(automated\)|GAP)", status), f"scenario {number}: {status}"
        if "V-" in status:
            assert "**Human / device / host:**" in body, f"scenario {number}: V-item unexplained"


def test_every_named_test_exists() -> None:
    checked = 0
    missing: list[str] = []
    current: str | None = None
    for line in DOC.read_text(encoding="utf-8").splitlines():
        if line.startswith("#"):
            current = None
        for match in REF.finditer(line):
            file = match.group("file")
            if file:
                current = file
            assert current is not None, f"no file for {match.group(0)} in: {line}"
            path = _resolve(current)
            if not path.is_file():
                missing.append(f"{current} (file)")
                continue
            title, name = match.group("title"), match.group("name")
            if title is not None:
                if not current.endswith((".ts", ".tsx")) or not _has_title(path, title):
                    missing.append(f'{current}::"{title}"')
            elif not current.endswith(".py") or not _defines(path, name):
                missing.append(f"{current}::{name}")
            checked += 1
        for match in SCRIPT.finditer(line):
            if not (REPO / match.group("script")).is_file():
                missing.append(match.group("script"))
    assert not missing, "docs/acceptance.md names tests that do not exist:\n" + "\n".join(missing)
    assert checked >= 80


def test_no_cited_test_is_skipped_or_expected_to_fail() -> None:
    """Evidence must run: a cited test marked skip/xfail (or ``test.skip``/``test.fixme``) fails
    here, so a scenario cannot keep a PASS while its test is switched off."""
    disabled: list[str] = []
    current: str | None = None
    for line in DOC.read_text(encoding="utf-8").splitlines():
        if line.startswith("#"):
            current = None
        for match in REF.finditer(line):
            current = match.group("file") or current
            assert current is not None, line
            path = _resolve(current)
            if not path.is_file():
                continue  # test_every_named_test_exists reports it
            source = path.read_text(encoding="utf-8")
            title, name = match.group("title"), match.group("name")
            if title is not None:
                reason = _disabled_ts(source, title)
            else:
                reason = _disabled_python(source, name)
            if reason:
                disabled.append(f"{current}::{title or name}: {reason}")
    assert not disabled, "docs/acceptance.md cites tests that do not run:\n" + "\n".join(disabled)


def test_the_disabled_test_detector_sees_every_form() -> None:
    marked = (
        "import pytest\n"
        "@pytest.mark.skip(reason='x')\ndef test_a():\n    pass\n"
        "@pytest.mark.xfail(strict=True)\ndef test_b():\n    pass\n"
        "@pytest.mark.skipif(True, reason='conditional')\ndef test_c():\n    pass\n"
        "@pytest.mark.skip\nasync def test_d():\n    pass\n"
        "def test_e():\n    pass\n"
        "@pytest.mark.xfail\nclass TestK:\n    def test_f(self):\n        pass\n"
        "STALE = pytest.mark.xfail(strict=True)\n@STALE\ndef test_g():\n    pass\n"
    )
    assert _disabled_python(marked, "test_a")
    assert _disabled_python(marked, "test_b")
    assert _disabled_python(marked, "test_c") is None  # skipif is a condition, not a switch-off
    assert _disabled_python(marked, "test_d")
    assert _disabled_python(marked, "test_e") is None
    assert _disabled_python(marked, "test_f")
    assert _disabled_python(marked, "test_g")  # through an alias, as the old live tests were
    assert _disabled_python(
        "import pytest\npytestmark = pytest.mark.skip\ndef test_x(): ...", "test_x"
    )
    assert _disabled_python(
        "import pytest\npytestmark = [pytest.mark.xfail]\ndef test_x(): ...", "test_x"
    )
    ts = (
        "test('runs', async () => {})\n"
        "test.skip('switched off', async () => {})\n"
        'test.fixme("also off", async () => {})\n'
        "it.skip(`vitest off`, () => {})\n"
    )
    assert _disabled_ts(ts, "runs") is None
    assert _disabled_ts(ts, "switched off")
    assert _disabled_ts(ts, "also off")
    assert _disabled_ts(ts, "vitest off")
    assert _disabled_ts("test.describe.skip('g', () => { test('a', () => {}) })", "a")


def test_every_scenario_cites_at_least_one_test() -> None:
    text = DOC.read_text(encoding="utf-8")
    for number in SCENARIOS:
        body = text.split(f"## Scenario {number} — ", 1)[1].split("\n## ", 1)[0]
        evidence = body.split("**Automated evidence**", 1)[1].split("**Human", 1)[0]
        assert REF.search(evidence), f"scenario {number} names no test"
