"""Verify and prepare a complete generation before publishing it with a single rename."""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import logging
import os
import re
import secrets
import shutil
import sqlite3
import zipfile
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from alembic.script import ScriptDirectory
from alembic.util.exc import CommandError

from slipcase.catalog_layout import active_generation, bootstrap_catalog
from slipcase.catalog_lock import hold_catalog
from slipcase.db.engine import create_db_engine, make_private_dirs
from slipcase.db.migrations import alembic_config, head_revision, upgrade_to_head
from slipcase.db.session import Database
from slipcase.db.snapshot import verify_database_file
from slipcase.domain.clock import utc_now
from slipcase.domain.state_machine import StateMachine
from slipcase.fs import PRIVATE_CREATE, atomic_symlink_replace, fsync_dir
from slipcase.images.store import ImageStore, UnsafeStorageKey
from slipcase.services import search_index
from slipcase.services.portability import export, journal
from slipcase.services.portability.archive import (
    DB_MEMBER,
    ArchiveError,
    ArchiveSource,
    file_sha256,
    image_references,
    member_allowed,
    member_chunks,
    verify_archive,
)
from slipcase.services.portability.gate import GateTimeout, MaintenanceGate
from slipcase.storage import is_disk_full

log = logging.getLogger(__name__)
_CHUNK = 1 << 20
_COPY_NAME = "archive.zip"
RESTORE_MARGIN = 64 << 20


class RestorePhase(StrEnum):
    IDLE = "idle"
    STAGING = "staging"
    VERIFIED = "verified"
    SWAPPED = "swapped"
    COMPLETED = "completed"
    FAILED = "failed"
    REFUSED = "refused"


RESTORE_STATE_MACHINE = StateMachine(
    "restore",
    {
        RestorePhase.IDLE: frozenset({RestorePhase.STAGING, RestorePhase.REFUSED}),
        RestorePhase.STAGING: frozenset({RestorePhase.VERIFIED, RestorePhase.FAILED}),
        RestorePhase.VERIFIED: frozenset(
            {RestorePhase.SWAPPED, RestorePhase.COMPLETED, RestorePhase.FAILED}
        ),
        RestorePhase.SWAPPED: frozenset({RestorePhase.COMPLETED, RestorePhase.FAILED}),
        RestorePhase.COMPLETED: frozenset(),
        RestorePhase.FAILED: frozenset(),
        RestorePhase.REFUSED: frozenset(),
    },
)
TRANSITIONS = RESTORE_STATE_MACHINE.transitions


def assert_transition(source: RestorePhase, target: RestorePhase) -> RestorePhase:
    return RESTORE_STATE_MACHINE.assert_transition(source, target)


class RestoreError(RuntimeError):
    def __init__(self, message: str, *, code: str = "archive_invalid", touched: bool = False):
        super().__init__(message)
        self.code = code
        self.touched = touched


class AlreadyCompleted(Exception):
    def __init__(self, record: journal.RestoreRecord):
        self.record = record


@dataclass(frozen=True, slots=True)
class RestoreReport:
    archive: Path
    archive_id: str
    archive_created_at: str
    archive_app_version: str
    archive_schema_revision: str
    schema_revision: str | None
    migrated: bool
    counts: dict[str, int]
    image_files_checked: int
    image_problems: tuple[dict[str, str], ...]
    search_index_rebuilt: int | None
    agent_tokens_to_rotate: int
    archive_problems: tuple[dict[str, str], ...] = ()
    replaced_existing: bool = False
    notes: tuple[str, ...] = field(default_factory=tuple)
    #: The whole archive file's SHA-256, and whether it was checked against ``--expect-sha256``.
    archive_sha256: str = ""
    sha256_expected: bool = False
    #: The archive's own problems found again (one plain line each); the restore is complete.
    warnings: tuple[str, ...] = ()
    op: str | None = None

    def view(self) -> dict[str, Any]:
        return {
            "archive": str(self.archive),
            "archive_id": self.archive_id,
            "archive_sha256": self.archive_sha256,
            "sha256_expected": self.sha256_expected,
            "archive_created_at": self.archive_created_at,
            "archive_app_version": self.archive_app_version,
            "archive_schema_revision": self.archive_schema_revision,
            "schema_revision": self.schema_revision,
            "migrated": self.migrated,
            "integrity_check": "ok",
            "foreign_key_check": "ok",
            "counts": self.counts,
            "counts_match_manifest": True,
            "image_files_checked": self.image_files_checked,
            "image_problems": [dict(p) for p in self.image_problems],
            "archive_problems": [dict(p) for p in self.archive_problems],
            "search_index_rebuilt": self.search_index_rebuilt,
            "agent_tokens_to_rotate": self.agent_tokens_to_rotate,
            "sessions_restored": 0,
            "replaced_existing": self.replaced_existing,
            "notes": list(self.notes),
            "warnings": list(self.warnings),
            "op": self.op,
        }


