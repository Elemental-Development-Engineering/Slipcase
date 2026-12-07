"""M8-03 restore drill (plan §13.4 step 6, ADR-0007 §5, api-contract §15.4 and B9).

A full archive restored into a clean instance gives back the catalog, holdings, activity, photos,
accounts and audit trail (spec scenario 13), verified before anything is touched, with the search
index rebuilt and every image checked. Sessions do not come back; agent tokens come back as
identities that must be rotated before they authenticate.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import zipfile
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from slipcase.admin.cli import main as admin_main
from slipcase.catalog_lock import CatalogInUse
from slipcase.config import Settings
from slipcase.db.engine import create_db_engine
from slipcase.db.migrations import head_revision
from slipcase.db.session import Database
from slipcase.domain.clock import utc_now
from slipcase.main import create_app
from slipcase.services.portability import restore as restore_module
from slipcase.services.portability.archive import (
    create_backup,
    instance_id,
    list_archives,
    read_instance_id,
    verify_archive,
)
from slipcase.services.portability.export import EXPORT_TABLES
from slipcase.services.portability.gate import MaintenanceGate
from slipcase.services.portability.journal import EXIT_RESTORE_REFUSED
from slipcase.services.portability.restore import (
    RestoreError,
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
        assert (scratch.images_dir / key).is_dir()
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
    active = next(t for t in tokens if t["status"] == "NEEDS_ROTATION")
    rotated = c.post(f"/api/v1/agent-tokens/{active['id']}/rotate", headers=csrf_headers(csrf))
    assert rotated.status_code == 200, rotated.text
    assert rotated.json()["agent_token"]["status"] == "ACTIVE"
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


def test_force_restore_replaces_newer_data_and_preserves_ai_staging(
    archive: Path, rich: RichCatalog, settings: Settings, client: TestClient, db: Database
) -> None:
    assert client.post("/api/v1/catalog-entries", json=new_entry("After")).status_code == 201
    with db.read() as s:
        after = s.execute(text("SELECT count(*) FROM works")).scalar_one()
    # Release the embedded server before the offline restore.
    client.app.state.catalog_lock.release()  # type: ignore[attr-defined]
    db.dispose()
    report = restore_archive(archive, settings.data_dir, force=True)
    assert report.counts["works"] == after - 1
    assert rich.staging_file.exists()
    assert rich.secret_file.read_text(encoding="utf-8") == "do-not-back-me-up"  # untouched


def test_refuses_while_an_app_uses_the_data_dir(
    archive: Path, settings: Settings, client: TestClient
) -> None:
    with pytest.raises(CatalogInUse, match="another Slipcase server or a restore"):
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
    assert admin_main(["restore", str(newer), "--verify-only", "--json"]) == EXIT_RESTORE_REFUSED
    assert json.loads(capsys.readouterr().out)["code"] == "schema_unknown"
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
    assert not (scratch.data_dir / "current").exists()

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
    assert "slipcase-admin hosts add NAME" in line


def test_cli_restore_without_other_addresses_still_says_how_to_add_this_hosts_names(
    archive: Path, scratch: Settings, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setenv("DATA_DIR", str(scratch.data_dir))
    assert admin_main(["restore", str(archive)]) == 0
    (line,) = [x for x in capsys.readouterr().out.splitlines() if "other addresses" in x]
    assert "none" in line and "slipcase-admin hosts add NAME" in line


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
        name = f"slipcase-backup-20200101T000000Z-{manifest['archive_id'][:8]}.zip"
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
    assert copy != archive and copy.parent.parent == scratch.data_dir / "catalogs"
    assert copy.parent.name.startswith(".staging-") and copy.name == "archive.zip"
    assert not [p for p in scratch.data_dir.iterdir() if p.name.startswith(".restore")]


def test_a_restore_keeps_this_machines_https_certificate(
    archive: Path, rich: RichCatalog, settings: Settings, client: TestClient, db: Database
) -> None:
    """An existing operator key outside the catalog generation survives restore."""
    tls = settings.data_dir / "tls"
    tls.mkdir()
    key = tls / "key.pem"
    key.write_bytes(b"existing-key")
    client.app.state.catalog_lock.release()  # type: ignore[attr-defined]
    db.dispose()
    restore_archive(archive, settings.data_dir, force=True)
    assert key.read_bytes() == b"existing-key"


def test_a_clean_restore_brings_no_certificate(archive: Path, scratch: Settings) -> None:
    restore_archive(archive, scratch.data_dir)
    assert not (scratch.data_dir / "tls").exists()


def test_declared_missing_image_is_recorded_as_a_restore_warning(
    rich: RichCatalog, settings: Settings, scratch: Settings
) -> None:
    from slipcase.services.portability.journal import read_record

    next((settings.images_dir / "originals").rglob("*.*")).unlink()
    made = create_backup(
        settings,
        gate=MaintenanceGate(settings.data_dir),
        retention=7,
        trigger="manual",
        created_by="user:ada",
    )
    report = restore_archive(made.path, scratch.data_dir)
    assert report.image_problems == made.problems
    assert report.warnings and "missing" in report.warnings[0]
    assert read_record(scratch.data_dir).metadata["warnings"] == list(report.warnings)
