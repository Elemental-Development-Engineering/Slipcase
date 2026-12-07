"""While the restore journal says ``started``, no admin command writes to (or reads from) the
part-restored catalog: each refuses with 76 and the journal's way out, except the way out itself
(``restore``), ``doctor`` (which says what to do) and the commands that never open the catalog.

The refusal comes before the command's handler runs, so it is the same for every command; the
allow-list is pinned here, so a new command refuses by default.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from accession.admin.cli import build_parser
from accession.admin.cli import main as admin_main
from accession.config import Settings
from accession.db.snapshot import snapshot_database
from accession.services.portability import journal
from accession.services.portability.journal import EXIT_RESTORE_REFUSED
from tests.factory import make_settings

#: The commands that run while a restore is unfinished, and why.
ALLOWED = {
    "restore": "the way out (and --status, --verify-only)",
    "doctor": "reads the journal first and prints only its way out",
    "backup": "refuses by itself with code restore_unfinished; --list-kept reads no catalog",
    "qr": "no settings, no catalog",
    "clients info": "no settings, no catalog",
    "clients export": "no settings, no catalog",
    "clients": "usage only",
}


def _leaves(parser: argparse.ArgumentParser, prefix: str = "") -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, sub in action.choices.items():
                path = f"{prefix} {name}".strip()
                found[path] = dict(sub._defaults)
                found.update(_leaves(sub, path))
    return found


def test_every_command_refuses_on_an_unfinished_restore_unless_it_is_allowed() -> None:
    leaves = _leaves(build_parser())
    allowed = {
        name
        for name, defaults in leaves.items()
        if defaults.get("needs_settings") is False or defaults.get("unfinished_restore_ok")
    }
    assert allowed == set(ALLOWED)


def _byte_hash(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


@pytest.fixture
def unfinished(settings: Settings, admin: Any) -> Settings:
    """``settings``' catalog (an admin exists) with a journal that says ``started``."""
    journal.mark_started(
        settings.data_dir, op="op-cut", archive="/backups/a.zip", archive_sha256=None
    )
    return settings


def _admin(
    monkeypatch: pytest.MonkeyPatch, capsys: Any, target: Settings, *argv: str
) -> tuple[int, str, str]:
    monkeypatch.setenv("DATA_DIR", str(target.data_dir))
    monkeypatch.setenv("BACKUP_DIR", str(target.backup_dir))
    capsys.readouterr()
    code = admin_main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


def _commands(tmp: Path, snapshot: Path) -> list[list[str]]:
    return [
        ["migrate"],
        ["restore-snapshot", str(snapshot), "--force"],
        ["snapshot", "--out", str(tmp / "s.sqlite3")],
        ["export", "--out", str(tmp / "e.json")],
        ["set-base-url", "https://catalog.example.lan"],
        ["create-admin", "--username", "eve", "--display-name", "Eve", "--password-stdin"],
        ["reset-password", "ada", "--password-stdin"],
        ["hosts", "list"],
        ["hosts", "add", "other.example.lan"],
        ["tokens", "list"],
        ["tokens", "create", "--name", "bot", "--scope", "catalog:read"],
        ["reindex"],
        ["mcp", "on"],
    ]


def test_catalog_commands_refuse_with_76_and_change_nothing(
    unfinished: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    snapshot = tmp_path / "snap.sqlite3"
    snapshot_database(unfinished.database_path, snapshot)
    before = _byte_hash(unfinished.database_path)
    for argv in _commands(tmp_path, snapshot):
        code, out, err = _admin(monkeypatch, capsys, unfinished, *argv)
        assert code == EXIT_RESTORE_REFUSED, (argv, out, err)
        assert err.startswith("error: ") and err.count("\n") == 1, (argv, err)
        assert "did not finish" in err and "accession-admin restore" in err, (argv, err)
        assert "Traceback" not in err
        assert _byte_hash(unfinished.database_path) == before, argv
    assert not (tmp_path / "s.sqlite3").exists() and not (tmp_path / "e.json").exists()


def test_a_part_restored_catalog_without_a_database_gets_none_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """Killed after the originals were moved aside: db/ is empty. `migrate` used to make a
    fresh, empty catalog there; `restore-snapshot` used to put only a database back (exit 0)."""
    target = make_settings(tmp_path / "target")
    (target.data_dir / "db").mkdir(parents=True)
    journal.mark_started(target.data_dir, op="op-cut", archive="/b/a.zip", archive_sha256=None)
    snapshot = tmp_path / "snap.sqlite3"
    snapshot.write_bytes(b"")  # never read: refused first
    for argv in (["migrate"], ["restore-snapshot", str(snapshot)], ["hosts", "list"]):
        code, _, err = _admin(monkeypatch, capsys, target, *argv)
        assert code == EXIT_RESTORE_REFUSED, (argv, err)
        assert not target.database_path.exists(), argv
    code, out, _ = _admin(monkeypatch, capsys, target, "restore-snapshot", str(snapshot), "--json")
    view = json.loads(out)
    assert code == EXIT_RESTORE_REFUSED and view["code"] == "restore_unfinished"


def test_the_way_out_and_the_reports_still_run(
    unfinished: Settings, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    code, out, _ = _admin(monkeypatch, capsys, unfinished, "restore", "--status", "--json")
    assert code == 0 and json.loads(out)["state"] == "started"
    code, out, _ = _admin(monkeypatch, capsys, unfinished, "backup", "--list-kept", "--json")
    assert code == 0 and json.loads(out)["kept"] == []
    code, out, _ = _admin(monkeypatch, capsys, unfinished, "doctor", "--json")
    checks = {c["name"]: c for c in json.loads(out)}
    assert code == 1 and checks["restore_journal"]["status"] == "fail"
    assert "migrate" not in out


@pytest.mark.parametrize(
    "argv",
    [
        ["backup", "--json"],
        ["backup", "--keep", "pre-restore", "--op", "op-1", "--json"],
        ["backup", "--dry-run", "--json"],
        ["backup", "--mark-kept", "x.zip", "--keep", "pre-restore", "--json"],
    ],
)
def test_a_backup_refused_for_an_unfinished_restore_says_so_in_its_json(
    unfinished: Settings, monkeypatch: pytest.MonkeyPatch, capsys: Any, argv: list[str]
) -> None:
    """The helper tells this refusal from every other one by its code, not by its text."""
    code, out, err = _admin(monkeypatch, capsys, unfinished, *argv)
    assert code == EXIT_RESTORE_REFUSED, err
    view = json.loads(out)
    assert view["code"] == "restore_unfinished" and view["result"] == "refused"
    assert view["reason"] in err and "did not finish" in view["reason"]
