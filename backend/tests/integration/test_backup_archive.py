"""M8-02 full backup archive and schedule (plan §13.4, ADR-0007, api-contract §15.1).

Verify lines: no dangling images in a backup; retention prunes only old generations. Also: the
manifest, secrets exclusion, the maintenance gate, the job, the REST routes, the schedule and
the CLI.
"""

from __future__ import annotations

import errno
import fcntl
import json
import os
import sqlite3
import threading
import time
import zipfile
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from slipcase.admin.cli import main as admin_main
from slipcase.config import Settings
from slipcase.db.migrations import head_revision
from slipcase.db.session import Database
from slipcase.domain.clock import parse_timestamp, utc_now
from slipcase.images.store import ImageStore
from slipcase.jobs import JobState
from slipcase.security.actor import Role
from slipcase.services.portability import archive as archive_mod
from slipcase.services.portability.archive import (
    REDACTED_SECRET,
    ArchiveError,
    create_backup,
    image_references,
    instance_id,
    list_archives,
    prune_archives,
    read_manifest,
    verify_archive,
)
from slipcase.services.portability.backups import DISK_FULL_ERROR, schedule_due_backup
from slipcase.services.portability.gate import MaintenanceGate
from tests.catalog_support import new_entry
from tests.conftest import SeededUser, SetActor
from tests.factory import insert_user, make_settings, user_actor
from tests.portability_support import RichCatalog, build_rich_catalog

BACKUPS = "/api/v1/admin/backups"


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
        trigger=kwargs.pop("trigger", "manual"),
        created_by="user:ada",
        **kwargs,
    )


def _snapshot_from(archive: Path, tmp_path: Path) -> Path:
    out = tmp_path / "from-archive.sqlite3"
    with zipfile.ZipFile(archive) as z:
        out.write_bytes(z.read("db/catalog.sqlite3"))
    return out


def test_archive_holds_db_every_referenced_image_manifest_and_export(
    rich: RichCatalog, settings: Settings, tmp_path: Path
) -> None:
    result = _backup(settings)
    assert result.path.parent == settings.backup_dir == settings.backup_destination() or (
        result.path.parent == settings.data_dir / "backups"
    )
    assert archive_mod.NAME_PATTERN.fullmatch(result.name)
    assert result.path.stat().st_mode & 0o777 == 0o600
    manifest = verify_archive(result.path)
    assert manifest["format"] == "slipcase-backup" and manifest["format_version"] == 1
    assert manifest["schema_revision"] == head_revision() and manifest["app_version"]
    assert manifest["created_at"].endswith("Z") and manifest["trigger"] == "manual"
    assert manifest["counts"]["works"] > 0 and manifest["counts"]["images"] == 2
    names = set(zipfile.ZipFile(result.path).namelist())
    assert {"manifest.json", "db/catalog.sqlite3", "export/catalog.json"} <= names
    assert "export/csv/works.csv" in names and "export/csv/manifest.json" in names
    for entry in manifest["files"]:
        assert len(entry["sha256"]) == 64 and entry["size"] >= 0
    # Verify: no dangling images. Every file the archived DB references is in the archive.
    snap = _snapshot_from(result.path, tmp_path)
    conn = sqlite3.connect(snap)
    try:
        refs = image_references(conn)
    finally:
        conn.close()
    assert len(refs) == 4  # two originals + the first image's two variants
    for ref in refs:
        assert f"images/{ref.storage_key}" in names, ref.storage_key
    image_members = {n for n in names if n.startswith("images/")}
    assert image_members == {f"images/{r.storage_key}" for r in refs}
    assert manifest["problems"] == [] and result.problems == ()
    assert manifest["images"] == {
        "rows": 2,
        "files": 4,
        "bytes": sum(f["size"] for f in manifest["files"] if f["path"].startswith("images/")),
    }
    # the exported JSON is the same snapshot's
    doc = json.loads(zipfile.ZipFile(result.path).read("export/catalog.json"))
    assert doc["counts"]["works"] == manifest["counts"]["works"]


