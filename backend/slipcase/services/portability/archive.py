"""The full backup archive (M8-02; plan §13.4, ADR-0007 "Archive procedure", api-contract §15.1).

One zip file per backup, ``slipcase-backup-<YYYYMMDDTHHMMSSZ>-<8 hex>.zip``, written to
``$BACKUP_DIR`` when it is mounted and writable, else ``$DATA_DIR/backups`` (ADR-0007 §3)::

    manifest.json                 versions, counts, problems and a SHA-256 for every other member
    db/catalog.sqlite3            consistent SQLite snapshot (online backup API), scrubbed
    images/<storage_key>          every original and variant the snapshot references
    export/catalog.json           the M8-01 JSON export of that same snapshot
    export/csv/<table>.csv …      the M8-01 CSV export (plus its README.txt and manifest.json)

The procedure (:func:`create_backup`):

1. Take the maintenance gate exclusive (:mod:`.gate`): new mutations get ``503`` and running ones
   drain. 2. Snapshot the DB with the SQLite backup API. 3. Read the image references from the
   snapshot and **hard-link** each referenced file into a private work directory on the same
   disk (a copy when a link is not possible). 4. Release the gate. The links keep the bytes even
   if a later mutation retires the original, so the gate is held for the snapshot and the links
   only, not for compression or the NAS write.
5. Build the zip next to its final name (``.<name>.partial-…``): DB and exports deflated, images
   stored (already compressed). Every file's SHA-256 is computed while it is written; an image
   whose bytes do not match the ``images`` row, or whose file is missing, is listed under
   ``problems`` (the backup still completes and reports ``warnings``: the live catalog already has
   that problem, and refusing every backup because of one lost photo would be worse).
6. Verify the finished zip exactly as a restore does (:func:`verify_archive`), ``fsync``, rename
   into place. 7. Prune to the retention count (:func:`prune_archives`).

**Kept archives** (``keep=KIND``, ``slipcase-admin backup --keep KIND``) are named
``slipcase-backup-<stamp>-<8 hex>-kept-<KIND>.zip``. Retention selects archives by
:data:`NAME_PATTERN`, which a kept name never matches, so it never counts or deletes them; writing
one prunes nothing. :func:`mark_kept` turns an existing archive of this instance into a kept one
(a rename in the same directory). Only a person deletes a kept archive (the installer's rollback
points: its pre-update and pre-rollback backups).

**Excluded:** ``$DATA_DIR/secrets/``, ``ai-staging/``, temp and lock files (nothing outside the
referenced image keys is ever read). In the DB snapshot, ``user_sessions`` and
``idempotency_records`` are emptied, every agent token's secret hash is **redacted** (plan §13.4
step 4 "exclude … API tokens": a restored token cannot authenticate until an admin rotates it)
and the backup's own queued/running ``BACKUP_CREATE`` jobs are dropped. Password hashes stay, so
people can sign in after a restore; the archive is therefore sensitive (security.md §6).
"""

from __future__ import annotations

import contextlib
import copy
import fcntl
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import time
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO, Final

from slipcase import __version__
from slipcase.catalog_lock import lock_unsupported
from slipcase.config import Settings
from slipcase.db.engine import make_private_dirs
from slipcase.db.snapshot import snapshot_database
from slipcase.domain.clock import format_timestamp, new_id, utc_now
from slipcase.fs import PRIVATE_CREATE, fsync_dir, publish_file, sibling_temp
from slipcase.images.store import KEY_PATTERN, ImageStore, UnsafeStorageKey
from slipcase.services.portability import export
from slipcase.services.portability.gate import MaintenanceGate
from slipcase.services.portability.journal import OP_PATTERN

__all__ = [
    "ARCHIVE_FORMAT",
    "ARCHIVE_VERSION",
    "NAME_PATTERN",
    "ArchiveError",
    "ArchiveInfo",
    "BackupPlan",
    "BackupResult",
    "KeptInfo",
    "create_backup",
    "file_sha256",
    "find_kept",
    "image_references",
    "instance_id",
    "instance_id_problem",
    "kept_name",
    "list_archives",
    "list_kept",
    "mark_kept",
    "plan_backup",
    "prune_archives",
    "read_instance_id",
    "read_manifest",
    "sweep_work_dirs",
    "verify_archive",
]

log = logging.getLogger(__name__)

