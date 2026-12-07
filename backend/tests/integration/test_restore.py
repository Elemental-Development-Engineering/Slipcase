"""M8-03 restore drill (plan §13.4 step 6, ADR-0007 §5, api-contract §15.4 and B9).

A full archive restored into a clean instance gives back the catalog, holdings, activity, photos,
accounts and audit trail (spec scenario 13), verified before anything is touched, with the search
index rebuilt and every image checked. Sessions do not come back; agent tokens come back as
identities that must be rotated before they authenticate.
"""

from __future__ import annotations

import errno
import fcntl
import hashlib
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import textwrap
import threading
import time
import zipfile
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from accession.admin.cli import main as admin_main
from accession.catalog_lock import CatalogInUse
from accession.config import Settings
from accession.db.engine import create_db_engine, make_private_dirs
from accession.db.migrations import head_revision
from accession.db.session import Database
from accession.domain.clock import utc_now
from accession.main import create_app
from accession.security.auto_tls import ensure_certificate
from accession.services import search_index
from accession.services.portability import journal
from accession.services.portability import restore as restore_module
from accession.services.portability.archive import (
    create_backup,
    instance_id,
    list_archives,
    read_instance_id,
    verify_archive,
)
from accession.services.portability.export import EXPORT_TABLES
from accession.services.portability.gate import InstanceLock, MaintenanceGate
from accession.services.portability.journal import EXIT_RESTORE_REFUSED, journal_path
from accession.services.portability.restore import (
    RestoreError,
    check_archive,
    find_restore_leftovers,
    restore_archive,
)
from tests.auth_helpers import LOGIN, bearer, csrf_headers
from tests.catalog_support import new_entry
from tests.conftest import SeededUser, SetActor
from tests.factory import FIXTURE_PASSWORD, make_settings
from tests.portability_support import RichCatalog, build_rich_catalog, table_rows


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


@pytest.fixture
def archive(rich: RichCatalog, settings: Settings) -> Path:
    result = create_backup(
        settings,
        gate=MaintenanceGate(settings.data_dir),
        retention=7,
        trigger="manual",
        created_by="user:ada",
    )
    return result.path


@pytest.fixture
def scratch(tmp_path: Path) -> Settings:
    return make_settings(tmp_path / "scratch")


@pytest.fixture
def restored_client(scratch: Settings, archive: Path) -> Iterator[TestClient]:
    restore_archive(archive, scratch.data_dir)
    app = create_app(scratch, web_dir=scratch.data_dir / "no-web")
    with TestClient(app, base_url="http://localhost:8080") as c:
        yield c


def _compare_tables(source: Path, restored: Path) -> None:
    for spec in EXPORT_TABLES:
        assert table_rows(restored, spec.name) == table_rows(source, spec.name), spec.name


def test_clean_instance_restore_brings_everything_back(
    rich: RichCatalog, archive: Path, settings: Settings, scratch: Settings
) -> None:
    report = restore_archive(archive, scratch.data_dir)
    assert report.schema_revision == head_revision() and not report.migrated
    assert not report.replaced_existing
    assert report.image_files_checked == 4 and report.image_problems == ()
    assert report.search_index_rebuilt is not None and report.search_index_rebuilt > 0
    assert report.counts["works"] > 0 and report.counts["activity_sessions"] > 0
    assert report.agent_tokens_to_rotate >= 1
    assert any("rotated" in n for n in report.notes)
    _compare_tables(settings.database_path, scratch.database_path)
    for key in ("originals", "variants"):
        assert (scratch.data_dir / "images" / key).is_dir()
    # excluded things stay excluded
    assert not (scratch.data_dir / "secrets").exists()
    assert not (scratch.data_dir / "ai-staging").exists()
    db = Database(create_db_engine(scratch.database_path))
    try:
        with db.read() as s:
            assert s.execute(text("SELECT count(*) FROM user_sessions")).scalar_one() == 0
            assert (
                s.execute(text("SELECT count(*) FROM search_docs")).scalar_one()
                == report.counts["works"]
            )
    finally:
        db.dispose()
    assert scratch.database_path.stat().st_mode & 0o777 == 0o600
    assert not [p for p in scratch.data_dir.iterdir() if p.name.startswith(".restore")]


def test_restored_instance_serves_search_images_and_logins(
    restored_client: TestClient, rich: RichCatalog
) -> None:
    c = restored_client
    r = c.post(LOGIN, json={"username": "admin_demo", "password": FIXTURE_PASSWORD})
    assert r.status_code == 200, r.text  # the password the account had at backup time
    csrf = r.json()["csrf_token"]
    works = c.get("/api/v1/works", params={"limit": 1}).json()
    title = works["items"][0]["title"]
    found = c.get("/api/v1/search", params={"q": title.split()[0]}).json()
    assert found["total"] >= 1
    image = c.get(f"/api/v1/images/{rich.image_ids[0]}")
    assert image.status_code == 200, image.text
    assert c.get(f"/api/v1/images/{rich.image_ids[0]}/variant/320").status_code == 200
    activity = c.get("/api/v1/activity-sessions")
    assert activity.status_code == 200 and activity.json()["total"] > 0
    # a token from before the backup cannot authenticate: its secret hash was redacted
    tokens = c.get("/api/v1/agent-tokens").json()["items"]
    active = next(t for t in tokens if t["status"] == "ACTIVE")
    rotated = c.post(f"/api/v1/agent-tokens/{active['id']}/rotate", headers=csrf_headers(csrf))
    assert rotated.status_code == 200, rotated.text
    secret = rotated.json()["token"]
    assert c.get("/api/v1/auth/me", headers=bearer(secret)).status_code == 200


def test_restored_token_does_not_authenticate_before_rotation(
    app: FastAPI,
    client: TestClient,
    set_actor: SetActor,
    admin: SeededUser,
    db: Database,
    settings: Settings,
    scratch: Settings,
) -> None:
    set_actor(admin.actor)
    created = client.post(
        "/api/v1/agent-tokens",
        json={"name": "malcador", "sponsor_user_id": admin.id, "scopes": ["catalog:read"]},
    )
    assert created.status_code == 201, created.text
    secret = created.json()["token"]
    result = create_backup(
        settings,
        gate=MaintenanceGate(settings.data_dir),
        retention=7,
        trigger="manual",
        created_by="t",
    )
    restore_archive(result.path, scratch.data_dir)
    restored = create_app(scratch, web_dir=scratch.data_dir / "no-web")
    with TestClient(restored, base_url="http://localhost:8080") as c:
        r = c.get("/api/v1/works", headers=bearer(secret))
        assert r.status_code == 401 and r.json()["error"]["code"] == "UNAUTHENTICATED"


def test_refuses_an_existing_catalog_without_force(
    archive: Path, settings: Settings, scratch: Settings, client: TestClient
) -> None:
    restore_archive(archive, scratch.data_dir)
    with pytest.raises(RestoreError, match="--force"):
        restore_archive(archive, scratch.data_dir)
    report = restore_archive(archive, scratch.data_dir, force=True)
    assert report.replaced_existing
    _compare_tables(settings.database_path, scratch.database_path)