def test_secrets_staging_sessions_and_token_hashes_are_excluded(
    rich: RichCatalog, settings: Settings, db: Database, tmp_path: Path
) -> None:
    with db.write() as s:
        s.execute(
            text(
                "INSERT INTO idempotency_records (id, actor_kind, actor_id, operation, key_sha256, "
                "request_fingerprint, response_status, response_body, expires_at) VALUES "
                "('i1', 'user', 'u', 'POST /x', 'k', 'f', 201, '{}', '2099-01-01T00:00:00Z')"
            )
        )
    result = _backup(settings)
    z = zipfile.ZipFile(result.path)
    blob = b"".join(z.read(n) for n in z.namelist())
    assert b"do-not-back-me-up" not in blob and b"staged photo bytes" not in blob
    assert not [n for n in z.namelist() if "secrets" in n or "ai-staging" in n or "lock" in n]
    snap = _snapshot_from(result.path, tmp_path)
    conn = sqlite3.connect(snap)
    try:
        assert conn.execute("SELECT count(*) FROM user_sessions").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM idempotency_records").fetchone()[0] == 0
        hashes = {r[0] for r in conn.execute("SELECT secret_sha256 FROM agent_tokens")}
        assert hashes == {REDACTED_SECRET}
        assert conn.execute("SELECT count(*) FROM users").fetchone()[0] > 0
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        conn.close()
    assert rich.session_hash.encode() not in blob
    # the live database is untouched
    with db.read() as s:
        assert s.execute(text("SELECT count(*) FROM user_sessions")).scalar_one() == 1
        live = s.execute(text("SELECT secret_sha256 FROM agent_tokens")).scalars().all()
        assert REDACTED_SECRET not in live
    # no temp files left behind
    assert not list((settings.data_dir / "tmp").iterdir())
    assert [p.name for p in result.path.parent.iterdir()] == [result.name]


def test_a_missing_image_is_reported_not_silently_dropped(
    rich: RichCatalog, settings: Settings, db: Database
) -> None:
    with db.read() as s:
        key = s.execute(
            text("SELECT storage_key FROM images WHERE id = :i"), {"i": rich.image_ids[1]}
        ).scalar_one()
    ImageStore.for_settings(settings).path(key).unlink()
    result = _backup(settings)
    assert result.problems == ({"storage_key": key, "problem": "missing"},)
    manifest = verify_archive(result.path)
    assert manifest["problems"] == [{"storage_key": key, "problem": "missing"}]


def test_verify_rejects_tampered_archives(
    rich: RichCatalog, settings: Settings, tmp_path: Path
) -> None:
    result = _backup(settings)
    good = zipfile.ZipFile(result.path)
    manifest = json.loads(good.read("manifest.json"))

    def rewrite(name: str, members: dict[str, bytes]) -> Path:
        path = tmp_path / name
        with zipfile.ZipFile(path, "w") as z:
            for member, data in members.items():
                z.writestr(member, data)
        return path

    members = {n: good.read(n) for n in good.namelist()}
    changed = dict(members)
    changed["export/catalog.json"] = b"{}"
    with pytest.raises(ArchiveError, match="size mismatch"):
        verify_archive(rewrite("changed.zip", changed))
    extra = dict(members)
    extra["images/../../etc/passwd"] = b"x"
    with pytest.raises(ArchiveError, match="differ"):
        verify_archive(rewrite("extra.zip", extra))
    evil = dict(members)
    bad_manifest = {
        **manifest,
        "files": [*manifest["files"], {"path": "../x", "sha256": "0" * 64, "size": 1}],
    }
    evil["manifest.json"] = json.dumps(bad_manifest).encode()
    with pytest.raises(ArchiveError, match="not allowed"):
        verify_archive(rewrite("evil.zip", evil))
    future = dict(members)
    future["manifest.json"] = json.dumps({**manifest, "format_version": 99}).encode()
    with pytest.raises(ArchiveError, match="format version"):
        verify_archive(rewrite("future.zip", future))
    (tmp_path / "junk.zip").write_bytes(b"not a zip")
    with pytest.raises(ArchiveError):
        verify_archive(tmp_path / "junk.zip")


def test_retention_prunes_only_old_generations(rich: RichCatalog, settings: Settings) -> None:
    dest = settings.backup_destination()
    dest.mkdir(parents=True, exist_ok=True)
    made = []
    for offset in range(4):
        moment = utc_now() - timedelta(days=4 - offset)
        made.append(_backup(settings, retention=100, now=lambda m=moment: m).name)
    # Files that are not this app's generations, including look-alikes.
    foreign = {
        "pre-migration-0004-20260101T000000Z.sqlite3": b"snapshot",
        "notes.txt": b"mine",
        "slipcase-backup-20200101T000000Z-deadbeef.zip": b"not really a zip",
        "slipcase-backup-old.zip": b"other naming",
        "my-slipcase-backup-20200101T000000Z-cafebabe.zip": b"prefixed",
    }
    for name, data in foreign.items():
        (dest / name).write_bytes(data)
    stale_partial = dest / ".slipcase-backup-20200101T000000Z-0badf00d.zip.partial-ab12"
    stale_partial.write_bytes(b"crashed")
    old = (utc_now() - timedelta(days=3)).timestamp()
    os.utime(stale_partial, (old, old))
    fresh_partial = dest / ".slipcase-backup-20990101T000000Z-0badf00d.zip.partial-cd34"
    fresh_partial.write_bytes(b"in progress elsewhere")

    result = prune_archives(dest, keep=2, instance=instance_id(settings.data_dir))
    assert set(result.removed) == set(made[:2])
    assert result.skipped == ("slipcase-backup-20200101T000000Z-deadbeef.zip",)
    left = {p.name for p in dest.iterdir()}
    assert left == set(made[2:]) | set(foreign) | {fresh_partial.name}
    # the next backup prunes to the configured retention as its last step
    newest = _backup(settings, retention=2)
    assert newest.pruned == (made[2],)
    assert {a.name for a in list_archives(dest)} == {made[3], newest.name} | {
        "slipcase-backup-20200101T000000Z-deadbeef.zip"
    }
    with pytest.raises(ValueError):
        prune_archives(dest, keep=0, instance=instance_id(settings.data_dir))