def _known_revision(revision: str) -> bool:
    script = ScriptDirectory.from_config(alembic_config())
    try:
        return script.get_revision(revision) is not None
    except CommandError:
        return False


def schema_known(revision: object) -> bool:
    """Whether this version knows REVISION: an unknown one was written by a newer Slipcase,
    which this version can neither open nor restore."""
    return isinstance(revision, str) and _known_revision(revision)


def _has_content(directory: Path) -> bool:
    return directory.is_dir() and any(directory.iterdir())


def _extract(archive_path: ArchiveSource, manifest: dict[str, Any], staging: Path) -> None:
    expected = {str(f["path"]): (str(f["sha256"]), int(f["size"])) for f in manifest["files"]}
    try:
        _extract_members(archive_path, expected, staging)
    except (ArchiveError, OSError):
        raise
    except Exception as exc:  # zipfile/zlib: any read error is a bad archive
        raise ArchiveError(
            f"verification failed: the archive cannot be read ({type(exc).__name__}: {exc})"
        ) from exc


def _extract_members(
    archive_path: ArchiveSource, expected: dict[str, tuple[str, int]], staging: Path
) -> None:
    with zipfile.ZipFile(archive_path) as archive:
        for name, (sha, size) in expected.items():
            if not member_allowed(name):  # verify_archive checked; never trust a path twice
                raise ArchiveError(f"refusing member {name!r}")
            if name == DB_MEMBER:
                target = staging / "db" / "catalog.sqlite3"
            elif name.startswith("images/"):
                target = staging / name
            else:
                continue  # the exports are for people and other tools, not for the restore
            make_private_dirs(target.parent)
            digest = hashlib.sha256()
            written = 0
            fd = os.open(target, PRIVATE_CREATE, 0o600)
            with os.fdopen(fd, "wb") as dest:
                for chunk in member_chunks(archive, name, size):
                    digest.update(chunk)
                    written += len(chunk)
                    dest.write(chunk)
                dest.flush()
                os.fsync(dest.fileno())
            if digest.hexdigest() != sha or written != size:
                raise ArchiveError(f"checksum mismatch while extracting {name}")


def _staged_counts(db_file: Path) -> dict[str, int]:
    conn = export.open_export_connection(db_file)
    try:
        counts = export.count_rows(conn)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table in ("jobs", "metadata_candidates"):
            if table in tables:
                counts[table] = int(conn.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0])  # noqa: S608
        return counts
    finally:
        conn.close()


def check_images(data_dir: Path, db_file: Path) -> tuple[int, list[dict[str, str]]]:
    """Every file the DB's ``images`` rows reference exists under ``data_dir/images`` and
    matches its SHA-256; returns (files checked, problems)."""
    store = ImageStore(data_dir / "images")
    conn = sqlite3.connect(f"{db_file.resolve().as_uri()}?mode=ro", uri=True)
    try:
        conn.execute("PRAGMA trusted_schema = OFF")
        refs = image_references(conn)
    finally:
        conn.close()
    problems: list[dict[str, str]] = []
    for ref in refs:
        try:
            path = store.path(ref.storage_key)
        except UnsafeStorageKey:
            problems.append({"storage_key": ref.storage_key, "problem": "unsafe_key"})
            continue
        if not path.is_file():
            problems.append({"storage_key": ref.storage_key, "problem": "missing"})
            continue
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(_CHUNK), b""):
                digest.update(chunk)
        if ref.sha256 and digest.hexdigest() != ref.sha256:
            problems.append({"storage_key": ref.storage_key, "problem": "checksum_mismatch"})
    return len(refs), problems


def _free_space(path: Path) -> int:
    """Free bytes of the volume holding ``path`` (or its nearest existing parent)."""
    probe = path
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    return shutil.disk_usage(probe).free


def _extraction_size(archive_path: Path) -> int | None:
    """The bytes the database and images will take once extracted: the sum of those members'
    sizes in the zip's central directory (cheap, no member is read). ``None`` if it cannot be
    read; verification then reports the real problem."""
    try:
        with zipfile.ZipFile(archive_path) as archive:
            return sum(
                info.file_size
                for info in archive.infolist()
                if info.filename == DB_MEMBER or info.filename.startswith("images/")
            )
    except (OSError, zipfile.BadZipFile, ValueError):
        return None


