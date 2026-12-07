"""Restore contract, fifth round: what a takeover keeps, said truly.

Once a run is a takeover, every catalog set aside by it or by any continuation of it is kept,
whatever instant a kill or a failed rollback cut its swap at (between two renames included). The
same ``--op`` with another archive is refused while the journal says started, as after it
completed. Doctor says each thing once and nothing false when the journal cannot be read or the
interrupted restore had no ``--op``. Each kept folder says which run set it aside and what it was.
A damaged database is not called a permission problem. And the guards nothing asserted before.
"""

from __future__ import annotations

import argparse
import errno
import json
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from accession.admin import cli as cli_module
from accession.config import Settings
from accession.services.portability import restore as restore_module
from accession.services.portability.journal import (
    EXIT_RESTORE_INCOMPLETE,
    EXIT_RESTORE_REFUSED,
    journal_path,
    read_journal,
    unfinished_message,
)
from accession.services.portability.restore import (
    Leftover,
    RestoreError,
    copy_out_command,
    find_restore_leftovers,
    recovery_script,
    recovery_steps,
    restore_archive,
)
from tests.factory import make_settings
from tests.integration.test_catalog_lock_processes import BACKEND, _env
from tests.integration.test_restore_contract import (  # noqa: F401 - fixtures
    _admin,
    _backup,
    _one_json,
    archive,
    rich,
    scratch,
)
from tests.integration.test_restore_contract_4 import (
    _catalog_files,
    _doctor,
    _kill_at,
    _named,
    _no_access,
    _restore_dirs,
    _whole_catalog,
)


def _held(path: Path) -> list[str]:
    """What a set-aside folder holds, named as :func:`_whole_catalog` names the catalog."""
    images = path / "images"
    return sorted(
        ([f"images/{p}" for p in _catalog_files(images)] if images.is_dir() else [])
        + [p.name for p in path.iterdir() if p.name.startswith("catalog.sqlite3")]
    )


def _kept_union(data_dir: Path) -> list[str]:
    return sorted(f for k in _named(data_dir, ".restore-kept-") for f in _held(k))


def _previous(data_dir: Path) -> Path:
    (aside,) = _named(data_dir, ".restore-previous-")
    return aside


# --------------------------------------------------------------------------- item 1


