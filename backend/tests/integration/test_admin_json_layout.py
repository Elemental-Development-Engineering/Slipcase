"""The ``--json`` layout is a contract (api-contract §15.4, "The `--json` layout").

The installer's helper (install.sh, POSIX ``sh``) reads these answers line by line with ``sed``
and ``awk``: ``json_str``/``json_num``/``json_val`` take ``  "KEY": VALUE`` lines (two spaces,
top level only), ``json_list`` the ``    "item"`` lines of a top-level list. These tests pin
the layout of every answer it reads and run the helper's own readers (taken from install.sh)
on answers carrying values built to fool them: a quote, a backslash, a newline, non-ASCII,
``": "``, and a value that is itself a key line.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

from accession.admin.cli import main as admin_main
from accession.admin.output import OneLineFormatter, json_text, one_line
from accession.config import Settings
from tests.factory import make_settings
from tests.integration.test_restore_contract import archive, rich  # noqa: F401 - fixtures

REPO = Path(__file__).resolve().parents[3]

#: A value that tries everything: a quote, a backslash, a newline followed by what looks like a
#: top-level key line (and a list item), non-ASCII, ": " and a carriage return.
EVIL = 'we"ird\\dir\n  "name": "evil-kept-x.zip",\n    "evil item",\ncafé ": " x\r  "state": "x"'


def _readers() -> str:
    """The helper's json_str, json_num, json_val and json_list, as install.sh has them."""
    lines = (REPO / "install.sh").read_text(encoding="utf-8").splitlines()
    picked: list[str] = []
    for i, line in enumerate(lines):
        if re.match(r"json_(str|num|val)\(\) \{", line):
            if line.endswith("{"):  # a reader of more than one line, to its closing brace
                end = lines.index("}", i)
                picked.extend(lines[i : end + 1])
            else:
                picked.append(line)
        elif line == "json_list() {":
            end = lines.index("}", i)
            picked.extend(lines[i : end + 1])
    assert len(picked) >= 6, "install.sh's JSON readers moved: update this test with them"
    return "\n".join(picked)


def _read(reader: str, key: str, text: str) -> str:
    """What the helper's ``reader KEY TEXT`` gives (its stdout, last newline removed)."""
    script = _readers() + f'\n{reader} "$1" "$2"\n'
    done = subprocess.run(
        ["sh", "-c", script, "sh", key, text], capture_output=True, check=True, timeout=30
    )
    return done.stdout.decode("utf-8").removesuffix("\n")


def _escaped(value: str) -> str:
    """A string's content as the layout writes it."""
    return json_text(value)[1:-1]


def _unescaped(value: str) -> str:
    """What json_str gives back for a string: the value itself, a line break or tab as a space
    (so that it never breaks a line of the helper's record)."""
    return value.replace("\r", " ").replace("\n", " ").replace("\t", " ")


def _assert_pinned(out: str) -> dict[str, Any]:
    """``out`` is one object in the pinned layout, written independently here."""
    value = json.loads(out)
    assert isinstance(value, dict)
    assert out == json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    lines = out.splitlines()
    assert lines[0] == "{" and lines[-1] == "}"
    top = [line for line in lines[1:-1] if not line.startswith("   ")]
    assert all(re.fullmatch(r'  "[a-z0-9_]+": .*', line) for line in top if line[2] not in "]}")
    keys = [re.match(r'  "([a-z0-9_]+)"', line)[1] for line in top if line[2] == '"']  # type: ignore[index]
    assert keys == sorted(value) and len(keys) == len(value)  # one key a line, sorted
    return value


def _admin(
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    data_dir: Path,
    backup_dir: Path,
    *argv: str,
) -> tuple[int, str, str]:
    monkeypatch.setenv("DATA_DIR", str(data_dir))
    monkeypatch.setenv("BACKUP_DIR", str(backup_dir))
    capsys.readouterr()
    code = admin_main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


# --------------------------------------------------------------------------- the layout itself