def _copy_archive(archive_path: Path, run_dir: Path) -> tuple[Path, str]:
    """Copy the archive to ``run_dir/archive.zip`` (``0600``, never over a file), hashing the
    bytes as they are copied. A full volume is reported as a disk_full error."""
    try:
        with archive_path.open("rb") as src:
            copy = run_dir / _COPY_NAME
            digest = hashlib.sha256()
            fd = os.open(copy, PRIVATE_CREATE, 0o600)
            with os.fdopen(fd, "wb") as dest:
                for chunk in iter(lambda: src.read(_CHUNK), b""):
                    digest.update(chunk)
                    dest.write(chunk)
                dest.flush()
                os.fsync(dest.fileno())
    except OSError as exc:
        if is_disk_full(exc):
            raise RestoreError(
                f"disk_full: the volume holding {run_dir.parent} filled up while the archive "
                "was copied; nothing was changed",
                code="disk_full",
            ) from exc
        raise RestoreError(f"cannot read the archive: {exc}; nothing was changed") from exc
    return copy, digest.hexdigest()


def _check_copy(copy: Path, sha256: str, expect_sha256: str | None) -> dict[str, Any]:
    """The expected SHA-256 first, then the full :func:`.archive.verify_archive`, both of the
    private copy; the manifest. :class:`RestoreError`, with nothing changed, otherwise."""
    if expect_sha256 is not None and sha256 != expect_sha256.strip().lower():
        raise RestoreError(
            f"archive verification failed, nothing was changed: its SHA-256 is {sha256}, not "
            f"the expected {expect_sha256.strip().lower()} (the file was changed or is not the "
            "archive you recorded)"
        )
    try:
        return verify_archive(copy)
    except ArchiveError as exc:
        raise RestoreError(f"archive verification failed, nothing was changed: {exc}") from exc


def _finish_restore(
    root: Path,
    archive_path: Path,
    manifest: dict[str, Any],
    revision: str,
    counts: dict[str, int],
    migrate: bool,
) -> RestoreReport:
    """Migrate, rebuild the search index, check keys and images of the catalog staged in
    ``root`` (``db/catalog.sqlite3`` and ``images/``), before it replaces anything; raises
    :class:`RestoreError` on any failure."""
    target_db = root / "db" / "catalog.sqlite3"
    os.chmod(target_db, 0o600)
    notes: list[str] = []
    db = Database(create_db_engine(target_db))
    try:
        migrated = False
        if migrate and revision != head_revision():
            try:
                upgrade_to_head(db.engine, db_path=target_db, snapshot_dir=None)
            except Exception as exc:
                raise RestoreError(
                    f"upgrading the archive's schema {revision} to {head_revision()} failed: "
                    f"{exc}. Nothing was changed. Restore it with --no-migrate and run the "
                    f"Slipcase version that made it ({manifest.get('app_version')}), or fix "
                    "the cause and try again",
                    code="migration_failed",
                ) from exc
            migrated = True
        with db.read() as session:
            current = (
                session.connection()
                .exec_driver_sql("SELECT version_num FROM alembic_version")
                .scalar_one_or_none()
            )
        rebuilt: int | None = None
        if migrate and current == head_revision():
            with db.write() as session:
                rebuilt = search_index.rebuild(session)
                drift = search_index.find_drift(session)
            if drift:
                raise RestoreError(
                    f"search index still inconsistent after rebuild: {drift[:5]}; nothing was "
                    "changed",
                    code="check_failed",
                )
        elif current != head_revision():
            notes.append(
                "schema is behind this version: the search index is rebuilt after the upgrade "
                "(start the app with AUTO_MIGRATE, or run `slipcase-admin migrate`)"
            )
        with db.read() as session:
            conn = session.connection()
            tables = {
                r[0]
                for r in conn.exec_driver_sql(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).all()
            }
            to_rotate = (
                int(
                    conn.exec_driver_sql(
                        "SELECT count(*) FROM agent_tokens WHERE revoked_at IS NULL"
                    ).scalar_one()
                )
                if "agent_tokens" in tables
                else 0
            )
            fk = conn.exec_driver_sql("PRAGMA foreign_key_check").all()
        if fk:
            raise RestoreError(
                f"foreign_key_check reported {len(fk)} violation(s) in the restored catalog; "
                "nothing was changed",
                code="check_failed",
            )
    finally:
        db.dispose()
    checked, problems = check_images(root, target_db)
    declared = {
        (p.get("storage_key"), p.get("problem"))
        for p in manifest.get("problems", [])
        if isinstance(p, dict)
    }
    unexpected = [p for p in problems if (p["storage_key"], p["problem"]) not in declared]
    if unexpected:  # the archive's own problems (B5) are reported; anything else is a failure
        raise RestoreError(
            f"image check failed: {unexpected[:5]}; nothing was changed", code="check_failed"
        )
    if to_rotate:
        notes.append(
            f"{to_rotate} agent token(s) must be rotated (Settings > Agents > Rotate) before "
            "their agents can connect; revoke any you no longer want"
        )
    notes.append("no session is restored: everyone signs in again")
    return RestoreReport(
        archive=archive_path,
        archive_id=str(manifest.get("archive_id")),
        archive_created_at=str(manifest.get("created_at")),
        archive_app_version=str(manifest.get("app_version")),
        archive_schema_revision=revision,
        schema_revision=current,
        migrated=migrated,
        counts=_staged_counts(target_db) if not migrated else counts,
        image_files_checked=checked,
        image_problems=tuple(problems),
        search_index_rebuilt=rebuilt,
        agent_tokens_to_rotate=to_rotate,
        archive_problems=tuple(p for p in manifest.get("problems", []) if isinstance(p, dict)),
        notes=tuple(notes),
    )


