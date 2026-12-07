"""Restore contract, third round: the guards a review found untested or wrong.

Someone else's unfinished restore is replaced only with ``--force``; refusals come before any
deletion; a kept archive is only ever this instance's; the answer agrees with the journal when
``started`` cannot be made durable; ``--op`` compares the archive's content; a journal that
cannot be replaced gets a way out; ``schema_known`` is ``null`` rather than absent.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from accession.config import Settings
from accession.services.portability import journal
from accession.services.portability.journal import (
    EXIT_RESTORE_INCOMPLETE,
    EXIT_RESTORE_REFUSED,
    journal_path,
    read_journal,
)
from tests.integration.test_restore_contract import (  # noqa: F401 - fixtures
    _admin,
    _backup,
    _one_json,
    archive,
    rich,
    scratch,
)


def test_someone_elses_unfinished_restore_is_replaced_only_with_force(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    """A different --op (or none) on a journal that says started: refused without --force, with
    a message naming --force (the catalog there is another restore's half-done work); with
    --force it is how a person gets out of it."""
    scratch.data_dir.mkdir(parents=True)
    journal.mark_started(scratch.data_dir, op="theirs", archive="/x.zip", archive_sha256=None)
    for extra in (["--op", "mine"], []):
        code, out, err = _admin(
            monkeypatch, capsys, scratch, "restore", str(archive), "--json", *extra
        )
        assert code == EXIT_RESTORE_REFUSED, err
        result = _one_json(out)
        assert result["code"] == "restore_unfinished" and result["touched"] is False
        assert "--force" in result["reason"] and "theirs" in result["reason"]
        assert read_journal(scratch.data_dir).op == "theirs"
    code, out, err = _admin(
        monkeypatch, capsys, scratch, "restore", str(archive), "--json", "--op", "mine", "--force"
    )
    assert code == 0, err
    state = read_journal(scratch.data_dir)
    assert state.state == "completed" and state.op == "mine"


def test_an_unreadable_journal_is_never_continued_without_force(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    journal_path(scratch.data_dir).parent.mkdir(parents=True)
    journal_path(scratch.data_dir).write_bytes(b'{"state": "sta')  # torn: counts as started
    args = ("restore", str(archive), "--json", "--op", "op-1")
    code, out, err = _admin(monkeypatch, capsys, scratch, *args)
    assert code == EXIT_RESTORE_REFUSED, err
    result = _one_json(out)
    assert result["code"] == "restore_unfinished" and "--force" in result["reason"]
    code, out, err = _admin(monkeypatch, capsys, scratch, *args, "--force")
    assert code == 0, err
    assert read_journal(scratch.data_dir).state == "completed"


def test_trash_of_a_killed_restore_is_swept_only_by_a_restore_that_goes_ahead(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    """Refusals come before any deletion: a 76 leaves .restore-done-* alone."""
    trash = scratch.data_dir / ".restore-done-0123456789ab"
    trash.mkdir(parents=True)
    (trash / "old.bin").write_bytes(b"x")
    wrong = "0" * 64
    code, out, _ = _admin(
        monkeypatch, capsys, scratch, "restore", str(archive), "--json", "--expect-sha256", wrong
    )
    assert code == EXIT_RESTORE_REFUSED and _one_json(out)["code"] == "archive_invalid"
    assert (trash / "old.bin").is_file()
    code, _, err = _admin(monkeypatch, capsys, scratch, "restore", str(archive), "--json")
    assert code == 0, err
    assert not trash.exists()


def test_a_kept_archive_of_another_instance_is_never_returned_for_the_same_op(
    archive: Path,  # noqa: F811
    settings: Settings,
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    """Two instances share the backup directory and use the same --op: each gets its own."""
    settings.backup_dir.mkdir(exist_ok=True)  # a real, shared directory (not the fallback)
    other = scratch.model_copy(update={"backup_dir": settings.backup_dir})
    assert _admin(monkeypatch, capsys, other, "restore", str(archive))[0] == 0
    args = ("backup", "--keep", "pre-update", "--op", "op-same", "--json")
    code, out, err = _admin(monkeypatch, capsys, other, *args)
    assert code == 0, err
    theirs = _one_json(out)
    code, out, err = _admin(monkeypatch, capsys, settings, *args)
    assert code == 0, err
    mine = _one_json(out)
    assert mine["destination"] == theirs["destination"] == str(settings.backup_dir)
    assert mine["existing"] is False and mine["name"] != theirs["name"]


def test_an_unreadable_instance_id_refuses_a_kept_backup_tied_to_an_op(
    archive: Path,  # noqa: F811
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    """Without a readable id no archive can be told to be this instance's: refuse rather than
    hand back another instance's archive as this one's safety copy."""
    settings.backup_dir.mkdir(exist_ok=True)
    (settings.data_dir / "instance-id").write_text("not an id\n")
    before = sorted(p.name for p in settings.backup_dir.iterdir())
    code, _, err = _admin(
        monkeypatch, capsys, settings, "backup", "--keep", "pre-update", "--op", "op-1", "--json"
    )
    assert code not in (0, EXIT_RESTORE_REFUSED), err
    assert "instance-id" in err and err.count("\n") == 1
    assert sorted(p.name for p in settings.backup_dir.iterdir()) == before


def test_the_answer_agrees_with_the_journal_when_started_cannot_be_made_durable(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    real_fsync = journal.fsync_dir
    failed: list[Path] = []

    def fsync_fails_once_after_started(directory: Path) -> None:
        path = journal_path(scratch.data_dir)
        if not failed and path.is_file() and b'"started"' in path.read_bytes():
            failed.append(directory)
            raise OSError(5, "injected: fsync failed")
        real_fsync(directory)

    monkeypatch.setattr(journal, "fsync_dir", fsync_fails_once_after_started)
    code, out, err = _admin(
        monkeypatch, capsys, scratch, "restore", str(archive), "--json", "--op", "o-1"
    )
    assert failed, "the injection never ran"
    assert code == EXIT_RESTORE_REFUSED, err
    assert _one_json(out)["code"] == "cannot_prepare"
    assert read_journal(scratch.data_dir).state == "none"  # put back: the answer is true
    assert not scratch.database_path.exists()

    # When it cannot even be put back, the journal says started: so does the answer (77).
    failed.clear()

    def revert_fails(entry: Any) -> None:
        raise OSError(5, "injected: cannot put the journal back")

    monkeypatch.setattr(journal, "revert", revert_fails)
    code, out, err = _admin(
        monkeypatch, capsys, scratch, "restore", str(archive), "--json", "--op", "o-2"
    )
    assert code == EXIT_RESTORE_INCOMPLETE, err
    result = _one_json(out)
    assert result["result"] == "incomplete" and result["code"] == "incomplete"
    state = read_journal(scratch.data_dir)
    assert state.state == "started" and state.op == "o-2"


def test_the_same_op_compares_the_archive_content_not_only_its_path(
    archive: Path,  # noqa: F811
    settings: Settings,
    scratch: Settings,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    first = tmp_path / "first.zip"
    first.write_bytes(archive.read_bytes())
    tail = ("--force", "--json", "--op", "op-same")
    assert _admin(monkeypatch, capsys, scratch, "restore", str(first), *tail)[0] == 0
    # The same content elsewhere (moved, or seen at another mount path): the same restore.
    moved = tmp_path / "moved" / "first.zip"
    moved.parent.mkdir()
    moved.write_bytes(first.read_bytes())
    code, out, err = _admin(monkeypatch, capsys, scratch, "restore", str(moved), *tail)
    assert code == 0, err
    assert _one_json(out)["already_completed"] is True
    # Other content at the same path: not the restore that op completed.
    first.write_bytes(_backup(settings).read_bytes())
    code, out, _ = _admin(monkeypatch, capsys, scratch, "restore", str(first), *tail)
    assert code == EXIT_RESTORE_REFUSED and _one_json(out)["code"] == "op_mismatch"


def test_a_journal_that_cannot_be_replaced_gets_a_way_out(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    path = journal_path(scratch.data_dir)
    path.mkdir(parents=True)  # a directory where the journal belongs
    code, out, err = _admin(
        monkeypatch, capsys, scratch, "restore", str(archive), "--json", "--force"
    )
    assert code == EXIT_RESTORE_REFUSED, err
    result = _one_json(out)
    assert result["code"] == "cannot_prepare"
    assert str(path) in result["reason"] and "is a directory" in result["reason"]
    assert "remove" in result["reason"].lower()
    # The server and `restore --status` give the same way out.
    assert "is a directory" in journal.unfinished_message(scratch.data_dir)


def test_schema_known_is_null_when_the_manifest_cannot_be_read(
    scratch: Settings,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    junk = tmp_path / "junk.zip"
    junk.write_bytes(b"not a zip")
    for extra in ([], ["--verify-only"]):
        code, out, _ = _admin(monkeypatch, capsys, scratch, "restore", str(junk), "--json", *extra)
        assert code == EXIT_RESTORE_REFUSED
        result = _one_json(out)
        assert "schema_known" in result and result["schema_known"] is None