def test_the_layout_is_pinned_exactly() -> None:
    """Indentation, key order, one scalar a line, lists and nested objects, empty ones, and how
    a string is written: only ``"``, ``\\`` and control characters escaped, UTF-8 as it is."""
    value = {
        "warnings": ['a "quoted" one', "back\\slash", "two\nlines", "café ✓", 'k": v'],
        "nested": {"z": None, "a": True, "list": [1, {"x": 2.5}]},
        "empty_list": [],
        "empty_object": {},
        "count": 3,
        "flag": False,
        "lone": "\udcff",
        "control": "\x1b\t\u2028",
    }
    expected = (
        "{\n"
        '  "control": "\\u001b\\t\u2028",\n'
        '  "count": 3,\n'
        '  "empty_list": [],\n'
        '  "empty_object": {},\n'
        '  "flag": false,\n'
        '  "lone": "\\udcff",\n'
        '  "nested": {\n'
        '    "a": true,\n'
        '    "list": [\n'
        "      1,\n"
        "      {\n"
        '        "x": 2.5\n'
        "      }\n"
        "    ],\n"
        '    "z": null\n'
        "  },\n"
        '  "warnings": [\n'
        '    "a \\"quoted\\" one",\n'
        '    "back\\\\slash",\n'
        '    "two\\nlines",\n'
        '    "café ✓",\n'
        '    "k\\": v"\n'
        "  ]\n"
        "}"
    )
    assert json_text(value) == expected
    assert json.loads(expected) == value  # and it reads back as the same value
    with pytest.raises(ValueError):
        json_text({"n": float("nan")})


def test_a_string_never_makes_a_line_of_its_own() -> None:
    """However a value is built, it stays on its key's line: JSON escapes every line break the
    helper's sed/awk split on (only ``\\n``); a value is never at the start of a line."""
    value = {"name": "real-kept-x.zip", "reason": EVIL, "warnings": [EVIL, "ok"], "z": EVIL}
    text = json_text(value)
    assert text.count("\n") == 8  # {, name, reason, warnings [, 2 items, ], z, }
    for line in text.splitlines():
        assert re.fullmatch(r'[{}]|  "[a-z]+": .*|    ".*",?|  \],?', line), line
    assert _read("json_str", "name", text) == "real-kept-x.zip"
    assert _read("json_str", "state", text) == ""
    assert _read("json_list", "warnings", text).splitlines() == [
        _escaped(EVIL).replace('\\"', '"'),  # json_list undoes \" only
        "ok",
    ]


def test_human_messages_are_one_line() -> None:
    assert one_line(EVIL).count("\n") == 0 and one_line("a\r\nb\rc") == "a\\nb\\nc"
    assert one_line("\udcff") == "\\udcff"
    record = logging.LogRecord("t", logging.WARNING, __file__, 1, "path %s", (EVIL,), None)
    assert "\n" not in OneLineFormatter("%(levelname)s %(message)s").format(record)


# --------------------------------------------------------------------------- each answer


@pytest.fixture
def evil_backups(tmp_path: Path) -> Path:
    """A backup directory whose path is EVIL: every answer naming it carries it."""
    path = tmp_path / EVIL.replace("\r", "")
    path.mkdir(parents=True)
    return path


