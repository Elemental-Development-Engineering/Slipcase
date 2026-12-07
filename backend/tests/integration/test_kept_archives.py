"""Kept archives: backups that retention never prunes (the installer's rollback points).

``slipcase-admin backup --keep KIND`` writes an archive named ``…-kept-KIND.zip``, which
retention never counts or deletes, and prunes nothing itself; ``--mark-kept ARCHIVE --keep KIND``
turns an existing archive of this instance into one; ``--list-kept`` lists them. Only a person
removes a kept archive. Two instances sharing one backup directory keep their own.
"""

from __future__ import annotations

import json
import zipfile
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from slipcase.admin.cli import main as admin_main
from slipcase.config import Settings
from slipcase.db.session import Database
from slipcase.domain.clock import utc_now
from slipcase.services.portability import archive as archive_mod
from slipcase.services.portability.archive import (
    ArchiveError,
    create_backup,
    instance_id,
    list_archives,
    list_kept,
    mark_kept,
)
from slipcase.services.portability.gate import MaintenanceGate
from tests.conftest import SeededUser, SetActor
from tests.portability_support import RichCatalog, build_rich_catalog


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


def _backup(settings: Settings, **kwargs: Any) -> archive_mod.BackupResult:
    return create_backup(
        settings,
        gate=MaintenanceGate(settings.data_dir),
        retention=kwargs.pop("retention", 7),
        trigger="cli",
        created_by="system:admin-cli",
        **kwargs,
    )


