"""Restore contract, fourth round: a takeover never deletes a set-aside catalog.

A restore that begins while the journal says ``started`` for another operation, or cannot be
read (a takeover), keeps every catalog set aside (the earlier restore's, and the one its own
swap sets aside): renamed ``.restore-kept-<id>``, recorded in the journal, reported in the
answer (``kept_aside``, ``kept_aside_lines``), by ``restore --status`` and by ``doctor`` (a WARN
with the command that deletes it, never "put it back"). Chained takeovers carry the earlier
runs' directories forward; a kill after the replaced catalog went to ``.restore-done-*`` is
described as it is on disk. And the guards nothing asserted before.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from accession.config import Settings
from accession.db.migrations import head_revision
from accession.services.portability import journal
from accession.services.portability import restore as restore_module
from accession.services.portability.archive import find_kept
from accession.services.portability.journal import (
    EXIT_RESTORE_REFUSED,
    journal_path,
    read_journal,
    unfinished_message,
)
from accession.services.portability.restore import (
    Leftover,
    find_restore_leftovers,
    recovery_script,
    recovery_steps,
    restore_archive,
)
from tests.factory import make_settings
from tests.integration.test_catalog_lock_processes import BACKEND, _env
from tests.integration.test_restore_contract import (  # noqa: F401 - fixtures
    _admin,
    _one_json,
    archive,
    rich,
    scratch,
)


class _Killed(BaseException):
    """What SIGKILL is to the code: nothing after it runs (no rollback, no clean-up)."""


def _kill_at(
    monkeypatch: pytest.MonkeyPatch, point: str, run: Callable[[], object], *, journal_too: bool
) -> None:
    """Run a restore that dies at ``point`` and leaves everything as a kill would: no rollback of
    the swap, no removal of its staging directory or of its ``.restore-done-*``. ``point`` is a
    pause point, or ``mark_completed`` (killed just before the journal says completed)."""

    def pause(name: str) -> None:
        if name == point:
            raise _Killed(name)

    def no_completion(*args: object, **kwargs: object) -> None:
        raise _Killed("mark_completed")

    with monkeypatch.context() as m:
        m.setattr(restore_module, "_pause_point", pause)
        m.setattr(restore_module, "_undo_swap", lambda *a, **k: None)
        m.setattr(restore_module.shutil, "rmtree", lambda *a, **k: None)
        if journal_too:
            m.setattr(restore_module.journal, "mark_completed", no_completion)
        with pytest.raises(_Killed):
            run()


def _named(data_dir: Path, prefix: str) -> list[Path]:
    return sorted(p for p in data_dir.iterdir() if p.name.startswith(prefix))


def _restore_dirs(data_dir: Path) -> list[str]:
    return sorted(p.name for p in data_dir.iterdir() if p.name.startswith(".restore"))


def _catalog_files(path: Path) -> list[str]:
    return sorted(str(p.relative_to(path)) for p in path.rglob("*") if p.is_file())


def _doctor(monkeypatch: pytest.MonkeyPatch, capsys: Any, target: Settings) -> list[dict[str, str]]:
    _, out, _ = _admin(monkeypatch, capsys, target, "doctor", "--json")
    return [c for c in json.loads(out) if c["name"].startswith("restore")]


def _whole_catalog(archive: Path, target: Settings) -> list[str]:  # noqa: F811
    """A whole catalog in ``target`` (what the takeover must not lose); its file listing."""
    restore_archive(archive, target.data_dir)
    (target.data_dir / "images" / "originals" / "only-here.bin").write_bytes(b"only here")
    db = target.data_dir / "db"
    return sorted(
        [f"images/{p}" for p in _catalog_files(target.data_dir / "images")]
        + [p.name for p in db.iterdir() if p.name.startswith("catalog.sqlite3")]
    )


# --------------------------------------------------------------------------- item 1


def test_a_forced_restore_over_one_killed_at_aside_keeps_the_catalog_it_had_set_aside(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    """The review's reproduction: the documented by-hand ``restore --force`` killed at aside
    holds the only copy of the catalog; a later forced restore keeps it, renamed, and says so
    everywhere: the answer, the human lines, --status, the journal and doctor."""
    data = scratch.data_dir
    before = _whole_catalog(archive, scratch)
    _kill_at(
        monkeypatch,
        "aside",
        lambda: restore_archive(archive, data, force=True),
        journal_too=False,
    )
    (aside,) = _named(data, ".restore-previous-")
    assert read_journal(data).state == "started"

    code, out, err = _admin(
        monkeypatch, capsys, scratch, "restore", str(archive), "--force", "--json"
    )
    assert code == 0, err
    view = _one_json(out)
    kept = data / aside.name.replace(".restore-previous-", ".restore-kept-")
    assert _named(data, ".restore-previous-") == []
    assert kept.is_dir()
    held = sorted(
        [f"images/{p}" for p in _catalog_files(kept / "images")]
        + [p.name for p in kept.iterdir() if p.name.startswith("catalog.sqlite3")]
    )
    assert held == before
    started_at = json.loads(journal_path(data).read_text())["origins"][aside.name[18:]]["at"]
    assert view["kept_aside"] == [
        {
            "path": str(kept),
            "holds": "full",
            "schema_revision": head_revision(),
            "schema_known": True,
            "origin": "catalog_before_restore",  # restore contract 5
            "set_aside_by_op": None,
            "set_aside_by_archive": str(archive),
            "set_aside_at": started_at,
        }
    ]
    (line,) = view["kept_aside_lines"]
    assert str(kept) in line and f"rm -rf {kept.name}" in line and "Nothing uses it" in line
    assert f"kept: {line}" in err.splitlines()
    record = json.loads(journal_path(data).read_text())
    assert record["state"] == "completed" and record["kept"] == [kept.name]

    code, out, _ = _admin(monkeypatch, capsys, scratch, "restore", "--status", "--json")
    status = _one_json(out)
    assert status["kept_aside"] == view["kept_aside"]
    assert status["kept_aside_lines"] == view["kept_aside_lines"]

    checks = _doctor(monkeypatch, capsys, scratch)
    assert [c["name"] for c in checks] == ["restore_kept"]
    (check,) = checks
    assert check["status"] == "warn"
    message = check["message"]
    assert "the catalog as it was before the restore of" in message
    assert "a restore run by hand" in message
    assert "Nothing uses it" in message and f"rm -rf {kept.name}" in message
    for banned in ("mv ", "put ", "Put "):
        assert banned not in message, banned


@pytest.mark.parametrize("damage", [b"", b"\x00garbage{", b'{"state": "sta'])
def test_a_restore_over_a_damaged_journal_keeps_the_catalog_that_was_in_place(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    damage: bytes,
) -> None:
    """An empty or garbage journal with the catalog in db/ intact: the takeover keeps it."""
    before = _whole_catalog(archive, scratch)
    journal_path(scratch.data_dir).write_bytes(damage)
    code, out, err = _admin(
        monkeypatch, capsys, scratch, "restore", str(archive), "--force", "--json"
    )
    assert code == 0, err
    (kept,) = _one_json(out)["kept_aside"]
    path = Path(kept["path"])
    assert path.parent == scratch.data_dir and path.name.startswith(".restore-kept-")
    held = sorted(
        [f"images/{p}" for p in _catalog_files(path / "images")]
        + [p.name for p in path.iterdir() if p.name.startswith("catalog.sqlite3")]
    )
    assert held == before and kept["holds"] == "full"
    assert _restore_dirs(scratch.data_dir) == [path.name]


def test_continuing_the_same_op_and_an_ordinary_restore_keep_nothing(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    data = scratch.data_dir
    _whole_catalog(archive, scratch)
    code, out, err = _admin(
        monkeypatch, capsys, scratch, "restore", str(archive), "--force", "--json"
    )
    assert code == 0, err
    view = _one_json(out)
    assert view["kept_aside"] == [] and view["kept_aside_lines"] == []
    assert _restore_dirs(data) == []
    _kill_at(
        monkeypatch,
        "aside",
        lambda: restore_archive(archive, data, force=True, op="op-same"),
        journal_too=False,
    )
    args = ("restore", str(archive), "--op", "op-same", "--json")
    code, out, err = _admin(monkeypatch, capsys, scratch, *args)
    assert code == 0, err
    assert _one_json(out)["kept_aside"] == []
    assert _restore_dirs(data) == []


def test_the_refusal_and_the_way_out_say_the_earlier_catalog_is_kept_not_deleted(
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
        lambda: restore_archive(archive, data, force=True, op="theirs"),
        journal_too=False,
    )
    (aside,) = _named(data, ".restore-previous-")
    code, out, _ = _admin(monkeypatch, capsys, scratch, "restore", str(archive), "--json")
    assert code == EXIT_RESTORE_REFUSED
    reason = _one_json(out)["reason"]
    assert ".restore-kept-" in reason and "not deleted" in reason
    message = unfinished_message(data)
    assert f"Do not delete {aside.name} in it by hand" in message
    assert ".restore-kept-" in message and "does not delete it" in message
    (leftover,) = [left for left in find_restore_leftovers(data) if left.kind == "previous"]
    steps = " ".join(recovery_steps(leftover, data))
    assert "the restore journal's line" in steps and "removes this folder" not in steps


def test_a_takeover_over_a_damaged_journal_keeps_every_set_aside_catalog_it_finds(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    """A restore killed at aside, then its journal damaged: the journal names nothing, so the
    takeover keeps every .restore-previous-* it finds."""
    data = scratch.data_dir
    _whole_catalog(archive, scratch)
    _kill_at(
        monkeypatch,
        "aside",
        lambda: restore_archive(archive, data, force=True, op="op-lost"),
        journal_too=False,
    )
    (aside,) = _named(data, ".restore-previous-")
    journal_path(data).write_bytes(b"\x00")
    code, out, err = _admin(
        monkeypatch, capsys, scratch, "restore", str(archive), "--force", "--json"
    )
    assert code == 0, err
    kept = data / aside.name.replace(".restore-previous-", ".restore-kept-")
    assert [k["path"] for k in _one_json(out)["kept_aside"]] == [str(kept)]
    assert _named(data, ".restore-previous-") == []


def test_continuing_a_takeover_still_keeps_what_it_was_keeping(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    """A restore killed after its swap (A: the catalog as it was; db/ holds its restored one), a
    takeover killed at aside (B: that restored catalog), then the takeover's own --op again: it
    continues its own run, and still keeps A and B (both set aside under a takeover)."""
    data = scratch.data_dir
    before = _whole_catalog(archive, scratch)
    _kill_at(
        monkeypatch,
        "swapped",
        lambda: restore_archive(archive, data, force=True, op="theirs"),
        journal_too=False,
    )
    (first,) = _named(data, ".restore-previous-")
    _kill_at(
        monkeypatch,
        "aside",
        lambda: restore_archive(archive, data, force=True, op="mine"),
        journal_too=False,
    )
    (second,) = [p for p in _named(data, ".restore-previous-") if p != first]
    report = restore_archive(archive, data, op="mine")
    names = {k.path.name: k.holds for k in report.kept_aside}
    assert names == {
        first.name.replace("-previous-", "-kept-"): "full",
        second.name.replace("-previous-", "-kept-"): "full",
    }
    kept_first = data / first.name.replace("-previous-", "-kept-")
    held = sorted(
        [f"images/{p}" for p in _catalog_files(kept_first / "images")]
        + [p.name for p in kept_first.iterdir() if p.name.startswith("catalog.sqlite3")]
    )
    assert held == before
    assert sorted(_restore_dirs(data)) == sorted(names)


# --------------------------------------------------------------------------- item 2


def test_chained_takeovers_keep_every_set_aside_catalog_and_sweep_every_staging_directory(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    """A rollback killed at aside (A), then a forced restore by hand killed at aside (B: the
    journal names only it), then the rollback completes: A is kept and reported, both staging
    directories are gone, and doctor reports no leftover."""
    data = scratch.data_dir
    before = _whole_catalog(archive, scratch)
    _kill_at(
        monkeypatch,
        "aside",
        lambda: restore_archive(archive, data, force=True, op="op-rollback"),
        journal_too=False,
    )
    (first,) = _named(data, ".restore-previous-")
    (first_staging,) = [p for p in _named(data, ".restore-") if p.name[9:].isalnum()]
    _kill_at(
        monkeypatch,
        "aside",
        lambda: restore_archive(archive, data, force=True),
        journal_too=False,
    )
    assert len(_named(data, ".restore-previous-")) == 2
    assert read_journal(data).aside != first.name
    report = restore_archive(archive, data, force=True, op="op-rollback")
    kept = data / first.name.replace(".restore-previous-", ".restore-kept-")
    assert _restore_dirs(data) == [kept.name]
    assert not first_staging.exists()
    held = sorted(
        [f"images/{p}" for p in _catalog_files(kept / "images")]
        + [p.name for p in kept.iterdir() if p.name.startswith("catalog.sqlite3")]
    )
    assert held == before
    assert [k.path for k in report.kept_aside] == [kept]
    assert [c["name"] for c in _doctor(monkeypatch, capsys, scratch)] == ["restore_kept"]


def test_a_stale_staging_directory_whose_lock_nobody_holds_is_reported_at_once(
    scratch: Settings,  # noqa: F811
) -> None:
    """A staging directory made by this version (it has its lock file) that no restore holds is
    a kill's leftover: no hour's grace for it."""
    staging = scratch.data_dir / ".restore-0123456789ab"
    staging.mkdir(parents=True)
    (staging / ".lock").write_bytes(b"")
    found = find_restore_leftovers(scratch.data_dir, staging_grace=restore_module.STAGING_GRACE)
    assert [leftover.path for leftover in found] == [staging]


# --------------------------------------------------------------------------- item 3


def test_a_kill_after_the_replaced_catalog_went_to_the_trash_is_described_as_it_is(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    data = scratch.data_dir
    _whole_catalog(archive, scratch)
    _kill_at(
        monkeypatch,
        "",
        lambda: restore_archive(archive, data, force=True, op="op-window"),
        journal_too=True,
    )
    state = read_journal(data)
    assert state.state == "started" and state.aside is not None
    assert not (data / state.aside).exists()
    (trash,) = _named(data, ".restore-done-")
    message = unfinished_message(data, state)
    assert f"Do not delete {state.aside}" not in message
    assert trash.name in message
    leftovers = [
        c for c in _doctor(monkeypatch, capsys, scratch) if c["name"] == "restore_leftover"
    ]
    assert any(trash.name in c["message"] for c in leftovers), leftovers
    code, _, err = _admin(
        monkeypatch, capsys, scratch, "restore", str(archive), "--op", "op-window"
    )
    assert code == 0, err
    assert _restore_dirs(data) == []


def test_a_kill_after_completed_leaves_a_trash_directory_that_doctor_reports(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    data = scratch.data_dir
    _whole_catalog(archive, scratch)
    _kill_at(
        monkeypatch,
        "completed",
        lambda: restore_archive(archive, data, force=True),
        journal_too=False,
    )
    assert read_journal(data).state == "completed"
    (trash,) = _named(data, ".restore-done-")
    (check,) = [c for c in _doctor(monkeypatch, capsys, scratch) if trash.name in c["message"]]
    assert check["status"] == "warn" and f"rm -rf {trash.name}" in check["message"]


# --------------------------------------------------------------------------- item 4


def test_find_kept_without_an_instance_id_never_returns_another_instances_archive(
    archive: Path,  # noqa: F811
    settings: Settings,
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    settings.backup_dir.mkdir(exist_ok=True)
    other = scratch.model_copy(update={"backup_dir": settings.backup_dir})
    assert _admin(monkeypatch, capsys, other, "restore", str(archive))[0] == 0
    args = ("backup", "--keep", "pre-update", "--op", "op-none", "--json")
    code, out, err = _admin(monkeypatch, capsys, other, *args)
    assert code == 0, err
    theirs = _one_json(out)
    destination = Path(theirs["destination"])
    assert find_kept(destination, "pre-update", "op-none", instance=None) is None
    (owner,) = [p for p in other.data_dir.iterdir() if p.name == "instance-id"]
    found = find_kept(destination, "pre-update", "op-none", instance=owner.read_text().strip())
    assert found is not None and found.name == theirs["name"]


def test_migrate_checks_the_journal_again_once_it_holds_the_catalog_lock(
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    """A restore that writes started after the command's first check (and is killed) before
    migrate takes the lock: migrate refuses, and makes no catalog."""
    from accession.admin.commands import migrate as migrate_module

    real = migrate_module.hold_catalog

    @contextmanager
    def raced(data_dir: Path) -> Iterator[None]:
        journal.mark_started(data_dir, op="racer", archive="/x.zip", archive_sha256=None)
        with real(data_dir):
            yield

    scratch.data_dir.mkdir(parents=True)
    monkeypatch.setattr(migrate_module, "hold_catalog", raced)
    code, _, err = _admin(monkeypatch, capsys, scratch, "migrate")
    assert code == EXIT_RESTORE_REFUSED, err
    assert "did not finish" in err
    assert not scratch.database_path.exists()


def test_the_way_out_says_not_to_delete_the_set_aside_catalog(scratch: Settings) -> None:  # noqa: F811
    data = scratch.data_dir
    aside = data / ".restore-previous-0123456789ab"
    aside.mkdir(parents=True)
    journal.mark_started(data, op="op-x", archive="/x.zip", archive_sha256=None, aside=aside.name)
    message = unfinished_message(data)
    assert (
        f"Do not delete {aside.name} in it by hand: it holds the catalog as it was before that "
        "restore" in message
    )


# --------------------------------------------------------------------------- item 5


def test_an_unreadable_journal_reads_as_a_sentence(scratch: Settings) -> None:  # noqa: F811
    path = journal_path(scratch.data_dir)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"garbage")
    message = unfinished_message(scratch.data_dir)
    assert message.startswith(f"cannot read the restore journal {path}: it is damaged (")
    assert "did not finish (its journal" not in message


def test_the_copy_out_and_the_mkdir_commands_are_given_whole(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = scratch.data_dir
    _whole_catalog(archive, scratch)
    _kill_at(
        monkeypatch,
        "aside",
        lambda: restore_archive(archive, data, force=True, op="op-copy"),
        journal_too=False,
    )
    (aside,) = _named(data, ".restore-previous-")
    leftover = Leftover("previous", aside, restore_module.timedelta(0))
    steps = "\n".join(recovery_steps(leftover, data))
    copy = f"/backups/catalog-before-restore-{aside.name.rsplit('-', 1)[1]}"
    assert (  # restore contract 5: refuses (mkdir fails) when run again
        f"{restore_module.RUN_IN_CONTAINER} 'mkdir -m 700 {copy} && cp -a /data/{aside.name}/. "
        f"{copy}/'" in steps
    )
    journal_path(data).unlink()
    script = recovery_script(leftover, data)
    assert "mkdir -m 700 .restore-undone" in script
    os.rename(data / "db", data / "db-gone")
    assert "mkdir -m 700 db" in recovery_script(leftover, data)


def test_clients_export_into_a_reader_that_went_away_is_quiet(tmp_path: Path) -> None:
    root = tmp_path / "clients"
    (root / "wheels").mkdir(parents=True)
    (root / "accessionctl-9.9.9-py3-none-any.whl").write_bytes(os.urandom(4 << 20))
    proc = subprocess.Popen(
        [sys.executable, "-m", "accession.admin.entry", "clients", "export"],
        env={**os.environ, "ACCESSION_CLIENTS_DIR": str(root)},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=BACKEND,
    )
    assert proc.stdout is not None and proc.stderr is not None
    proc.stdout.read(10)
    proc.stdout.close()  # `| head -c 10`
    err = proc.stderr.read()
    assert proc.wait(timeout=60) == 0, err
    assert b"Traceback" not in err and b"BrokenPipe" not in err, err


#: The real entry point, with a SIGINT sent to itself just before the restore's signal handling
#: is installed (the instant between the CLI taking over and the guard).
_GAP = """
import os, signal, sys
from accession.services.portability import restore
real = restore.signal_guard
sent = []
def guard(*args, **kwargs):
    if not sent:
        sent.append(1)
        os.kill(os.getpid(), signal.SIGINT)
    return real(*args, **kwargs)