def test_backup_answers_keep_their_layout_and_the_helper_reads_them_right(
    settings: Settings,
    rich: Any,  # noqa: F811
    evil_backups: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    """``backup`` (plain, ``--dry-run``, ``--keep KIND --op TOKEN`` new and existing,
    ``--list-kept``, ``--mark-kept``): the pinned layout, and the helper's readers, given stderr
    and stdout together as make_kept takes them (``2>&1``), find the real name and size."""
    data = settings.data_dir

    def run(*argv: str) -> dict[str, Any]:
        code, out, err = _admin(monkeypatch, capsys, data, evil_backups, "backup", *argv)
        assert code == 0, err
        assert all(not line.startswith(" ") for line in err.splitlines()), err
        view = _assert_pinned(out)
        merged = err + out
        if "name" in view:
            assert _read("json_str", "name", merged) == view["name"]
        if "destination" in view:
            assert _read("json_str", "destination", merged) == _unescaped(view["destination"])
        if "size_bytes" in view:
            assert _read("json_num", "size_bytes", merged) == str(view["size_bytes"])
        return view

    plain = run("--json")
    run("--dry-run", "--json")
    kept = run("--keep", "pre-update", "--op", "op-layout", "--json")
    assert kept["destination"] == str(evil_backups) and kept["name"].endswith(
        "-kept-pre-update.zip"
    )
    again = run("--keep", "pre-update", "--op", "op-layout", "--json")
    assert again["existing"] is True and again["name"] == kept["name"]
    listed = run("--list-kept", "--json")
    assert [k["name"] for k in listed["kept"]] == [kept["name"]]
    # The kept list's own "name" keys are nested (six spaces): never read as the top-level one.
    assert _read("json_str", "name", json_text(listed)) == ""
    marked = run("--mark-kept", plain["name"], "--keep", "pre-restore", "--json")
    assert marked["kept"] == "pre-restore"


def test_restore_answers_keep_their_layout_and_the_helper_reads_them_right(
    archive: Path,  # noqa: F811
    tmp_path: Path,
    evil_backups: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    """``restore`` (completed, already completed, refused), ``--status`` and ``--verify-only``:
    the pinned layout, and what the helper reads (verified, schema_known, state, op, warnings)."""
    target = make_settings(tmp_path / EVIL.replace("\r", "")).data_dir
    target.mkdir(parents=True)
    # An archive path that is EVIL too: every answer names it.
    tricky = evil_backups / "a.zip"
    tricky.write_bytes(archive.read_bytes())

    def run(*argv: str, code: int = 0) -> tuple[dict[str, Any], str]:
        got, out, err = _admin(monkeypatch, capsys, target, evil_backups, "restore", *argv)
        assert got == code, err
        assert all(not line.startswith(" ") for line in err.splitlines()), err
        return _assert_pinned(out), out

    view, out = run(str(tricky), "--verify-only", "--json")
    assert _read("json_val", "verified", out) == "true"
    assert _read("json_val", "schema_known", out) == "true"
    assert _read("json_str", "archive", out) == _unescaped(str(tricky))
    view, out = run("--status", "--json")
    assert _read("json_str", "state", out) == "none"
    view, out = run(str(tricky), "--force", "--op", "op-layout", "--json")
    assert view["result"] == "completed"
    assert _read("json_str", "result", out) == "completed"
    assert _read("json_list", "warnings", out) == ""
    view, out = run(str(tricky), "--force", "--op", "op-layout", "--json")
    assert view["already_completed"] is True
    view, out = run("--status", "--json")
    assert _read("json_str", "state", out) == "completed"
    assert _read("json_str", "op", out) == "op-layout"
    assert _read("json_list", "kept_aside_lines", out) == ""
    # A takeover over a damaged journal keeps the catalog in place: kept_aside (objects, their
    # keys at six spaces) and kept_aside_lines (one string each, what json_list prints).
    (target / "locks" / "restore-journal.json").write_bytes(b"damaged")
    view, out = run("--status", "--json")
    assert _read("json_val", "readable", out) == "false"
    assert _read("json_str", "unreadable_kind", out) == "damaged"
    assert _read("json_str", "state", out) == "started"
    view, out = run(str(tricky), "--force", "--json")
    (kept,) = view["kept_aside"]
    assert sorted(kept) == [
        "holds",
        "origin",
        "path",
        "schema_known",
        "schema_revision",
        "set_aside_at",
        "set_aside_by_archive",
        "set_aside_by_op",
    ]
    assert kept["path"].startswith(str(target / ".restore-kept-"))
    assert kept["origin"] == "in_place_unreadable_journal"
    assert kept["set_aside_by_archive"] == str(tricky) and kept["set_aside_by_op"] is None
    (line,) = view["kept_aside_lines"]
    assert _read("json_list", "kept_aside_lines", out) == _escaped(line).replace('\\"', '"')
    assert _read("json_list", "kept_aside", out) == ""  # objects: never read as strings
    for nested in ("path", "origin", "set_aside_at", "set_aside_by_archive"):
        assert _read("json_str", nested, out) == "", nested  # never read as a top-level key
    view, out = run("--status", "--json")
    assert _read("json_list", "kept_aside_lines", out) == _escaped(line).replace('\\"', '"')
    view, out = run(str(tricky), "--force", "--op", "op-layout-2", "--json")
    assert view["kept_aside"] == [kept]  # still there, still reported
    view, out = run(str(tricky), "--json", code=76)  # a catalog is there and no --force
    assert _read("json_str", "code", out) == "catalog_exists"
    assert _read("json_str", "state", out) == ""
    view, out = run(str(tmp_path / "missing.zip"), "--verify-only", "--json", code=76)
    assert _read("json_val", "verified", out) == "false"


def test_an_error_naming_a_hostile_path_is_one_line(
    settings: Settings, evil_backups: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """stderr, read together with stdout (``2>&1``), never has a line that looks like a key."""
    code, out, err = _admin(
        monkeypatch,
        capsys,
        settings.data_dir,
        evil_backups,
        "backup",
        "--mark-kept",
        str(evil_backups.parent / EVIL.replace("\r", "") / "elsewhere" / "a.zip"),  # not inside
        "--keep",
        "pre-update",
        "--json",
    )
    assert code != 0 and out == ""
    assert err.startswith("error: ") and err.count("\n") == 1, err
    assert _read("json_str", "name", err) == ""
