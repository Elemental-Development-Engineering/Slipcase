"""Publication boundaries of a complete catalog generation."""

from __future__ import annotations

import hashlib
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from slipcase.catalog_layout import ensure_catalog_layout
from slipcase.config import Settings
from slipcase.main import create_app
from slipcase.services.portability import restore
from slipcase.services.portability.journal import RestoreRecordState, read_record
from slipcase.services.portability.restore import RestorePhase, assert_transition, restore_archive
from tests.integration.test_restore import archive, rich, scratch  # noqa: F401


@pytest.mark.parametrize("source", RestorePhase)
@pytest.mark.parametrize("target", RestorePhase)
def test_restore_transitions(source: RestorePhase, target: RestorePhase) -> None:
    allowed = {
        ("idle", "staging"),
        ("idle", "refused"),
        ("staging", "verified"),
        ("staging", "failed"),
        ("verified", "swapped"),
        ("verified", "failed"),
        ("verified", "completed"),
        ("swapped", "completed"),
        ("swapped", "failed"),
    }
    if (source, target) in allowed:
        assert assert_transition(source, target) == target
    else:
        with pytest.raises(ValueError):
            assert_transition(source, target)


def test_legacy_promotion_resumes_after_first_rename(tmp_path: Path) -> None:
    initial = tmp_path / "catalogs" / "initial"
    (initial / "db").mkdir(parents=True)
    (initial / "db" / "catalog.sqlite3").write_bytes(b"legacy database")
    (tmp_path / "images").mkdir()
    (tmp_path / "images" / "photo").write_bytes(b"legacy photo")
    current = ensure_catalog_layout(tmp_path)
    assert current.readlink() == Path("catalogs/initial")
    assert (current / "db/catalog.sqlite3").read_bytes() == b"legacy database"
    assert (current / "images/photo").read_bytes() == b"legacy photo"
    assert ensure_catalog_layout(tmp_path) == current


def test_verify_and_publish(archive: Path, scratch: Settings) -> None:  # noqa: F811
    data = scratch.data_dir
    current = ensure_catalog_layout(data)
    old = current.resolve()
    (old / "images" / "prior").touch()
    restore_archive(archive, data, verify_only=True)
    assert current.resolve() == old
    assert read_record(data).state == RestoreRecordState.NONE
    restore_archive(archive, data, force=True)
    assert not old.exists()
    assert current.readlink().parent == Path("catalogs")
    assert not (scratch.images_dir / "prior").exists()
    assert scratch.database_path.is_file() and (scratch.images_dir / "originals").is_dir()
    record = read_record(data)
    assert record.state == RestoreRecordState.COMPLETED
    assert record.metadata["archive_sha256"] == hashlib.sha256(archive.read_bytes()).hexdigest()
    assert record.metadata["previous_generation_removed"] == old.name


@pytest.mark.parametrize("phase", ["staging", "verified"])
def test_killed_restore_preserves_generation(archive: Path, scratch: Settings, phase: str) -> None:  # noqa: F811
    data = scratch.data_dir
    restore_archive(archive, data)
    current = data / "current"
    previous = current.readlink()
    (scratch.images_dir / "previous-photo").write_bytes(b"live")
    before = scratch.database_path.read_bytes()
    # Kill a real subprocess at the transition boundary, using test-local instrumentation.
    script = """
import os, signal, sys
from pathlib import Path
from slipcase.services.portability import restore
transition = restore.assert_transition
def kill_at_phase(source, target):
    phase = transition(source, target)
    if phase == sys.argv[3]:
        os.kill(os.getpid(), signal.SIGKILL)
    return phase
restore.assert_transition = kill_at_phase
restore.restore_archive(Path(sys.argv[1]), Path(sys.argv[2]), force=True)
"""
    proc = subprocess.run(
        [sys.executable, "-c", script, str(archive), str(data), phase], timeout=60
    )
    assert proc.returncode == -signal.SIGKILL
    assert current.readlink() == previous
    assert scratch.database_path.read_bytes() == before
    assert (scratch.images_dir / "previous-photo").read_bytes() == b"live"
    assert list((data / "catalogs").glob(".staging-*"))
    with TestClient(create_app(scratch), base_url="http://localhost") as client:
        assert client.get("/readyz").status_code == 200
    assert not list((data / "catalogs").glob(".staging-*"))
    assert current.readlink() == previous


def test_failed_pointer_publication_leaves_previous_generation(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    restore_archive(archive, scratch.data_dir)
    current = scratch.data_dir / "current"
    old = current.readlink()

    def fail(*args: Any, **kwargs: Any) -> None:
        raise OSError("simulated rename failure")

    monkeypatch.setattr(restore, "atomic_symlink_replace", fail)
    with pytest.raises(restore.RestoreError, match="simulated rename failure"):
        restore_archive(archive, scratch.data_dir, force=True)
    assert current.readlink() == old
    assert list((scratch.data_dir / "catalogs").iterdir()) == [current.resolve()]


def test_staged_database_disables_trusted_schema(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from slipcase.db import snapshot

    real = snapshot._check
    checks = []

    def inspect(conn: Any) -> None:
        checks.append(conn.execute("PRAGMA trusted_schema").fetchone()[0])
        real(conn)

    monkeypatch.setattr(snapshot, "_check", inspect)
    restore_archive(archive, scratch.data_dir, verify_only=True)
    assert checks == [0]


def test_incomplete_legacy_catalog_is_not_promoted(tmp_path: Path) -> None:
    (tmp_path / "locks").mkdir()
    (tmp_path / "locks/restore-journal.json").write_text('{"state":"started"}')
    (tmp_path / "db").mkdir()
    with pytest.raises(OSError, match="cannot promote"):
        ensure_catalog_layout(tmp_path)
    assert (tmp_path / "db").is_dir()
    assert not (tmp_path / "current").is_symlink()


def test_cleanup_failure_records_warning_for_active_generation(
    archive: Path,  # noqa: F811
    scratch: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = scratch.data_dir
    restore_archive(archive, data)
    previous = (data / "current").resolve()
    remove = restore.shutil.rmtree

    def fail_old_directory(path: Path, *args: Any, **kwargs: Any) -> Any:
        if path == previous:
            raise OSError("previous generation is busy")
        return remove(path, *args, **kwargs)

    monkeypatch.setattr(restore.shutil, "rmtree", fail_old_directory)
    report = restore_archive(archive, data, force=True)
    current = (data / "current").resolve()
    assert previous.is_dir() and current != previous
    assert (current / "db/catalog.sqlite3").is_file() and (current / "images/originals").is_dir()
    record = read_record(data)
    assert record.metadata["previous_generation_removed"] is None
    assert list(report.warnings) == record.metadata["warnings"]
    assert "previous generation is busy" in report.warnings[-1]