ARCHIVE_FORMAT: Final = "slipcase-backup"
ARCHIVE_VERSION: Final = 1
NAME_PATTERN: Final = re.compile(r"slipcase-backup-(\d{8}T\d{6}Z)-([0-9a-f]{8})\.zip")
#: A kept archive: never matched by NAME_PATTERN, so retention never counts or prunes it.
KEPT_PATTERN: Final = re.compile(
    r"slipcase-backup-(\d{8}T\d{6}Z)-([0-9a-f]{8})-kept-([a-z][a-z0-9-]{0,23})\.zip"
)
KEEP_KIND: Final = re.compile(r"[a-z][a-z0-9-]{0,23}")
_PARTIAL: Final = re.compile(r"\.slipcase-backup-\d{8}T\d{6}Z-[0-9a-f]{8}\.zip\.partial-[0-9a-f]+")
#: A partial file this old is a crashed backup's leftover and is removed by pruning.
_PARTIAL_MAX_AGE: Final = timedelta(hours=24)
_CSV_MEMBER: Final = re.compile(r"export/csv/(?:[a-z_]+\.csv|README\.txt|manifest\.json)")
DB_MEMBER: Final = "db/catalog.sqlite3"
JSON_MEMBER: Final = "export/catalog.json"
MANIFEST: Final = "manifest.json"
#: Agent token secret hashes in the archive's DB are replaced with this (never a valid digest).
REDACTED_SECRET: Final = "redacted-by-backup"  # noqa: S105 - a marker, not a secret
_CHUNK: Final = 1 << 20
_WORK_DIR: Final = re.compile(r"backup-[0-9a-f]{8}-[0-9a-f]{8}")
_WORK_LOCK: Final = ".lock"
#: A work directory without a lock file this old is a crashed backup's (the job lease).
_WORK_MAX_AGE: Final = timedelta(seconds=600)
_WORK_LOCK_GRACE: Final = timedelta(seconds=60)
#: ``$DATA_DIR/instance-id``: this installation's id, written into every archive's manifest.
INSTANCE_ID_FILE: Final = "instance-id"
_INSTANCE_ID: Final = re.compile(r"[0-9A-Za-z][0-9A-Za-z-]{7,63}")


class ArchiveError(RuntimeError):
    """The archive cannot be written, or is not a valid, intact Slipcase backup."""


def member_allowed(path: str) -> bool:
    """Only these member names are ever written or read (no traversal, no surprises)."""
    if path in (DB_MEMBER, JSON_MEMBER):
        return True
    if path.startswith("images/"):
        return KEY_PATTERN.fullmatch(path.removeprefix("images/")) is not None
    return _CSV_MEMBER.fullmatch(path) is not None


# --------------------------------------------------------------------------- image references


@dataclass(frozen=True, slots=True)
class ImageRef:
    image_id: str
    storage_key: str
    sha256: str
    byte_size: int | None
    kind: str  # "original" or "variant"


def image_references(conn: sqlite3.Connection) -> list[ImageRef]:
    """Every file the ``images`` rows of ``conn`` reference (originals and their variants)."""
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "images" not in tables:
        return []
    refs: list[ImageRef] = []
    rows = conn.execute(
        "SELECT id, storage_key, sha256, byte_size, variants FROM images ORDER BY id"
    ).fetchall()
    for image_id, key, sha, size, variants in rows:
        refs.append(ImageRef(str(image_id), str(key), str(sha), int(size), "original"))
        try:
            entries = json.loads(variants or "[]")
        except ValueError:
            entries = []
        for entry in entries if isinstance(entries, list) else []:
            if isinstance(entry, dict) and isinstance(entry.get("storage_key"), str):
                refs.append(
                    ImageRef(
                        str(image_id),
                        entry["storage_key"],
                        str(entry.get("sha256", "")),
                        int(entry["byte_size"]) if "byte_size" in entry else None,
                        "variant",
                    )
                )
    return refs


# --------------------------------------------------------------------------- listing and pruning


@dataclass(frozen=True, slots=True)
class ArchiveInfo:
    name: str
    path: Path
    created_at: str
    size_bytes: int

    def view(self) -> dict[str, Any]:
        return {"name": self.name, "created_at": self.created_at, "size_bytes": self.size_bytes}


def _stamp_to_iso(stamp: str) -> str:
    moment = datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(tzinfo=utc_now().tzinfo)
    return format_timestamp(moment)


def list_archives(destination: Path) -> list[ArchiveInfo]:
    """Archives this app wrote in ``destination`` (by name; regular files only), newest first."""
    if not destination.is_dir():
        return []
    out: list[ArchiveInfo] = []
    for entry in os.scandir(destination):
        match = NAME_PATTERN.fullmatch(entry.name)
        if match is None or not entry.is_file(follow_symlinks=False):
            continue
        out.append(
            ArchiveInfo(entry.name, Path(entry.path), _stamp_to_iso(match[1]), entry.stat().st_size)
        )
    return sorted(out, key=lambda a: a.name, reverse=True)


def kept_name(name: str, kind: str) -> str:
    """The kept form of the archive name ``name`` (``…-kept-KIND.zip``)."""
    if KEEP_KIND.fullmatch(kind) is None:
        raise ArchiveError(
            f"{kind!r} is not a kind for a kept archive: lowercase letters, numbers and -, "
            "starting with a letter (like pre-update)"
        )
    return f"{name[: -len('.zip')]}-kept-{kind}.zip"


@dataclass(frozen=True, slots=True)
class KeptInfo:
    name: str
    path: Path
    kind: str
    created_at: str
    size_bytes: int
    #: Written by the instance asked about (``None``: not asked).
    ours: bool | None = None
    #: The operation token it was made for (``backup --keep KIND --op TOKEN``), if any.
    op: str | None = None

    def view(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "created_at": self.created_at,
            "size_bytes": self.size_bytes,
            "ours": self.ours,
            "op": self.op,
        }


def _archive_meta(path: Path) -> tuple[str | None, str | None]:
    """The manifest's ``(instance_id, op)``; ``(None, None)`` when it cannot be read."""
    try:
        manifest = read_manifest(path)
    except Exception:  # unreadable: nobody's
        return None, None
    owner, op = manifest.get("instance_id"), manifest.get("op")
    return (owner if isinstance(owner, str) else None, op if isinstance(op, str) else None)


def _archive_instance(path: Path) -> str | None:
    return _archive_meta(path)[0]


