"""The restore contract the installer codes against (``accession-admin restore``).

Exit status: ``0`` completed (archive-declared problems are warnings), ``75`` catalog in use,
``76`` refused with nothing touched, ``77`` started and did not finish. ``--json`` prints one
object on stdout. The restore journal (``$DATA_DIR/locks/restore-journal.json``) says ``started``
before the first destructive write and ``completed`` at the end; ``restore --status`` prints it
without a lock or a database. ``--op TOKEN`` makes a finished restore a no-op when repeated, and
ties a kept backup (``backup --keep KIND --op TOKEN``) to one operation. ``backup`` refuses while
a restore is unfinished.
"""

from __future__ import annotations

import json
import os
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from accession.admin.cli import main as admin_main
from accession.catalog_lock import EXIT_CATALOG_IN_USE, CatalogLock, in_use_message
from accession.config import Settings
from accession.db.session import Database
from accession.main import create_app
from accession.services.portability import journal
from accession.services.portability.archive import create_backup
from accession.services.portability.gate import MaintenanceGate
from accession.services.portability.journal import (
    EXIT_RESTORE_INCOMPLETE,
    EXIT_RESTORE_REFUSED,
    journal_path,
    read_journal,
)
from tests.conftest import SeededUser, SetActor
from tests.factory import make_settings
from tests.portability_support import RichCatalog, build_rich_catalog
from tests.unit.test_catalog_lock import held_by_other_process

not_root = pytest.mark.skipif(os.geteuid() == 0, reason="root ignores permissions")


@pytest.fixture
def rich(
    app: FastAPI,
    client: TestClient,
    db: Database,
    settings: Settings,
    set_actor: SetActor,
    admin: SeededUser,
) -> RichCatalog:
    set_actor(admin.actor)
    return build_rich_catalog(app, client, db, settings, admin)


def _backup(settings: Settings) -> Path:
    return create_backup(
        settings,
        gate=MaintenanceGate(settings.data_dir),
        retention=50,
        trigger="manual",
        created_by="user:ada",
    ).path


@pytest.fixture
def archive(rich: RichCatalog, settings: Settings) -> Path:
    return _backup(settings)


@pytest.fixture
def scratch(tmp_path: Path) -> Settings:
    # A non-ASCII path: JSON keeps it as it is (UTF-8, never \\u escapes).
    return make_settings(tmp_path / "café")


def _admin(
    monkeypatch: pytest.MonkeyPatch, capsys: Any, target: Settings, *argv: str
) -> tuple[int, str, str]:
    monkeypatch.setenv("DATA_DIR", str(target.data_dir))
    monkeypatch.setenv("BACKUP_DIR", str(target.backup_dir))
    capsys.readouterr()
    code = admin_main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


def _one_json(out: str) -> dict[str, Any]:
    """stdout must be exactly one JSON object (human text goes to stderr with --json)."""
    value = json.loads(out)
    assert isinstance(value, dict)
    return value


def _newer(archive: Path, tmp_path: Path) -> Path:
    newer = tmp_path / "newer.zip"
    with zipfile.ZipFile(archive) as src, zipfile.ZipFile(newer, "w") as dst:
        for name in src.namelist():
            data = src.read(name)
            if name == "manifest.json":
                manifest = json.loads(data)
                manifest["schema_revision"] = "9999_from_the_future"
                data = json.dumps(manifest).encode()
            dst.writestr(name, data)
    return newer


# --------------------------------------------------------------------------- 0: completed


