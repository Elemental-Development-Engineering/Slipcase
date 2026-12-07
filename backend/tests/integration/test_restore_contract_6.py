"""Restore contract, sixth round: the printed advice is true when it is followed.

A restore that begins with ``.restore-previous-*`` folders on disk and no record of how they got
there (no journal, or one that says ``none`` or ``completed``) is a takeover: it keeps them and
its own aside. So the way out of a journal that is in the way (a directory, or ``locks`` a file)
loses nothing when followed step by step. Every command printed for the host is in the pinned
``docker compose run`` form, each thing is said once, and ``/backups/NAME`` says how to list the
names.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from accession.config import Settings
from accession.services.portability import restore as restore_module
from accession.services.portability.journal import (
    EXIT_RESTORE_REFUSED,
    journal_path,
    read_journal,
    unfinished_message,
)
from accession.services.portability.restore import Leftover, recovery_steps, restore_archive
from tests.integration.test_restore_contract import (  # noqa: F401 - fixtures
    _admin,
    _one_json,
    archive,
    rich,
    scratch,
)
from tests.integration.test_restore_contract_4 import (
    _doctor,
    _kill_at,
    _named,
    _no_access,
    _restore_dirs,
    _whole_catalog,
)

#: A host command in the form the installer's helper pins (``docker compose run``), or prose.
_PINNED = re.compile(r"docker compose run --rm (--no-deps )?accession accession-admin $")


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _catalog_hashes(data: Path) -> dict[str, str]:
    """Every file of the catalog in place: ``db/catalog.sqlite3*`` and ``images/…``, by hash."""
    found = {f"db/{p.name}": _digest(p) for p in (data / "db").glob("catalog.sqlite3*")}
    images = data / "images"
    found |= {
        f"images/{p.relative_to(images)}": _digest(p) for p in images.rglob("*") if p.is_file()
    }
    return found


def _kept_hashes(data: Path) -> dict[str, str]:
    """The same names, for every file in the ``.restore-kept-*`` folders together."""
    found: dict[str, str] = {}
    for kept in _named(data, ".restore-kept-"):
        for p in kept.rglob("*"):
            if p.is_file():
                rel = p.relative_to(kept)
                name = f"db/{rel}" if rel.parts[0].startswith("catalog.sqlite3") else str(rel)
                found[name] = _digest(p)
    return found


def _script(command: str) -> str:
    """The quoted ``sh -c`` script of a printed ``docker compose run … -c '…'`` command."""
    match = re.search(r"-c '([^']*)'", command)
    assert match is not None, command
    return match.group(1)


def _run_printed(command: str, data: Path, backups: Path) -> None:
    """Run a printed command's script here, ``/data`` and ``/backups`` standing for the test's."""
    script = _script(command).replace(" /data/", f" {data}/").replace(" /backups/", f" {backups}/")
    done = subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=False)
    assert done.returncode == 0, (script, done.stderr)


def _obstruct(data: Path, how: str) -> None:
    if how == "journal-dir":
        journal_path(data).unlink()
        journal_path(data).mkdir()
    else:
        shutil.rmtree(data / "locks")
        (data / "locks").write_bytes(b"not a directory")


# --------------------------------------------------------------------------- item 1


@pytest.mark.parametrize("how", ["journal-dir", "locks-file"])
@pytest.mark.parametrize("order", ["doctor", "refusal"])
def test_following_the_printed_steps_over_an_obstructed_journal_loses_no_original_file(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    tmp_path: Path,
    how: str,
    order: str,
) -> None:
    """The review's reproduction: a restore with --op killed after it moved the database aside
    and before the images; then something is in the journal's way. Followed literally, either
    doctor's steps or the restore's own refusal, every original file survives, by hash."""
    data = scratch.data_dir
    _whole_catalog(archive, scratch)
    before = _catalog_hashes(data)
    _kill_at(
        monkeypatch,
        "aside:catalog.sqlite3",
        lambda: restore_archive(archive, data, force=True, op="op-cut"),
        journal_too=False,
    )
    _obstruct(data, how)
    backups = tmp_path / "backups"
    backups.mkdir()
    restore = ("restore", str(archive), "--force", "--json")
    if order == "doctor":
        (leftover,) = [
            c
            for c in _doctor(monkeypatch, capsys, scratch)
            if c["name"] == "restore_leftover" and ".restore-previous-" in c["message"]
        ]
        lines = leftover["message"].splitlines()
        commands = [line for line in lines if line.strip().startswith("docker compose run")]
        assert len(commands) == 2, leftover["message"]  # the copy out, then what is in the way
        for command in commands:
            _run_printed(command, data, backups)
        assert any("restore /backups/NAME --force" in line for line in lines)
    else:
        code, out, err = _admin(monkeypatch, capsys, scratch, *restore)
        assert code == EXIT_RESTORE_REFUSED, err
        reason = _one_json(out)["reason"]
        assert "run the restore again" in reason, reason
        (command,) = re.findall(r"docker compose run [^']*'[^']*'", reason)
        _run_printed(command, data, backups)
    code, out, err = _admin(monkeypatch, capsys, scratch, *restore)
    assert code == 0, err
    assert len(_one_json(out)["kept_aside"]) == 2
    kept = _kept_hashes(data)
    assert {name: kept.get(name) for name in before} == before
    assert _named(data, ".restore-previous-") == []


def test_a_restore_with_set_aside_folders_and_no_journal_keeps_them(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The root: no record of how a .restore-previous-* got there (journal missing, or none or
    completed), so the restore takes over and keeps it and what it sets aside itself."""
    data = scratch.data_dir
    _whole_catalog(archive, scratch)
    before = _catalog_hashes(data)
    _kill_at(
        monkeypatch,
        "aside:catalog.sqlite3",
        lambda: restore_archive(archive, data, force=True, op="op-cut"),
        journal_too=False,
    )
    journal_path(data).unlink()
    report = restore_archive(archive, data, force=True)
    assert len(report.kept_aside) == 2
    assert {k.view()["origin"] for k in report.kept_aside} == {
        "unknown",
        "in_place_unrecorded_restore",
    }
    kept = _kept_hashes(data)
    assert {name: kept.get(name) for name in before} == before