def list_kept(destination: Path, *, instance: str | None = None) -> list[KeptInfo]:
    """The kept archives in ``destination`` (regular files only), newest first. With
    ``instance``, ``ours`` says which that instance wrote."""
    if not destination.is_dir():
        return []
    out: list[KeptInfo] = []
    for entry in os.scandir(destination):
        match = KEPT_PATTERN.fullmatch(entry.name)
        if match is None or not entry.is_file(follow_symlinks=False):
            continue
        path = Path(entry.path)
        owner, op = _archive_meta(path)
        ours = None if instance is None else owner == instance
        stamp, size = _stamp_to_iso(match[1]), entry.stat().st_size
        out.append(KeptInfo(entry.name, path, match[3], stamp, size, ours, op))
    return sorted(out, key=lambda k: k.name, reverse=True)


def find_kept(destination: Path, kind: str, op: str, *, instance: str | None) -> KeptInfo | None:
    """The newest kept archive of KIND made for operation ``op`` by ``instance``, or ``None``.
    With ``instance`` ``None`` (no id yet) only an archive that carries no instance id matches:
    another instance's is never returned."""
    for info in list_kept(destination, instance=instance):
        if info.kind != kind or info.op != op:
            continue
        if instance is None:
            if _archive_meta(info.path)[0] is None:
                return info
        elif info.ours:
            return info
    return None


def mark_kept(destination: Path, name: str, kind: str, *, instance: str | None) -> KeptInfo:
    """Keep the archive ``destination/name``: rename it to its kept name, out of retention's reach.

    Only an archive this app wrote under that name (its manifest's archive id is in the name) and
    that ``instance`` wrote (or that has no instance id) is kept: another instance sharing the
    directory keeps its own. An archive already kept is returned as it is. Never replaces a file.
    """
    kept_name("slipcase-backup.zip", kind)  # a bad kind fails first
    already = KEPT_PATTERN.fullmatch(name)
    if already is not None:
        path = destination / name
        if path.is_symlink() or not path.is_file():
            raise ArchiveError(f"{path} does not exist")
        _check_named(path, already[2], destination, instance)
        if already[3] != kind:
            raise ArchiveError(f"{name} is already kept as {already[3]!r}, not {kind!r}")
        return KeptInfo(name, path, kind, _stamp_to_iso(already[1]), path.stat().st_size)
    match = NAME_PATTERN.fullmatch(name)
    if match is None:
        raise ArchiveError(
            f"{name} is not an archive name this app writes (slipcase-backup-<time>-<id>.zip)"
        )
    path = destination / name
    if path.is_symlink() or not path.is_file():
        done = destination / kept_name(name, kind)
        if done.is_file() and not done.is_symlink():
            # Asked again after the mark finished (the plain name is gone): it is kept.
            _check_named(done, match[2], destination, instance)
            return KeptInfo(done.name, done, kind, _stamp_to_iso(match[1]), done.stat().st_size)
        raise ArchiveError(f"{path} does not exist")
    _check_named(path, match[2], destination, instance)
    target = destination / kept_name(name, kind)
    if target.is_file() and not target.is_symlink() and os.path.samefile(path, target):
        # A mark cut off between the link and the unlink: the same file under both names.
        path.unlink()
        fsync_dir(destination)
        return KeptInfo(target.name, target, kind, _stamp_to_iso(match[1]), target.stat().st_size)
    if target.exists() or target.is_symlink():
        raise ArchiveError(f"{target} already exists")
    try:
        os.link(path, target)  # never replaces a file
    except OSError:
        if target.exists():
            raise ArchiveError(f"{target} already exists") from None
        os.rename(path, target)  # a filesystem without hard links
    else:
        path.unlink()
    fsync_dir(destination)
    return KeptInfo(target.name, target, kind, _stamp_to_iso(match[1]), target.stat().st_size)


def _check_named(path: Path, id8: str, destination: Path, instance: str | None) -> None:
    """``path`` is an archive this app wrote under its name (the manifest's archive id starts
    with ``id8``) and ``instance`` wrote it (or it has no instance id); :class:`ArchiveError`
    otherwise. A file that only has a kept archive's name is never accepted as one."""
    manifest = read_manifest(path)
    archive_id = str(manifest.get("archive_id", ""))
    if not archive_id or archive_id[:8] != id8:
        raise ArchiveError(f"{path.name}: its manifest does not match its name, so it is not kept")
    owner = manifest.get("instance_id")
    if owner is not None and instance is not None and owner != instance:
        raise ArchiveError(
            f"{path.name} was written by another Slipcase instance sharing {destination}; only "
            "that instance can keep it"
        )


#: An archive is read from its path, or from a file already open for reading (so a restore can
#: check the whole-file SHA-256 and then read the very same open file).
ArchiveSource = Path | BinaryIO


def _label(source: ArchiveSource) -> str:
    return (
        source.name
        if isinstance(source, Path)
        else Path(str(getattr(source, "name", "archive"))).name
    )


def file_sha256(source: ArchiveSource) -> str:
    """SHA-256 of the whole file (an open file is read from the start and rewound)."""
    digest = hashlib.sha256()
    if isinstance(source, Path):
        with source.open("rb") as handle:
            for chunk in iter(lambda: handle.read(_CHUNK), b""):
                digest.update(chunk)
        return digest.hexdigest()
    source.seek(0)
    for chunk in iter(lambda: source.read(_CHUNK), b""):
        digest.update(chunk)
    source.seek(0)
    return digest.hexdigest()