def _prepare(
    staging: Path, archive_path: Path, expected: str | None, migrate: bool
) -> RestoreReport:
    source, sha = _copy_archive(archive_path, staging)
    # Recheck the actual copy: the source may have changed since the space preflight.
    if (_extraction_size(source) or 0) + RESTORE_MARGIN > _free_space(staging):
        raise RestoreError("insufficient room for the staged catalog", code="disk_full")
    manifest = _check_copy(source, sha, expected)
    revision = manifest.get("schema_revision")
    if not isinstance(revision, str) or not schema_known(revision):
        raise RestoreError(
            f"schema revision {revision!r} is unknown to this version", code="schema_unknown"
        )
    _extract(source, manifest, staging)
    source.unlink()
    (staging / "images").mkdir(mode=0o700, exist_ok=True)
    db_file = staging / DB_MEMBER
    staged_revision, _ = verify_database_file(db_file)
    if revision != staged_revision:
        raise ArchiveError("the snapshot's schema revision differs from the manifest's")
    with contextlib.closing(sqlite3.connect(db_file)) as conn:
        conn.execute("PRAGMA trusted_schema = OFF")
        if conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise RestoreError("staged database failed quick_check", code="check_failed")
    counts = _staged_counts(db_file)
    if any(counts.get(k) != v for k, v in manifest["counts"].items()):
        raise ArchiveError("row counts differ from the manifest")
    report = _finish_restore(staging, archive_path, manifest, revision, counts, migrate)
    with contextlib.closing(sqlite3.connect(db_file)) as conn:
        conn.execute("PRAGMA trusted_schema = OFF")
        if conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
            raise RestoreError("staged WAL is busy", code="check_failed")
    with db_file.open("rb") as db:
        os.fsync(db.fileno())
    for directory, _, _ in os.walk(staging, topdown=False):
        fsync_dir(Path(directory))
    return dataclasses.replace(
        report,
        archive_sha256=sha,
        sha256_expected=expected is not None,
        warnings=tuple(f"image {p['storage_key']}: {p['problem']}" for p in report.image_problems),
    )


def restore_archive(
    archive_path: Path,
    data_dir: Path,
    *,
    force: bool = False,
    migrate: bool = True,
    expect_sha256: str | None = None,
    verify_only: bool = False,
    op: str | None = None,
) -> RestoreReport:
    with hold_catalog(data_dir):
        try:
            with MaintenanceGate(data_dir).hold():
                return _restore(
                    archive_path, data_dir, force, migrate, expect_sha256, verify_only, op
                )
        except (OSError, GateTimeout) as exc:
            raise RestoreError(str(exc), code="cannot_prepare") from exc