def test_force_restore_replaces_newer_data_and_staging(
    archive: Path, rich: RichCatalog, settings: Settings, client: TestClient, db: Database
) -> None:
    assert client.post("/api/v1/catalog-entries", json=new_entry("After")).status_code == 201
    with db.read() as s:
        after = s.execute(text("SELECT count(*) FROM works")).scalar_one()
    # Stop "the app" for the drill: a running app's instance lock would refuse the restore.
    client.app.state.instance_lock.release()  # type: ignore[attr-defined]
    db.dispose()
    report = restore_archive(archive, settings.data_dir, force=True)
    assert report.counts["works"] == after - 1
    assert not rich.staging_file.exists()  # the replaced catalog's staged AI photo
    assert rich.secret_file.read_text(encoding="utf-8") == "do-not-back-me-up"  # untouched


def test_refuses_while_an_app_uses_the_data_dir(
    archive: Path, settings: Settings, client: TestClient
) -> None:
    # An in-process app holds the instance lock (not the catalog lock, which only
    # `python -m accession` takes); the refusal is the same either way (exit 75 from the CLI).
    with pytest.raises(CatalogInUse, match="another Accession server or a restore"):
        restore_archive(archive, settings.data_dir, force=True)


def test_a_damaged_archive_changes_nothing(
    archive: Path, scratch: Settings, settings: Settings, tmp_path: Path
) -> None:
    restore_archive(archive, scratch.data_dir)
    before = sorted(
        (p.relative_to(scratch.data_dir), p.stat().st_size)
        for p in scratch.data_dir.rglob("*")
        if p.is_file() and "locks" not in p.parts
    )
    damaged = tmp_path / "damaged.zip"
    with zipfile.ZipFile(archive) as src, zipfile.ZipFile(damaged, "w") as dst:
        for name in src.namelist():
            data = src.read(name)
            if name.startswith("images/originals/"):
                data = data[:-1] + bytes([data[-1] ^ 1])
            dst.writestr(name, data)
    with pytest.raises(RestoreError, match="verification failed"):
        restore_archive(damaged, scratch.data_dir, force=True)
    after = sorted(
        (p.relative_to(scratch.data_dir), p.stat().st_size)
        for p in scratch.data_dir.rglob("*")
        if p.is_file() and "locks" not in p.parts
    )
    assert after == before


def test_refuses_an_archive_from_a_newer_schema(
    archive: Path, scratch: Settings, tmp_path: Path
) -> None:
    newer = tmp_path / "newer.zip"
    with zipfile.ZipFile(archive) as src, zipfile.ZipFile(newer, "w") as dst:
        for name in src.namelist():
            data = src.read(name)
            if name == "manifest.json":
                manifest = json.loads(data)
                manifest["schema_revision"] = "9999_from_the_future"
                data = json.dumps(manifest).encode()
            dst.writestr(name, data)
    with pytest.raises(RestoreError, match="unknown to this version"):
        restore_archive(newer, scratch.data_dir)
    assert not scratch.database_path.exists()