def member_chunks(archive: zipfile.ZipFile, name: str, size: int) -> Iterator[bytes]:
    """Read at most one byte beyond the agreed size, even if the ZIP header understates it."""
    info = copy.copy(archive.getinfo(name))
    if info.orig_filename != name:
        raise ArchiveError(f"invalid member name {info.orig_filename!r}")
    if size < 0 or info.file_size != size:
        raise ArchiveError(f"size mismatch for {name}")
    if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        raise ArchiveError(f"unsupported compression for {name}")
    # ZipExtFile truncates at file_size, hiding surplus decompressed bytes. Give it one
    # sentinel byte of headroom. Its ordinary CRC and local header checks still apply.
    info.file_size += 1
    remaining = size
    with archive.open(info) as src:
        while chunk := src.read(min(_CHUNK, remaining + 1)):
            if len(chunk) > remaining:
                raise ArchiveError(f"{name} exceeds its declared size")
            remaining -= len(chunk)
            yield chunk
    if remaining:
        raise ArchiveError(f"truncated member {name}")


def read_manifest(path: ArchiveSource) -> dict[str, Any]:
    """``manifest.json`` of the archive at ``path`` (checked for format, not for checksums)."""
    label = _label(path)
    try:
        with zipfile.ZipFile(path) as archive:
            info = archive.getinfo(MANIFEST)
            if info.file_size > 64 * 1024 * 1024:
                raise ArchiveError("manifest.json is implausibly large")
            manifest = json.loads(b"".join(member_chunks(archive, MANIFEST, info.file_size)))
    except ArchiveError:
        raise
    except Exception as exc:  # zipfile/zlib raise many types for unreadable data
        # BadZipFile, KeyError (no manifest), ValueError (JSON), OSError, NotImplementedError (an
        # unsupported compression method), RuntimeError (encrypted), zlib.error, EOFError ...
        raise ArchiveError(
            f"{label} is not a readable Slipcase backup archive ({type(exc).__name__}: {exc})"
        ) from exc
    if not isinstance(manifest, dict) or manifest.get("format") != ARCHIVE_FORMAT:
        raise ArchiveError(f"{label} is not a Slipcase backup archive (format)")
    version = manifest.get("format_version")
    if not isinstance(version, int) or not 1 <= version <= ARCHIVE_VERSION:
        raise ArchiveError(
            f"{label} has archive format version {version!r}; this version reads "
            f"1-{ARCHIVE_VERSION}"
        )
    return manifest


def read_instance_id(data_dir: Path) -> str | None:
    """The id in ``$DATA_DIR/instance-id``, or ``None`` before the first backup made one."""
    path = data_dir / INSTANCE_ID_FILE
    try:
        value = path.read_text(encoding="ascii").strip()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        raise ArchiveError(
            f"cannot read {path}: {exc}; with the app stopped, fix its permissions (it should "
            "be owned by the container user, mode 0600) or delete it so a new one is made at "
            "the next backup, but only if no other Slipcase instance shares this backup "
            "directory"
        ) from exc
    if _INSTANCE_ID.fullmatch(value) is None:
        raise ArchiveError(
            f"{path} does not hold an instance id; with the app stopped, delete it so a new "
            "one is made at the next backup, but only if no other Slipcase instance shares "
            "this backup directory (this instance's older archives are then no longer pruned "
            "automatically)"
        )
    return value


def instance_id_problem(data_dir: Path) -> str | None:
    """Why ``$DATA_DIR/instance-id`` cannot be used (it names the file and the fix), or ``None``
    when it is fine or absent. Never raises: a bad id must not stop a backup or a dry run."""
    try:
        read_instance_id(data_dir)
    except ArchiveError as exc:
        return str(exc)
    return None


def instance_id(data_dir: Path) -> str:
    """This installation's id, from ``$DATA_DIR/instance-id`` (created once, ``0600``).

    It lives in a file beside the database, not in it, so a restore (which replaces only the
    database and ``images/``) never copies another instance's id: a scratch instance restored
    from this one's archive has its own id, and its retention never prunes this one's archives.
    """
    existing = read_instance_id(data_dir)
    if existing is not None:
        return existing
    path = data_dir / INSTANCE_ID_FILE
    make_private_dirs(data_dir)
    fresh = new_id()
    with sibling_temp(path) as (tmp, handle):
        handle.write((fresh + "\n").encode("ascii"))
        handle.flush()
        os.fsync(handle.fileno())
        try:
            os.link(tmp, path)  # Another process may have published its id first.
        except FileExistsError:
            return instance_id(data_dir)
    fsync_dir(data_dir)
    return fresh


def _ours(info: ArchiveInfo, instance: str) -> bool:
    """True when the file's manifest says this instance wrote it under this name.

    An archive without ``instance_id`` (written before it existed) or with another instance's is
    not ours, so it is never pruned."""
    try:
        manifest = read_manifest(info.path)
    except Exception as exc:  # unreadable means "not ours", never a failure
        log.warning(
            "skipping %s: %s",
            info.name,
            exc,
            extra={"event": "backup.archive_skipped", "detail": {"name": info.name}},
        )
        return False
    archive_id = str(manifest.get("archive_id", ""))
    return (
        bool(archive_id)
        and info.name.endswith(f"-{archive_id[:8]}.zip")
        and manifest.get("instance_id") == instance
    )