def test_the_archive_just_written_is_never_pruned_even_beside_a_future_dated_one(
    rich: RichCatalog, settings: Settings
) -> None:
    future = _backup(settings, retention=100, now=lambda: utc_now() + timedelta(days=3650))
    older = _backup(settings, retention=100, now=lambda: utc_now() - timedelta(days=1))
    newest = _backup(settings, retention=1)  # sorts before the future-dated name
    assert newest.name not in newest.pruned and newest.path.is_file()
    assert set(newest.pruned) == {future.name, older.name}
    assert [a.name for a in list_archives(settings.backup_destination())] == [newest.name]


def test_falls_back_to_data_dir_backups_and_warns(
    client: TestClient, set_actor: SetActor, admin: SeededUser, tmp_path: Path, db: Database
) -> None:
    settings = make_settings(tmp_path, backup_dir=tmp_path / "not-mounted")
    result = _backup(settings)
    assert result.path.parent == settings.data_dir / "backups"
    assert result.shares_data_disk


# --------------------------------------------------------------------------- unreadable (R1A-05)


def _with_method(source: Path, target: Path, members: set[str] | None, method: int) -> Path:
    """Copy of the zip at ``source`` whose ``members`` (all if ``None``) claim compression
    ``method`` in both the local and the central headers."""
    data = bytearray(source.read_bytes())
    with zipfile.ZipFile(source) as z:
        infos = {i.filename: i for i in z.infolist()}
        start = z.start_dir  # type: ignore[attr-defined]
    for name, info in infos.items():
        if members is None or name in members:
            data[info.header_offset + 8 : info.header_offset + 10] = method.to_bytes(2, "little")
    pos = start
    while data[pos : pos + 4] == b"PK\x01\x02":
        n, m, k = (int.from_bytes(data[pos + o : pos + o + 2], "little") for o in (28, 30, 32))
        name = data[pos + 46 : pos + 46 + n].decode()
        if members is None or name in members:
            data[pos + 10 : pos + 12] = method.to_bytes(2, "little")
        pos += 46 + n + m + k
    target.write_bytes(bytes(data))
    return target