def _cli(monkeypatch: pytest.MonkeyPatch, settings: Settings, capsys: Any, *args: str) -> Any:
    monkeypatch.setenv("DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("BACKUP_DIR", str(settings.backup_dir))
    settings.backup_dir.mkdir(exist_ok=True)
    code = admin_main(["backup", *args])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_a_kept_backup_is_never_pruned_and_prunes_nothing(
    rich: RichCatalog, settings: Settings
) -> None:
    dest = settings.backup_destination()
    start = utc_now() - timedelta(days=5)
    ordinary = [
        _backup(settings, retention=100, now=lambda m=start + timedelta(days=i): m).name
        for i in range(3)
    ]
    kept = _backup(settings, retention=1, keep="pre-update")
    assert kept.name.endswith("-kept-pre-update.zip") and kept.path.is_file()
    assert kept.pruned == ()  # a kept backup prunes nothing, even with retention 1
    assert {a.name for a in list_archives(dest)} == set(ordinary)
    # Ordinary backups prune to retention and never count or touch the kept one.
    newest = _backup(settings, retention=1)
    assert set(newest.pruned) == set(ordinary)
    assert kept.path.is_file()
    assert [k.name for k in list_kept(dest)] == [kept.name]
    info = list_kept(dest, instance=instance_id(settings.data_dir))[0]
    assert info.kind == "pre-update" and info.size_bytes == kept.size_bytes
    assert info.view()["ours"] is True


def test_marking_an_archive_kept_renames_it_out_of_retentions_reach(
    rich: RichCatalog, settings: Settings
) -> None:
    dest = settings.backup_destination()
    first = _backup(settings, retention=100, now=lambda: utc_now() - timedelta(days=2))
    info = mark_kept(dest, first.name, "pre-update", instance=instance_id(settings.data_dir))
    assert info.name == first.name[: -len(".zip")] + "-kept-pre-update.zip"
    assert not first.path.exists() and (dest / info.name).is_file()
    _backup(settings, retention=1)
    _backup(settings, retention=1)
    assert (dest / info.name).is_file()
    # Marking it again (by either name) is harmless.
    again = mark_kept(dest, info.name, "pre-update", instance=instance_id(settings.data_dir))
    assert again.name == info.name


def test_marking_refuses_what_is_not_this_instances_archive(
    rich: RichCatalog, settings: Settings, tmp_path: Path
) -> None:
    dest = settings.backup_destination()
    mine = _backup(settings, retention=100)
    with pytest.raises(ArchiveError, match="another Slipcase instance"):
        mark_kept(dest, mine.name, "pre-update", instance="another-instance-0001")
    with pytest.raises(ArchiveError, match="does not exist"):
        mark_kept(
            dest, "slipcase-backup-20200101T000000Z-deadbeef.zip", "pre-update", instance=None
        )
    (dest / "notes.zip").write_bytes(b"x")
    with pytest.raises(ArchiveError, match="not an archive name"):
        mark_kept(dest, "notes.zip", "pre-update", instance=None)
    with pytest.raises(ArchiveError, match="kind"):
        mark_kept(dest, mine.name, "Pre Update", instance=None)
    # A look-alike whose manifest names another archive id is not marked.
    fake = dest / "slipcase-backup-20200101T000000Z-0badf00d.zip"
    with zipfile.ZipFile(mine.path) as src, zipfile.ZipFile(fake, "w") as dst:
        for member in src.namelist():
            dst.writestr(member, src.read(member))
    with pytest.raises(ArchiveError, match="does not match its name"):
        mark_kept(dest, fake.name, "pre-update", instance=None)
    assert mine.path.is_file() and fake.is_file()


def test_two_instances_sharing_a_directory_each_keep_their_own(
    rich: RichCatalog, settings: Settings, tmp_path: Path
) -> None:
    from slipcase.services.portability.restore import restore_archive
    from tests.factory import make_settings

    shared = settings.backup_destination()
    live_kept = _backup(settings, keep="pre-update")
    other = make_settings(tmp_path / "other", backup_dir=shared)
    restore_archive(live_kept.path, other.data_dir)
    other_kept = _backup(other, keep="pre-rollback")
    for _ in range(3):
        _backup(other, retention=1)
        _backup(settings, retention=1)
    assert {k.name for k in list_kept(shared)} == {live_kept.name, other_kept.name}
    # Each instance's listing says which are its own.
    ours = {k.name for k in list_kept(shared, instance=instance_id(settings.data_dir)) if k.ours}
    assert ours == {live_kept.name}
    with pytest.raises(ArchiveError, match="another Slipcase instance"):
        mark_kept(shared, other_kept.name, "pre-update", instance=instance_id(settings.data_dir))


def test_cli_keep_mark_and_list(
    client: TestClient,
    rich: RichCatalog,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    code, out, _ = _cli(monkeypatch, settings, capsys, "--keep", "pre-update", "--json")
    assert code == 0
    view = json.loads(out)
    assert view["kept"] == "pre-update" and view["name"].endswith("-kept-pre-update.zip")
    assert view["destination"] == str(settings.backup_dir)
    assert view["pruned"] == []

    code, out, _ = _cli(monkeypatch, settings, capsys, "--json")
    plain = json.loads(out)["name"]
    code, out, _ = _cli(
        monkeypatch, settings, capsys, "--mark-kept", plain, "--keep", "pre-rollback", "--json"
    )
    assert code == 0
    marked = json.loads(out)
    assert marked["previous_name"] == plain
    assert marked["name"] == plain[: -len(".zip")] + "-kept-pre-rollback.zip"
    assert marked["destination"] == str(settings.backup_dir)
    # An absolute path names the directory too (BACKUP_DIR unwritable: $DATA_DIR/backups).
    code, out, _ = _cli(
        monkeypatch,
        settings,
        capsys,
        "--mark-kept",
        str(settings.backup_dir / marked["name"]),
        "--keep",
        "pre-rollback",
        "--json",
    )
    assert code == 0 and json.loads(out)["name"] == marked["name"]

    code, out, _ = _cli(monkeypatch, settings, capsys, "--list-kept", "--json")
    listed = json.loads(out)
    assert listed["destination"] == str(settings.backup_dir)
    assert {k["name"]: k["kind"] for k in listed["kept"]} == {
        view["name"]: "pre-update",
        marked["name"]: "pre-rollback",
    }
    assert all(k["ours"] and k["size_bytes"] > 0 and k["created_at"] for k in listed["kept"])

    code, out, _ = _cli(monkeypatch, settings, capsys, "--list-kept")
    assert code == 0 and view["name"] in out and "pre-update" in out

    code, _, err = _cli(monkeypatch, settings, capsys, "--mark-kept", plain)
    assert code != 0 and "--keep" in err
    code, _, err = _cli(monkeypatch, settings, capsys, "--keep", "No Good")
    assert code != 0
    code, _, err = _cli(
        monkeypatch, settings, capsys, "--mark-kept", "slipcase-backup-x.zip", "--keep", "a"
    )
    assert code != 0 and "not an archive name" in err


def test_cli_mark_and_list_need_no_database(
    rich: RichCatalog,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    """The installer marks an older version's archive with a one-off container of the new
    version, before that version has migrated (or even opened) the catalog."""
    settings.backup_dir.mkdir(exist_ok=True)
    plain = _backup(settings, retention=100)
    (settings.database_path).rename(settings.data_dir / "elsewhere.sqlite3")
    code, out, err = _cli(
        monkeypatch, settings, capsys, "--mark-kept", plain.name, "--keep", "pre-update", "--json"
    )
    assert code == 0, err
    assert json.loads(out)["name"].endswith("-kept-pre-update.zip")
    code, out, err = _cli(monkeypatch, settings, capsys, "--list-kept", "--json")
    assert code == 0, err
    assert len(json.loads(out)["kept"]) == 1


def test_a_kept_archive_verifies_and_restores_like_any_other(
    rich: RichCatalog,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    kept = _backup(settings, keep="pre-update")
    monkeypatch.setenv("DATA_DIR", str(settings.data_dir))
    assert (
        admin_main(
            [
                "restore",
                str(kept.path),
                "--verify-only",
                "--data-dir",
                str(settings.data_dir / "tmp/verify"),
                "--json",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["verified"] is True


# ------------------------------------------------------------------------- round 5 (review)


def test_a_mark_cut_off_between_link_and_unlink_is_finished_when_asked_again(
    rich: RichCatalog, settings: Settings
) -> None:
    """A crash after the hard link and before the unlink left both names: asking again finishes
    the job (the same file under both names), instead of refusing because the target exists."""
    dest = settings.backup_destination()
    plain = _backup(settings, retention=100)
    target = dest / (plain.name[: -len(".zip")] + "-kept-pre-update.zip")
    target.hardlink_to(plain.path)
    info = mark_kept(dest, plain.name, "pre-update", instance=instance_id(settings.data_dir))
    assert info.name == target.name and target.is_file() and not plain.path.exists()
    # A different file under the kept name is still never replaced.
    other = _backup(settings, retention=100)
    clash = dest / (other.name[: -len(".zip")] + "-kept-pre-update.zip")
    clash.write_bytes(b"someone else's")
    with pytest.raises(ArchiveError, match="already exists"):
        mark_kept(dest, other.name, "pre-update", instance=instance_id(settings.data_dir))


def test_cli_mark_kept_takes_only_archives_in_the_backup_directory(
    rich: RichCatalog,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    tmp_path: Path,
) -> None:
    settings.backup_dir.mkdir(exist_ok=True)
    plain = _backup(settings, retention=100)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    moved = elsewhere / plain.name
    plain.path.rename(moved)
    code, _, err = _cli(
        monkeypatch, settings, capsys, "--mark-kept", str(moved), "--keep", "pre-update"
    )
    assert code != 0 and "not in the backup directory" in err
    assert moved.is_file()


def test_cli_mark_kept_with_an_unreadable_instance_id_refuses(
    rich: RichCatalog,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    """An instance id that cannot be read must not turn the cross-instance check off."""
    settings.backup_dir.mkdir(exist_ok=True)
    theirs = _backup(settings, retention=100)
    (settings.data_dir / archive_mod.INSTANCE_ID_FILE).write_text("not an id\n")
    code, _, err = _cli(
        monkeypatch, settings, capsys, "--mark-kept", theirs.name, "--keep", "pre-update"
    )
    assert code != 0 and "instance id" in err
    assert theirs.path.is_file()


def test_cli_keep_dry_run_prunes_nothing(
    rich: RichCatalog,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    settings.backup_dir.mkdir(exist_ok=True)
    for _ in range(3):
        _backup(settings, retention=100)
    monkeypatch.setenv("BACKUP_RETENTION", "1")
    code, out, err = _cli(
        monkeypatch, settings, capsys, "--keep", "pre-update", "--dry-run", "--json"
    )
    assert code == 0, err
    assert json.loads(out)["would_prune"] == []
    code, out, err = _cli(monkeypatch, settings, capsys, "--dry-run", "--json")
    assert code == 0, err
    assert len(json.loads(out)["would_prune"]) == 3


def test_cli_json_keeps_a_non_ascii_backup_directory_as_it_is(
    rich: RichCatalog,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    tmp_path: Path,
) -> None:
    """The installer reads these answers with sed: a \\u escape would be recorded as the name."""
    where = tmp_path / "Sauvegardes-été"
    where.mkdir()
    monkeypatch.setenv("DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("BACKUP_DIR", str(where))
    code = admin_main(["backup", "--keep", "pre-update", "--json"])
    out = capsys.readouterr().out
    assert code == 0
    assert '"destination": "' + str(where) + '"' in out
    assert "\\u" not in out


def test_restore_of_a_kept_archive_next_to_a_held_catalog_lock_exits_75(
    rich: RichCatalog,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    """The installer's guarded restore tells "catalog in use" apart by exit status 75: nothing on
    the kept-archive path may turn it into 1. Keeping and listing take no lock."""
    from slipcase.catalog_lock import EXIT_CATALOG_IN_USE, in_use_message

    settings.backup_dir.mkdir(exist_ok=True)
    plain = _backup(settings, retention=100)
    code, _, err = _cli(
        monkeypatch, settings, capsys, "--mark-kept", plain.name, "--keep", "pre-update"
    )
    assert code == 0, err
    kept = settings.backup_destination() / (plain.name[: -len(".zip")] + "-kept-pre-update.zip")
    monkeypatch.setenv("DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("BACKUP_DIR", str(settings.backup_dir))
    assert admin_main(["restore", str(kept), "--verify-only"]) == EXIT_CATALOG_IN_USE
    capsys.readouterr()
    assert admin_main(["restore", str(kept), "--force"]) == EXIT_CATALOG_IN_USE
    assert capsys.readouterr().err == f"error: {in_use_message(settings.data_dir)}\n"
    assert kept.is_file()


def test_a_kept_backup_tied_to_an_op_is_made_once(
    rich: RichCatalog, settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    settings.backup_dir.mkdir(exist_ok=True)
    args = ("--keep", "pre-restore", "--op", "op-42", "--json")
    code, out, err = _cli(monkeypatch, settings, capsys, *args)
    assert code == 0, err
    first = json.loads(out)
    assert first["existing"] is False and first["op"] == "op-42" and first["kept"] == "pre-restore"
    code, out, err = _cli(monkeypatch, settings, capsys, *args)
    assert code == 0, err
    again = json.loads(out)
    assert again["existing"] is True and again["name"] == first["name"]
    assert again["sha256"] == first["sha256"]
    code, out, _ = _cli(
        monkeypatch, settings, capsys, "--keep", "pre-restore", "--op", "op-43", "--json"
    )
    assert json.loads(out)["name"] != first["name"]
    code, out, _ = _cli(monkeypatch, settings, capsys, "--list-kept", "--json")
    ops = {k["name"]: k["op"] for k in json.loads(out)["kept"]}
    assert ops[first["name"]] == "op-42" and sorted(ops.values()) == ["op-42", "op-43"]
    # --op is only for a kept backup.
    code, _, _ = _cli(monkeypatch, settings, capsys, "--op", "op-1")
    assert code != 0


def test_mark_kept_refuses_folders_junk_and_a_kind_mismatch(
    rich: RichCatalog,
    settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    settings.backup_dir.mkdir(exist_ok=True)
    plain = _backup(settings)
    code, _, err = _cli(
        monkeypatch, settings, capsys, "--mark-kept", f"dir/x/{plain.name}",
        "--keep", "pre-update",
    )  # fmt: skip
    assert code != 0 and "dir/x" in err
    assert (settings.backup_destination() / plain.name).is_file()  # not marked
    junk = settings.backup_destination() / "slipcase-backup-20990101T000000Z-0badf00d-kept-a.zip"
    junk.write_bytes(b"not an archive")
    code, _, err = _cli(monkeypatch, settings, capsys, "--mark-kept", junk.name, "--keep", "a")
    assert code != 0, err
    code, out, err = _cli(
        monkeypatch, settings, capsys, "--mark-kept", plain.name, "--keep", "a", "--json"
    )
    assert code == 0, err
    kept_name = json.loads(out)["name"]
    code, _, err = _cli(monkeypatch, settings, capsys, "--mark-kept", kept_name, "--keep", "b")
    assert code != 0 and "b" in err
    # JSON destination is the resolved directory.
    link = tmp_path / "backups-link"
    link.symlink_to(settings.backup_dir, target_is_directory=True)
    monkeypatch.setenv("DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("BACKUP_DIR", str(link))
    capsys.readouterr()
    assert admin_main(["backup", "--mark-kept", kept_name, "--keep", "a", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["destination"] == str(settings.backup_dir.resolve())


def test_mark_kept_refuses_a_symlink_with_an_archive_name(
    rich: RichCatalog, settings: Settings, tmp_path: Path
) -> None:
    from slipcase.services.portability.archive import ArchiveError, mark_kept, read_instance_id

    settings.backup_dir.mkdir(exist_ok=True)
    real = _backup(settings).path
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