@dataclass(frozen=True, slots=True)
class PruneResult:
    removed: tuple[str, ...] = ()
    #: Matching names that are not confirmed as this instance's archives: never deleted.
    skipped: tuple[str, ...] = ()


def prune_archives(
    destination: Path,
    keep: int,
    *,
    instance: str,
    protect: str | None = None,
    now: datetime | None = None,
    dry_run: bool = False,
) -> PruneResult:
    """Keep the newest ``keep`` archives this instance wrote; delete older ones.

    Only files whose name matches :data:`NAME_PATTERN` **and** whose ``manifest.json`` says
    ``format: slipcase-backup`` with the archive id in the name and this ``instance``'s id
    count as generations. Nothing else in the directory is ever touched (pre-migration
    snapshots, other tools' files, archives that cannot be read, archives of another instance
    sharing the directory, archives from before instance ids), except this app's own
    ``.partial`` leftovers older than 24 hours.

    ``protect`` (the archive a backup just wrote) is never pruned and takes one of the ``keep``
    places, whatever the name order says (a clock set back, or a future-dated archive).
    """
    if keep < 1:
        raise ValueError("keep at least one generation")
    removed: list[str] = []
    skipped: list[str] = []
    archives = list_archives(destination)
    kept = 1 if protect is not None and any(a.name == protect for a in archives) else 0
    for info in archives:
        if info.name == protect:
            continue
        if not _ours(info, instance):
            skipped.append(info.name)
            continue
        kept += 1
        if kept <= keep:
            continue
        if not dry_run:
            with contextlib.suppress(FileNotFoundError):
                info.path.unlink()
        removed.append(info.name)
    moment = (now or utc_now()).timestamp()
    if destination.is_dir() and not dry_run:
        for entry in os.scandir(destination):
            stale = (
                _PARTIAL.fullmatch(entry.name)
                and entry.is_file(follow_symlinks=False)
                and moment - entry.stat().st_mtime > _PARTIAL_MAX_AGE.total_seconds()
            )
            if stale:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(entry.path)
    return PruneResult(tuple(removed), tuple(skipped))


# --------------------------------------------------------------------------- verify


def _hash_member(archive: zipfile.ZipFile, name: str, size: int) -> str:
    digest = hashlib.sha256()
    for chunk in member_chunks(archive, name, size):
        digest.update(chunk)
    return digest.hexdigest()


def verify_archive(path: ArchiveSource) -> dict[str, Any]:
    """Check the archive completely before anything trusts it; returns its manifest.

    The manifest must be ours, every member name allowed, the member set exactly the manifest's
    file list plus ``manifest.json`` (nothing missing, nothing extra, no duplicates), and every
    member's size and SHA-256 equal to the manifest's. :class:`ArchiveError` otherwise.

    This detects corruption, not tampering: the manifest is not signed, so whoever can write the
    archive can also rewrite its checksums. Against that, compare the whole file's SHA-256 with
    the one recorded off-host when the backup was made (``restore --expect-sha256``).
    """
    manifest = read_manifest(path)
    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        raise ArchiveError("manifest.json lists no files")
    expected: dict[str, tuple[str, int]] = {}
    for entry in files:
        if not isinstance(entry, dict):
            raise ArchiveError("manifest.json has a malformed file entry")
        name, sha, size = entry.get("path"), entry.get("sha256"), entry.get("size")
        if not isinstance(name, str) or not member_allowed(name):
            raise ArchiveError(f"manifest.json names a file that is not allowed: {name!r}")
        if not isinstance(sha, str) or not isinstance(size, int) or name in expected:
            raise ArchiveError(f"manifest.json has a malformed or duplicate entry for {name}")
        expected[name] = (sha, size)
    if DB_MEMBER not in expected:
        raise ArchiveError("the archive has no database snapshot")
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            if len(names) != len(set(names)):
                raise ArchiveError("the archive has duplicate member names")
            actual = set(names) - {MANIFEST}
            if actual != set(expected):
                missing = sorted(set(expected) - actual)[:5]
                extra = sorted(actual - set(expected))[:5]
                raise ArchiveError(
                    "archive members differ from the manifest: "
                    f"missing {missing}, unexpected {extra}"
                )
            for name, (sha, size) in expected.items():
                if _hash_member(archive, name, size) != sha:
                    raise ArchiveError(f"checksum mismatch for {name}")
    except ArchiveError:
        raise
    except Exception as exc:  # see read_manifest: any read error is "damaged"
        raise ArchiveError(f"{_label(path)} is damaged ({type(exc).__name__}: {exc})") from exc
    return manifest


# --------------------------------------------------------------------------- create


def _archive_scrub(conn: sqlite3.Connection) -> None:
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "agent_tokens" in tables:
        conn.execute("UPDATE agent_tokens SET secret_sha256 = ?", (REDACTED_SECRET,))
    if "jobs" in tables:
        conn.execute(
            "DELETE FROM jobs WHERE type = 'BACKUP_CREATE' AND state IN ('PENDING', 'RUNNING')"
        )


def _counts(conn: sqlite3.Connection) -> dict[str, int]:
    counts = export.count_rows(conn)
    for table in ("jobs", "metadata_candidates"):
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if table in tables:
            counts[table] = int(conn.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0])  # noqa: S608
    return counts