def test_an_unreadable_archive_named_file_is_skipped_and_pruning_still_runs(
    app: FastAPI,
    client: TestClient,
    rich: RichCatalog,
    settings: Settings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    dest = settings.backup_destination()
    dest.mkdir(parents=True, exist_ok=True)
    made = [
        _backup(settings, retention=100, now=lambda m=utc_now() - timedelta(days=5 - i): m).name
        for i in range(3)
    ]
    planted = _with_method(
        dest / made[0], dest / "slipcase-backup-20200101T000000Z-0badc0de.zip", None, 99
    )
    planted_bytes = planted.read_bytes()

    # the job: one attempt, one new archive, and the planted file is skipped
    assert client.post(BACKUPS).status_code == 202
    (job,) = [j for j in app.state.jobs.drain() if j.type == "BACKUP_CREATE"]
    assert job.state is JobState.SUCCEEDED and job.attempts == 1, job.last_error
    assert len([a for a in list_archives(dest) if a.name not in made]) == 2  # + the planted one
    assert planted.read_bytes() == planted_bytes
    assert any(
        "skipping" in r.getMessage() and planted.name in r.getMessage() for r in caplog.records
    )

    # other generations are pruned as usual
    newest = _backup(settings, retention=2)
    assert newest.warnings == ()
    left = {a.name for a in list_archives(dest)}
    assert planted.name in left and newest.name in left and len(left) == 3


def test_a_prune_failure_is_a_warning_and_never_rewrites_the_archive(
    app: FastAPI,
    client: TestClient,
    rich: RichCatalog,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise PermissionError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(archive_mod, "prune_archives", broken)
    assert client.post(BACKUPS).status_code == 202
    (job,) = [j for j in app.state.jobs.drain() if j.type == "BACKUP_CREATE"]
    assert job.state is JobState.SUCCEEDED and job.attempts == 1
    assert job.result is not None
    assert job.result["warnings"] == [
        "retention pruning failed: PermissionError: [Errno 13] Permission denied"
    ]
    assert len(list_archives(settings.backup_destination())) == 1
    codes = [w["code"] for w in client.get(BACKUPS).json()["warnings"]]
    assert "BACKUP_PRUNE_FAILED" in codes


def test_verify_and_restore_refuse_unreadable_archives_cleanly(
    rich: RichCatalog,
    settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    good = _backup(settings).path
    whole = _with_method(good, tmp_path / "method99.zip", None, 99)
    member = _with_method(good, tmp_path / "db-method99.zip", {"db/catalog.sqlite3"}, 99)
    for bad in (whole, member):
        with pytest.raises(ArchiveError):
            verify_archive(bad)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "restore-target"))
    for bad in (whole, member):
        for argv in (["restore", str(bad), "--verify-only"], ["restore", str(bad)]):
            assert admin_main(argv) == 76, argv  # refused, nothing changed
            err = capsys.readouterr().err
            assert "verification failed" in err and "Traceback" not in err, err
    assert not (tmp_path / "restore-target" / "db").exists()


# --------------------------------------------------------------------------- work files (R1A-04)


def _partials(destination: Path) -> list[Path]:
    return [p for p in destination.iterdir() if ".partial-" in p.name]


def _work_dirs(settings: Settings) -> list[Path]:
    root = settings.data_dir / "tmp"
    return [p for p in root.iterdir() if p.name.startswith("backup-")] if root.is_dir() else []


def test_the_partial_archive_is_0600_from_the_moment_it_exists(
    rich: RichCatalog, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_add = archive_mod._add_file
    modes: list[int] = []

    def watching(archive: Any, source: Path, name: str, *, compress: bool) -> Any:
        (partial,) = _partials(settings.backup_destination())
        modes.append(partial.stat().st_mode & 0o777)
        return real_add(archive, source, name, compress=compress)

    old_umask = os.umask(0o022)  # the old code created the partial 0644 under this umask
    try:
        monkeypatch.setattr(archive_mod, "_add_file", watching)
        result = _backup(settings)
    finally:
        os.umask(old_umask)
    assert modes and set(modes) == {0o600}
    assert result.path.stat().st_mode & 0o777 == 0o600
    assert _work_dirs(settings) == []

    def failing(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError(errno.EIO, "injected write failure")

    monkeypatch.setattr(archive_mod, "_add_file", failing)
    with pytest.raises(OSError, match="injected"):
        _backup(settings)
    assert _partials(settings.backup_destination()) == []  # nothing left on a normal failure
    assert _work_dirs(settings) == []


def _work_dir(settings: Settings, name: str, *, lock: bool, age_seconds: float) -> Path:
    path = settings.data_dir / "tmp" / name
    (path / "images").mkdir(parents=True, mode=0o700)
    (path / "catalog.sqlite3").write_bytes(b"left over")
    if lock:
        (path / ".lock").touch(mode=0o600)
    then = utc_now().timestamp() - age_seconds
    os.utime(path, (then, then))
    return path


def test_stale_work_dirs_are_swept_and_live_ones_kept(
    rich: RichCatalog, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    crashed = _work_dir(settings, "backup-00000001-aaaaaaaa", lock=True, age_seconds=3600)
    lockless = _work_dir(settings, "backup-00000002-bbbbbbbb", lock=False, age_seconds=3600)
    starting = _work_dir(settings, "backup-00000003-cccccccc", lock=False, age_seconds=1)
    held = _work_dir(settings, "backup-00000004-dddddddd", lock=True, age_seconds=3600)
    other = settings.data_dir / "tmp" / "not-a-backup"
    other.mkdir()
    fd = os.open(held / ".lock", os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX)  # as a backup in another process holds it
    try:
        assert set(archive_mod.sweep_work_dirs(settings.data_dir)) == {crashed.name, lockless.name}
        assert starting.is_dir() and held.is_dir() and other.is_dir()

        # A running backup's own work dir is never swept, however old it looks.
        real_add = archive_mod._add_file
        swept: list[tuple[str, ...]] = []

        def sweeping(archive: Any, source: Path, name: str, *, compress: bool) -> Any:
            if not swept:
                (mine,) = [p for p in _work_dirs(settings) if p not in (starting, held)]
                then = utc_now().timestamp() - 3600
                os.utime(mine, (then, then))
                swept.append(archive_mod.sweep_work_dirs(settings.data_dir))
                assert mine.is_dir()
            return real_add(archive, source, name, compress=compress)

        monkeypatch.setattr(archive_mod, "_add_file", sweeping)
        _backup(settings)
        assert swept == [()]
    finally:
        os.close(fd)
    assert held.is_dir()
    # once its holder is gone, the next backup's prune step sweeps it
    monkeypatch.setattr(archive_mod, "_add_file", real_add)
    _backup(settings)
    assert not held.exists() and starting.is_dir()


def test_startup_sweeps_a_crashed_backups_work_dir(app: FastAPI, settings: Settings) -> None:
    crashed = _work_dir(settings, "backup-00000005-eeeeeeee", lock=True, age_seconds=3600)
    with TestClient(app, base_url="http://localhost:8080"):
        assert not crashed.exists()


# --------------------------------------------------------------------------- gate


def test_writes_get_503_while_the_gate_is_held_and_reads_continue(
    app: FastAPI, client: TestClient, set_actor: SetActor, admin: SeededUser, settings: Settings
) -> None:
    set_actor(admin.actor)
    gate: MaintenanceGate = app.state.maintenance_gate
    with gate.hold(timeout=1):
        r = client.post("/api/v1/catalog-entries", json=new_entry())
        assert r.status_code == 503, r.text
        assert r.json()["error"]["code"] == "MAINTENANCE_IN_PROGRESS"
        assert r.headers["Retry-After"] == "10"
        assert r.json()["error"]["details"] == {"retry_after_seconds": 10}
        # a dry run writes nothing and still answers; reads are unaffected
        dry = client.post("/api/v1/catalog-entries", json=new_entry(), params={"dry_run": "true"})
        assert dry.status_code == 200, dry.text
        assert client.get("/api/v1/works").status_code == 200
        status = client.get(BACKUPS).json()
        assert status["maintenance_in_progress"] is True
    assert client.post("/api/v1/catalog-entries", json=new_entry()).status_code == 201


# --------------------------------------------------------------------------- REST and the job


def test_post_queues_one_backup_job_and_get_reports_it(
    app: FastAPI, client: TestClient, rich: RichCatalog, settings: Settings
) -> None:
    status = client.get(BACKUPS).json()
    assert status["last_success"] is None and status["archives"] == []
    assert status["schedule"] == "daily" and status["retention"] == 7
    r = client.post(BACKUPS, headers={"Idempotency-Key": "backup-1"})
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["created"] is True and body["plan"] is None
    assert body["job"]["type"] == "BACKUP_CREATE" and body["job"]["state"] == "PENDING"
    assert r.headers["Location"] == f"/api/v1/jobs/{body['job']['id']}"
    again = client.post(BACKUPS)
    assert again.status_code == 202 and again.json()["created"] is False
    assert again.json()["job"]["id"] == body["job"]["id"]
    replay = client.post(BACKUPS, headers={"Idempotency-Key": "backup-1"})
    assert replay.headers.get("Idempotent-Replayed") == "true"
    assert client.get(BACKUPS).json()["active"]["job_id"] == body["job"]["id"]

    done = [j for j in app.state.jobs.drain() if j.type == "BACKUP_CREATE"]
    assert [j.state for j in done] == [JobState.SUCCEEDED]
    result = done[0].result
    assert result is not None and result["image_files"] >= 4 and result["problems"] == []
    status = client.get(BACKUPS).json()
    assert status["active"] is None and status["last_failure"] is None
    last = status["last_success"]
    assert last["job_id"] == body["job"]["id"] and last["trigger"] == "manual"
    assert last["requested_by"] == "user:ada" and last["result"]["name"] == result["name"]
    assert [a["name"] for a in status["archives"]] == [result["name"]]
    assert status["next_due_at"] is not None
    job = client.get(f"/api/v1/jobs/{body['job']['id']}").json()
    assert job["state"] == "SUCCEEDED"


def test_dry_run_reports_the_plan_and_writes_nothing(
    client: TestClient, rich: RichCatalog, settings: Settings, db: Database
) -> None:
    before = {p for p in settings.data_dir.rglob("*")}
    r = client.post(BACKUPS, params={"dry_run": "true"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["dry_run"] is True and body["job"] is None
    plan = body["plan"]
    assert plan["image_files"] == 4 and plan["counts"]["works"] > 0
    assert plan["estimated_bytes"] >= plan["database_bytes"] > 0
    assert plan["retention"] == 7 and plan["would_prune"] == []
    with db.read() as s:
        assert (
            s.execute(text("SELECT count(*) FROM jobs WHERE type='BACKUP_CREATE'")).scalar_one()
            == 0
        )
    assert {p for p in settings.data_dir.rglob("*")} == before
    assert not settings.backup_destination().exists() or not list(
        settings.backup_destination().iterdir()
    )


def test_backup_routes_are_admin_only(
    client: TestClient, set_actor: SetActor, db: Database, admin: SeededUser
) -> None:
    editor = insert_user(db, "eve", Role.EDITOR)
    set_actor(user_actor(editor, "eve", Role.EDITOR))
    assert client.get(BACKUPS).status_code == 403
    assert client.post(BACKUPS).status_code == 403
    set_actor(None)
    assert client.get(BACKUPS).status_code == 401
    set_actor(admin.actor)
    r = client.post(BACKUPS, params={"dryrun": "true"})
    assert r.status_code == 422  # a typo never becomes a real backup


def test_a_backup_requested_by_a_demoted_admin_fails(
    app: FastAPI, client: TestClient, set_actor: SetActor, db: Database
) -> None:
    boss = insert_user(db, "boss", Role.ADMIN)
    set_actor(user_actor(boss, "boss", Role.ADMIN))
    assert client.post(BACKUPS).status_code == 202
    with db.write() as s:
        s.execute(text("UPDATE users SET role='editor' WHERE id=:u"), {"u": boss})
    (job,) = app.state.jobs.drain()
    assert job.state is JobState.FAILED and "actor_not_allowed" in (job.last_error or "")


def test_a_full_disk_fails_the_backup_as_disk_full_and_leaves_no_archive(
    app: FastAPI,
    client: TestClient,
    rich: RichCatalog,
    settings: Settings,
    db: Database,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    def full(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(archive_mod, "_add_file", full)
    assert client.post(BACKUPS).status_code == 202
    (job,) = [j for j in app.state.jobs.drain() if j.type == "BACKUP_CREATE"]
    assert job.state is JobState.PENDING and DISK_FULL_ERROR in (job.last_error or "")  # retried
    destination = settings.backup_destination()
    assert not destination.exists() or list(destination.iterdir()) == []
    with db.write() as s:
        s.execute(text("UPDATE jobs SET state='FAILED' WHERE id=:i"), {"i": job.id})
    (failed,) = [w for w in client.get(BACKUPS).json()["warnings"] if w["code"] == "BACKUP_FAILED"]
    assert failed["details"] == {"job_id": job.id, "reason": "disk_full"}
    # the CLI reports the same reason, and records it
    monkeypatch.setenv("DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("BACKUP_DIR", str(settings.backup_dir))
    assert admin_main(["backup"]) == 1
    assert "disk_full" in capsys.readouterr().err


def _sqlite_full(*_args: Any, **_kwargs: Any) -> Any:
    """A real ``SQLITE_FULL``, as the online backup API raises on a full volume."""
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("PRAGMA max_page_count=1")
        conn.execute("CREATE TABLE t (x)")  # needs a second page: database or disk is full
    finally:
        conn.close()
    raise AssertionError("expected SQLITE_FULL")


def test_sqlite_full_during_the_snapshot_is_disk_full_for_the_job_and_the_cli(
    app: FastAPI,
    client: TestClient,
    rich: RichCatalog,
    settings: Settings,
    db: Database,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    monkeypatch.setattr(archive_mod, "snapshot_database", _sqlite_full)
    assert client.post(BACKUPS).status_code == 202
    (job,) = [j for j in app.state.jobs.drain() if j.type == "BACKUP_CREATE"]
    assert job.state is JobState.PENDING and DISK_FULL_ERROR in (job.last_error or "")
    with db.read() as s:
        run_after = s.execute(text("SELECT run_after FROM jobs WHERE id=:i"), {"i": job.id})
        delay = parse_timestamp(run_after.scalar_one()) - utc_now()
    assert timedelta(minutes=55) < delay <= timedelta(hours=1)  # the disk_full backoff
    with db.write() as s:
        s.execute(text("UPDATE jobs SET state='CANCELLED' WHERE id=:i"), {"i": job.id})

    monkeypatch.setenv("DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("BACKUP_DIR", str(settings.backup_dir))
    assert admin_main(["backup"]) == 1
    err = capsys.readouterr().err
    assert "disk_full" in err and "Traceback" not in err
    with db.read() as s:
        recorded = s.execute(
            text("SELECT state, last_error FROM jobs WHERE actor_id='admin-cli'")
        ).one()
    assert recorded.state == "FAILED" and DISK_FULL_ERROR in recorded.last_error


# --------------------------------------------------------------------------- schedule


def test_schedule_queues_when_due_and_only_then(
    db: Database, settings: Settings, tmp_path: Path
) -> None:
    now = utc_now()
    first = schedule_due_backup(db, settings, now=now)
    assert first is not None and first.payload == {"trigger": "scheduled"}
    assert first.actor_label == "system:scheduler" and first.max_attempts == 3
    assert schedule_due_backup(db, settings, now=now + timedelta(hours=1)) is None  # active
    with db.write() as s:
        s.execute(text("UPDATE jobs SET state='SUCCEEDED' WHERE id=:i"), {"i": first.id})
    assert schedule_due_backup(db, settings, now=now + timedelta(hours=23)) is None
    second = schedule_due_backup(db, settings, now=now + timedelta(hours=24, minutes=1))
    assert second is not None and second.id != first.id
    off = make_settings(tmp_path, backup_schedule="off")
    assert schedule_due_backup(db, off, now=now + timedelta(days=30)) is None
    weekly = make_settings(tmp_path, backup_schedule="weekly")
    with db.write() as s:
        s.execute(text("UPDATE jobs SET state='SUCCEEDED'"))
    assert schedule_due_backup(db, weekly, now=now + timedelta(days=3)) is None


def test_worker_tick_runs_a_scheduled_backup(
    app: FastAPI, client: TestClient, rich: RichCatalog, settings: Settings
) -> None:
    queued = schedule_due_backup(app.state.db, settings)
    assert queued is not None
    assert schedule_due_backup(app.state.db, settings) is None  # one at a time
    (job,) = [j for j in app.state.jobs.drain() if j.type == "BACKUP_CREATE"]
    assert job.state is JobState.SUCCEEDED and job.result is not None
    assert client.get(BACKUPS).json()["last_success"]["trigger"] == "scheduled"


# --------------------------------------------------------------------------- CLI


def test_cli_backup_writes_an_archive_and_records_it(
    client: TestClient,
    rich: RichCatalog,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    monkeypatch.setenv("DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("BACKUP_DIR", str(settings.backup_dir))
    settings.backup_dir.mkdir(exist_ok=True)
    assert admin_main(["backup", "--dry-run", "--json"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["dry_run"] is True and plan["image_files"] == 4
    assert list_archives(settings.backup_dir) == []
    assert admin_main(["backup", "--json"]) == 0
    view = json.loads(capsys.readouterr().out)
    assert (settings.backup_dir / view["name"]).is_file()
    status = client.get(BACKUPS).json()
    assert status["last_success"]["trigger"] == "cli"
    assert status["last_success"]["requested_by"] == "system:admin-cli"


# R2-04: a bad instance-id


def _break_instance_id(settings: Settings, how: str) -> Path:
    """Corrupt ``$DATA_DIR/instance-id`` (``garbage``) or make it unreadable (``unreadable``)."""
    if how == "unreadable" and os.geteuid() == 0:
        pytest.skip("root reads a mode-000 file")
    path = settings.data_dir / "instance-id"
    path.write_text("this is not an instance id\n", encoding="ascii")
    if how == "unreadable":
        path.chmod(0o000)
    return path


@pytest.fixture
def restore_mode() -> Any:
    paths: list[Path] = []
    yield paths
    for p in paths:
        p.chmod(0o600)


BAD_IDS = pytest.mark.parametrize("how", ["garbage", "unreadable"])


@BAD_IDS
def test_a_bad_instance_id_never_blocks_a_backup_and_pauses_pruning(
    rich: RichCatalog, settings: Settings, restore_mode: list[Path], how: str
) -> None:
    restore_mode.append(_break_instance_id(settings, how))
    first = _backup(settings, retention=1)
    second = _backup(settings, retention=1)  # retention 1 would prune the first if ids matched
    for result in (first, second):
        assert result.path.is_file() and verify_archive(result.path)
        assert "instance_id" not in read_manifest(result.path)
        (warning,) = result.warnings
        assert "instance-id" in warning and "pruning skipped" in warning
        assert "delete it" in warning
    assert second.pruned == ()
    assert len(list_archives(settings.backup_destination())) == 2  # nothing was pruned


@BAD_IDS
def test_a_bad_instance_id_is_a_warning_on_the_rest_dry_run(
    client: TestClient, rich: RichCatalog, settings: Settings, restore_mode: list[Path], how: str
) -> None:
    restore_mode.append(_break_instance_id(settings, how))
    r = client.post(BACKUPS, params={"dry_run": "true"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["plan"]["would_prune"] == []
    (warning,) = body["warnings"]
    assert warning["code"] == "BACKUP_INSTANCE_ID" and "instance-id" in warning["message"]


@BAD_IDS
def test_a_bad_instance_id_is_a_warning_on_the_cli_dry_run_and_backup(
    client: TestClient,
    rich: RichCatalog,
    settings: Settings,
    restore_mode: list[Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    how: str,
) -> None:
    restore_mode.append(_break_instance_id(settings, how))
    monkeypatch.setenv("DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("BACKUP_DIR", str(settings.backup_dir))
    settings.backup_dir.mkdir(exist_ok=True)
    assert admin_main(["backup", "--dry-run", "--json"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["would_prune"] == [] and "instance-id" in plan["warnings"][0]
    assert admin_main(["backup", "--dry-run"]) == 0
    assert "warning:" in capsys.readouterr().out
    assert admin_main(["backup"]) == 0
    out = capsys.readouterr().out
    assert "backup written" in out and "retention pruning skipped" in out
    assert len(list_archives(settings.backup_dir)) == 1


@BAD_IDS
def test_the_scheduled_job_writes_the_archive_and_reports_the_warning(
    client: TestClient,
    rich: RichCatalog,
    settings: Settings,
    restore_mode: list[Path],
    app: FastAPI,
    how: str,
) -> None:
    restore_mode.append(_break_instance_id(settings, how))
    assert client.post(BACKUPS, headers={"Idempotency-Key": "bad-id"}).status_code == 202
    app.state.jobs.drain()
    status = client.get(BACKUPS).json()
    assert status["last_failure"] is None and len(status["archives"]) == 1
    assert [w["code"] for w in status["warnings"]].count("BACKUP_PRUNE_FAILED") == 1


@BAD_IDS
def test_doctor_names_the_bad_instance_id_file_and_the_fix(
    rich: RichCatalog,
    settings: Settings,
    restore_mode: list[Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    how: str,
) -> None:
    path = _break_instance_id(settings, how)
    restore_mode.append(path)
    monkeypatch.setenv("DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("BACKUP_DIR", str(settings.backup_dir))
    admin_main(["doctor"])
    line = next(ln for ln in capsys.readouterr().out.splitlines() if "instance_id" in ln)
    assert line.startswith("[WARN]") and str(path) in line
    assert "delete it" in line and "no other Slipcase instance shares" in line


def test_a_backup_waits_out_a_sweeper_probing_its_lock_file(
    rich: RichCatalog, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sweeper that opens the new work dir's lock file in the instant before the backup locks
    it holds the lock briefly; the backup must wait for it, not fail (M8 R2-07)."""
    real_open = os.open
    probed: list[float] = []
    sweeper_fds: list[int] = []

    def probing_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        fd = real_open(path, flags, *args, **kwargs)
        if Path(path).name == ".lock" and flags & os.O_EXCL and not probed:
            probe = real_open(path, os.O_RDWR)
            fcntl.flock(probe, fcntl.LOCK_EX)  # the sweeper has it ...
            sweeper_fds.append(probe)
            probed.append(time.monotonic())

            def release() -> None:
                os.close(probe)  # ... and lets go a moment later

            threading.Timer(0.3, release).start()
        return fd

    monkeypatch.setattr(os, "open", probing_open)
    result = _backup(settings)
    monkeypatch.setattr(os, "open", real_open)
    assert probed and result.path.is_file() and verify_archive(result.path)
    assert time.monotonic() - probed[0] >= 0.25  # it really waited for the sweeper


def test_the_https_certificate_and_private_key_are_never_archived(
    rich: RichCatalog, settings: Settings
) -> None:
    """ADR-0014: $DATA_DIR/tls is machine state, like secrets/: never in a backup or export."""
    tls = settings.data_dir / "tls"
    tls.mkdir()
    key_pem = b"private-key-marker"
    (tls / "key.pem").write_bytes(key_pem)
    (tls / "cert.pem").write_bytes(b"certificate-marker")
    result = _backup(settings)
    z = zipfile.ZipFile(result.path)
    assert not [n for n in z.namelist() if n.startswith("tls") or "/tls/" in n or ".pem" in n]
    blob = b"".join(z.read(n) for n in z.namelist())
    assert b"PRIVATE KEY" not in blob and key_pem not in blob
    assert b"certificate-marker" not in blob


@pytest.mark.parametrize("name", ["manifest.json", "db/catalog.sqlite3"])
def test_stream_rejects_output_over_declared_size(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A small ordinary compressed stream with a simulated understated ZIP directory entry."""
    from copy import copy

    from slipcase.services.portability import restore

    data = b"abcd" * 16
    path = tmp_path / "size.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as out:
        out.writestr(name, data)
    actual = zipfile.ZipFile.getinfo

    def understated(zf: zipfile.ZipFile, member: str) -> zipfile.ZipInfo:
        info = copy(actual(zf, member))
        info.file_size = 4
        # Isolate length enforcement from the independent ZIP checksum check.
        info.CRC = zipfile.crc32(data[:5])
        return info

    monkeypatch.setattr(zipfile.ZipFile, "getinfo", understated)
    if name == "manifest.json":
        with pytest.raises(ArchiveError, match="exceeds its declared size"):
            read_manifest(path)
    else:
        with pytest.raises(ArchiveError, match="exceeds its declared size"):
            restore._extract_members(path, {name: ("unused", 4)}, tmp_path / "staged")
        assert (tmp_path / "staged" / name).stat().st_size == 0
        with (
            zipfile.ZipFile(path) as zf,
            pytest.raises(ArchiveError, match="exceeds its declared size"),
        ):
            archive_mod._hash_member(zf, name, 4)