def test_a_takeover_killed_between_two_renames_then_continued_keeps_all_of_the_catalog(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The review's reproduction: a takeover (over a journal that cannot be read) moves the
    database aside and is killed before the images move; its own --op again (the helper's
    --finish) moves the images into its new aside. Both are kept: together, the whole catalog."""
    data = scratch.data_dir
    before = _whole_catalog(archive, scratch)
    journal_path(data).write_bytes(b"\x00")
    _kill_at(
        monkeypatch,
        "aside:catalog.sqlite3",
        lambda: restore_archive(archive, data, force=True, op="op-mine"),
        journal_too=False,
    )
    first = _previous(data)
    assert _held(first) == ["catalog.sqlite3"]  # its side files and the images: not yet
    assert (data / "images" / "originals" / "only-here.bin").is_file()
    report = restore_archive(archive, data, op="op-mine")
    assert len(report.kept_aside) == 2
    assert _kept_union(data) == before
    assert _named(data, ".restore-previous-") == [] and _named(data, ".restore-done-") == []


def test_a_continuation_of_a_takeover_killed_between_two_renames_keeps_what_it_moved(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A restore killed after its swap (A: the catalog from before), a takeover killed between
    its renames (B: that restore's database), its continuation killed between its renames (C:
    that restore's images), then the takeover's --op once more: A, B and C are all kept."""
    data = scratch.data_dir
    before = _whole_catalog(archive, scratch)
    _kill_at(
        monkeypatch,
        "swapped",
        lambda: restore_archive(archive, data, force=True, op="op-theirs"),
        journal_too=False,
    )
    first = _previous(data)
    _kill_at(
        monkeypatch,
        "aside:catalog.sqlite3",
        lambda: restore_archive(archive, data, force=True, op="op-mine"),
        journal_too=False,
    )
    (second,) = [p for p in _named(data, ".restore-previous-") if p != first]
    _kill_at(
        monkeypatch,
        "aside:images",
        lambda: restore_archive(archive, data, op="op-mine"),
        journal_too=False,
    )
    (third,) = [p for p in _named(data, ".restore-previous-") if p not in (first, second)]
    assert (third / "images").is_dir()
    report = restore_archive(archive, data, op="op-mine")
    kept = lambda p: p.name.replace("-previous-", "-kept-")  # noqa: E731
    assert sorted(k.path.name for k in report.kept_aside) == sorted(
        map(kept, (first, second, third))
    )
    assert _held(data / kept(first)) == before
    assert _held(data / kept(second)) == ["catalog.sqlite3"]
    assert any(f.startswith("images/") for f in _held(data / kept(third)))


def _partly_rolled_back(
    monkeypatch: pytest.MonkeyPatch,
    archive: Path,  # noqa: F811
    data: Path,
    op: str | None,
) -> str:
    """A forced restore whose swap fails once the restored images are in, and whose rollback
    puts the database back but not the images (77): its message."""
    real_replace = os.replace

    def pause(name: str) -> None:
        if name == "in:images":
            raise OSError(errno.EIO, "the disk said no")

    def replace(src: Any, dst: Any) -> None:
        if Path(dst) == data / "images" and Path(src).parent.name.startswith(".restore-prev"):
            raise OSError(errno.EIO, "cannot put the images back")
        real_replace(src, dst)

    with monkeypatch.context() as m:
        m.setattr(restore_module, "_pause_point", pause)
        m.setattr(restore_module.os, "replace", replace)
        with pytest.raises(RestoreError) as caught:
            restore_archive(archive, data, force=True, op=op)
    assert caught.value.code == "incomplete"
    return str(caught.value)


def test_a_rollback_that_put_back_only_part_of_a_restore_by_hand_says_it_is_kept(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without --op every later restore takes over: the set-aside images are kept, never
    removed, and the message says so; with an --op the same one again removes them."""
    data = scratch.data_dir
    _whole_catalog(archive, scratch)
    message = _partly_rolled_back(monkeypatch, archive, data, None)
    assert "neither deletes it" in message and "removes it" not in message
    restore_archive(archive, data, force=True)
    assert len(_named(data, ".restore-kept-")) == 2  # its images, and the database put back
    for kept in _named(data, ".restore-kept-"):
        restore_module.shutil.rmtree(kept)
    message = _partly_rolled_back(monkeypatch, archive, data, "op-mine")
    assert "with the same --op, removes it" in message and "neither deletes it" not in message


def test_a_takeover_whose_rollback_put_back_only_part_keeps_the_rest_when_continued(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A takeover's swap fails after the restored images went in; its rollback puts the database
    back but not the images (77). Its --op again sets the database aside: it is kept too."""
    data = scratch.data_dir
    before = _whole_catalog(archive, scratch)
    journal_path(data).write_bytes(b"\x00")
    message = _partly_rolled_back(monkeypatch, archive, data, "op-mine")
    assert "neither deletes it" in message and "removes it" not in message
    assert "renamed .restore-kept-" in message
    first = _previous(data)
    assert _held(first) == [f for f in before if f.startswith("images/")]
    report = restore_archive(archive, data, op="op-mine")
    assert sorted(k.holds for k in report.kept_aside) == ["db_only", "images_only"]
    assert _kept_union(data) == before


def test_the_same_op_with_another_archive_is_refused_while_started_too(
    archive: Path,  # noqa: F811
    settings: Settings,
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    data = scratch.data_dir
    _whole_catalog(archive, scratch)
    _kill_at(
        monkeypatch,
        "aside",
        lambda: restore_archive(archive, data, force=True, op="op-one"),
        journal_too=False,
    )
    other = _backup(settings)
    assert other.read_bytes() != archive.read_bytes()
    record = journal_path(data).read_bytes()
    dirs = _restore_dirs(data)
    code, out, err = _admin(
        monkeypatch, capsys, scratch, "restore", str(other), "--op", "op-one", "--json"
    )
    assert code == EXIT_RESTORE_REFUSED, err
    view = _one_json(out)
    assert view["code"] == "op_mismatch" and view["touched"] is False
    assert "did not finish" in view["reason"] and str(archive) in view["reason"]
    with pytest.raises(RestoreError) as caught:  # the service checks it too, under the lock
        restore_archive(other, data, op="op-one")
    assert caught.value.code == "op_mismatch" and not caught.value.touched
    assert journal_path(data).read_bytes() == record
    assert _restore_dirs(data) == dirs
    code, out, err = _admin(monkeypatch, capsys, scratch, "restore", str(archive), "--op", "op-one")
    assert code == 0, err


# --------------------------------------------------------------------------- item 2


def test_doctor_over_a_journal_unreadable_by_permission_with_a_set_aside_catalog_says_true_things(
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
    aside = _previous(data)
    with _no_access(journal_path(data)):
        assert read_journal(data).unreadable_kind == "permission"
        steps = recovery_steps(Leftover("previous", aside, restore_module.timedelta(0)), data)
        journal_line = unfinished_message(data)
        checks = _doctor(monkeypatch, capsys, scratch)
    text = "\n".join(steps)
    for false in ("journal says started", "the same --op", "deletes this folder", "not a sign"):
        assert false not in text, false
        assert false not in journal_line, false
    chown = text.index("chown")
    status = text.index("restore --status")
    copy = text.index(copy_out_command(Leftover("previous", aside, restore_module.timedelta(0)))[0])
    forced = text.index("accession-admin restore /backups/NAME --force")
    assert chown < status < copy < forced, text
    assert f"keeps {aside.name}, renamed {aside.name.replace('-previous-', '-kept-')}" in text
    everything = "\n".join(c["message"] for c in checks)
    assert everything.count("cannot read the restore journal") == 1, everything


def test_doctor_over_a_damaged_journal_with_a_set_aside_catalog_gives_the_command(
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
    aside = _previous(data)
    journal_path(data).write_bytes(b"\x00")
    leftover = Leftover("previous", aside, restore_module.timedelta(0))
    text = "\n".join(recovery_steps(leftover, data))
    assert "chown" not in text and "journal says started" not in text
    copy = text.index(copy_out_command(leftover)[0])
    forced = text.index("accession-admin restore /backups/NAME --force")
    assert copy < forced and f"keeps {aside.name}" in text
    message = unfinished_message(data)
    assert "accession-admin restore /backups/NAME --force" in message
    assert "with --force over it keeps them" not in message


def test_an_interrupted_restore_without_an_op_is_not_said_to_be_finished_by_running_it_again(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    """Without --op a re-run is a takeover: it keeps the set-aside catalog, never deletes it."""
    data = scratch.data_dir
    _whole_catalog(archive, scratch)
    _kill_at(
        monkeypatch,
        "aside",
        lambda: restore_archive(archive, data, force=True),
        journal_too=False,
    )
    aside = _previous(data)
    message = unfinished_message(data)
    steps = "\n".join(
        recovery_steps(Leftover("previous", aside, restore_module.timedelta(0)), data)
    )
    for text in (message, steps):
        assert "the same --op" not in text and f"deletes {aside.name}" not in text, text
        assert "deletes this folder" not in text, text
    # Said once (restore contract 6): in the journal's line; the folder's line points there.
    assert f"renamed .restore-kept-{aside.name.rsplit('-', 1)[1]}" in message, message
    assert "the restore journal's line" in steps and "renamed" not in steps, steps
    checks = _doctor(monkeypatch, capsys, scratch)
    everything = "\n".join(c["message"] for c in checks)
    assert everything.count("did not finish (started") == 1, everything
    code, _, err = _admin(monkeypatch, capsys, scratch, "restore", str(archive), "--force")
    assert code == 0, err
    assert [p.name for p in _named(data, ".restore-kept-")] == [
        aside.name.replace("-previous-", "-kept-")
    ]


# --------------------------------------------------------------------------- item 3


def test_each_kept_folder_says_which_run_set_it_aside_and_what_it_was(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    """After a chained takeover the catalog from before and the interrupted restore's partial
    result read differently, with the run that set each aside; a later ordinary restore keeps
    knowing it."""
    data = scratch.data_dir
    _whole_catalog(archive, scratch)
    _kill_at(
        monkeypatch,
        "swapped",
        lambda: restore_archive(archive, data, force=True, op="op-theirs"),
        journal_too=False,
    )
    first = _previous(data)
    theirs_started = read_journal(data).started_at
    code, out, err = _admin(
        monkeypatch, capsys, scratch, "restore", str(archive), "--force", "--op", "op-mine",
        "--json",
    )  # fmt: skip
    assert code == 0, err
    view = _one_json(out)
    mine_started = read_journal(data).started_at
    by_name = {Path(k["path"]).name: k for k in view["kept_aside"]}
    before = by_name.pop(first.name.replace("-previous-", "-kept-"))
    (after,) = by_name.values()
    assert before["origin"] == "catalog_before_restore"
    assert before["set_aside_by_op"] == "op-theirs"
    assert before["set_aside_by_archive"] == str(archive)
    assert before["set_aside_at"] == theirs_started
    assert after["origin"] == "left_by_unfinished_restore"
    assert after["set_aside_by_op"] == "op-mine" and after["set_aside_at"] == mine_started
    lines = view["kept_aside_lines"]
    assert len(set(lines)) == 2
    (line_before,) = [line for line in lines if before["path"] in line]
    (line_after,) = [line for line in lines if after["path"] in line]
    assert "the catalog as it was before the restore of" in line_before
    assert "--op op-theirs" in line_before and archive.name in line_before
    assert "did not finish had left in place" in line_after and "--op op-mine" in line_after
    assert "possibly from another version" not in " ".join(lines)
    code, out, err = _admin(monkeypatch, capsys, scratch, "restore", str(archive), "--force")
    assert code == 0, err
    code, out, _ = _admin(monkeypatch, capsys, scratch, "restore", "--status", "--json")
    status = _one_json(out)
    assert status["kept_aside"] == view["kept_aside"]
    assert status["kept_aside_lines"] == lines


def test_a_kept_folder_from_a_restore_run_by_hand_says_so(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = scratch.data_dir
    _whole_catalog(archive, scratch)
    _kill_at(
        monkeypatch,
        "aside",
        lambda: restore_archive(archive, data, force=True),
        journal_too=False,
    )
    report = restore_archive(archive, data, force=True)
    (kept,) = report.kept_aside
    assert kept.view()["set_aside_by_op"] is None
    assert kept.view()["origin"] == "catalog_before_restore"
    assert "a restore run by hand" in kept.line()


def test_kept_folders_whose_origin_the_journal_does_not_know_say_exactly_that(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = scratch.data_dir
    _whole_catalog(archive, scratch)
    journal_path(data).write_bytes(b"\x00")
    report = restore_archive(archive, data, force=True)
    (taken,) = report.kept_aside
    assert taken.view()["origin"] == "in_place_unreadable_journal"
    assert "could not be read" in taken.line()
    found = data / ".restore-kept-0123456789ab"
    (found / "images").mkdir(parents=True)
    report = restore_archive(archive, data, force=True)
    (unknown,) = [k for k in report.kept_aside if k.path == found]
    assert unknown.view() | {"path": None} == {
        "path": None,
        "holds": "images_only",
        "schema_revision": None,
        "schema_known": None,
        "origin": "unknown",
        "set_aside_by_op": None,
        "set_aside_by_archive": None,
        "set_aside_at": None,
    }
    assert "does not record which restore set it aside" in unknown.line()


# --------------------------------------------------------------------------- item 4


def _corrupt(db_file: Path, *, header: bool) -> None:
    data = bytearray(db_file.read_bytes())
    if header:
        data[:100] = b"\xa5" * 100
    else:
        page = 4096
        for start in range(page, len(data), page):
            data[start : start + 64] = b"\xa5" * 64
    db_file.write_bytes(bytes(data))
    for suffix in ("-wal", "-shm"):
        Path(f"{db_file}{suffix}").unlink(missing_ok=True)


@pytest.mark.parametrize("header", [True, False])
def test_a_damaged_database_is_not_called_a_permission_problem(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    header: bool,
) -> None:
    _whole_catalog(archive, scratch)
    _corrupt(scratch.database_path, header=header)
    with pytest.raises(sqlite3.DatabaseError):
        conn = sqlite3.connect(scratch.database_path)
        try:
            conn.execute("SELECT count(*) FROM sqlite_master").fetchall()
            conn.execute("PRAGMA integrity_check").fetchall()
            conn.execute("SELECT count(*) FROM users").fetchall()
        finally:
            conn.close()
    code, out, err = _admin(monkeypatch, capsys, scratch, "tokens", "list")
    assert code == 1, err
    assert err.startswith("error: ") and err.count("\n") == 1, err
    assert "chown" not in err and "damaged" in err and "restore" in err, err
    code, out, err = _admin(monkeypatch, capsys, scratch, "doctor", "--json")
    assert code == 1 and "Traceback" not in err
    (database,) = [c for c in json.loads(out) if c["name"] == "database"]
    assert "chown" not in database["message"] and "damaged" in database["message"]


def test_any_other_database_error_is_one_line_with_the_real_error_not_a_permission_problem(
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    from sqlalchemy.exc import IntegrityError

    scratch.data_dir.mkdir(parents=True)
    monkeypatch.setenv("DATA_DIR", str(scratch.data_dir))
    monkeypatch.setenv("BACKUP_DIR", str(scratch.backup_dir))

    def bug(args: argparse.Namespace, ctx: Any) -> int:
        raise IntegrityError("INSERT INTO t", {}, sqlite3.IntegrityError("UNIQUE failed: t.x"))

    capsys.readouterr()
    code = cli_module._run(argparse.Namespace(), bug)
    err = capsys.readouterr().err
    assert code == 1
    assert err.startswith("error: ") and err.count("\n") == 1, err
    assert "UNIQUE failed: t.x" in err and "chown" not in err and "permission" not in err, err


def test_a_raw_sqlite_error_of_another_kind_is_one_line_not_a_permission_problem(
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    """A real SQLite error with its own result code (a constraint), not wrapped by SQLAlchemy."""
    scratch.data_dir.mkdir(parents=True)
    monkeypatch.setenv("DATA_DIR", str(scratch.data_dir))
    monkeypatch.setenv("BACKUP_DIR", str(scratch.backup_dir))

    def bug(args: argparse.Namespace, ctx: Any) -> int:
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE t (x UNIQUE)")
        conn.execute("INSERT INTO t VALUES (1)")
        conn.execute("INSERT INTO t VALUES (1)")
        return 0

    capsys.readouterr()
    assert cli_module._run(argparse.Namespace(), bug) == 1
    err = capsys.readouterr().err
    assert err.startswith("error: database error (IntegrityError): ") and err.count("\n") == 1
    assert "chown" not in err, err


def test_a_read_only_database_still_gets_the_chown_line(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    from sqlalchemy.exc import OperationalError

    scratch.data_dir.mkdir(parents=True)
    monkeypatch.setenv("DATA_DIR", str(scratch.data_dir))
    monkeypatch.setenv("BACKUP_DIR", str(scratch.backup_dir))
    for raw in (
        sqlite3.OperationalError("attempt to write a readonly database"),
        sqlite3.OperationalError("unable to open database file"),
    ):

        def fails(args: argparse.Namespace, ctx: Any, raw: Exception = raw) -> int:
            raise OperationalError("UPDATE t", {}, raw)

        capsys.readouterr()
        assert cli_module._run(argparse.Namespace(), fails) == 1
        err = capsys.readouterr().err
        assert "chown" in err and err.count("\n") == 1, err


# --------------------------------------------------------------------------- item 5


def test_a_kept_catalog_that_cannot_be_read_after_the_swap_is_77_with_the_chown_line(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    data = scratch.data_dir
    before = _whole_catalog(archive, scratch)
    _kill_at(
        monkeypatch,
        "aside",
        lambda: restore_archive(archive, data, force=True, op="op-theirs"),
        journal_too=False,
    )
    first = _previous(data)
    with _no_access(first):
        code, out, err = _admin(
            monkeypatch, capsys, scratch, "restore", str(archive), "--force", "--op", "op-mine",
            "--json",
        )  # fmt: skip
    assert code == EXIT_RESTORE_INCOMPLETE, err
    view = _one_json(out)
    assert view["code"] == "incomplete" and view["touched"] is True
    assert "chown" in view["reason"] and "Traceback" not in err
    assert read_journal(data).state == "started"
    code, out, err = _admin(
        monkeypatch, capsys, scratch, "restore", str(archive), "--op", "op-mine"
    )
    assert code == 0, err
    assert _held(data / first.name.replace("-previous-", "-kept-")) == before


def test_a_kept_folder_that_cannot_be_searched_is_listed_not_a_failure(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    data = scratch.data_dir
    _whole_catalog(archive, scratch)
    journal_path(data).write_bytes(b"\x00")
    restore_archive(archive, data, force=True)
    (kept,) = _named(data, ".restore-kept-")
    with _no_access(kept):
        code, out, err = _admin(monkeypatch, capsys, scratch, "restore", "--status", "--json")
    assert code == 0, err
    (view,) = _one_json(out)["kept_aside"]
    assert view["holds"] == "unknown" and view["schema_revision"] is None


@pytest.mark.parametrize("obstruction", ["file", "loop"])
def test_a_locks_entry_that_is_not_a_directory_is_named_as_what_to_remove(
    scratch: Settings,  # noqa: F811
    obstruction: str,
) -> None:
    """``locks`` a file (ENOTDIR) or a symlink loop (ELOOP): obstructed, and the command removes
    ``locks``, not the journal path inside it (which cannot work)."""
    data = scratch.data_dir
    data.mkdir(parents=True)
    locks = data / "locks"
    if obstruction == "file":
        locks.write_bytes(b"not a directory")
    else:
        os.symlink("locks", locks)
    state = read_journal(data)
    assert state.unreadable_kind == "obstructed", state
    message = unfinished_message(data, state)
    assert f"'rm {locks}'" in message, message
    assert "restore-journal.json'" not in message, message


def test_a_signal_while_the_restores_handlers_go_in_is_76_cancelled_not_a_traceback(
    archive: Path,  # noqa: F811
    tmp_path: Path,
) -> None:
    script = """
import os, signal, sys
from accession.services.portability import restore
real = signal.signal
sent = []
def install(sig, handler):
    old = real(sig, handler)
    if handler == restore._SIGNALS._handle and not sent:
        sent.append(1)
        os.kill(os.getpid(), signal.SIGINT)
    return old
signal.signal = install
from accession.admin.entry import main
sys.exit(main(sys.argv[1:]))
"""
    target = make_settings(tmp_path / "target")
    target.data_dir.mkdir(parents=True)
    done = subprocess.run(
        [sys.executable, "-c", script, "restore", str(archive), "--json"],
        env=_env(target),
        capture_output=True,
        cwd=BACKEND,
        timeout=120,
        check=False,
    )
    assert done.returncode == EXIT_RESTORE_REFUSED, (done.stdout, done.stderr)
    assert b"Traceback" not in done.stderr, done.stderr
    assert json.loads(done.stdout)["code"] == "cancelled"
    assert read_journal(target.data_dir).state == "none"


def test_a_signal_while_the_restores_handlers_come_out_does_not_cancel_a_completed_restore(
    archive: Path,  # noqa: F811
    tmp_path: Path,
) -> None:
    """The other end of the guard: a SIGINT as its handlers are replaced by the CLI's ``_ignore``
    (the restore has completed) is recorded, never a 76 ``cancelled`` for a restore that is done."""
    script = """
import os, signal, sys
real = signal.signal
sent = []
def install(sig, handler):
    if getattr(handler, "__name__", "") == "_ignore" and not sent:
        sent.append(1)
        os.kill(os.getpid(), signal.SIGINT)
    return real(sig, handler)
signal.signal = install
from accession.admin.entry import main
sys.exit(main(sys.argv[1:]))
"""
    target = make_settings(tmp_path / "target")
    target.data_dir.mkdir(parents=True)
    done = subprocess.run(
        [sys.executable, "-c", script, "restore", str(archive), "--json"],
        env=_env(target),
        capture_output=True,
        cwd=BACKEND,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert json.loads(done.stdout)["result"] == "completed"
    assert read_journal(target.data_dir).state == "completed"


def _in_sh(command: str, data: Path, backups: Path) -> subprocess.CompletedProcess[str]:
    """Run the quoted script of a printed ``docker compose run … sh -c '…'`` command here, with
    ``/data`` and ``/backups`` standing for the test's directories."""
    match = re.search(r"-c '(.*)'$", command.strip(), re.S)
    assert match is not None, command
    script = match.group(1).replace("/data", str(data)).replace("/backups", str(backups))
    return subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=False)


def test_the_copy_out_command_run_twice_refuses_instead_of_nesting_a_copy(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data = scratch.data_dir
    before = _whole_catalog(archive, scratch)
    _kill_at(
        monkeypatch,
        "aside",
        lambda: restore_archive(archive, data, force=True, op="op-copy"),
        journal_too=False,
    )
    aside = _previous(data)
    (command,) = copy_out_command(Leftover("previous", aside, restore_module.timedelta(0)))
    backups = tmp_path / "backups"
    backups.mkdir()
    first = _in_sh(command, data, backups)
    assert first.returncode == 0, first.stderr
    (copy,) = list(backups.iterdir())
    assert _held(copy) == before
    assert (copy.stat().st_mode & 0o777) == 0o700
    second = _in_sh(command, data, backups)
    assert second.returncode != 0
    assert _held(copy) == before and not (copy / aside.name).exists()
    assert _held(aside) == before


def test_a_takeover_over_an_unreadable_journal_leaves_the_earlier_staging_with_a_right_command(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    tmp_path: Path,
) -> None:
    data = scratch.data_dir
    _whole_catalog(archive, scratch)
    _kill_at(
        monkeypatch,
        "aside",
        lambda: restore_archive(archive, data, force=True, op="op-lost"),
        journal_too=False,
    )
    (staging,) = [
        p for p in _named(data, ".restore-") if re.fullmatch(r"\.restore-[0-9a-f]{12}", p.name)
    ]
    journal_path(data).write_bytes(b"\x00")
    restore_archive(archive, data, force=True)
    assert staging.is_dir()
    (leftover,) = find_restore_leftovers(data, staging_grace=restore_module.STAGING_GRACE)
    assert leftover.path == staging
    (check,) = [c for c in _doctor(monkeypatch, capsys, scratch) if c["name"] == "restore_leftover"]
    assert check["status"] == "warn" and f"rm -rf {staging.name}" in check["message"]
    script = "\n".join(recovery_script(leftover, data))
    done = subprocess.run(
        ["sh", "-c", script.replace("cd /data", f"cd '{data}'")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert not staging.exists() and len(_named(data, ".restore-kept-")) == 1


# --------------------------------------------------------------------------- item 6


def test_an_unsearchable_locks_directory_is_a_permission_problem(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
) -> None:
    data = scratch.data_dir
    _whole_catalog(archive, scratch)
    assert journal_path(data).is_file()
    with _no_access(data / "locks"):
        state = read_journal(data)
        message = unfinished_message(data, state)
    assert state.unreadable_kind == "permission", state
    assert "chown" in message and "remove it" not in message and "'rm " not in message


def test_kept_names_that_leave_the_data_directory_are_never_touched(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = scratch.data_dir
    _whole_catalog(archive, scratch)
    _kill_at(
        monkeypatch,
        "aside",
        lambda: restore_archive(archive, data, force=True, op="op-x"),
        journal_too=False,
    )
    empty = data.parent / "victim"
    empty.mkdir()
    full = data.parent / ".restore-previous-0a"
    full.mkdir()
    (full / "keep.txt").write_text("mine")
    path = journal_path(data)
    record = json.loads(path.read_text())
    record["kept"] = ["../victim", "../.restore-previous-0a", ".restore-previous-0a/../../victim"]
    path.write_text(json.dumps(record))
    restore_archive(archive, data, op="op-x")
    assert empty.is_dir() and (full / "keep.txt").read_text() == "mine"
    assert not (data.parent / ".restore-kept-0a").exists()
    assert json.loads(path.read_text())["kept"] == []