@dataclass(frozen=True, slots=True)
class BackupPlan:
    """What a backup would do now (``POST /admin/backups?dry_run=true``, ``backup --dry-run``)."""

    destination: Path
    shares_data_disk: bool
    retention: int
    database_bytes: int
    image_files: int
    image_bytes: int
    counts: dict[str, int]
    would_prune: tuple[str, ...]
    #: Problems that do not stop a backup but change what it does (a bad ``instance-id``).
    warnings: tuple[str, ...] = ()

    @property
    def estimated_bytes(self) -> int:
        return self.database_bytes + self.image_bytes

    def view(self) -> dict[str, Any]:
        return {
            "destination": str(self.destination),
            "shares_data_disk": self.shares_data_disk,
            "retention": self.retention,
            "estimated_bytes": self.estimated_bytes,
            "database_bytes": self.database_bytes,
            "image_files": self.image_files,
            "image_bytes": self.image_bytes,
            "counts": self.counts,
            "would_prune": list(self.would_prune),
        }


def shares_data_disk(settings: Settings, destination: Path) -> bool:
    """True when backups would land on the live data's disk (ADR-0007 §3 warning)."""
    if destination != settings.backup_dir:
        return True
    try:
        return os.stat(destination).st_dev == os.stat(settings.data_dir).st_dev
    except OSError:
        return False


def plan_backup(settings: Settings, *, retention: int, keep: bool = False) -> BackupPlan:
    """A dry run: reads the live DB (one read snapshot) and lists the destination; writes
    nothing, takes no gate."""
    destination = settings.backup_destination()
    db_path = settings.database_path
    conn = export.open_export_connection(db_path)
    try:
        refs = image_references(conn)
        counts = _counts(conn)
    finally:
        conn.close()
    store = ImageStore.for_settings(settings)
    image_bytes = 0
    for ref in refs:
        if ref.byte_size is not None:
            image_bytes += ref.byte_size
        else:
            with contextlib.suppress(OSError, UnsafeStorageKey):
                image_bytes += store.path(ref.storage_key).stat().st_size
    warnings: list[str] = []
    instance: str | None = None
    problem = instance_id_problem(settings.data_dir)  # a dry run creates nothing
    if problem is None:
        instance = read_instance_id(settings.data_dir)
    else:
        warnings.append(
            f"{problem}. Until then backups are written without an instance id and never pruned."
        )
    existing = [a for a in list_archives(destination) if _ours(a, instance)] if instance else []
    # A kept backup (keep=True) is not a generation and prunes nothing.
    would_prune = () if keep else tuple(a.name for a in existing[max(retention - 1, 0) :])
    return BackupPlan(
        destination=destination,
        shares_data_disk=shares_data_disk(settings, destination),
        retention=retention,
        database_bytes=db_path.stat().st_size if db_path.exists() else 0,
        image_files=len(refs),
        image_bytes=image_bytes,
        counts=counts,
        would_prune=would_prune,
        warnings=tuple(warnings),
    )


@dataclass(frozen=True, slots=True)
class BackupResult:
    archive_id: str
    name: str
    path: Path
    created_at: str
    size_bytes: int
    sha256: str
    schema_revision: str | None
    counts: dict[str, int]
    image_files: int
    gate_seconds: float
    problems: tuple[dict[str, str], ...] = ()
    pruned: tuple[str, ...] = ()
    shares_data_disk: bool = False
    #: Things that went wrong after the archive was safely in place (retention pruning).
    warnings: tuple[str, ...] = ()

    def view(self) -> dict[str, Any]:
        """The ``BACKUP_CREATE`` job result (api-contract §15.1 ``BackupResult``)."""
        return {
            "archive_id": self.archive_id,
            "name": self.name,
            "destination": str(self.path.parent),
            "created_at": self.created_at,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "schema_revision": self.schema_revision,
            "counts": self.counts,
            "image_files": self.image_files,
            "gate_seconds": round(self.gate_seconds, 3),
            "problems": [dict(p) for p in self.problems],
            "pruned": list(self.pruned),
            "shares_data_disk": self.shares_data_disk,
            "warnings": list(self.warnings),
        }


def _link_or_copy(source: Path, target: Path) -> None:
    make_private_dirs(target.parent)
    try:
        os.link(source, target)
    except OSError:
        shutil.copy2(source, target)


def _file_sha256(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK), b""):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _add_file(
    archive: zipfile.ZipFile, source: Path, name: str, *, compress: bool
) -> tuple[str, int]:
    """Add ``source`` as member ``name``, hashing what is written."""
    digest = hashlib.sha256()
    size = 0
    compression = zipfile.ZIP_DEFLATED if compress else zipfile.ZIP_STORED
    info = zipfile.ZipInfo.from_file(source, name)
    info.compress_type = compression
    info.external_attr = 0o600 << 16
    with source.open("rb") as src, archive.open(info, "w", force_zip64=True) as dest:
        for chunk in iter(lambda: src.read(_CHUNK), b""):
            digest.update(chunk)
            size += len(chunk)
            dest.write(chunk)
    return digest.hexdigest(), size


def _hold_work_dir(work: Path) -> int:
    """Lock ``work/.lock`` exclusive for the backup's lifetime (released when the fd closes,
    which the kernel also does when the process dies): how :func:`sweep_work_dirs` tells a
    running backup's work directory from a crashed one's.

    The lock is taken *blocking*: the only other holder of this file is a sweeper probing it for
    an instant (it opens the file the moment it exists), and failing the backup because a probe
    happened to coincide would be wrong. A backup waits that instant out."""
    fd = os.open(
        work / _WORK_LOCK, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600
    )
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
    except OSError as exc:
        if not lock_unsupported(exc, work.parent.parent):
            os.close(fd)
            raise
    except BaseException:
        os.close(fd)
        raise
    return fd