def test_a_lost_photo_restores_completely_with_exit_0_and_a_warning(
    rich: RichCatalog,
    settings: Settings,
    scratch: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    """The reviewer's case: a photo whose file was lost on disk. The backup records it as a
    problem; every restore of that archive is complete and must say so (0, a warning)."""
    lost = next((settings.data_dir / "images" / "originals").rglob("*.*"))
    lost.unlink()
    archive = _backup(settings)
    code, out, err = _admin(
        monkeypatch, capsys, scratch, "restore", str(archive), "--json", "--op", "op-1"
    )
    assert code == 0, err
    result = _one_json(out)
    assert result["result"] == "completed" and result["touched"] is True
    assert result["already_completed"] is False
    assert result["op"] == "op-1" and result["archive"] == str(archive)
    assert result["reason"] is None
    assert result["warnings"] and all(isinstance(w, str) for w in result["warnings"])
    assert any("missing" in w for w in result["warnings"])
    assert result["archive_schema_revision"] == result["schema_revision"]
    assert "café" in out and "\\u" not in out
    state = read_journal(scratch.data_dir)
    assert state.state == "completed" and state.op == "op-1"
    assert state.warnings == result["warnings"]
    # And the human form: the same restore over the existing catalog, warnings on stdout, 0.
    code, out, err = _admin(monkeypatch, capsys, scratch, "restore", str(archive), "--force")
    assert code == 0, err
    assert "warning: image" in out and "missing" in out


# --------------------------------------------------------------------------- 76: refused


def test_refusals_exit_76_touch_nothing_and_leave_the_journal(
    archive: Path,
    scratch: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    damaged = tmp_path / "damaged.zip"
    damaged.write_bytes(archive.read_bytes()[:-200])
    cases: list[tuple[list[str], str]] = [
        (["restore", str(_newer(archive, tmp_path)), "--json"], "schema_unknown"),
        (["restore", str(damaged), "--json"], "archive_invalid"),
        (["restore", str(tmp_path / "missing.zip"), "--json"], "archive_invalid"),
        (["restore", str(archive), "--json", "--expect-sha256", "abc"], "bad_argument"),
        (["restore", str(archive), "--json", "--op", "../x"], "bad_argument"),
    ]
    for argv, why in cases:
        code, out, err = _admin(monkeypatch, capsys, scratch, *argv)
        assert code == EXIT_RESTORE_REFUSED, (argv, out, err)
        result = _one_json(out)
        assert result["result"] == "refused" and result["touched"] is False, argv
        assert result["code"] == why, (argv, result)
        assert result["reason"] and err.startswith("error: "), argv
        assert not scratch.database_path.exists()
        assert read_journal(scratch.data_dir).state == "none"
    newer = _one_json(_admin(monkeypatch, capsys, scratch, *cases[0][0])[1])
    assert newer["archive_schema_revision"] == "9999_from_the_future"
    assert newer["head_revision"] and newer["archive_app_version"]
    # An existing catalog without --force: 76, and the catalog is exactly as it was.
    assert _admin(monkeypatch, capsys, scratch, "restore", str(archive))[0] == 0
    before = scratch.database_path.read_bytes()
    code, out, _ = _admin(monkeypatch, capsys, scratch, "restore", str(archive), "--json")
    assert code == EXIT_RESTORE_REFUSED
    assert _one_json(out)["code"] == "catalog_exists"
    assert scratch.database_path.read_bytes() == before


def test_verify_only_is_76_for_an_archive_that_does_not_verify(
    archive: Path,
    scratch: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    """--verify-only: 0 when the archive verifies, 76 when it does not or the arguments are bad.
    A newer schema still verifies (0, schema_known false): install.sh --use-existing-data reads
    that case from a successful run's text."""
    damaged = tmp_path / "damaged.zip"
    damaged.write_bytes(archive.read_bytes()[:-200])
    for argv in (
        ["restore", str(damaged), "--verify-only", "--json"],
        ["restore", str(archive), "--verify-only", "--json", "--expect-sha256", "abc"],
        ["restore", str(archive), "--verify-only", "--json", "--expect-sha256", "0" * 64],
    ):
        code, out, err = _admin(monkeypatch, capsys, scratch, *argv)
        assert code == EXIT_RESTORE_REFUSED, (argv, err)
        view = _one_json(out)
        assert view["verified"] is False and view["result"] == "refused", argv
    code, out, _ = _admin(
        monkeypatch, capsys, scratch, "restore", str(_newer(archive, tmp_path)), "--verify-only",
        "--json",
    )  # fmt: skip
    assert code == 0
    view = _one_json(out)
    assert view["verified"] is True and view["schema_known"] is False
    code, out, _ = _admin(
        monkeypatch, capsys, scratch, "restore", str(archive), "--verify-only", "--json"
    )
    assert code == 0 and _one_json(out)["schema_known"] is True


# --------------------------------------------------------------------------- 75: in use


def test_in_use_is_75_for_restore_and_restore_snapshot_alike(
    archive: Path,
    settings: Settings,
    scratch: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    """Next to a live server and without --force, both commands say "in use" (75): the lock is
    checked before "a catalog is already there"."""
    assert _admin(monkeypatch, capsys, scratch, "restore", str(archive))[0] == 0
    snap = tmp_path / "snap.sqlite3"
    assert _admin(monkeypatch, capsys, scratch, "snapshot", "--out", str(snap))[0] == 0
    with held_by_other_process(scratch.data_dir):
        for argv in (["restore", str(archive)], ["restore-snapshot", str(snap)]):
            code, _, err = _admin(monkeypatch, capsys, scratch, *argv)
            assert code == EXIT_CATALOG_IN_USE, (argv, err)
            assert err == f"error: {in_use_message(scratch.data_dir)}\n"
        code, out, _ = _admin(monkeypatch, capsys, scratch, "restore", str(archive), "--json")
        assert code == EXIT_CATALOG_IN_USE
        result = _one_json(out)
        assert result["result"] == "refused" and result["code"] == "catalog_in_use"
    # restore-snapshot refusals are 76 too.
    code, _, err = _admin(monkeypatch, capsys, scratch, "restore-snapshot", str(snap))
    assert code == EXIT_RESTORE_REFUSED and "--force" in err


# --------------------------------------------------------------------------- --op and --status


def test_the_same_op_after_completion_is_a_no_op(
    archive: Path,
    settings: Settings,
    scratch: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    args = ("restore", str(archive), "--force", "--json", "--op", "rollback-7")
    assert _admin(monkeypatch, capsys, scratch, *args)[0] == 0
    marker = scratch.data_dir / "db" / "catalog.sqlite3"
    stamp = marker.stat().st_mtime_ns
    code, out, err = _admin(monkeypatch, capsys, scratch, *args)
    assert code == 0, err
    result = _one_json(out)
    assert result["already_completed"] is True and result["result"] == "completed"
    assert result["touched"] is False
    assert marker.stat().st_mtime_ns == stamp  # nothing was restored again
    # The same op with another archive is a mistake, not a no-op.
    other = _backup(settings)
    code, out, _ = _admin(
        monkeypatch, capsys, scratch, "restore", str(other), "--force", "--json", "--op",
        "rollback-7",
    )  # fmt: skip
    assert code == EXIT_RESTORE_REFUSED and _one_json(out)["code"] == "op_mismatch"


def test_status_needs_no_lock_or_database_and_never_calls_garbage_none(
    archive: Path, scratch: Settings, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    code, out, _ = _admin(monkeypatch, capsys, scratch, "restore", "--status", "--json")
    assert code == 0 and _one_json(out)["state"] == "none"
    journal_path(scratch.data_dir).parent.mkdir(parents=True, exist_ok=True)
    journal_path(scratch.data_dir).write_bytes(b'{"state": "comp')  # torn
    with held_by_other_process(scratch.data_dir):  # takes no lock
        code, out, _ = _admin(monkeypatch, capsys, scratch, "restore", "--status", "--json")
    status = _one_json(out)
    assert code == 0 and status["state"] == "started" and status["unreadable"]
    assert status["readable"] is False and status["unreadable_kind"] == "damaged"
    code, out, _ = _admin(monkeypatch, capsys, scratch, "restore", "--status")
    # Never "none"; and not called an unfinished restore either (it cannot tell).
    assert code == 0 and "restore journal: cannot be read (damaged)" in out
    assert not scratch.database_path.exists()  # no database was opened or made


def test_status_reports_a_completed_restore(
    archive: Path, scratch: Settings, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    assert _admin(monkeypatch, capsys, scratch, "restore", str(archive), "--op", "op-9")[0] == 0
    code, out, _ = _admin(monkeypatch, capsys, scratch, "restore", "--status", "--json")
    status = _one_json(out)
    assert code == 0 and status["state"] == "completed" and status["op"] == "op-9"
    assert status["archive"] == str(archive)
    assert status["started_at"] and status["finished_at"] and status["warnings"] == []
    assert journal_path(scratch.data_dir).stat().st_mode & 0o777 == 0o600


# --------------------------------------------------------------------------- backup


def _started(data_dir: Path) -> None:
    journal.mark_started(data_dir, op="x-1", archive="/a.zip", archive_sha256=None)


def test_backup_refuses_with_76_while_a_restore_is_unfinished(
    rich: RichCatalog, settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    settings.backup_dir.mkdir(exist_ok=True)
    plain = _backup(settings)
    _started(settings.data_dir)
    for argv in (
        ["backup"],
        ["backup", "--json"],
        ["backup", "--keep", "pre-restore"],
        ["backup", "--dry-run"],
        ["backup", "--mark-kept", plain.name, "--keep", "pre-update"],
    ):
        code, _, err = _admin(monkeypatch, capsys, settings, *argv)
        assert code == EXIT_RESTORE_REFUSED, (argv, err)
        assert "did not finish" in err
    code, _, err = _admin(monkeypatch, capsys, settings, "backup", "--list-kept", "--json")
    assert code == 0, err  # read-only: the installer needs it to find its safety copy


def test_a_kept_backup_tied_to_an_op_is_made_once(
    rich: RichCatalog, settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    settings.backup_dir.mkdir(exist_ok=True)
    args = ("backup", "--keep", "pre-restore", "--op", "op-42", "--json")
    code, out, err = _admin(monkeypatch, capsys, settings, *args)
    assert code == 0, err
    first = _one_json(out)
    assert first["existing"] is False and first["op"] == "op-42" and first["kept"] == "pre-restore"
    code, out, err = _admin(monkeypatch, capsys, settings, *args)
    assert code == 0, err
    again = _one_json(out)
    assert again["existing"] is True and again["name"] == first["name"]
    assert again["sha256"] == first["sha256"]
    code, out, _ = _admin(
        monkeypatch, capsys, settings, "backup", "--keep", "pre-restore", "--op", "op-43", "--json"
    )
    assert _one_json(out)["name"] != first["name"]
    code, out, _ = _admin(monkeypatch, capsys, settings, "backup", "--list-kept", "--json")
    ops = {k["name"]: k["op"] for k in _one_json(out)["kept"]}
    assert ops[first["name"]] == "op-42" and sorted(ops.values()) == ["op-42", "op-43"]
    # --op is only for a kept backup.
    code, _, _ = _admin(monkeypatch, capsys, settings, "backup", "--op", "op-1")
    assert code != 0


def test_the_journal_never_reaches_an_archive_and_a_fresh_dir_stays_fresh(
    archive: Path, scratch: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    assert _admin(monkeypatch, capsys, scratch, "restore", str(archive), "--op", "a-1")[0] == 0
    scratch.backup_dir.mkdir(exist_ok=True)
    code, out, err = _admin(monkeypatch, capsys, scratch, "backup", "--json")
    assert code == 0, err
    made = _one_json(out)
    with zipfile.ZipFile(Path(made["destination"]) / made["name"]) as zf:
        assert not [n for n in zf.namelist() if "journal" in n or "lock" in n]
    # A data directory holding only a completed journal and the lock file is still fresh.
    fresh = make_settings(tmp_path / "fresh")
    journal_path(fresh.data_dir).parent.mkdir(parents=True)
    journal_path(fresh.data_dir).write_bytes(journal_path(scratch.data_dir).read_bytes())
    lock = CatalogLock(fresh.data_dir)
    assert lock.acquire()
    lock.release()
    code, out, err = _admin(monkeypatch, capsys, fresh, "restore", str(archive), "--json")
    assert code == 0, err  # no --force needed
    other = make_settings(tmp_path / "fresh2")
    journal_path(other.data_dir).parent.mkdir(parents=True)
    journal_path(other.data_dir).write_bytes(journal_path(scratch.data_dir).read_bytes())
    app = create_app(other, web_dir=other.data_dir / "no-web")
    with TestClient(app, base_url="http://localhost:8080") as c:
        assert c.get("/api/v1/setup").json() == {"setup_required": True}


# --------------------------------------------------------------------------- small fixes


@not_root
def test_lock_dir_that_cannot_be_made_is_one_plain_line(
    archive: Path, scratch: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    assert _admin(monkeypatch, capsys, scratch, "restore", str(archive))[0] == 0
    snap = tmp_path / "snap.sqlite3"
    assert _admin(monkeypatch, capsys, scratch, "snapshot", "--out", str(snap))[0] == 0
    locks = scratch.data_dir / "locks"
    for child in locks.iterdir():
        child.unlink()
    locks.rmdir()
    scratch.data_dir.chmod(0o500)
    try:
        for argv, status in (
            (["restore-snapshot", str(snap), "--force"], EXIT_RESTORE_REFUSED),
            (["migrate"], 1),
        ):
            code, out, err = _admin(monkeypatch, capsys, scratch, *argv)
            assert code == status, (argv, err)
            assert "Traceback" not in out + err
            assert len(err.strip().splitlines()) == 1 and err.startswith("error: "), err
    finally:
        scratch.data_dir.chmod(0o700)


def test_mark_kept_refuses_folders_junk_and_a_kind_mismatch(
    rich: RichCatalog,
    settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    settings.backup_dir.mkdir(exist_ok=True)
    plain = _backup(settings)
    code, _, err = _admin(
        monkeypatch, capsys, settings, "backup", "--mark-kept", f"dir/x/{plain.name}",
        "--keep", "pre-update",
    )  # fmt: skip
    assert code != 0 and "dir/x" in err
    assert (settings.backup_destination() / plain.name).is_file()  # not marked
    junk = settings.backup_destination() / "accession-backup-20990101T000000Z-0badf00d-kept-a.zip"
    junk.write_bytes(b"not an archive")
    code, _, err = _admin(
        monkeypatch, capsys, settings, "backup", "--mark-kept", junk.name, "--keep", "a"
    )
    assert code != 0, err
    code, out, err = _admin(
        monkeypatch, capsys, settings, "backup", "--mark-kept", plain.name, "--keep", "a", "--json"
    )
    assert code == 0, err
    kept_name = _one_json(out)["name"]
    code, _, err = _admin(
        monkeypatch, capsys, settings, "backup", "--mark-kept", kept_name, "--keep", "b"
    )
    assert code != 0 and "b" in err
    # JSON destination is the resolved directory.
    link = tmp_path / "backups-link"
    link.symlink_to(settings.backup_dir, target_is_directory=True)
    monkeypatch.setenv("DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("BACKUP_DIR", str(link))
    capsys.readouterr()
    assert admin_main(["backup", "--mark-kept", kept_name, "--keep", "a", "--json"]) == 0
    assert _one_json(capsys.readouterr().out)["destination"] == str(settings.backup_dir.resolve())


def test_mark_kept_refuses_a_symlink_with_an_archive_name(
    rich: RichCatalog, settings: Settings, tmp_path: Path
) -> None:
    from accession.services.portability.archive import ArchiveError, mark_kept, read_instance_id

    settings.backup_dir.mkdir(exist_ok=True)
    real = _backup(settings)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    moved = elsewhere / real.name
    real.rename(moved)
    real.symlink_to(moved)
    instance = read_instance_id(settings.data_dir)
    with pytest.raises(ArchiveError):
        mark_kept(real.parent, real.name, "pre-update", instance=instance)
    kept = real.parent / (real.name[: -len(".zip")] + "-kept-pre-update.zip")
    assert not kept.exists()
    kept.symlink_to(moved)
    with pytest.raises(ArchiveError):
        mark_kept(real.parent, kept.name, "pre-update", instance=instance)


def test_exit_codes_are_distinct_and_documented() -> None:
    assert (EXIT_CATALOG_IN_USE, EXIT_RESTORE_REFUSED, EXIT_RESTORE_INCOMPLETE) == (75, 76, 77)


# --------------------------------------------------------------------------- the swap window


def _fail_mid_swap(name: str) -> None:
    if name == "aside":  # the originals are aside, nothing restored is in place yet
        raise OSError(5, "simulated I/O error")


def test_a_swap_that_fails_and_is_rolled_back_is_refused_and_leaves_the_journal(
    archive: Path,
    scratch: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    from accession.services.portability import restore as restore_module

    args = ("restore", str(archive), "--json", "--op", "first")
    assert _admin(monkeypatch, capsys, scratch, *args)[0] == 0
    journal_before = journal_path(scratch.data_dir).read_bytes()
    db_before = scratch.database_path.read_bytes()
    monkeypatch.setattr(restore_module, "_pause_point", _fail_mid_swap)
    code, out, err = _admin(
        monkeypatch, capsys, scratch, "restore", str(archive), "--force", "--json", "--op", "two"
    )
    assert code == EXIT_RESTORE_REFUSED, err
    result = _one_json(out)
    assert result["code"] == "rolled_back" and result["touched"] is False
    assert "back in place" in result["reason"]
    assert journal_path(scratch.data_dir).read_bytes() == journal_before  # as it was
    assert scratch.database_path.read_bytes() == db_before
    assert not [p for p in scratch.data_dir.iterdir() if p.name.startswith(".restore")]


def test_a_rollback_that_fails_is_77_and_the_journal_stays_started(
    archive: Path,
    scratch: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    from accession.services.portability import restore as restore_module
    from accession.services.portability.restore import RestoreError

    def failing_undo(*args: Any, cause: BaseException, **kwargs: Any) -> None:
        raise RestoreError(
            f"restore failed ({cause}) and the previous catalog could not be put back"
        )

    monkeypatch.setattr(restore_module, "_pause_point", _fail_mid_swap)
    monkeypatch.setattr(restore_module, "_undo_swap", failing_undo)
    code, out, err = _admin(
        monkeypatch, capsys, scratch, "restore", str(archive), "--json", "--op", "op-x"
    )
    assert code == EXIT_RESTORE_INCOMPLETE, err
    result = _one_json(out)
    assert result["result"] == "incomplete" and result["touched"] is True
    assert result["code"] == "incomplete" and result["reason"]
    state = read_journal(scratch.data_dir)
    assert state.state == "started" and state.op == "op-x"
    monkeypatch.undo()
    # The way out: the same restore again completes (the same op implies --force).
    code, out, err = _admin(
        monkeypatch, capsys, scratch, "restore", str(archive), "--json", "--op", "op-x"
    )
    assert code == 0, err
    assert read_journal(scratch.data_dir).state == "completed"


def test_backups_made_now_carry_the_op_only_in_a_field_older_versions_ignore(
    rich: RichCatalog, settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """The archive format is unchanged: format_version stays, and the one new manifest field
    (op, only on a kept backup made with --op) is one the previous code never reads."""
    from accession.services.portability.archive import ARCHIVE_VERSION, read_manifest

    settings.backup_dir.mkdir(exist_ok=True)
    code, out, err = _admin(
        monkeypatch, capsys, settings, "backup", "--keep", "pre-restore", "--op", "o-1", "--json"
    )
    assert code == 0, err
    made = _one_json(out)
    manifest = read_manifest(Path(made["destination"]) / made["name"])
    assert manifest["format_version"] == ARCHIVE_VERSION and manifest["op"] == "o-1"
    plain = _backup(settings)
    assert "op" not in read_manifest(plain)