restore.signal_guard = guard
from accession.admin.entry import main
sys.exit(main(sys.argv[1:]))
"""


def test_a_signal_just_before_the_restores_guard_is_76_cancelled_not_dropped(
    archive: Path,  # noqa: F811
    tmp_path: Path,
) -> None:
    target = make_settings(tmp_path / "target")
    target.data_dir.mkdir(parents=True)
    done = subprocess.run(
        [sys.executable, "-c", _GAP, "restore", str(archive), "--json"],
        env=_env(target),
        capture_output=True,
        cwd=BACKEND,
        timeout=120,
        check=False,
    )
    assert done.returncode == EXIT_RESTORE_REFUSED, (done.stdout, done.stderr)
    assert json.loads(done.stdout)["code"] == "cancelled"
    assert read_journal(target.data_dir).state == "none"
    assert not target.database_path.exists()


# --------------------------------------------------------------------------- addendum A, B


@contextmanager
def _no_access(path: Path) -> Iterator[None]:
    mode = path.stat().st_mode
    os.chmod(path, 0)
    try:
        yield
    finally:
        os.chmod(path, mode)


def test_a_journal_unreadable_by_permission_is_not_called_an_unfinished_restore(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    """The review's case: a healthy catalog whose journal another UID owns. The server and backup
    still refuse, but nothing calls it part-restored or offers a restore first; a forced restore
    over it is a takeover and keeps the catalog that was in place, reported."""
    data = scratch.data_dir
    before = _whole_catalog(archive, scratch)
    path = journal_path(data)
    with _no_access(path):
        code, out, _ = _admin(monkeypatch, capsys, scratch, "restore", "--status", "--json")
        status = _one_json(out)
        assert status["state"] == "started" and status["readable"] is False
        assert status["unreadable_kind"] == "permission"
        message = unfinished_message(data)
        assert message.startswith(f"cannot read the restore journal {path}: ")
        assert "permission problem" in message and "chown" in message
        for banned in ("half restored", "did not finish", "restore another backup", "--force"):
            assert banned not in message, banned
        code, out, err = _admin(monkeypatch, capsys, scratch, "backup", "--json")
        assert code == EXIT_RESTORE_REFUSED and "cannot read the restore journal" in err
        code, out, err = _admin(monkeypatch, capsys, scratch, "restore", str(archive), "--json")
        assert code == EXIT_RESTORE_REFUSED
        reason = _one_json(out)["reason"]
        assert reason.startswith("cannot read the restore journal") and "--force" in reason
        assert "half restored" not in reason
        code, out, err = _admin(
            monkeypatch, capsys, scratch, "restore", str(archive), "--force", "--json"
        )
        assert code == 0, err
    assert read_journal(data).state == "completed"  # readable again: the restore replaced it
    (kept,) = _one_json(out)["kept_aside"]
    path_kept = Path(kept["path"])
    held = sorted(
        [f"images/{p}" for p in _catalog_files(path_kept / "images")]
        + [p.name for p in path_kept.iterdir() if p.name.startswith("catalog.sqlite3")]
    )
    assert held == before
    code, out, _ = _admin(monkeypatch, capsys, scratch, "restore", "--status", "--json")
    status = _one_json(out)
    assert status["readable"] is True and status["unreadable_kind"] is None
    assert [k["path"] for k in status["kept_aside"]] == [kept["path"]]


def test_each_kind_of_unreadable_journal_gets_its_own_way_out(scratch: Settings) -> None:  # noqa: F811
    data = scratch.data_dir
    path = journal_path(data)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"")
    state = read_journal(data)
    assert (state.unreadable_kind, state.unreadable) == ("damaged", "it is empty")
    message = unfinished_message(data)
    assert message.startswith(f"cannot read the restore journal {path}: it is empty.")
    assert "probably not in progress" in message and f"'rm {path}'" in message
    assert "half restored" not in message
    (data / ".restore-previous-0123456789ab").mkdir()
    message = unfinished_message(data)
    assert ".restore-previous-0123456789ab" in message and "may have been cut off" in message
    assert "'rm " not in message
    (data / ".restore-previous-0123456789ab").rmdir()
    path.unlink()
    path.mkdir()
    state = read_journal(data)
    assert state.unreadable_kind == "obstructed" and "directory" in (state.unreadable or "")
    assert f"'rm -r {path}'" in unfinished_message(data)


def test_a_restore_that_cannot_take_the_lock_for_permissions_says_so(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    _whole_catalog(archive, scratch)
    with _no_access(scratch.data_dir / "locks"):
        code, out, err = _admin(
            monkeypatch, capsys, scratch, "restore", str(archive), "--force", "--json"
        )
    assert code == EXIT_RESTORE_REFUSED, err
    view = _one_json(out)
    assert view["code"] == "cannot_prepare"
    assert "permission problem" in view["reason"] and "chown" in view["reason"]


@pytest.mark.parametrize("where", ["db", "db/catalog.sqlite3"])
def test_no_admin_command_prints_a_traceback_for_a_permission_error(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    where: str,
) -> None:
    _whole_catalog(archive, scratch)
    with _no_access(scratch.data_dir / where):
        code, out, err = _admin(monkeypatch, capsys, scratch, "doctor", "--json")
        assert code == 1 and "Traceback" not in err
        (database,) = [c for c in json.loads(out) if c["name"] == "database"]
        assert database["status"] == "fail" and "chown" in database["message"]
        for argv in (["tokens", "list"], ["backup", "--json"], ["migrate"]):
            code, out, err = _admin(monkeypatch, capsys, scratch, *argv)
            assert code == 1, (argv, err)
            assert err.startswith("error: ") and err.count("\n") == 1 and "chown" in err, err