def test_ordinary_restores_never_start_keeping_folders(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
) -> None:
    """The other direction: an ordinary restore that completes leaves no .restore-previous-*,
    so the next one (journal completed, or removed) is no takeover and keeps nothing."""
    data = scratch.data_dir
    _whole_catalog(archive, scratch)
    for _ in range(2):
        report = restore_archive(archive, data, force=True)
        assert report.kept_aside == () and _restore_dirs(data) == []
    journal_path(data).unlink()
    report = restore_archive(archive, data, force=True)
    assert report.kept_aside == () and _restore_dirs(data) == []


# --------------------------------------------------------------------------- items 2, 3, 4


def _texts(data: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, target: Settings) -> str:
    checks = _doctor(monkeypatch, capsys, target)
    return "\n".join(c["message"] for c in checks)


def _bare_admin(text: str) -> list[str]:
    """Each ``accession-admin`` not in the pinned ``docker compose run`` form."""
    bare = []
    for match in re.finditer(r"accession-admin", text):
        start = match.start()
        head = text[max(0, start - 60) : start]
        if not _PINNED.search(head + "accession-admin "):
            bare.append(text[max(0, start - 40) : start + 40])
    return bare


def test_the_permission_advice_is_runnable_on_the_host_and_said_once(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    data = scratch.data_dir
    _whole_catalog(archive, scratch)
    _kill_at(
        monkeypatch,
        "aside",
        lambda: restore_archive(archive, data, force=True, op="op-cut"),
        journal_too=False,
    )
    with _no_access(journal_path(data)):
        text = _texts(data, monkeypatch, capsys, scratch)
        line = unfinished_message(data)
    status = "docker compose run --rm --no-deps accession accession-admin restore --status"
    assert status in line and status in text
    assert _bare_admin(text) == [], _bare_admin(text)
    assert text.count("chown -R") == 1, text
    assert text.count("ls /backups") >= 1, text


@pytest.mark.parametrize("op", [None, "op-cut"])
def test_doctor_says_each_thing_once_over_an_unfinished_restore(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    op: str | None,
) -> None:
    data = scratch.data_dir
    _whole_catalog(archive, scratch)
    _kill_at(
        monkeypatch,
        "aside",
        lambda: restore_archive(archive, data, force=True, op=op),
        journal_too=False,
    )
    (aside,) = _named(data, ".restore-previous-")
    kept = aside.name.replace("-previous-", "-kept-")
    checks = _doctor(monkeypatch, capsys, scratch)
    text = "\n".join(c["message"] for c in checks)
    assert text.count(f"renamed {kept}") == 1, text
    for check in checks:
        # What becomes of the set-aside catalog is said once: by name, never again in general.
        assert check["message"].count(".restore-kept-") <= 1, check
    assert _bare_admin(text) == [], _bare_admin(text)
    assert "ls /backups" in text


def test_every_message_naming_backups_name_says_how_to_list_them(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = scratch.data_dir
    _whole_catalog(archive, scratch)
    _kill_at(
        monkeypatch,
        "aside",
        lambda: restore_archive(archive, data, force=True, op="op-cut"),
        journal_too=False,
    )
    (aside,) = _named(data, ".restore-previous-")
    leftover = Leftover("previous", aside, restore_module.timedelta(0))
    texts = [unfinished_message(data), "\n".join(recovery_steps(leftover, data))]
    journal_path(data).write_bytes(b"\x00")
    texts += [unfinished_message(data), "\n".join(recovery_steps(leftover, data))]
    for text in texts:
        if "/backups/NAME" in text:
            assert "'ls /backups'" in text, text
    assert read_journal(data).unreadable_kind == "damaged"
    assert json.dumps(texts)  # plain strings