def test_cli_verify_only_says_when_the_schema_is_from_a_newer_version(
    archive: Path,
    scratch: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    """The installer asks `restore --verify-only` whether this version can open a catalog it is
    about to take over (`install.sh --use-existing-data`): the check passes, and says so."""
    newer = tmp_path / "newer.zip"
    with zipfile.ZipFile(archive) as src, zipfile.ZipFile(newer, "w") as dst:
        for name in src.namelist():
            data = src.read(name)
            if name == "manifest.json":
                manifest = json.loads(data)
                manifest["schema_revision"] = "9999_from_the_future"
                data = json.dumps(manifest).encode()
            dst.writestr(name, data)
    monkeypatch.setenv("DATA_DIR", str(scratch.data_dir))
    assert admin_main(["restore", str(newer), "--verify-only"]) == 0
    out = capsys.readouterr().out
    assert "note: schema 9999_from_the_future is unknown to this version" in out
    assert "written by a newer Accession" in out
    assert admin_main(["restore", str(newer), "--verify-only", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["schema_known"] is False
    assert admin_main(["restore", str(archive), "--verify-only"]) == 0
    assert "unknown to this version" not in capsys.readouterr().out
    assert admin_main(["restore", str(archive), "--verify-only", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["schema_known"] is True
    assert not scratch.database_path.exists()


def _tampered_with_recomputed_manifest(archive: Path, target: Path) -> Path:
    """The archive with one member changed and its manifest checksum rewritten to match: what
    someone who can write the backup location can do. ``verify_archive`` cannot tell."""
    with zipfile.ZipFile(archive) as src:
        manifest = json.loads(src.read("manifest.json"))
        members = {n: src.read(n) for n in src.namelist() if n != "manifest.json"}
    members["export/catalog.json"] = b'{"tampered": true}'
    for entry in manifest["files"]:
        if entry["path"] == "export/catalog.json":
            data = members["export/catalog.json"]
            entry["sha256"], entry["size"] = hashlib.sha256(data).hexdigest(), len(data)
    with zipfile.ZipFile(target, "w") as dst:
        dst.writestr("manifest.json", json.dumps(manifest))
        for name, data in members.items():
            dst.writestr(name, data)
    return target


def test_expect_sha256_refuses_a_mismatch_before_any_change_and_restores_a_match(
    archive: Path,
    scratch: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    good = hashlib.sha256(archive.read_bytes()).hexdigest()
    tampered = _tampered_with_recomputed_manifest(archive, tmp_path / archive.name)
    verify_archive(tampered)  # the internal checksums are consistent: corruption checks pass

    with pytest.raises(RestoreError, match=r"SHA-256 is .* not the expected"):
        restore_archive(tampered, scratch.data_dir, expect_sha256=good)
    with pytest.raises(RestoreError, match="nothing was changed"):
        restore_archive(archive, scratch.data_dir, expect_sha256="0" * 64)
    assert _written(scratch.data_dir) == []

    monkeypatch.setenv("DATA_DIR", str(scratch.data_dir))
    refused = EXIT_RESTORE_REFUSED  # nothing changed
    assert (
        admin_main(["restore", str(tampered), "--verify-only", "--expect-sha256", good]) == refused
    )
    assert "not the expected" in capsys.readouterr().err
    assert admin_main(["restore", str(tampered), "--expect-sha256", good]) == refused
    assert "not the expected" in capsys.readouterr().err
    assert not scratch.database_path.exists()
    assert admin_main(["restore", str(archive), "--expect-sha256", "abc"]) == refused
    assert "64 hexadecimal" in capsys.readouterr().err

    assert admin_main(["restore", str(archive), "--verify-only", "--expect-sha256", good]) == 0
    assert f"sha256: {good} (matches --expect-sha256)" in capsys.readouterr().out
    assert admin_main(["restore", str(archive), "--json", "--expect-sha256", good.upper()]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["archive_sha256"] == good and report["sha256_expected"] is True
    assert scratch.database_path.is_file()


def test_cli_restore_verify_only_and_restore(
    archive: Path,
    scratch: Settings,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    monkeypatch.setenv("DATA_DIR", str(scratch.data_dir))
    assert admin_main(["restore", str(archive), "--verify-only", "--json"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["verified"] is True and summary["schema_revision"] == head_revision()
    assert not scratch.database_path.exists()
    assert admin_main(["restore", str(archive), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["integrity_check"] == "ok" and report["sessions_restored"] == 0
    assert report["image_problems"] == [] and report["counts_match_manifest"] is True
    assert admin_main(["restore", str(archive)]) == EXIT_RESTORE_REFUSED  # existing catalog
    assert "--force" in capsys.readouterr().err
    _compare_tables(settings.database_path, scratch.database_path)


def test_cli_restore_lists_the_other_addresses_that_came_from_the_backup(
    rich: RichCatalog,
    client: TestClient,
    settings: Settings,
    scratch: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    """A restore on another host brings the old host's names (its tailnet name, say) and not
    this one's: say which came back, and how to add this host's."""
    r = client.patch("/api/v1/settings", json={"allowed_hosts": ["old-box.tail1234.ts.net"]})
    assert r.status_code == 200, r.text
    made = create_backup(
        settings, gate=MaintenanceGate(settings.data_dir), retention=7, trigger="manual",
        created_by="user:ada",
    )  # fmt: skip
    monkeypatch.setenv("DATA_DIR", str(scratch.data_dir))
    assert admin_main(["restore", str(made.path)]) == 0
    out = capsys.readouterr().out
    (line,) = [x for x in out.splitlines() if "other addresses" in x]
    assert "old-box.tail1234.ts.net" in line
    assert "accession-admin hosts add NAME" in line


def test_cli_restore_without_other_addresses_still_says_how_to_add_this_hosts_names(
    archive: Path, scratch: Settings, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setenv("DATA_DIR", str(scratch.data_dir))
    assert admin_main(["restore", str(archive)]) == 0
    (line,) = [x for x in capsys.readouterr().out.splitlines() if "other addresses" in x]
    assert "none" in line and "accession-admin hosts add NAME" in line


def test_restore_snapshot_still_works(
    rich: RichCatalog,
    settings: Settings,
    scratch: Settings,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: Any,
) -> None:
    monkeypatch.setenv("DATA_DIR", str(settings.data_dir))
    snap = tmp_path / "snap.sqlite3"
    assert admin_main(["snapshot", "--out", str(snap)]) == 0
    capsys.readouterr()
    assert admin_main(["restore-snapshot", str(snap), "--data-dir", str(scratch.data_dir)]) == 0
    out = capsys.readouterr().out
    # A snapshot keeps token hashes (seamless rollback), so it says when it was taken and that
    # revocations since then must be redone (R1A-11).
    taken = datetime.fromtimestamp(snap.stat().st_mtime, tz=UTC).strftime("%Y-%m-%dT%H:%M:%S")
    assert f"note: this snapshot was taken at {taken}" in out
    assert "a token revoked since then works again" in out
    shutil.rmtree(scratch.data_dir)

    named = tmp_path / "pre-migration-db006_proposals-20261101T030000Z.sqlite3"
    shutil.copyfile(snap, named)
    target = tmp_path / "named-target"
    assert admin_main(["restore-snapshot", str(named), "--data-dir", str(target), "--json"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["snapshot_taken_at"] == "2026-11-01T03:00:00.000Z"
    assert "revoked since then" in summary["notes"][0]


# --------------------------------------------------------------------------- instance id (R1A-02)


def _backup_at(settings: Settings, moment: datetime, retention: int) -> str:
    return create_backup(
        settings,
        gate=MaintenanceGate(settings.data_dir),
        retention=retention,
        trigger="manual",
        created_by="t",
        now=lambda: moment,
    ).name


def _without_instance_id(source: Path, destination: Path) -> str:
    """A copy of ``source`` as an archive from before instance ids (no ``instance_id``)."""
    with zipfile.ZipFile(source) as src:
        manifest = json.loads(src.read("manifest.json"))
        manifest.pop("instance_id")
        name = f"accession-backup-20200101T000000Z-{manifest['archive_id'][:8]}.zip"
        with zipfile.ZipFile(destination / name, "w") as dst:
            for member in src.namelist():
                data = json.dumps(manifest).encode() if member == "manifest.json" else None
                dst.writestr(member, data if data is not None else src.read(member))
    return name


def test_a_drill_instance_sharing_the_backups_dir_never_prunes_the_live_archives(
    rich: RichCatalog, settings: Settings, tmp_path: Path
) -> None:
    shared = tmp_path / "shared-backups"
    shared.mkdir(mode=0o700)
    live = make_settings(tmp_path, backup_dir=shared)
    start = utc_now() - timedelta(days=10)
    live_names = [_backup_at(live, start + timedelta(days=i), 100) for i in range(3)]
    legacy = _without_instance_id(shared / live_names[0], shared)
    live_id = instance_id(live.data_dir)

    drill = make_settings(tmp_path / "drill", backup_dir=shared)
    restore_archive(shared / live_names[-1], drill.data_dir)
    assert read_instance_id(drill.data_dir) is None  # the archive did not bring the live id
    drill_names = [_backup_at(drill, utc_now() - timedelta(hours=3 - i), 2) for i in range(3)]
    assert instance_id(drill.data_dir) != live_id

    left = {a.name for a in list_archives(shared)}
    assert set(live_names) <= left  # the drill's retention never touched the live archives
    assert legacy in left
    assert left == set(live_names) | {legacy} | set(drill_names[1:])
    # the live instance prunes its own, never the drill's nor the pre-instance-id one
    newest = _backup_at(live, start + timedelta(days=5), 1)
    left = {a.name for a in list_archives(shared)}
    assert left == {newest, legacy} | set(drill_names[1:])


def test_the_instance_id_survives_a_restore(
    archive: Path, settings: Settings, scratch: Settings
) -> None:
    restore_archive(archive, scratch.data_dir)
    mine = instance_id(scratch.data_dir)
    with zipfile.ZipFile(archive) as z:
        assert json.loads(z.read("manifest.json"))["instance_id"] == instance_id(settings.data_dir)
    restore_archive(archive, scratch.data_dir, force=True)
    assert instance_id(scratch.data_dir) == mine != instance_id(settings.data_dir)
    path = scratch.data_dir / "instance-id"
    assert path.stat().st_mode & 0o777 == 0o600


# --------------------------------------------------------------------------- rollback (R1A-01)


def _written(data_dir: Path) -> list[str]:
    """Everything under ``data_dir`` but the lock files the instance lock makes."""
    if not data_dir.exists():
        return []
    return sorted(
        str(p.relative_to(data_dir)) for p in data_dir.rglob("*") if "locks" not in p.parts
    )


def _listing(data_dir: Path) -> list[tuple[str, str]]:
    return sorted(
        (str(p.relative_to(data_dir)), hashlib.sha256(p.read_bytes()).hexdigest())
        for p in data_dir.rglob("*")
        if p.is_file() and "locks" not in p.parts
    )


def _previous_catalog(archive: Path, scratch: Settings) -> list[tuple[str, str]]:
    """A restored scratch catalog made distinguishable from the archive's content."""
    restore_archive(archive, scratch.data_dir)
    marker = scratch.data_dir / "images" / "originals" / "previous-only.bin"
    marker.write_bytes(b"only in the previous catalog")
    db = Database(create_db_engine(scratch.database_path))
    try:
        with db.write() as s:
            s.execute(
                text(
                    "UPDATE works SET title = 'Previous catalog' WHERE id IN "
                    "(SELECT id FROM works ORDER BY id LIMIT 1)"
                )
            )
    finally:
        db.dispose()
    return _listing(scratch.data_dir)


def _is_staged_db(src: Any) -> bool:
    path = Path(src)
    run_dir = path.parent.parent.name
    return (
        path.name == "catalog.sqlite3"
        and run_dir.startswith(".restore-")
        and not run_dir.startswith(".restore-previous-")
    )


def _fail_the_staged_db_rename(monkeypatch: pytest.MonkeyPatch, errno_: int = errno.EIO) -> None:
    """The swap's last rename (the staged database into place) fails, after the originals were
    moved aside and the restored images moved in: the one place a rollback is still needed now
    that every check runs on the staged copy first."""
    real_replace = os.replace

    def failing_replace(src: Any, dst: Any, *args: Any, **kwargs: Any) -> None:
        if _is_staged_db(src):
            raise OSError(errno_, "injected: rename of the staged database failed")
        real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "replace", failing_replace)


def test_a_failed_db_swap_puts_the_previous_images_and_db_back(
    archive: Path, scratch: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _previous_catalog(archive, scratch)
    real_replace = os.replace

    def failing_replace(src: Any, dst: Any, *args: Any, **kwargs: Any) -> None:
        if _is_staged_db(src):  # after the images were swapped in
            raise OSError(errno.EIO, "injected: rename of the staged database failed")
        real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "replace", failing_replace)
    with pytest.raises(RestoreError, match="injected"):
        restore_archive(archive, scratch.data_dir, force=True)
    monkeypatch.setattr(os, "replace", real_replace)
    assert _listing(scratch.data_dir) == before  # the previous images and database, untouched
    assert not [p for p in scratch.data_dir.iterdir() if p.name.startswith(".restore")]


def test_a_failed_check_of_the_staged_catalog_changes_nothing(
    archive: Path, scratch: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every check runs on the staged copy before the swap: a failure is a refusal."""
    before = _previous_catalog(archive, scratch)
    monkeypatch.setattr(search_index, "find_drift", lambda _session: ["injected drift"])
    with pytest.raises(RestoreError, match=r"drift.*nothing was changed") as err:
        restore_archive(archive, scratch.data_dir, force=True)
    assert err.value.code == "check_failed" and err.value.touched is False
    assert _listing(scratch.data_dir) == before
    assert not [p for p in scratch.data_dir.iterdir() if p.name.startswith(".restore")]


def test_a_rollback_that_fails_says_where_the_previous_catalog_is(
    archive: Path, scratch: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _previous_catalog(archive, scratch)
    _fail_the_staged_db_rename(monkeypatch)
    staged_fail = os.replace

    def no_way_back(src: Any, dst: Any, *args: Any, **kwargs: Any) -> None:
        if Path(src).parent.name.startswith(".restore-previous-"):
            raise OSError(errno.EIO, "injected: cannot move back")
        staged_fail(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "replace", no_way_back)
    with pytest.raises(RestoreError, match=r"put back in part") as err:
        restore_archive(archive, scratch.data_dir, force=True)
    monkeypatch.undo()
    assert err.value.code == "incomplete" and err.value.touched is True
    (aside,) = [p for p in scratch.data_dir.iterdir() if p.name.startswith(".restore-previous-")]
    assert str(aside) in str(err.value)
    assert (aside / "images" / "originals" / "previous-only.bin").is_file()
    assert (aside / "catalog.sqlite3").is_file()


# R2-03: one private copy


def _rewrite_in_place(path: Path) -> None:
    """What the reviewer's probe did: change the file under the restore, same name and size."""
    with path.open("r+b") as handle:
        handle.seek(64)
        handle.write(b"\xff" * 32)


@pytest.mark.parametrize("when", ["before_verify", "after_verify"])
def test_restore_uses_the_bytes_it_hashed_not_a_file_rewritten_afterwards(
    archive: Path,
    scratch: Settings,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    when: str,
) -> None:
    good = hashlib.sha256(archive.read_bytes()).hexdigest()
    real_verify = restore_module.verify_archive
    seen: list[Path] = []

    def wrapped(source: Any) -> dict[str, Any]:
        if when == "before_verify":
            _rewrite_in_place(archive)
        manifest = real_verify(source)
        if when == "after_verify":
            _rewrite_in_place(archive)
        seen.append(Path(str(source)))
        return manifest

    monkeypatch.setattr(restore_module, "verify_archive", wrapped)
    report = restore_archive(archive, scratch.data_dir, expect_sha256=good)
    assert report.archive_sha256 == good
    _compare_tables(settings.database_path, scratch.database_path)
    assert hashlib.sha256(archive.read_bytes()).hexdigest() != good  # the probe did tamper
    (copy,) = seen
    assert copy != archive and copy.parent.parent == scratch.data_dir
    assert copy.parent.name.startswith(".restore-") and copy.name == "archive.zip"
    assert not [p for p in scratch.data_dir.iterdir() if p.name.startswith(".restore")]


def test_the_private_copy_is_0600_and_removed_after_a_failed_restore(
    archive: Path, scratch: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_verify = restore_module.verify_archive
    modes: list[int] = []

    def wrapped(source: Any) -> dict[str, Any]:
        modes.append(Path(str(source)).stat().st_mode & 0o777)
        return real_verify(source)

    monkeypatch.setattr(restore_module, "verify_archive", wrapped)
    monkeypatch.setattr(search_index, "find_drift", lambda _session: ["injected drift"])
    with pytest.raises(RestoreError, match="drift"):
        restore_archive(archive, scratch.data_dir)
    assert modes == [0o600]
    assert not [p for p in scratch.data_dir.iterdir() if p.name.startswith(".restore")]


def test_verify_only_checks_the_copy_it_hashed(
    archive: Path,
    scratch: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    good = hashlib.sha256(archive.read_bytes()).hexdigest()
    real_verify = restore_module.verify_archive

    def wrapped(source: Any) -> dict[str, Any]:
        _rewrite_in_place(archive)  # after the hash was taken
        return real_verify(source)

    monkeypatch.setattr(restore_module, "verify_archive", wrapped)
    monkeypatch.setenv("DATA_DIR", str(scratch.data_dir))
    assert admin_main(["restore", str(archive), "--verify-only", "--expect-sha256", good]) == 0
    assert good in capsys.readouterr().out
    assert not [p for p in scratch.data_dir.iterdir() if p.name.startswith(".restore")]


def test_a_full_volume_is_a_disk_full_error_before_anything_is_copied(
    archive: Path, scratch: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    usage = shutil._ntuple_diskusage(100, 100, 1024)  # type: ignore[attr-defined]
    monkeypatch.setattr(restore_module.shutil, "disk_usage", lambda _path: usage)
    with pytest.raises(RestoreError, match="disk_full") as err:
        restore_archive(archive, scratch.data_dir)
    assert "nothing was changed" in str(err.value)
    assert not scratch.database_path.exists()
    assert _written(scratch.data_dir) == []  # refused before anything was written (but locks)


def _fake_usage(monkeypatch: pytest.MonkeyPatch, free: int, total: int = 1 << 40) -> None:
    usage = shutil._ntuple_diskusage(total, total - free, free)  # type: ignore[attr-defined]
    monkeypatch.setattr(restore_module.shutil, "disk_usage", lambda _path: usage)


def test_a_restore_needs_room_for_the_copy_and_the_extraction(
    archive: Path, scratch: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    size = archive.stat().st_size
    extracted = restore_module._extraction_size(archive)
    assert extracted is not None and extracted > 0
    needed = size + extracted + restore_module.RESTORE_MARGIN
    _fake_usage(monkeypatch, needed - 1)  # room for the copy and margin, not for the extraction
    assert needed - 1 > size + restore_module.RESTORE_MARGIN
    with pytest.raises(RestoreError, match="disk_full") as err:
        restore_archive(archive, scratch.data_dir)
    assert "nothing was changed" in str(err.value) and "extracted catalog" in str(err.value)
    assert _written(scratch.data_dir) == []  # refused before any copy (only lock files exist)
    _fake_usage(monkeypatch, needed)
    restore_archive(archive, scratch.data_dir)
    assert scratch.database_path.is_file()


def test_verify_only_keeps_a_reserve_free_so_a_running_app_is_not_starved(
    archive: Path, scratch: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    size = archive.stat().st_size
    # After the copy at least 256 MiB + 5% of the space that was free must remain.
    minimum = int((size + restore_module.VERIFY_ONLY_RESERVE) / 0.95)
    _fake_usage(monkeypatch, minimum - 4096)
    with pytest.raises(RestoreError, match="disk_full") as err:
        check_archive(archive, scratch.data_dir)
    assert "leaves at least" in str(err.value) and "Nothing was changed" in str(err.value)
    assert not scratch.data_dir.exists()
    _fake_usage(monkeypatch, minimum + 4096)
    manifest, _ = check_archive(archive, scratch.data_dir)
    assert manifest["files"]
    assert not [p for p in scratch.data_dir.iterdir() if p.name.startswith(".restore")]


def test_enospc_during_extraction_is_disk_full_and_the_previous_catalog_is_untouched(
    archive: Path, scratch: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    previous = _previous_catalog(archive, scratch)

    def full(*_args: Any, **_kwargs: Any) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(restore_module, "_extract_members", full)
    with pytest.raises(RestoreError, match="disk_full") as err:
        restore_archive(archive, scratch.data_dir, force=True)
    assert "nothing was changed" in str(err.value) and err.value.code == "disk_full"
    assert _listing(scratch.data_dir) == previous
    assert not [p for p in scratch.data_dir.iterdir() if p.name.startswith(".restore")]


def test_enospc_during_the_swap_is_disk_full_and_rolls_back(
    archive: Path, scratch: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    previous = _previous_catalog(archive, scratch)
    _fail_the_staged_db_rename(monkeypatch, errno.ENOSPC)
    with pytest.raises(RestoreError, match="disk_full") as err:
        restore_archive(archive, scratch.data_dir, force=True)
    monkeypatch.undo()
    assert "back in place" in str(err.value)
    assert err.value.code == "rolled_back" and err.value.touched is False
    assert _listing(scratch.data_dir) == previous


def test_a_partial_rollback_lists_what_was_put_back_and_what_is_still_aside(
    archive: Path, scratch: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _previous_catalog(archive, scratch)
    _fail_the_staged_db_rename(monkeypatch)
    images = scratch.data_dir / "images"
    real_rmtree = shutil.rmtree

    def stuck_rmtree(path: Any, *args: Any, **kwargs: Any) -> None:
        if Path(path) == images:  # the restored images cannot be removed
            raise OSError(errno.EBUSY, "injected: images busy")
        real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", stuck_rmtree)
    with pytest.raises(RestoreError, match="put back in part") as err:
        restore_archive(archive, scratch.data_dir, force=True)
    monkeypatch.undo()
    (aside,) = [p for p in scratch.data_dir.iterdir() if p.name.startswith(".restore-previous-")]
    message = str(err.value)
    assert f"Already put back: {scratch.database_path}" in message
    assert f"Still in {aside}: images" in message
    assert "injected: images busy" in message
    assert scratch.database_path.is_file()  # the previous database really is back
    assert (aside / "images" / "originals" / "previous-only.bin").is_file()


# R2-06: what a crashed restore leaves behind


def _crash_after_the_swap(
    archive: Path,
    scratch: Settings,
    monkeypatch: pytest.MonkeyPatch,
    *,
    journal_started: bool = False,
) -> tuple[Path, list[tuple[str, str]]]:
    """A restore that dies after the swap: nothing clears ``aside`` away (what a kill -9 or a
    power cut leaves). Returns the ``.restore-previous-*`` directory and the previous catalog's
    file listing.

    The journal then says ``started``, and the only advice is the journal's way out. With
    ``journal_started=False`` it is removed afterwards: what a version before the journal left
    (or a journal that a later, completed restore replaced), for which the leftover's own
    scripts are the advice."""
    previous = _previous_catalog(archive, scratch)

    def killed(name: str) -> None:
        if name == "swapped":
            raise RestoreError("injected: the process died here")

    monkeypatch.setattr(restore_module, "_pause_point", killed)
    with pytest.raises(RestoreError, match="process died"):
        restore_archive(archive, scratch.data_dir, force=True)
    monkeypatch.undo()
    (aside,) = [p for p in scratch.data_dir.iterdir() if p.name.startswith(".restore-previous-")]
    if not journal_started:
        journal_path(scratch.data_dir).unlink()
    return aside, previous


def _doctor(
    scratch: Settings, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> tuple[int, list[dict[str, str]]]:
    monkeypatch.setenv("DATA_DIR", str(scratch.data_dir))
    monkeypatch.setenv("BACKUP_DIR", str(scratch.backup_dir))
    code = admin_main(["doctor", "--json"])
    return code, [c for c in json.loads(capsys.readouterr().out) if c["name"] == "restore_leftover"]


REPO = Path(__file__).resolve().parents[3]
_DOCKER_RUN = "docker compose run --rm --no-deps --entrypoint sh accession -c"


def _container_script(message: str, *, which: int = -1) -> str:
    """The inner ``sh -c '…'`` script of the ``which``-th printed container command."""
    lines = message.splitlines()
    starts = [i for i, line in enumerate(lines) if line.strip() == f"{_DOCKER_RUN} '"]
    assert starts, message
    begin = starts[which]
    end = next(i for i in range(begin + 1, len(lines)) if lines[i].strip() == "'")
    return textwrap.dedent("\n".join(lines[begin + 1 : end])) + "\n"


def _run_in_data(script: str, data_dir: Path) -> subprocess.CompletedProcess[str]:
    """What the container does: ``sh -c`` the script with ``/data`` being ``data_dir``."""
    assert "cd /data || exit 1" in script
    return subprocess.run(
        ["sh", "-c", script.replace("cd /data ", f"cd {data_dir} ", 1)],
        capture_output=True,
        text=True,
        check=False,
    )


def _without_undone(listing: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Without the aside directory and the WAL index (``-shm``, which every open rewrites)."""
    return [
        (path, h)
        for path, h in listing
        if not path.startswith(".restore-undone") and not path.endswith("-shm")
    ]


def _doctor_message(
    scratch: Settings, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> tuple[int, dict[str, str]]:
    code, (check,) = _doctor(scratch, monkeypatch, capsys)
    return code, check


def test_doctor_fails_on_a_leftover_previous_catalog_and_its_steps_undo_the_restore(
    archive: Path,
    scratch: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    aside, previous = _crash_after_the_swap(archive, scratch, monkeypatch)
    code, check = _doctor_message(scratch, monkeypatch, capsys)
    message = check["message"]
    assert code == 1 and check["status"] == "fail"
    assert str(aside) in message and "docker compose stop accession" in message
    assert aside.is_dir()  # doctor never deletes it
    # One step per line, never joined; the moves run in the container, not on the host.
    lines = message.splitlines()
    assert "      docker compose stop accession" in lines  # an indented line of its own
    assert all(line.startswith("  ") for line in lines[1:])  # the block is indented
    assert not any("docker compose stop" in line and "&&" in line for line in lines)
    assert "compose directory" in message and "compose.yaml" in message
    assert not any("cd data" in line for line in lines)
    assert not any(line.strip().startswith("mv ") and "docker" in line for line in lines)
    script = _container_script(message)
    assert script.startswith("set -e\ncd /data || exit 1\n")
    # The printed script, run in `/data`, puts the previous catalog back.
    done = _run_in_data(script, scratch.data_dir)
    assert done.returncode == 0, done.stderr
    assert _without_undone(_listing(scratch.data_dir)) == _without_undone(previous)
    assert (scratch.data_dir / "images" / "originals" / "previous-only.bin").is_file()
    assert not aside.exists()
    code, checks = _doctor(scratch, monkeypatch, capsys)
    assert code == 0 and [c for c in checks if c["status"] == "fail"] == []


def test_the_keep_choice_deletes_only_the_originals(
    archive: Path, scratch: Settings, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    aside, _ = _crash_after_the_swap(archive, scratch, monkeypatch)
    _, check = _doctor_message(scratch, monkeypatch, capsys)
    restored = _listing(scratch.data_dir)
    keep = _container_script(check["message"], which=0)
    assert _run_in_data(keep, scratch.data_dir).returncode == 0
    assert not aside.exists()
    assert _listing(scratch.data_dir) == [
        (p, h) for p, h in restored if not p.startswith(aside.name)
    ]


def test_a_failed_step_stops_the_recovery_script(
    archive: Path, scratch: Settings, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    aside, _ = _crash_after_the_swap(archive, scratch, monkeypatch)
    _, check = _doctor_message(scratch, monkeypatch, capsys)
    (scratch.data_dir / ".restore-undone").mkdir()  # the first step now fails
    before = _listing(scratch.data_dir)
    done = _run_in_data(_container_script(check["message"]), scratch.data_dir)
    assert done.returncode != 0
    assert _listing(scratch.data_dir) == before and aside.is_dir()  # nothing moved


def test_a_partial_rollback_leftover_gets_steps_that_never_touch_the_original_database(
    archive: Path,
    scratch: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    previous = _previous_catalog(archive, scratch)
    _fail_the_staged_db_rename(monkeypatch)
    images = scratch.data_dir / "images"
    real_rmtree = shutil.rmtree

    def stuck_rmtree(path: Any, *args: Any, **kwargs: Any) -> None:
        if Path(path) == images:
            raise OSError(errno.EBUSY, "injected: images busy")
        real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", stuck_rmtree)
    with pytest.raises(RestoreError, match="put back in part"):
        restore_archive(archive, scratch.data_dir, force=True)
    monkeypatch.undo()
    (aside,) = [p for p in scratch.data_dir.iterdir() if p.name.startswith(".restore-previous-")]
    assert sorted(p.name for p in aside.iterdir()) == ["images"]  # the DB was put back
    journal_path(scratch.data_dir).unlink()  # as a version before the journal left it
    code, check = _doctor_message(scratch, monkeypatch, capsys)
    message = check["message"]
    assert code == 1 and check["status"] == "fail"
    assert "only the images" in message and "never touch" in message
    script = _container_script(message)
    assert "catalog.sqlite3" not in script and "db/" not in script
    assert "rm -rf" not in message  # "keep the restored catalog" is not offered
    db_before = scratch.database_path.read_bytes()
    done = _run_in_data(script, scratch.data_dir)
    assert done.returncode == 0, done.stderr
    assert scratch.database_path.read_bytes() == db_before
    assert _without_undone(_listing(scratch.data_dir)) == _without_undone(previous)
    assert not aside.exists()


def test_an_empty_leftover_is_a_warning_with_only_a_rmdir(
    scratch: Settings, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    make_private_dirs(scratch.data_dir)
    keep = scratch.data_dir / "images"
    keep.mkdir()
    (keep / "a.bin").write_bytes(b"original")
    empty = scratch.data_dir / ".restore-previous-0123456789ab"
    empty.mkdir(mode=0o700)
    _, check = _doctor_message(scratch, monkeypatch, capsys)
    message = check["message"]
    assert check["status"] == "warn"  # (doctor's exit status here is about the missing database)
    assert "is empty" in message and "safe to remove" in message
    assert "rmdir" in message and "mv " not in message and "mkdir" not in message
    assert "go back" not in message.lower()
    assert _run_in_data(_container_script(message), scratch.data_dir).returncode == 0
    assert not empty.exists() and (keep / "a.bin").read_bytes() == b"original"


def test_a_staging_leftover_is_removed_by_the_printed_script(
    scratch: Settings, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    make_private_dirs(scratch.data_dir)
    stale = scratch.data_dir / ".restore-ba9876543210"
    stale.mkdir(mode=0o700)
    (stale / "archive.zip").write_bytes(b"x")
    old = time.time() - 48 * 3600
    os.utime(stale, (old, old))
    _, check = _doctor_message(scratch, monkeypatch, capsys)
    assert _run_in_data(_container_script(check["message"]), scratch.data_dir).returncode == 0
    assert not stale.exists()


def _deployment_blocks() -> dict[str, str]:
    text = (REPO / "docs" / "deployment.md").read_text()
    section = text[text.index("**If a restore is interrupted**") :]
    section = section[: section.index("**Accounts, sessions and tokens after a restore**")]
    blocks = re.findall(r"```sh\n(.*?)```", section, flags=re.S)
    # The two scripts for a leftover (the one-line copy-out and delete commands are not these).
    blocks = [b for b in blocks if 'PREV=".restore-previous-<id>"' in b]
    return {"keep": blocks[0], "undo": blocks[1]}


@pytest.mark.parametrize("name", ["keep", "undo"])
def test_the_deployment_recovery_blocks_are_valid_shell(name: str) -> None:
    block = _deployment_blocks()[name]
    for shell in ("bash", "sh"):
        done = subprocess.run([shell, "-n"], input=block, capture_output=True, text=True)
        assert done.returncode == 0, done.stderr


_DOCKER_STUB = r"""
docker() {
  echo "docker $1 $2" >> "$CALLS"
  if [ "$1 $2" = "compose run" ]; then
    shift 2
    while [ "$1" != "-c" ]; do shift; done
    script="$2"; shift 2
    sh -c "${script//cd \/data /cd $DATA }" "$@"
  fi
}
"""


def _run_block(
    block: str, tmp_path: Path, data_dir: Path, compose_dir: Path, prev: str
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    assert "cd ~/accession || exit 1" in block  # the installer's directory; run here in compose_dir
    body = block.replace("~/accession", str(compose_dir)).replace("<id>", prev.split("-")[-1])
    calls = tmp_path / "calls"
    env = {**os.environ, "CALLS": str(calls), "DATA": str(data_dir)}
    done = subprocess.run(
        ["bash", "-c", _DOCKER_STUB + body], capture_output=True, text=True, env=env
    )
    return done, calls.read_text().splitlines() if calls.exists() else []


def test_the_deployment_undo_block_puts_the_previous_catalog_back(
    archive: Path, scratch: Settings, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    aside, previous = _crash_after_the_swap(archive, scratch, monkeypatch)
    compose = tmp_path / "compose"
    compose.mkdir()
    done, calls = _run_block(
        _deployment_blocks()["undo"], tmp_path, scratch.data_dir, compose, aside.name
    )
    assert done.returncode == 0, done.stderr
    assert _without_undone(_listing(scratch.data_dir)) == _without_undone(previous)
    assert calls == [
        "docker compose stop",
        "docker compose run",
        "docker compose up",
        "docker compose exec",
    ]


def test_the_deployment_undo_block_stops_when_a_step_fails_or_the_directory_is_wrong(
    archive: Path, scratch: Settings, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    aside, _ = _crash_after_the_swap(archive, scratch, monkeypatch)
    block = _deployment_blocks()["undo"]
    done, calls = _run_block(block, tmp_path, scratch.data_dir, tmp_path / "missing", aside.name)
    assert done.returncode != 0 and calls == []  # nothing runs in the wrong directory
    compose = tmp_path / "compose"
    compose.mkdir()
    (scratch.data_dir / ".restore-undone").mkdir()  # makes the container's first step fail
    done, calls = _run_block(block, tmp_path, scratch.data_dir, compose, aside.name)
    assert done.returncode != 0
    assert "docker compose up" not in calls  # the app is not started on a failed step
    assert aside.is_dir()


def test_doctor_warns_about_stale_staging_dirs_only(
    scratch: Settings, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    make_private_dirs(scratch.data_dir)
    fresh = scratch.data_dir / ".restore-0123456789ab"  # may belong to a running restore
    stale = scratch.data_dir / ".restore-ba9876543210"
    for path in (fresh, stale):
        path.mkdir(mode=0o700)
        (path / "archive.zip").write_bytes(b"x")
    old = time.time() - 48 * 3600
    os.utime(stale, (old, old))
    _, checks = _doctor(scratch, monkeypatch, capsys)
    (check,) = checks
    assert check["status"] == "warn" and str(stale) in check["message"]
    assert f"rm -rf {stale.name}" in check["message"]
    assert "docker compose run --rm --no-deps --entrypoint sh accession -c" in check["message"]
    assert fresh.is_dir() and stale.is_dir()  # warn only: doctor has no fix mode


def _doctor_checks(
    scratch: Settings, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> tuple[int, dict[str, list[dict[str, str]]]]:
    monkeypatch.setenv("DATA_DIR", str(scratch.data_dir))
    monkeypatch.setenv("BACKUP_DIR", str(scratch.backup_dir))
    capsys.readouterr()
    code = admin_main(["doctor", "--json"])
    by_name: dict[str, list[dict[str, str]]] = {}
    for check in json.loads(capsys.readouterr().out):
        by_name.setdefault(check["name"], []).append(check)
    return code, by_name


#: What advice for a leftover must never contain while the journal says started: no script, no
#: deletion, and none of the claims that are false for a part-restored catalog.
_NOT_WHILE_STARTED = (
    "rm -rf",
    "mv ",
    "Keep the restored",
    "now sees",
    "go back",
    "migrate",
)


def _assert_only_the_journal_way_out(message: str, aside: Path) -> None:
    for banned in _NOT_WHILE_STARTED:
        assert banned not in message, (banned, message)
    # The one command given is the copy out (into /backups), which changes nothing in /data.
    commands = message.split("--entrypoint sh accession -c ")[1:]
    commands = [c for c in commands if not c.startswith("'ls /backups'")]  # and the listing
    copy = f"/backups/catalog-before-restore-{aside.name.rsplit('-', 1)[1]}"
    assert commands and all(
        c.startswith(f"'mkdir -m 700 {copy} && cp -a /data/{aside.name}/. {copy}/'")
        for c in commands
    )
    assert aside.name in message
    assert "did not finish" in message and "Do not delete" in message
    # The journal's way out is said once, by the journal's own line, and pointed to here.
    assert "restore --status" in message and "The way out is" not in message


@pytest.mark.parametrize("point", ["swapped", "aside"])
def test_with_the_journal_started_the_advice_is_only_the_journals_way_out(
    archive: Path,
    scratch: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    caplog: pytest.LogCaptureFixture,
    point: str,
) -> None:
    """The review's case: a restore killed at "aside" (the originals moved aside, nothing placed)
    or after the swap. Doctor and start-up must not say "keep the restored catalog" (it is not
    there, and starting gives 77), offer to delete the originals, or "go back" by hand (the
    journal would still say started), and doctor must not suggest `migrate` (an empty catalog
    inside the part-restored one)."""
    if point == "swapped":
        aside, _ = _crash_after_the_swap(archive, scratch, monkeypatch, journal_started=True)
    else:  # a kill at "aside": what the swap leaves, made by hand (a raise there rolls back)
        _previous_catalog(archive, scratch)
        aside = scratch.data_dir / ".restore-previous-0123456789ab"
        aside.mkdir(mode=0o700)
        for name in os.listdir(scratch.data_dir / "db"):
            os.replace(scratch.data_dir / "db" / name, aside / name)
        os.replace(scratch.data_dir / "images", aside / "images")
        journal.mark_started(
            scratch.data_dir, op="op-cut", archive=str(archive), archive_sha256=None,
            aside=aside.name,
        )  # fmt: skip
    code, checks = _doctor_checks(scratch, monkeypatch, capsys)
    assert code == 1
    (leftover,) = checks["restore_leftover"]
    assert leftover["status"] == "fail"
    _assert_only_the_journal_way_out(leftover["message"], aside)
    (journal_check,) = checks["restore_journal"]
    assert journal_check["status"] == "fail" and "did not finish" in journal_check["message"]
    assert all("migrate" not in c["message"] for cs in checks.values() for c in cs)
    if point == "aside":
        assert not scratch.database_path.exists()  # doctor made no empty catalog
    # Start-up gives the same advice (the server itself refuses before it gets there).
    caplog.set_level(logging.WARNING)
    app = create_app(scratch, web_dir=scratch.data_dir / "no-web")
    with TestClient(app, base_url="http://localhost:8080"):
        pass
    (warning,) = [
        r.getMessage()
        for r in caplog.records
        if r.name == "accession.main" and aside.name in r.getMessage()
    ]
    _assert_only_the_journal_way_out(warning, aside)
    assert aside.is_dir()


def test_a_full_leftover_with_no_catalog_in_place_is_only_put_back(
    archive: Path, scratch: Settings, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """No journal (a version before it), the originals aside and no database in place: "keep the
    catalog in place" would delete the only catalog there is; only putting it back is offered."""
    aside, _ = _crash_after_the_swap(archive, scratch, monkeypatch)
    for path in (scratch.data_dir / "db").iterdir():
        path.unlink()
    _, check = _doctor_message(scratch, monkeypatch, capsys)
    message = check["message"]
    assert "rm -rf" not in message and "now sees" not in message
    assert "no catalog in db/" in message
    done = _run_in_data(_container_script(message), scratch.data_dir)
    assert done.returncode == 0, done.stderr
    assert scratch.database_path.is_file() and not aside.exists()


def test_a_full_leftover_without_a_journal_describes_what_is_there(
    archive: Path, scratch: Settings, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    aside, _ = _crash_after_the_swap(archive, scratch, monkeypatch)
    _, check = _doctor_message(scratch, monkeypatch, capsys)
    message = check["message"]
    assert "now sees" not in message and "did not finish" not in message
    assert "no restore is recorded" in message
    assert "Keep the catalog in place" in message and f"rm -rf {aside.name}" in message


def test_a_signal_while_the_run_directory_is_made_leaves_nothing_behind(
    archive: Path, scratch: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Between making ``.restore-new-*`` and renaming it, a signal (or any error) removes it."""
    real_flock = fcntl.flock

    def interrupted(fd: int, op: int) -> None:
        building = [p for p in scratch.data_dir.iterdir() if p.name.startswith(".restore-new-")]
        if op == fcntl.LOCK_EX and building:  # the run directory's lock, before its rename
            raise restore_module.RestoreCancelled(signal.SIGINT)
        real_flock(fd, op)

    monkeypatch.setattr(restore_module.fcntl, "flock", interrupted)
    with pytest.raises(restore_module.RestoreCancelled):
        restore_archive(archive, scratch.data_dir)
    monkeypatch.undo()
    assert [p.name for p in scratch.data_dir.iterdir() if p.name.startswith(".restore")] == []


def test_a_stale_run_directory_still_being_made_is_reported_and_removed(
    scratch: Settings, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """What a SIGKILL between making it and renaming it leaves: reported like staging."""
    make_private_dirs(scratch.data_dir)
    stale = scratch.data_dir / ".restore-new-0123456789ab"
    stale.mkdir(mode=0o700)
    (stale / ".lock").write_bytes(b"")
    old = time.time() - 48 * 3600
    os.utime(stale, (old, old))
    assert [p.path.name for p in find_restore_leftovers(scratch.data_dir)] == [stale.name]
    _, check = _doctor_message(scratch, monkeypatch, capsys)
    assert check["status"] == "warn"
    assert _run_in_data(_container_script(check["message"]), scratch.data_dir).returncode == 0
    assert not stale.exists()


def test_startup_warns_about_every_restore_leftover(
    archive: Path,
    scratch: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    aside, _ = _crash_after_the_swap(archive, scratch, monkeypatch)
    staging = scratch.data_dir / ".restore-0123456789ab"
    staging.mkdir(mode=0o700)  # even a fresh one: nothing can be restoring while an app starts
    caplog.set_level(logging.WARNING)
    app = create_app(scratch, web_dir=scratch.data_dir / "no-web")
    with TestClient(app, base_url="http://localhost:8080"):
        pass
    messages = [r.getMessage() for r in caplog.records if r.name == "accession.main"]
    assert any(
        str(aside) in m and "interrupted restore" in m and "Stop the app" in m for m in messages
    )
    assert any(str(staging) in m for m in messages)
    assert aside.is_dir() and staging.is_dir()  # never deleted automatically


# R3-05: a live copy is never reported as a leftover; cheap refusals come before any copy


def _hold(run_dir: Path) -> int:
    fd = os.open(run_dir / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


def test_a_run_directory_whose_lock_is_held_is_not_reported(
    scratch: Settings, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    make_private_dirs(scratch.data_dir)
    live = scratch.data_dir / ".restore-0123456789ab"
    dead = scratch.data_dir / ".restore-ba9876543210"
    for path in (live, dead):
        path.mkdir(mode=0o700)
        (path / "archive.zip").write_bytes(b"x")
    old = time.time() - 48 * 3600
    for path in (live, dead):
        os.utime(path, (old, old))
    fd = _hold(live)
    try:
        names = [leftover.path.name for leftover in find_restore_leftovers(scratch.data_dir)]
        assert names == [dead.name]  # start-up's view: grace 0, only the unheld one
        _, checks = _doctor(scratch, monkeypatch, capsys)
        assert [live.name in c["message"] for c in checks] == [False]
        assert dead.name in checks[0]["message"]
    finally:
        os.close(fd)
    names = [leftover.path.name for leftover in find_restore_leftovers(scratch.data_dir)]
    assert names == [live.name, dead.name]  # released: now it is one


def test_a_running_restore_is_not_reported_by_start_up_or_doctor_and_its_dir_is_removed(
    archive: Path, scratch: Settings, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    inside = threading.Event()
    release = threading.Event()
    real_check = restore_module._check_copy

    def slow_check(*args: Any, **kwargs: Any) -> Any:
        inside.set()
        assert release.wait(30)
        return real_check(*args, **kwargs)

    monkeypatch.setattr(restore_module, "_check_copy", slow_check)
    outcome: list[BaseException] = []

    def run() -> None:
        try:
            restore_archive(archive, scratch.data_dir)
        except BaseException as exc:
            outcome.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    try:
        assert inside.wait(30)
        (run_dir,) = [p for p in scratch.data_dir.iterdir() if p.name.startswith(".restore-")]
        assert (run_dir / "archive.zip").is_file()  # the copy exists: this is a live run
        os.utime(run_dir, (time.time() - 99 * 3600,) * 2)  # even one that looks ancient
        assert find_restore_leftovers(scratch.data_dir) == []
        _, checks = _doctor(scratch, monkeypatch, capsys)
        assert checks == []
    finally:
        release.set()
        thread.join(60)
    assert outcome == []
    assert not [p for p in scratch.data_dir.iterdir() if p.name.startswith(".restore")]


def test_a_non_force_restore_over_a_catalog_is_refused_before_any_copy(
    archive: Path, scratch: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _previous_catalog(archive, scratch)
    before = _listing(scratch.data_dir)
    names_before = sorted(p.name for p in scratch.data_dir.rglob("*"))

    def never(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the archive must not be copied")

    monkeypatch.setattr(restore_module, "_copy_archive", never)
    monkeypatch.setattr(restore_module, "_run_dir", never)
    with pytest.raises(RestoreError, match="already holds a catalog") as err:
        restore_archive(archive, scratch.data_dir)
    assert "Nothing was copied" in str(err.value)
    assert _listing(scratch.data_dir) == before
    assert sorted(p.name for p in scratch.data_dir.rglob("*")) == names_before


def test_a_running_app_is_refused_before_any_copy(
    archive: Path, scratch: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    app_lock = InstanceLock(scratch.data_dir)
    app_lock.acquire_shared()

    def never(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the archive must not be copied")

    monkeypatch.setattr(restore_module, "_copy_archive", never)
    try:
        with pytest.raises(CatalogInUse, match="another Accession server or a restore"):
            restore_archive(archive, scratch.data_dir)
    finally:
        app_lock.release()
    assert _written(scratch.data_dir) == []


def test_verify_only_takes_no_instance_lock(archive: Path, scratch: Settings) -> None:
    app_lock = InstanceLock(scratch.data_dir)
    app_lock.acquire_shared()  # an app is running
    try:
        manifest, _ = check_archive(archive, scratch.data_dir)
    finally:
        app_lock.release()
    assert manifest["files"]
    assert not [p for p in scratch.data_dir.iterdir() if p.name.startswith(".restore")]


def test_a_restore_keeps_this_machines_https_certificate(
    archive: Path, rich: RichCatalog, settings: Settings, client: TestClient, db: Database
) -> None:
    """ADR-0014: a restore never touches $DATA_DIR/tls, so phones that accepted this server's
    certificate are not warned again; a restored instance makes its own on first start."""
    before = ensure_certificate(settings.data_dir, ())
    pair = (before.cert_path.read_bytes(), before.key_path.read_bytes())
    client.app.state.instance_lock.release()  # type: ignore[attr-defined]
    db.dispose()
    restore_archive(archive, settings.data_dir, force=True)
    assert (before.cert_path.read_bytes(), before.key_path.read_bytes()) == pair
    after = ensure_certificate(settings.data_dir, ())
    assert not after.generated and after.fingerprint_sha256 == before.fingerprint_sha256


def test_a_clean_restore_brings_no_certificate(archive: Path, scratch: Settings) -> None:
    restore_archive(archive, scratch.data_dir)
    assert not (scratch.data_dir / "tls").exists()