def _work_dir_in_use(path: Path, moment: float) -> bool:
    try:
        age = moment - path.stat().st_mtime
    except FileNotFoundError:
        return True  # already gone
    try:
        fd = os.open(path / _WORK_LOCK, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        # No lock yet (a backup that is just starting) or none at all (an older version's, or a
        # crash before the lock was made): only its age can tell.
        return age <= _WORK_MAX_AGE.total_seconds()
    except OSError:
        return True  # cannot tell: keep it
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True  # a live backup holds it
    except OSError as exc:
        if not lock_unsupported(exc, path.parent.parent):
            raise
        return True  # ownership cannot be determined safely
    finally:
        os.close(fd)
    # Free: its backup ended without removing it. The grace period covers the moment between a
    # starting backup creating the lock file and locking it.
    return age <= _WORK_LOCK_GRACE.total_seconds()


def sweep_work_dirs(data_dir: Path, *, now: datetime | None = None) -> tuple[str, ...]:
    """Remove ``$DATA_DIR/tmp/backup-*`` work directories no live backup holds (a crashed
    backup's leftovers, with their hard links to images). Run at start-up and with each prune."""
    root = data_dir / "tmp"
    if not root.is_dir():
        return ()
    moment = (now or utc_now()).timestamp()
    removed: list[str] = []
    for entry in os.scandir(root):
        if _WORK_DIR.fullmatch(entry.name) is None or not entry.is_dir(follow_symlinks=False):
            continue
        if _work_dir_in_use(Path(entry.path), moment):
            continue
        shutil.rmtree(entry.path, ignore_errors=True)
        removed.append(entry.name)
    if removed:
        log.info(
            "removed stale backup work directories",
            extra={"event": "backup.work_dirs_swept", "detail": removed},
        )
    return tuple(removed)


def create_backup(
    settings: Settings,
    *,
    gate: MaintenanceGate,
    retention: int,
    trigger: str,
    created_by: str,
    gate_timeout: float = 60.0,
    progress: Callable[[], object] | None = None,
    now: Callable[[], datetime] = utc_now,
    keep: str | None = None,
    op: str | None = None,
) -> BackupResult:
    """Write one verified archive (see the module docstring) and prune old generations.

    ``keep=KIND`` writes a kept archive (``…-kept-KIND.zip``), which retention never prunes, and
    prunes nothing. ``op`` (only with ``keep``) ties it to a caller's operation: it is recorded
    in the manifest (``op``; older versions ignore the field) and :func:`find_kept` finds it."""
    if keep is not None:
        kept_name("slipcase-backup.zip", keep)  # a bad kind fails before anything is written
    if op is not None and (keep is None or OP_PATTERN.fullmatch(op) is None):
        raise ArchiveError(f"{op!r} is not an operation token for a kept archive")
    destination = settings.backup_destination()
    make_private_dirs(destination)
    db_path = settings.database_path
    if not db_path.is_file():
        raise ArchiveError(f"database {db_path} does not exist")
    instance: str | None
    id_problem: str | None = None
    try:
        instance = instance_id(settings.data_dir)
    except (ArchiveError, OSError) as exc:
        # A bad id never blocks an archive: write it without one (it is then never pruned, which
        # is safe) and skip pruning for this run.
        instance, id_problem = None, str(exc)
        log.error(
            "backing up without an instance id: %s",
            exc,
            extra={"event": "backup.instance_id_unusable", "detail": {"error": str(exc)}},
        )
    started = now()
    archive_id = new_id()
    name = f"slipcase-backup-{started.strftime('%Y%m%dT%H%M%SZ')}-{archive_id[:8]}.zip"
    # The partial file keeps the ordinary name, so a crashed kept backup's leftover is swept too.
    partial = destination / f".{name}.partial-{secrets.token_hex(4)}"
    if keep is not None:
        name = kept_name(name, keep)
    final = destination / name
    store = ImageStore.for_settings(settings)
    problems: list[dict[str, str]] = []
    tmp_root = settings.data_dir / "tmp"
    make_private_dirs(tmp_root)
    work = tmp_root / f"backup-{archive_id[:8]}-{secrets.token_hex(4)}"
    work_lock: int | None = None
    created_partial = False
    try:
        make_private_dirs(work)
        work_lock = _hold_work_dir(work)
        # 1-4: the gate covers the snapshot and the hard links only.
        gate_start = time.monotonic()
        with gate.hold(timeout=gate_timeout):
            snapshot = snapshot_database(db_path, work / "catalog.sqlite3", scrub=_archive_scrub)
            conn = sqlite3.connect(snapshot.path, isolation_level=None)
            try:
                refs = image_references(conn)
            finally:
                conn.close()
            staged: list[tuple[ImageRef, Path]] = []
            for ref in refs:
                try:
                    source = store.path(ref.storage_key)
                except UnsafeStorageKey:
                    problems.append({"storage_key": ref.storage_key, "problem": "unsafe_key"})
                    continue
                if not source.is_file():
                    problems.append({"storage_key": ref.storage_key, "problem": "missing"})
                    continue
                target = work / "images" / ref.storage_key
                if not target.exists():
                    _link_or_copy(source, target)
                staged.append((ref, target))
        gate_seconds = time.monotonic() - gate_start
        if progress is not None:
            progress()

        # 5: the exports of the same snapshot, then the zip.
        meta = export.ExportMeta(
            exported_by=created_by, exported_at=format_timestamp(started), app_version=__version__
        )
        conn = export.open_export_connection(snapshot.path)
        try:
            with (work / "catalog.json").open("w", encoding="utf-8") as out:
                export.write_json(conn, out, meta)
            csv_files = export.write_csv_dir(conn, work / "csv", meta)
            counts = _counts(conn)
        finally:
            conn.close()
        if progress is not None:
            progress()

        files: list[dict[str, Any]] = []
        # Created 0600 (never with the umask's mode, not even for a moment) and never over an
        # existing file; the zip is written through this one descriptor.
        fd = os.open(partial, PRIVATE_CREATE, 0o600)
        created_partial = True
        with (
            os.fdopen(fd, "wb") as zip_out,
            zipfile.ZipFile(zip_out, "w", allowZip64=True) as archive,
        ):
            sha, size = _add_file(archive, snapshot.path, DB_MEMBER, compress=True)
            files.append({"path": DB_MEMBER, "size": size, "sha256": sha, "kind": "database"})
            seen: set[str] = set()
            for index, (ref, staged_path) in enumerate(staged):
                member = f"images/{ref.storage_key}"
                if member in seen:
                    continue
                seen.add(member)
                sha, size = _add_file(archive, staged_path, member, compress=False)
                if ref.sha256 and sha != ref.sha256:
                    problems.append(
                        {"storage_key": ref.storage_key, "problem": "checksum_mismatch"}
                    )
                files.append(
                    {"path": member, "size": size, "sha256": sha, "kind": f"image_{ref.kind}"}
                )
                if progress is not None and index % 200 == 199:
                    progress()
            sha, size = _add_file(archive, work / "catalog.json", JSON_MEMBER, compress=True)
            files.append({"path": JSON_MEMBER, "size": size, "sha256": sha, "kind": "export_json"})
            for path in csv_files:
                member = f"export/csv/{path.name}"
                sha, size = _add_file(archive, path, member, compress=True)
                files.append({"path": member, "size": size, "sha256": sha, "kind": "export_csv"})
            manifest = {
                "format": ARCHIVE_FORMAT,
                "format_version": ARCHIVE_VERSION,
                "archive_id": archive_id,
                **({"instance_id": instance} if instance is not None else {}),
                **({"op": op} if op is not None else {}),
                "created_at": format_timestamp(started),
                "app_version": __version__,
                "schema_revision": snapshot.schema_revision,
                "trigger": trigger,
                "created_by": created_by,
                "counts": counts,
                "images": {
                    "rows": counts.get("images", 0),
                    "files": len(seen),
                    "bytes": sum(f["size"] for f in files if str(f["kind"]).startswith("image_")),
                },
                "problems": problems,
                "excluded": [
                    "$DATA_DIR/secrets/",
                    "$DATA_DIR/ai-staging/",
                    "temporary and lock files",
                    "user_sessions rows (every session ends)",
                    "idempotency_records rows",
                    "agent token secret hashes (redacted; rotate each token after a restore)",
                    "queued or running BACKUP_CREATE jobs",
                ],
                "contains_sensitive": [
                    "Argon2id password hashes (users can sign in after a restore)",
                    "personal reading and viewing history",
                ],
                "files": files,
            }
            archive.writestr(MANIFEST, json.dumps(manifest, indent=2, ensure_ascii=False))
            archive.close()  # writes the central directory, before the fsync below
            zip_out.flush()
            os.fsync(zip_out.fileno())

        # 6: verify as a restore would, then publish atomically.
        verify_archive(partial)
        archive_sha, archive_size = _file_sha256(partial)
        publish_file(partial, final)
        created_partial = False
    except BaseException:
        if created_partial:
            with contextlib.suppress(FileNotFoundError):
                partial.unlink()
        raise
    finally:
        shutil.rmtree(work, ignore_errors=True)
        if work_lock is not None:
            os.close(work_lock)

    # 7: retention, and leftovers of crashed backups. The archive is in place and verified: a
    # failure here is a warning on the result, never a reason to write the archive again.
    warnings: list[str] = []
    pruned: tuple[str, ...] = ()
    if id_problem is not None:
        warnings.append(
            f"retention pruning skipped: {id_problem}. This archive has no instance id, so it "
            "is never pruned either."
        )
    try:
        sweep_work_dirs(settings.data_dir)
        if instance is not None and keep is None:
            pruned = prune_archives(destination, retention, instance=instance, protect=name).removed
    except Exception as exc:
        log.warning(
            "backup written, but pruning old archives failed: %s",
            exc,
            exc_info=True,
            extra={"event": "backup.prune_failed", "detail": {"name": name}},
        )
        warnings.append(f"retention pruning failed: {type(exc).__name__}: {exc}")
    return BackupResult(
        archive_id=archive_id,
        name=name,
        path=final,
        created_at=format_timestamp(started),
        size_bytes=archive_size,
        sha256=archive_sha,
        schema_revision=snapshot.schema_revision,
        counts=counts,
        image_files=len(seen),
        gate_seconds=gate_seconds,
        problems=tuple(problems),
        pruned=pruned,
        shares_data_disk=shares_data_disk(settings, destination),
        warnings=tuple(warnings),
    )