def _restore(
    archive: Path,
    data_dir: Path,
    force: bool,
    migrate: bool,
    expected: str | None,
    verify_only: bool,
    op: str | None,
) -> RestoreReport:
    phase = RestorePhase.IDLE
    catalogs = data_dir / "catalogs"
    generation_id = secrets.token_hex(16)
    staging = catalogs / f".staging-{generation_id}"
    new = catalogs / generation_id
    created_catalogs = False
    try:
        if not archive.is_file():
            raise RestoreError(f"cannot read the archive: {archive}")
        if expected is not None and not re.fullmatch(r"[a-fA-F0-9]{64}", expected):
            raise RestoreError(
                "--expect-sha256 requires 64 hexadecimal characters", code="bad_argument"
            )
        if op is not None and not journal.valid_op(op):
            raise RestoreError("invalid operation token", code="bad_argument")
        previous = active_generation(data_dir)
        if op and not verify_only and previous:
            record = journal.read_record(data_dir)
            if (
                record.metadata.get("op") == op
                and record.metadata.get("generation") == previous.name
            ):
                sha = file_sha256(archive)
                if sha != record.metadata["archive_sha256"] or (
                    expected and sha != expected.lower()
                ):
                    raise RestoreError(
                        "operation token belongs to another archive", code="op_mismatch"
                    )
                raise AlreadyCompleted(record)
        old_roots = [previous] if previous else [data_dir, catalogs / "initial"]
        replacing = any(
            _has_content(root / name) for root in old_roots for name in ("db", "images")
        )
        if replacing and not force and not verify_only:
            raise RestoreError("existing catalog; use --force to replace it", code="catalog_exists")
        replaced_dirs = (
            [previous] if previous else [data_dir / "db", data_dir / "images", catalogs / "initial"]
        )
        if not verify_only and any(
            archive.resolve().is_relative_to(path.resolve()) for path in replaced_dirs
        ):
            raise RestoreError(
                "move the archive outside the generation being replaced", code="bad_argument"
            )
        if catalogs.is_symlink():
            raise RestoreError("invalid catalogs directory", code="cannot_prepare")
        needed = archive.stat().st_size + (_extraction_size(archive) or 0) + RESTORE_MARGIN
        if needed > _free_space(data_dir):
            raise RestoreError(
                "insufficient free space for the archive and its extraction", code="disk_full"
            )
        if not catalogs.exists():
            catalogs.mkdir(mode=0o700)
            created_catalogs = True
        staging.mkdir(mode=0o700)
        phase = assert_transition(phase, RestorePhase.STAGING)
        report = _prepare(staging, archive, expected, migrate)
        phase = assert_transition(phase, RestorePhase.VERIFIED)
        if verify_only:
            phase = assert_transition(phase, RestorePhase.COMPLETED)
            return report
        if previous is None and any(
            (data_dir / name).exists() for name in ("db", "images", "catalogs/initial")
        ):
            previous = bootstrap_catalog(data_dir)
        staging.rename(new)
        fsync_dir(catalogs)
        atomic_symlink_replace(data_dir / "current", f"catalogs/{generation_id}")
        phase = assert_transition(phase, RestorePhase.SWAPPED)
        warnings = list(report.warnings)
        removed = None
        if previous is not None:
            try:
                shutil.rmtree(previous)
                fsync_dir(catalogs)
                removed = previous.name
            except OSError as exc:
                warnings.append(f"could not finish removing {previous}: {exc}")
                log.warning("%s", warnings[-1])
        journal.write_record(
            data_dir,
            {
                "archive": str(archive),
                "archive_sha256": report.archive_sha256,
                "op": op,
                "generation": generation_id,
                "finished_at": utc_now().isoformat(),
                "warnings": warnings,
                "previous_generation_removed": removed,
            },
        )
        phase = assert_transition(phase, RestorePhase.COMPLETED)
        return dataclasses.replace(
            report, replaced_existing=replacing, warnings=tuple(warnings), op=op
        )
    except AlreadyCompleted:
        raise
    except Exception as exc:
        assert_transition(
            phase, RestorePhase.REFUSED if phase == RestorePhase.IDLE else RestorePhase.FAILED
        )
        if isinstance(exc, RestoreError):
            raise
        if phase != RestorePhase.IDLE and active_generation(data_dir) == new:
            raise RestoreError(
                f"generation {generation_id} is active; finalization failed: {exc}",
                code="finalization_failed",
                touched=True,
            ) from exc
        code = "disk_full" if is_disk_full(exc) else "check_failed"
        raise RestoreError(f"restore verification failed: {exc}", code=code) from exc
    finally:
        if phase != RestorePhase.IDLE:
            if staging.exists():
                shutil.rmtree(staging)
            elif new.exists() and active_generation(data_dir) != new:
                shutil.rmtree(new)
        if created_catalogs and not any(catalogs.iterdir()):
            catalogs.rmdir()
