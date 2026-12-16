"""Pin the admin ``--json`` contract and hostile-string safety properties.

The installer no longer parses admin JSON. The Rust host CLI owns that integration and parses JSON.
Tests cover valid JSON, correct values, control-character escaping, and one-line human diagnostics.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

import pytest

from slipcase.admin.cli import main as admin_main
from slipcase.admin.output import OneLineFormatter, json_text, one_line
from slipcase.config import Settings
from tests.factory import make_settings
from tests.integration.test_restore import archive, rich  # noqa: F401 - fixtures

#: A value that tries everything: a quote, a backslash, a newline followed by what looks like a
#: top-level key line (and a list item), non-ASCII, ": " and a carriage return.
EVIL = 'we"ird\\dir\n  "name": "evil-kept-x.zip",\n    "evil item",\ncafé ": " x\r  "state": "x"'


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
    line-oriented parsers split on (only ``\\n``); a value is never at the start of a line."""
    value = {"name": "real-kept-x.zip", "reason": EVIL, "warnings": [EVIL, "ok"], "z": EVIL}
    text = json_text(value)
    assert text.count("\n") == 8  # {, name, reason, warnings [, 2 items, ], z, }
    for line in text.splitlines():
        assert re.fullmatch(r'[{}]|  "[a-z]+": .*|    ".*",?|  \],?', line), line
    parsed = json.loads(text)
    assert parsed["name"] == "real-kept-x.zip"
    assert parsed["reason"] == EVIL
    assert parsed["warnings"] == [EVIL, "ok"]
    assert "state" not in parsed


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


def test_backup_answers_keep_their_json_layout_and_values(
    settings: Settings,
    rich: Any,  # noqa: F811
    evil_backups: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    """``backup`` (plain, ``--dry-run``, ``--keep KIND --op TOKEN`` new and existing,
    ``--list-kept``, ``--mark-kept``): the pinned layout, and parsed JSON values, given stderr
    and stdout together as make_kept takes them (``2>&1``), find the real name and size."""
    data = settings.data_dir

    def run(*argv: str) -> dict[str, Any]:
        code, out, err = _admin(monkeypatch, capsys, data, evil_backups, "backup", *argv)
        assert code == 0, err
        assert all(not line.startswith(" ") for line in err.splitlines()), err
        view = _assert_pinned(out)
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
    # Nested names remain nested data; they are not top-level fields.
    assert "name" not in listed
    assert listed["kept"][0]["name"] == kept["name"]
    marked = run("--mark-kept", plain["name"], "--keep", "pre-restore", "--json")
    assert marked["kept"] == "pre-restore"


def test_restore_answers_keep_their_json_layout_and_values(
    archive: Path,  # noqa: F811
    tmp_path: Path,
    evil_backups: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    """``restore`` (completed, already completed, refused), ``--status`` and ``--verify-only``:
    the pinned layout, and JSON values (verified, schema_known, state, op, warnings)."""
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

    view, _out = run(str(tricky), "--verify-only", "--json")
    assert view["verified"] is True
    assert view["schema_known"] is True
    assert view["archive"] == str(tricky)
    view, _out = run("--status", "--json")
    assert view["state"] == "none"
    view, _out = run(str(tricky), "--force", "--op", "op-layout", "--json")
    assert view["result"] == "completed"
    assert view["warnings"] == []
    view, _out = run(str(tricky), "--force", "--op", "op-layout", "--json")
    assert view["already_completed"] is True
    view, _out = run("--status", "--json")
    assert view["state"] == "completed"
    assert view["op"] == "op-layout"
    (target / "locks" / "restore-record.json").write_bytes(b"damaged")
    view, _out = run("--status", "--json")
    assert view["state"] == "unreadable"
    view, _out = run(str(tricky), "--json", code=76)  # a catalog is there and no --force
    assert view["code"] == "catalog_exists"
    assert "state" not in view
    view, _out = run(str(tmp_path / "missing.zip"), "--verify-only", "--json", code=76)
    assert view["verified"] is False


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
    assert not any(item.startswith(chr(32) * 2 + chr(34)) for item in err.splitlines())
