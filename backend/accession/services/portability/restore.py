"""Restore a backup archive into a stopped or clean instance (M8-03; plan §13.4 step 6, ADR-0007
§5, api-contract §15.4).

:func:`restore_archive` does, in order, and stops at the first failure:

0. **Cheap checks, before anything is copied** (nothing is written but the lock files): the
   catalog lock (:mod:`accession.catalog_lock`) and the instance lock (:mod:`.gate`) must be
   free, so a server using the same ``$DATA_DIR`` (or another restore) blocks the restore with
   :class:`~accession.catalog_lock.CatalogInUse` (``accession-admin`` exits ``75``) and both are
   then held until the restore ends, which keeps a server from starting meanwhile; then an
   existing database or non-empty ``images/`` is refused unless ``force``; and there must be
   room for the copy plus the extraction (``disk_full`` otherwise).
1. **Copy the archive** once into ``$DATA_DIR/.restore-<hex>/archive.zip`` (``0600``) while
   hashing it. Everything below reads that private copy, never the original again, so a file
   rewritten in place after it was hashed cannot be what is verified or restored. The run
   directory holds an exclusive ``flock`` on its ``.lock`` file for as long as the restore runs
   (the way a backup's work directory does), so start-up and ``doctor`` never mistake a live run
   for a leftover; it is removed when the restore ends. ``--verify-only`` does only this step and
   the next, takes no instance lock (it may run while the app is up) and removes its copy.
2. **Verify the archive** completely (:func:`.archive.verify_archive`: format, allowed member
   names, exact member set, every size and SHA-256) and check that its schema revision is one this
   version knows (an archive from a newer version is refused). Nothing has been touched yet.
3. **Extract** into a private staging directory inside ``$DATA_DIR`` (checksums re-checked while
   writing; only the archive's allowed member names are ever used as paths), then run
   ``integrity_check`` and ``foreign_key_check`` on the staged database and compare its row counts
   with the manifest.
4. **Migrate** the staged database to this version's schema when the archive is older (unless
   ``migrate=False``, for rolling back to the archive's own app version), then **rebuild the
   search index** and check it for drift (only at head, where the index builder matches the
   schema), and check its foreign keys.
5. **Check image integrity** of the staged images: every original and variant the restored rows
   reference exists and matches its SHA-256. Problems the archive's manifest already lists (B5)
   are reported (as warnings: the restore is complete); any other is a failure. Up to here
   nothing in the catalog has changed: every failure is a refusal (``RestoreError.code``).
6. **Swap in** the staged database and ``images/`` by renames, bracketed by the restore journal
   (:mod:`.journal`): ``started`` is written durably just before the first rename and
   ``completed`` once the renames are durable (directories fsynced). The previous files are
   moved aside to ``.restore-previous-<hex>/`` first; if a rename fails, the restored files are
   removed, the previous ones put back and the journal put back as it was (a rollback that
   itself fails is reported with the directory that holds them, never silently, and leaves the
   journal ``started``). Before ``completed`` is written, what was replaced (the previous
   catalog, its ``ai-staging/`` files, and an earlier unfinished restore's directories) is
   renamed into ``.restore-done-<hex>/``, deleted after. ``$DATA_DIR/secrets/`` and
   ``$DATA_DIR/locks/`` are never touched.

Accounts, sessions and tokens (the decision is api-contract §15 B9): users and their password
hashes come back, so people sign in with the passwords they had when the backup was taken; no
session is in an archive, so everyone signs in again; agent tokens come back as identities (name,
sponsor, scopes, grants) with their secret hash redacted, so **every agent token must be rotated**
(or revoked) before an agent can connect again. Provider keys and the AI key are environment
settings and are not in the archive.
"""

from __future__ import annotations

import contextlib
import dataclasses
import errno
import fcntl
import hashlib
import logging
import os
import re
import secrets
import shutil
import signal
import sqlite3
import threading
import zipfile
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from types import FrameType
from typing import Any, Final

from alembic.script import ScriptDirectory
from alembic.util.exc import CommandError

from accession.catalog_lock import CatalogInUse, CatalogLockError, hold_catalog
from accession.db.engine import create_db_engine, make_private_dirs
from accession.db.migrations import alembic_config, head_revision, upgrade_to_head
from accession.db.session import Database
from accession.db.snapshot import SIDE_FILES, SnapshotError, verify_database_file
from accession.domain.clock import utc_now
from accession.images.store import ImageStore, UnsafeStorageKey
from accession.services import search_index
from accession.services.portability import export, journal
from accession.services.portability.archive import (
    DB_MEMBER,
    ArchiveError,
    ArchiveSource,
    image_references,
    member_allowed,
    verify_archive,
)
from accession.services.portability.gate import InstanceBusy, InstanceLock, MaintenanceGate
from accession.storage import chown_hint, is_disk_full

__all__ = [
    "REFUSAL_CODES",
    "KeptAside",
    "Leftover",
    "RestoreCancelled",
    "RestoreError",
    "RestoreReport",
    "check_archive",
    "check_images",
    "copy_out_command",
    "defer_signals",
    "find_restore_leftovers",
    "format_recovery",
    "kept_aside_view",
    "kept_asides",
    "leftover_state",
    "op_mismatch_message",
    "recovery_script",
    "recovery_steps",
    "restore_archive",
    "signal_guard",
]

log = logging.getLogger(__name__)

_CHUNK: Final = 1 << 20
_COPY_NAME: Final = "archive.zip"
#: A real restore needs the private copy (the archive's size) plus the extracted database and
#: images (the sum of the manifest's member sizes, read from the zip's central directory before
#: anything is copied), plus this much for the migration and the search index.
RESTORE_MARGIN: Final = 64 << 20
#: ``--verify-only`` needs only the copy, but may run while the app is up: it must not leave the
#: live ``$DATA_DIR`` nearly full, so it is refused unless at least this much, plus
#: :data:`VERIFY_ONLY_RESERVE_FRACTION` of the space that is free now, would remain after the copy
#: (a fraction of the free space, not of the volume, so a large disk is not penalised).
VERIFY_ONLY_RESERVE: Final = 256 << 20
VERIFY_ONLY_RESERVE_FRACTION: Final = 0.05


#: Why a restore did not complete (``RestoreError.code``, the ``code`` of ``restore --json``).
#: All but ``incomplete`` and ``catalog_in_use`` mean "refused, nothing changed".
REFUSAL_CODES: Final = (
    "bad_argument",
    "archive_invalid",
    "schema_unknown",
    "catalog_exists",
    "op_mismatch",
    "disk_full",
    "cannot_prepare",
    "migration_failed",
    "check_failed",
    "rolled_back",
    "cancelled",
    "restore_unfinished",
)


class RestoreError(RuntimeError):
    """The restore was refused or failed; the message says what to do.

    ``code`` says why (:data:`REFUSAL_CODES`, ``catalog_in_use`` or ``incomplete``); ``touched``
    is true only when the catalog was left changed and the restore did not finish (the journal
    still says ``started``)."""

    def __init__(self, message: str, *, code: str = "archive_invalid", touched: bool = False):
        super().__init__(message)
        self.code = code
        self.touched = touched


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
    #: The signal (``SIGINT``…) received once the swap had begun: deferred, the restore finished.
    interrupted: str | None = None
    #: Every ``.restore-kept-*`` catalog in the data directory once it completed (a takeover's,
    #: this one's or an earlier one's: :func:`kept_asides`).
    kept_aside: tuple[KeptAside, ...] = ()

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
            "interrupted": self.interrupted,
            **kept_aside_view(self.kept_aside),
        }


_PREVIOUS_DIR: Final = re.compile(r"\.restore-previous-[0-9a-f]+")
_STAGING_DIR: Final = re.compile(r"\.restore-[0-9a-f]{12}")
#: A staging directory still being made (renamed to ``.restore-<hex>`` once it is locked): what a
#: SIGKILL in that instant leaves. Reported and removed like staging.
_BUILDING_DIR: Final = re.compile(r"\.restore-new-[0-9a-f]{12}")
#: What a finished restore replaced, renamed here before the journal says ``completed`` and
#: deleted after (a restore deletes any that a kill left behind).
_DONE_DIR: Final = re.compile(r"\.restore-done-[0-9a-f]{12}")
#: A catalog set aside by a restore that was taken over (journal module docstring): never
#: deleted by a restore; reported by the restore, ``restore --status`` and ``doctor``.
_KEPT_DIR: Final = re.compile(r"\.restore-kept-[0-9a-f]+")
#: A staging directory younger than this may belong to a restore that is running right now.
STAGING_GRACE: Final = timedelta(hours=1)


#: ``origin`` of a kept folder, from what the journal recorded as it was set aside
#: (:data:`.journal.REPLACED`); ``unknown`` when it recorded nothing about it.
_ORIGIN: Final = {
    "settled": "catalog_before_restore",
    "unfinished": "left_by_unfinished_restore",
    "unreadable": "in_place_unreadable_journal",
    "unrecorded": "in_place_unrecorded_restore",
}


@dataclass(frozen=True, slots=True)
class KeptAside:
    """A ``.restore-kept-<id>`` directory: a catalog (or the part of one that had been moved)
    set aside by a restore that did not finish, or by one that took over from it, and kept.
    ``holds`` is what it holds (:func:`leftover_state`'s ``full``, ``db_only``, ``images_only``,
    ``empty``, ``unknown``); ``schema_revision`` is its database's, when it can be read;
    ``origin`` what the journal recorded as it was set aside (``None``: nothing)."""

    path: Path
    holds: str
    schema_revision: str | None
    origin: dict[str, str | None] | None = None

    def view(self) -> dict[str, Any]:
        revision = self.schema_revision
        origin = self.origin or {}
        return {
            "path": str(self.path),
            "holds": self.holds,
            "schema_revision": revision,
            "schema_known": None if revision is None else schema_known(revision),
            "origin": _ORIGIN.get(origin.get("replaced") or "", "unknown"),
            "set_aside_by_op": origin.get("op"),
            "set_aside_by_archive": origin.get("archive"),
            "set_aside_at": origin.get("at"),
        }

    def _what_it_is(self) -> str:
        origin = self.origin or {}
        replaced = origin.get("replaced")
        if replaced not in _ORIGIN:
            return (
                "a catalog, or part of one, that a restore set aside and kept; the restore "
                "journal does not record which restore set it aside or what it was then (an "
                "older version kept it, or the journal was missing or could not be read)"
            )
        archive = Path(origin.get("archive") or "an unknown archive").name
        op = origin.get("op")
        run = f"the restore of {archive} ({f'--op {op}' if op else 'a restore run by hand'})"
        at = origin.get("at") or "an unknown time"
        if replaced == "settled":
            return f"the catalog as it was before {run} set it aside at {at}"
        if replaced == "unfinished":
            return (
                "what a restore that did not finish had left in place (part of its result, "
                f"part of the catalog before it, or both), set aside at {at} by {run}"
            )
        if replaced == "unrecorded":
            return (
                "what was in place while a catalog set aside by a restore was there and the "
                "restore journal recorded no unfinished restore (the catalog as it was, or what "
                f"a restore cut off had left), set aside at {at} by {run}"
            )
        return (
            "what was in place while the restore journal could not be read (the catalog as it "
            f"was, or what a restore cut off had left), set aside at {at} by {run}"
        )

    def line(self) -> str:
        """One line: what it is, that nothing uses it, and the command that deletes it."""
        what = {
            "full": "database and images",
            "db_only": "the database only",
            "images_only": "the images only",
            "empty": "nothing",
        }.get(self.holds, "files this version does not recognise")
        if self.schema_revision is None:
            schema = ""
        elif schema_known(self.schema_revision):
            schema = f", schema {self.schema_revision}"
        else:
            schema = f", schema {self.schema_revision}, which this version does not know"
        return (
            f"{self.path} holds {self._what_it_is()} ({what}{schema}). Nothing uses it, and no "
            "restore deletes it. Once you no longer want it, delete it from the compose "
            f"directory: {RUN_IN_CONTAINER} 'cd /data && rm -rf {self.path.name}'"
        )


def _schema_revision(db_file: Path) -> str | None:
    """The ``alembic_version`` of a database file, read-only (``None`` if it cannot be read)."""
    try:
        if not db_file.is_file():
            return None
        conn = sqlite3.connect(f"{db_file.as_uri()}?mode=ro&immutable=1", uri=True)
        try:
            row = conn.execute("SELECT version_num FROM alembic_version").fetchone()
        finally:
            conn.close()
    except (OSError, sqlite3.Error):  # a folder that cannot be searched: not known
        return None
    return str(row[0]) if row and row[0] is not None else None


def kept_asides(data_dir: Path) -> list[KeptAside]:
    """The ``.restore-kept-*`` directories in ``data_dir``, by name, with what the journal
    recorded about each (reads only; no lock)."""
    try:
        entries = sorted(os.scandir(data_dir), key=lambda e: e.name)
    except OSError:
        return []
    origins = journal.read_journal(data_dir).origins
    found: list[KeptAside] = []
    for entry in entries:
        if not _KEPT_DIR.fullmatch(entry.name) or not entry.is_dir(follow_symlinks=False):
            continue
        path = Path(entry.path)
        holds = leftover_state(Leftover("previous", path, timedelta(0)))
        origin = origins.get(journal.folder_id(entry.name) or "")
        found.append(KeptAside(path, holds, _schema_revision(path / "catalog.sqlite3"), origin))
    return found


def kept_aside_view(kept: Sequence[KeptAside]) -> dict[str, Any]:
    """``kept_aside`` (objects) and ``kept_aside_lines`` (one string each) of a ``--json``
    answer: the installer's helper prints the lines (``json_list``)."""
    return {
        "kept_aside": [k.view() for k in kept],
        "kept_aside_lines": [k.line() for k in kept],
    }


@dataclass(frozen=True, slots=True)
class Leftover:
    """A directory a restore left in ``$DATA_DIR``: ``previous`` holds the catalog that was
    replaced (the originals), ``staging`` is scratch space (the archive copy, extracted files),
    ``done`` is what a finished restore replaced, on its way to deletion."""

    kind: str
    path: Path
    age: timedelta


_RUN_LOCK: Final = ".lock"


def _run_dir_lock(path: Path) -> str:
    """``held`` when a restore holds ``path/.lock`` right now (probed without waiting), ``free``
    when the lock file is there and nobody holds it (the restore that made it is gone), ``none``
    when there is no lock file (a crash before it was made, or an older version's). One that
    cannot be probed is ``held`` (never report what might be live)."""
    try:
        fd = os.open(path / _RUN_LOCK, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return "none"
    except OSError:
        return "held"
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:  # BlockingIOError: held; anything else: cannot tell, so keep it
        return "held"
    finally:
        os.close(fd)
    return "free"


def _run_dir_held(path: Path) -> bool:
    return _run_dir_lock(path) == "held"


def find_restore_leftovers(
    data_dir: Path, *, staging_grace: timedelta = timedelta(0)
) -> list[Leftover]:
    """``.restore-previous-*`` directories, ``.restore-done-*`` ones and ``.restore-*`` staging
    directories older than ``staging_grace``, except those of a restore that is running now.
    (``.restore-kept-*`` are not leftovers: :func:`kept_asides`.)

    A running restore (or ``--verify-only``) holds an exclusive ``flock`` on ``<run dir>/.lock``
    for its whole life; a staging directory whose lock is held is skipped (probed with
    ``LOCK_NB``), and while any is held the ``.restore-previous-*`` directories are skipped too
    (one of them may be that restore's own, in use for the moment). Only unheld directories are
    reported. ``doctor`` also allows :data:`STAGING_GRACE` for staging directories with no lock
    file (a run made by a version without the lock, or one just being made); one whose lock file
    is there and free belongs to a restore that is gone, and is reported at once."""
    try:
        entries = list(os.scandir(data_dir))
    except OSError:
        return []
    moment = utc_now().timestamp()
    found: list[Leftover] = []
    live_run = False
    for entry in entries:
        if not entry.is_dir(follow_symlinks=False):
            continue
        grace = staging_grace
        if _PREVIOUS_DIR.fullmatch(entry.name):
            kind = "previous"
        elif _DONE_DIR.fullmatch(entry.name):
            kind = "done"
        elif _STAGING_DIR.fullmatch(entry.name) or _BUILDING_DIR.fullmatch(entry.name):
            kind = "staging"
            lock = _run_dir_lock(Path(entry.path))
            if lock == "held":
                live_run = True
                continue
            if lock == "free" and _STAGING_DIR.fullmatch(entry.name):
                grace = timedelta(0)  # made by a restore that is gone (a kill's leftover)
        else:
            continue
        try:
            age = timedelta(seconds=max(moment - entry.stat(follow_symlinks=False).st_mtime, 0))
        except OSError:
            continue
        if kind == "staging" and age < grace:
            continue
        found.append(Leftover(kind, Path(entry.path), age))
    if live_run:  # its own aside and trash may be among them, in use for the moment
        found = [leftover for leftover in found if leftover.kind == "staging"]
    return sorted(found, key=lambda leftover: leftover.path.name)


#: How the recovery commands reach ``data/``: it is ``0700`` and owned by the container's user, so
#: a host admin of any UID cannot ``cd`` into it. The shell runs *inside* the container, as that
#: user (the compose file's ``user:``), in ``/data``; the root file system stays read-only.
RUN_IN_CONTAINER: Final = journal.RUN_IN_CONTAINER
_UNDONE_DIR: Final = ".restore-undone"
_INDENT: Final = "    "


def leftover_state(leftover: Leftover) -> str:
    """What a leftover directory holds, from its actual contents: ``staging`` (scratch space),
    ``full`` (``previous`` with the database and the images), ``images_only`` (the rollback of a
    restore that already put the original database back, M8 R2-05), ``db_only``, ``empty`` or
    ``unknown`` (only entries this version does not recognise); ``done`` for what a finished
    restore replaced, on its way to deletion."""
    if leftover.kind in ("staging", "done"):
        return leftover.kind
    try:
        names = sorted(p.name for p in leftover.path.iterdir())
    except OSError:
        return "unknown"
    if not names:
        return "empty"
    has_db = any(n.startswith("catalog.sqlite3") for n in names)
    has_images = (leftover.path / "images").is_dir()
    if has_db and has_images:
        return "full"
    if has_images:
        return "images_only"
    if has_db:
        return "db_only"
    return "unknown"


def _glob_exists(directory: Path, prefix: str) -> bool:
    try:
        return any(p.name.startswith(prefix) for p in directory.iterdir())
    except OSError:
        return False


def _script(*commands: str) -> list[str]:
    """The lines run by ``sh -c`` in ``/data``: stop at the first failure, never run anywhere
    but ``/data``."""
    return ["set -e", "cd /data || exit 1", *commands]


def recovery_script(leftover: Leftover, data_dir: Path, *, undo: bool = True) -> list[str]:
    """The ``sh`` script (run in ``/data``, as the container's user) for one leftover; ``[]`` when
    there is nothing to run. ``undo=False`` is the "keep the restored catalog" choice (delete the
    originals). Only what is actually there is moved (:func:`leftover_state`)."""
    name = leftover.path.name
    state = leftover_state(leftover)
    if state in ("staging", "done"):
        return _script(f"rm -rf {name}")
    if state == "empty":
        return _script(f"rmdir {name}")
    if state == "unknown":
        return []
    if not undo:
        return _script(f"rm -rf {name}")
    # Go back: set the restored files aside, then put the originals back. Only the parts the
    # leftover holds are touched; a database that is already in place is never moved.
    put_db = state in ("full", "db_only")
    put_images = state in ("full", "images_only")
    aside: list[str] = []
    if put_db and _glob_exists(data_dir / "db", "catalog.sqlite3"):
        aside.append("db/catalog.sqlite3*")
    if put_images and (data_dir / "images").exists():
        aside.append("images")
    commands = [f"mkdir -m 700 {_UNDONE_DIR}"]
    if aside:
        commands.append(f"mv {' '.join(aside)} {_UNDONE_DIR}/")
    if put_db:
        if not (data_dir / "db").is_dir():
            commands.append("mkdir -m 700 db")
        commands.append(f"mv {name}/catalog.sqlite3* db/")
    if put_images:
        commands.append(f"mv {name}/images images")
    commands.append(f"rmdir {name}")
    return _script(*commands)


def _docker_command(script: list[str], indent: str) -> list[str]:
    inner = f"{indent}{_INDENT}"
    return [f"{indent}{RUN_IN_CONTAINER} '", *(f"{inner}{line}" for line in script), f"{indent}'"]


def recovery_steps(leftover: Leftover, data_dir: Path) -> list[str]:
    """What to do about one leftover, as lines (print them one per line, never joined).

    **The journal is read first.** While it says ``started`` (or cannot be read) the catalog is
    part-restored and the only way out is the journal's (:func:`.journal.unfinished_message`):
    run the restore again, or restore another backup. Then no command is given for the leftover
    at all: ``.restore-previous-*`` holds the catalog as it was before that restore (deleting it
    by hand loses it; putting it back by hand leaves the journal saying ``started``), and a
    restore that completes removes it.

    Otherwise (``none``, ``completed``) the commands depend on what the leftover and ``data_dir``
    actually contain (:func:`leftover_state`). They are meant to be run **from the compose
    directory** (the one holding ``compose.yaml``: ``~/accession`` for an install made by the
    installer) on the host, as any user who may run Docker: the file moves happen inside the
    container, as its user, because the data belongs to that user (and on Docker Desktop is in a
    Docker volume, not in ``data/``). The app must be stopped first."""
    name = leftover.path.name
    state = leftover_state(leftover)
    recorded = journal.read_journal(data_dir)
    if recorded.unreadable is not None:
        return _steps_unreadable(leftover, data_dir, recorded)
    if recorded.state == "started":
        # The journal's own paragraph (its restore_journal check, the refusals) is said once,
        # there; these lines are only about this folder.
        if leftover.kind == "previous":
            # What each restore does with it is said here only when the journal's line does not
            # say it (that line names the unfinished restore's aside and the kept ones).
            if name in recorded.kept or name == recorded.aside:
                fate = "What each restore does with it: the restore journal's line."
            elif name in recorded.earlier_asides:
                fate = journal.fate_of_aside(recorded, name)
            else:
                fate = "The restore journal does not name it, and no restore deletes it."
            what = (
                f"{name} holds a catalog that a restore set aside (all of it, or the part that "
                "was already moved). Do not delete it or move anything back by hand: a restore "
                "did not finish, so the app will not start until a restore completes (the "
                f"restore journal's line says how; `{journal.STATUS_ON_HOST}` repeats it). "
                f"{fate} To keep a copy of it anyway (in backups/, next to compose.yaml), run "
                "this from the compose directory:"
            )
            return [what, *copy_out_command(leftover)]
        if leftover.kind == "done":
            what = (
                f"{name} holds what a restore replaced, moved there to be deleted once the "
                "restore is recorded as completed; it was stopped just before that. Leave it: a "
                "restore that completes deletes it."
            )
        else:
            what = (
                f"{name} is the scratch space of a restore. Do not delete anything by hand "
                "while a restore did not finish: leave it until a restore has completed (doctor "
                "then says whether it is still there)."
            )
        return [what]
    where = (
        "Run these from the compose directory (the folder with compose.yaml: ~/accession for an "
        "install made by the installer). They run inside the container as its user, so they "
        "reach the data wherever it is kept (data/, or a Docker volume on Docker Desktop)."
    )
    if state == "staging":
        return [
            f"Nothing in {name} is needed: with no restore running, delete it. {where}",
            *_docker_command(recovery_script(leftover, data_dir), _INDENT),
        ]
    if state == "done":
        return [
            f"{name} holds what a completed restore replaced, which it was deleting when it was "
            f"stopped: nothing in it is needed, and the next restore that completes deletes it. "
            f"To delete it now: {where}",
            *_docker_command(recovery_script(leftover, data_dir), _INDENT),
        ]
    if state == "empty":
        return [
            f"{name} is empty: nothing is left in it, and it is safe to remove. {where}",
            *_docker_command(recovery_script(leftover, data_dir), _INDENT),
        ]
    if state == "unknown":
        return [
            f"{name} holds only files this version does not recognise "
            f"({', '.join(sorted(p.name for p in leftover.path.iterdir()))}). Look at it by hand "
            "before removing anything; no commands are given."
        ]
    journal_says = (
        "the restore journal says the last restore completed"
        if recorded.state == "completed"
        else "no restore is recorded in the restore journal (a version before it, or it was "
        "removed)"
    )
    in_place = _glob_exists(data_dir / "db", "catalog.sqlite3")
    lines = []
    if state == "full":
        lines.append(
            f"{name} holds a catalog (database and images) that a restore set aside and did not "
            f"remove; {journal_says}. The catalog in db/ and images/ is the one the app uses."
        )
        if not in_place:
            lines.append(
                "There is no catalog in db/ now: put this one back before starting the app, or "
                "the app starts with a new, empty catalog."
            )
    elif state == "images_only":
        lines.append(
            f"{name} holds only the images of a catalog that a restore set aside; {journal_says}. "
            "The database in db/ is the one the restore's rollback put back (or a later one), "
            "so these steps never touch it. The images in place may not match that database."
        )
    else:
        lines.append(
            f"{name} holds only the database of a catalog that a restore set aside; "
            f"{journal_says}. The images in place are the ones the app uses."
        )
    lines += [where, "Stop the app first:", f"{_INDENT}docker compose stop accession"]
    if state == "full" and in_place:
        lines += [
            "Then choose one.",
            "Keep the catalog in place: start the app (docker compose up -d), check it "
            f"({journal.DOCTOR_ON_HOST}, sign in), then delete the set-aside one:",
            *_docker_command(recovery_script(leftover, data_dir, undo=False), _INDENT),
            "Or put the set-aside catalog back (the files in place are kept in "
            f"{_UNDONE_DIR}; check the result with {journal.DOCTOR_ON_HOST}):",
        ]
    else:
        lines.append(
            "Put the set-aside files back (any files they replace are kept in "
            f"{_UNDONE_DIR}; check the result with {journal.DOCTOR_ON_HOST}):"
        )
    lines += _docker_command(recovery_script(leftover, data_dir), _INDENT)
    lines.append(f"{_INDENT}docker compose up -d")
    return lines


def _steps_unreadable(leftover: Leftover, data_dir: Path, recorded: journal.Journal) -> list[str]:
    """:func:`recovery_steps` while the journal cannot be read: nothing about this folder can be
    told from it, so nothing here says what it says. For a set-aside catalog, the way forward in
    order (the journal's own line, said once elsewhere, says why it cannot be read)."""
    name = leftover.path.name
    if leftover.kind == "done":
        return [
            f"{name} holds what a restore replaced, moved there to be deleted once that restore "
            "was recorded as completed. The restore journal cannot be read, so whether it was "
            "cannot be told: leave it. A restore that completes deletes it."
        ]
    if leftover.kind == "staging":
        return [
            f"{name} is the scratch space of a restore. The restore journal cannot be read: "
            "leave it until it can be, or until a restore has completed (doctor then says "
            "whether it is still there)."
        ]
    if leftover_state(leftover) == "empty":
        return [
            f"{name} is empty: nothing is in it. The restore journal cannot be read: leave it; "
            "a restore that completes removes it."
        ]
    kept = journal.kept_name(name)
    lines = [
        f"{name} holds a catalog that a restore set aside (all of it, or the part that was "
        "already moved). The restore journal cannot be read, so whether that restore finished "
        "cannot be told: do not delete it or move anything back by hand. The way forward, in "
        "order:"
    ]
    copy = f"keep a copy of {name} (in backups/, next to compose.yaml): from the compose directory"
    if recorded.unreadable_kind == "permission":
        lines += [
            "1. Fix the ownership with the chown in the restore journal's line (said there "
            f"once). Then check again with `{journal.STATUS_ON_HOST}`: once the journal can be "
            f"read, it says what happened, and `{journal.DOCTOR_ON_HOST}` what to do about "
            f"{name}.",
            f"2. If it still cannot be read, {copy}:",
        ]
        step = 3
    else:
        lines.append(f"1. {copy[0].upper()}{copy[1:]}:")
        step = 2
    lines += copy_out_command(leftover)
    cleared = journal.obstruction_command(data_dir)
    if recorded.unreadable_kind == "obstructed" and cleared is not None:
        # No restore can record itself while something is in the journal's way: remove it
        # first (a restore that then begins with this folder there takes over and keeps it).
        lines += [
            f"{step}. With the app stopped, remove what is in the journal's way:",
            f"{_INDENT}{cleared}",
        ]
        step += 1
    lines.append(
        f"{step}. Then, with the app stopped, restore a backup from the compose directory: "
        f"{journal.FORCED_RESTORE_HOW}. That restore keeps {name}, renamed {kept}, and the "
        "catalog in place too; it deletes neither, and reports what it kept."
    )
    return lines


def copy_out_command(leftover: Leftover) -> list[str]:
    """The command (one line, indented) that copies a set-aside catalog into ``/backups``
    (``backups/`` next to ``compose.yaml``), inside the container as its user: it reaches
    ``/data`` whether it is a bind mount or a named volume, and it changes nothing in ``/data``.
    Run again, it refuses (``mkdir`` fails: the copy is there) rather than nest a second copy
    inside the first."""
    name = leftover.path.name
    copy = f"/backups/catalog-before-restore-{name.rsplit('-', 1)[1]}"
    return [f"{_INDENT}{RUN_IN_CONTAINER} 'mkdir -m 700 {copy} && cp -a /data/{name}/. {copy}/'"]


def format_recovery(leftover: Leftover, data_dir: Path) -> str:
    """:func:`recovery_steps` as one text block, one step per line, indented under its heading."""
    return "\n".join(f"  {line}" for line in recovery_steps(leftover, data_dir))


def _known_revision(revision: str) -> bool:
    script = ScriptDirectory.from_config(alembic_config())
    try:
        return script.get_revision(revision) is not None
    except CommandError:
        return False


def schema_known(revision: object) -> bool:
    """Whether this version knows REVISION: an unknown one was written by a newer Accession,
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
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with archive.open(name) as src, os.fdopen(fd, "wb") as dest:
                for chunk in iter(lambda: src.read(_CHUNK), b""):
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
    conn = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True)
    try:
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


def _swapped_paths(data_dir: Path) -> tuple[Path, ...]:
    target_db = data_dir / "db" / "catalog.sqlite3"
    return (target_db, *(Path(f"{target_db}{s}") for s in SIDE_FILES), data_dir / "images")


def _swap_in(
    staging: Path, data_dir: Path, aside: Path, *, kept: bool = False
) -> list[tuple[Path, Path]]:
    """Move the current DB (+ side files) and images aside, the staged ones in; undo on error.

    Returns the ``(aside copy, original path)`` pairs: :func:`_undo_swap` needs them until every
    post-swap check has passed."""
    target_db = data_dir / "db" / "catalog.sqlite3"
    images = data_dir / "images"
    moved: list[tuple[Path, Path]] = []
    placed: tuple[Path, ...] = ()
    make_private_dirs(aside)
    make_private_dirs(target_db.parent)
    try:
        for path in _swapped_paths(data_dir):
            if path.exists():
                dest = aside / path.name
                os.replace(path, dest)
                moved.append((dest, path))
                _pause_point(f"aside:{path.name}")  # this one aside, the next not yet
        # From here on nothing at these paths is the original: it is aside, or never existed.
        placed = _swapped_paths(data_dir)
        _pause_point("aside")
        staged_images = staging / "images"
        if staged_images.is_dir():
            os.replace(staged_images, images)
        else:
            make_private_dirs(images)
        _pause_point("in:images")
        staged_db = staging / "db" / "catalog.sqlite3"
        for suffix in SIDE_FILES:  # none after _settle; moved with the file if there are
            if Path(f"{staged_db}{suffix}").exists():
                os.replace(f"{staged_db}{suffix}", f"{target_db}{suffix}")
        os.replace(staged_db, target_db)  # last: the catalog is the restored one from here
    except BaseException as exc:
        _undo_swap(data_dir, aside, moved, placed, cause=exc, kept=kept)
        raise
    return moved


def _undo_swap(
    data_dir: Path,
    aside: Path,
    moved: list[tuple[Path, Path]],
    placed: tuple[Path, ...],
    *,
    cause: BaseException,
    kept: bool = False,
) -> None:
    """Remove what the restore put at ``placed`` and move the originals back from ``aside``.

    Never silent: if anything cannot be undone, the error is logged and a :class:`RestoreError`
    names where the previous catalog's files are. The journal still says ``started``, so the
    way out is the journal's (run the restore again, or restore another backup), never a move by
    hand: the message says so, not to delete them, and what each way out does with ``aside``
    (``kept``: a takeover's, which no restore deletes)."""
    problems: list[str] = []
    put_back: list[str] = []
    for path in placed:
        try:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            elif path.exists() or path.is_symlink():
                path.unlink()
        except OSError as exc:
            problems.append(f"removing {path}: {exc}")
    for dest, original in reversed(moved):
        try:
            os.replace(dest, original)
            put_back.append(str(original))
        except OSError as exc:
            problems.append(f"putting back {original}: {exc}")
    if problems:
        try:
            still_aside = sorted(p.name for p in aside.iterdir())
        except OSError:
            still_aside = []
        log.error(
            "restore rollback failed; still in %s: %s; put back: %s; %s",
            aside,
            ", ".join(still_aside) or "nothing",
            ", ".join(put_back) or "nothing",
            "; ".join(problems),
            extra={
                "event": "restore.rollback_failed",
                "detail": {
                    "aside": str(aside),
                    "still_aside": still_aside,
                    "put_back": put_back,
                },
            },
        )
        renamed = journal.kept_name(aside.name)
        fate = (
            f"neither deletes it: the one that completes leaves it, renamed {renamed}"
            if kept
            else "the same restore again, with the same --op, removes it; another restore "
            f"leaves it, renamed {renamed}, and does not delete it"
        )
        raise RestoreError(
            f"restore failed ({cause}) and the previous catalog could only be put back in "
            f"part ({'; '.join(problems)}). Already put back: "
            f"{', '.join(put_back) or 'nothing'}. Still in {aside}: "
            f"{', '.join(still_aside) or 'nothing'}. Do not delete {aside.name} or move "
            "anything by hand: the restore journal says started, and the way out is to run the "
            f"restore again, or to restore another backup ({fate})."
        ) from cause
    with contextlib.suppress(OSError):
        aside.rmdir()  # empty now; anything still in it is kept


# --------------------------------------------------------------------------- signals

#: Signals a restore turns into a clean stop (``docker compose run`` passes Ctrl-C on as SIGINT;
#: ``docker stop`` sends SIGTERM; a closed terminal SIGHUP).
_HANDLED: Final = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


class RestoreCancelled(BaseException):
    """A signal stopped the restore before it changed anything (the CLI answers ``76``, code
    ``cancelled``). A ``BaseException``, so no ``except Exception`` turns it into another error;
    every ``finally`` (the staging directory, the locks) still runs."""

    def __init__(self, signum: int) -> None:
        self.signum = signum
        self.name = signal.Signals(signum).name
        super().__init__(
            f"interrupted ({self.name}) before anything was changed; nothing was changed"
        )


class _Signals:
    """While installed: the first of :data:`_HANDLED` raises :class:`RestoreCancelled` (once;
    later ones are only recorded, so the clean-up is not cut short), until :meth:`defer` is
    called just before the journal says ``started``. From then on to the end of the command they
    are only recorded (``pending``): the swap is never cut in two by a signal, only by SIGKILL or
    a power cut."""

    def __init__(self) -> None:
        self.active = False
        self.deferring = False
        #: While the handlers go in, one by one: a signal is only recorded (raising there would
        #: leave some installed and some not); :func:`signal_guard` acts on it once all are in.
        self.holding = False
        self.raised = False
        self.pending: int | None = None
        self.count = 0  # every signal received while installed

    def _handle(self, signum: int, frame: FrameType | None) -> None:
        self.count += 1
        if self.pending is None:
            self.pending = signum
        if not self.deferring and not self.holding and not self.raised:
            self.raised = True
            raise RestoreCancelled(signum)

    def defer(self) -> None:
        self.deferring = True

    def pending_name(self) -> str | None:
        return None if self.pending is None else signal.Signals(self.pending).name


_SIGNALS = _Signals()


def defer_signals() -> None:
    """From now to the end of :func:`signal_guard`, signals are recorded, not acted on (a
    command about to write its answer, or to change the catalog)."""
    _SIGNALS.defer()


@contextlib.contextmanager
def signal_guard(
    *, then: Callable[[int, FrameType | None], Any] | None = None
) -> Iterator[_Signals]:
    """Install the restore's signal handling for a block (see :class:`_Signals`); nested use
    keeps the outer one. Only in the main thread (elsewhere signals cannot be handled). At the
    end the handlers it replaced are put back, or ``then`` is installed instead (the CLI: the
    command is done, so a signal from then on is ignored). It replaces them directly: there is
    no instant between the two in which a signal is lost.

    A signal while the handlers go in is recorded, and once all are in it is the
    :class:`RestoreCancelled` raised here, on entering the block (so the caller catches it
    around the ``with``), with the handlers already put back as at the end."""
    if _SIGNALS.active or threading.current_thread() is not threading.main_thread():
        yield _SIGNALS
        return
    _SIGNALS.__init__()  # type: ignore[misc]
    _SIGNALS.holding = True
    previous: dict[int, Any] = {}
    try:
        for sig in _HANDLED:
            previous[sig] = signal.signal(sig, _SIGNALS._handle)
        _SIGNALS.active = True
        _SIGNALS.holding = False
        if _SIGNALS.pending is not None and not _SIGNALS.raised:
            _SIGNALS.raised = True
            raise RestoreCancelled(_SIGNALS.pending)
        yield _SIGNALS
    finally:
        _SIGNALS.active = False
        _SIGNALS.holding = True  # nor while they come out again
        for signum, handler in previous.items():
            signal.signal(signum, handler if then is None else then)


def restore_archive(
    archive_path: Path,
    data_dir: Path,
    *,
    force: bool = False,
    migrate: bool = True,
    expect_sha256: str | None = None,
    op: str | None = None,
) -> RestoreReport:
    """Restore ``archive_path`` into ``data_dir`` (see the module docstring).

    The catalog and instance locks are taken first (and held to the end;
    :class:`~accession.catalog_lock.CatalogInUse` while a server or another restore uses the
    catalog), then an existing catalog without ``force`` is refused, then the free space is
    checked. Only then is the archive read, **once**, into a private copy under ``$DATA_DIR``
    made while it is hashed (``expect_sha256``, when given, must match before anything else
    happens); the verification, the extraction and every check read only that copy, so a file
    rewritten in place after the hash is taken cannot be what is restored. The copy's directory
    is locked while the restore runs and removed again whatever happens.

    ``op`` (a caller's token, :data:`.journal.OP_PATTERN`) is recorded in the journal. When the
    journal says a restore with the same ``op`` started and did not finish, this one continues
    that operation: the catalog there is that restore's, so ``force`` is implied.

    SIGINT, SIGTERM and SIGHUP (:func:`signal_guard`) before the journal says ``started`` stop it
    with :class:`RestoreCancelled`, nothing changed and the staging directory removed; from then
    on they are deferred, the restore completes, and ``report.interrupted`` names the signal."""
    with signal_guard() as signals:
        report = _restore_archive(archive_path, data_dir, force, migrate, expect_sha256, op)
    return dataclasses.replace(report, interrupted=signals.pending_name())


def _restore_archive(
    archive_path: Path,
    data_dir: Path,
    force: bool,
    migrate: bool,
    expect_sha256: str | None,
    op: str | None,
) -> RestoreReport:
    stack = contextlib.ExitStack()
    try:
        stack.enter_context(hold_catalog(data_dir))  # one server or restore per catalog
        stack.enter_context(InstanceLock(data_dir).exclusive())  # an in-process app (M8-03)
    except CatalogInUse:
        stack.close()
        raise
    except InstanceBusy as exc:
        stack.close()
        raise CatalogInUse(data_dir) from exc
    except (CatalogLockError, OSError) as exc:
        stack.close()
        raise RestoreError(_cannot_prepare(data_dir, exc), code="cannot_prepare") from exc
    except BaseException:  # RestoreCancelled while taking the locks
        stack.close()
        raise
    with stack:
        prior = journal.read_journal(data_dir)
        continuing = prior.state == "started" and prior.unreadable is None and op is not None
        continuing = continuing and prior.op == op
        # A takeover: another operation's unfinished restore, a journal that cannot be read, or
        # set-aside catalogs with no record of how they got there (no journal, or one that says
        # none or completed: an obstruction removed, a journal deleted; a restore that completes
        # never leaves one). It never deletes a set-aside catalog (_carried, _clear_replaced).
        takeover = (prior.state == "started" and not continuing) or (
            prior.state != "started" and bool(_previous_on_disk(data_dir))
        )
        _refuse_unforced_takeover(data_dir, prior, force or continuing)
        try:
            replacing = _refuse_unforced_replace(data_dir, force or continuing)
        except OSError as exc:
            raise RestoreError(_cannot_prepare(data_dir, exc), code="cannot_prepare") from exc
        _require_space(archive_path, data_dir, verify_only=False)
        with _run_dir(data_dir) as run_dir:
            copy, sha256 = _copy_archive(archive_path, run_dir)
            _pause_point("copied")
            if continuing and prior.archive_sha256 not in (None, sha256):
                message = op_mismatch_message(str(op), prior.archive, archive_path, finished=False)
                raise RestoreError(message, code="op_mismatch")
            manifest = _check_copy(copy, sha256, expect_sha256)
            run = _Run(
                archive_path, data_dir, run_dir, replacing, migrate, op, sha256, prior, takeover
            )
            report = _restore_verified(copy, manifest, run)
    checked = expect_sha256 is not None
    return dataclasses.replace(report, archive_sha256=sha256, sha256_expected=checked)


def op_mismatch_message(op: str, recorded: str | None, archive: Path, *, finished: bool) -> str:
    """The refusal of ``--op OP`` with another archive than the one the journal records for it
    (``op_mismatch``): after it completed, or while it is unfinished (continuing it with another
    archive would delete what it set aside, as if it were the same restore)."""
    if finished:
        return (
            f"--op {op} already completed a restore of {recorded}, not {archive}; nothing was "
            "changed (use another --op for another restore)"
        )
    return (
        f"--op {op} is the restore of {recorded} that did not finish, not of {archive}; nothing "
        f"was changed. To finish it, run it again with {recorded}; to restore {archive} "
        "instead, use another --op (with --force): that restore takes over and keeps what the "
        "unfinished one set aside"
    )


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


def _mib(n: int) -> str:
    return f"{n / (1 << 20):,.1f} MiB"


def _require_space(archive_path: Path, data_dir: Path, *, verify_only: bool) -> None:
    """Refuse up front, with nothing written, when ``data_dir``'s volume cannot hold the work.

    A restore needs the private copy plus the extracted files (``size + extracted +``
    :data:`RESTORE_MARGIN`); ``--verify-only`` needs only the copy, but leaves at least
    :data:`VERIFY_ONLY_RESERVE` plus :data:`VERIFY_ONLY_RESERVE_FRACTION` of today's free space."""
    try:
        size = archive_path.stat().st_size
    except OSError as exc:
        raise RestoreError(f"cannot read the archive: {exc}; nothing was changed") from exc
    try:
        free = _free_space(data_dir)
    except OSError as exc:
        raise RestoreError(_cannot_prepare(data_dir, exc), code="cannot_prepare") from exc
    if verify_only:
        reserve = VERIFY_ONLY_RESERVE + int(free * VERIFY_ONLY_RESERVE_FRACTION)
        if free - size < reserve:
            raise RestoreError(
                f"disk_full: verifying copies the archive ({_mib(size)}) into {data_dir}, which "
                f"has {_mib(free)} free; --verify-only leaves at least {_mib(reserve)} free "
                f"({_mib(VERIFY_ONLY_RESERVE)} plus {VERIFY_ONLY_RESERVE_FRACTION:.0%} of the "
                "space free now) so a running app is not starved. Nothing was changed. Free some "
                "space and try again",
                code="disk_full",
            )
        return
    extracted = _extraction_size(archive_path)
    if extracted is None:
        extracted = size  # unreadable: verification will say why; assume it expands to its size
    needed = size + extracted + RESTORE_MARGIN
    if free < needed:
        raise RestoreError(
            f"disk_full: restoring needs about {_mib(needed)} free in {data_dir} (the archive's "
            f"copy {_mib(size)} + the extracted catalog {_mib(extracted)} + {_mib(RESTORE_MARGIN)} "
            f"to spare) but only {_mib(free)} is free; nothing was changed. Free some space and "
            "try again",
            code="disk_full",
        )


def _permission_hint(data_dir: Path, exc: BaseException) -> str:
    """`` (a permission problem …: the fix)`` when ``exc`` (or its cause) is EACCES or EPERM."""
    cause = exc if isinstance(exc, OSError) else exc.__cause__
    if isinstance(cause, OSError) and cause.errno in (errno.EACCES, errno.EPERM):
        return f" (a permission problem in the data directory: {chown_hint(data_dir)})"
    return ""


def _cannot_prepare(data_dir: Path, exc: BaseException) -> str:
    what = str(exc).removesuffix("; nothing was changed")  # CatalogLockError says it already
    obstruction = journal.journal_obstruction(data_dir)  # `locks` a file: the lock is there too
    return (
        f"cannot prepare {data_dir}: {what}{_permission_hint(data_dir, exc)}; nothing was changed"
        + (f". {obstruction}" if obstruction else "")
    )


def _refuse_unforced_takeover(data_dir: Path, prior: journal.Journal, force: bool) -> None:
    """A restore that did not finish (another ``--op``, none, or a journal that cannot be read)
    is replaced only with ``force``: its catalog may be half restored, and it is someone's
    unfinished operation. The same ``--op`` continues it (``force`` implied by the caller)."""
    if prior.state != "started" or force:
        return
    if prior.unreadable is not None:
        raise RestoreError(
            f"{journal.unreadable_message(data_dir, prior)} To restore anyway, pass --force: "
            "the catalog in place, and any catalog an earlier restore set aside, are then left "
            f"in the data directory in folders named {journal.KEPT_PREFIX}<id>, not deleted "
            "(this restore reports them, and so does doctor). Nothing was changed",
            code="restore_unfinished",
        )
    else:
        what = f"a restore into {data_dir} did not finish (started {prior.started_at}, " + (
            f"archive {prior.archive}, " + (f"--op {prior.op})" if prior.op else "no --op)")
        )
    raise RestoreError(
        f"{what}, so the catalog there may be half "
        "restored. To continue that restore, run it again with the same archive and --op; to "
        "replace it with this one, pass --force: the catalog from before the interrupted "
        f"restore is then left in the data directory in a folder named {journal.KEPT_PREFIX}"
        "<id>, not deleted (this restore reports it, and so does doctor). Nothing was changed",
        code="restore_unfinished",
    )


def _refuse_unforced_replace(data_dir: Path, force: bool) -> bool:
    """Whether ``data_dir`` already holds a catalog (a database or a non-empty ``images/``);
    :class:`RestoreError` if so and not ``force``. Reads only."""
    target_db = data_dir / "db" / "catalog.sqlite3"
    existing = any(p.exists() for p in (target_db, *(Path(f"{target_db}{s}") for s in SIDE_FILES)))
    replacing = existing or _has_content(data_dir / "images")
    if replacing and not force:
        raise RestoreError(
            f"{data_dir} already holds a catalog; restore into a clean data directory, or pass "
            "--force to replace it (stop the app first). Nothing was copied or changed",
            code="catalog_exists",
        )
    return replacing


@contextlib.contextmanager
def _run_dir(data_dir: Path) -> Iterator[Path]:
    """A private ``$DATA_DIR/.restore-<hex>/`` for the archive copy and the staged files, locked
    (``.lock``, exclusive ``flock``) for as long as the ``with`` block runs and removed at its
    end. It is made under another name, locked, and only then renamed, so no probe can ever see
    it without the lock."""
    token = secrets.token_hex(6)
    building = data_dir / f".restore-new-{token}"
    run_dir = data_dir / f".restore-{token}"
    fd: int | None = None
    try:
        make_private_dirs(data_dir)
        make_private_dirs(building)
        fd = os.open(
            building / _RUN_LOCK,
            os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
        )
        fcntl.flock(fd, fcntl.LOCK_EX)  # nobody else can know this name yet
    except BaseException as exc:  # an error, or a signal (RestoreCancelled): leave nothing
        shutil.rmtree(building, ignore_errors=True)
        if fd is not None:
            os.close(fd)
        if isinstance(exc, OSError):
            raise RestoreError(_cannot_prepare(data_dir, exc), code="cannot_prepare") from exc
        raise
    try:
        try:
            os.rename(building, run_dir)
        except OSError as exc:
            raise RestoreError(_cannot_prepare(data_dir, exc), code="cannot_prepare") from exc
        yield run_dir
    finally:
        _pause_point("cleaning")
        shutil.rmtree(building, ignore_errors=True)  # when the rename did not happen
        shutil.rmtree(run_dir, ignore_errors=True)
        os.close(fd)  # the lock goes with the descriptor, after the directory is gone


def _copy_archive(archive_path: Path, run_dir: Path) -> tuple[Path, str]:
    """Copy the archive to ``run_dir/archive.zip`` (``0600``, never over a file), hashing the
    bytes as they are copied; returns ``(copy, sha256)``. The room for it was checked by
    :func:`_require_space`; a volume that fills up anyway is a ``disk_full`` error."""
    try:
        with archive_path.open("rb") as src:
            copy = run_dir / _COPY_NAME
            digest = hashlib.sha256()
            fd = os.open(copy, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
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


def check_archive(
    archive_path: Path, data_dir: Path, *, expect_sha256: str | None = None
) -> tuple[dict[str, Any], str]:
    """Hash and verify ``archive_path`` from one private copy under ``data_dir`` (locked while
    it exists, removed again): the SHA-256 (compared with ``expect_sha256`` first, when given),
    then the full :func:`.archive.verify_archive`; returns ``(manifest, sha256)``. Needs room for
    the copy and leaves a reserve (:func:`_require_space`); takes no instance lock, so it may
    run while the app is up. :class:`RestoreError`, with nothing changed, otherwise;
    :class:`RestoreCancelled` on SIGINT, SIGTERM or SIGHUP (the copy is removed)."""
    with signal_guard():
        _require_space(archive_path, data_dir, verify_only=True)
        with _run_dir(data_dir) as run_dir:
            copy, sha256 = _copy_archive(archive_path, run_dir)
            _pause_point("copied")
            return _check_copy(copy, sha256, expect_sha256), sha256


@dataclass(frozen=True, slots=True)
class _Run:
    """One restore's facts, passed down from :func:`restore_archive`."""

    archive_path: Path
    data_dir: Path
    staging: Path
    replacing: bool
    migrate: bool
    op: str | None
    sha256: str
    #: The journal as it was when this restore took the lock.
    prior: journal.Journal
    #: It began while ``prior`` said started for another operation, or could not be read.
    takeover: bool = False


def _pause_point(name: str) -> None:
    """Does nothing. Tests replace it to stop a real restore process at a named point
    (``copied``, ``staged``; ``started``; inside :func:`_swap_in` ``aside:<name>`` after each
    rename aside, ``aside`` once all are aside, ``in:images`` once the restored images are in;
    ``swapped``, ``completed``; ``cleaning`` when the staging directory is removed) and signal or
    kill it there."""


def _restore_verified(source: Path, manifest: dict[str, Any], run: _Run) -> RestoreReport:
    revision = manifest.get("schema_revision")
    if not isinstance(revision, str) or not _known_revision(revision):
        raise RestoreError(
            f"the archive's schema revision {revision!r} is unknown to this version "
            f"(head {head_revision()}); restore it with the Accession version that made it "
            f"({manifest.get('app_version')}) or newer",
            code="schema_unknown",
        )
    try:
        with MaintenanceGate(run.data_dir).hold(timeout=5.0):
            return _restore_locked(source, manifest, revision, run)
    except (OSError, ArchiveError, SnapshotError) as exc:
        if is_disk_full(exc):
            raise RestoreError(
                _disk_full_message(exc, "nothing was changed"), code="disk_full"
            ) from exc
        invalid = isinstance(exc, (ArchiveError, SnapshotError))
        raise RestoreError(
            f"restore failed: {exc}; nothing was changed",
            code="archive_invalid" if invalid else "cannot_prepare",
        ) from exc
    except RuntimeError as exc:  # InstanceBusy, GateTimeout
        if isinstance(exc, RestoreError):
            raise
        raise RestoreError(str(exc), code="catalog_in_use") from exc


def _disk_full_message(exc: BaseException, state: str) -> str:
    return (
        f"disk_full: the volume holding the data directory filled up during the restore ({exc}); "
        f"{state}. Free some space and try again"
    )


def _restore_locked(
    source: Path, manifest: dict[str, Any], revision: str, run: _Run
) -> RestoreReport:
    """Extract, verify, migrate and check everything in staging; then swap it in by renames (the
    only part the journal brackets); then clear away what was replaced."""
    data_dir, staging = run.data_dir, run.staging
    _extract(source, manifest, staging)
    staged_db = staging / "db" / "catalog.sqlite3"
    staged_revision, _ = verify_database_file(staged_db)  # integrity + foreign keys
    if staged_revision != revision:
        raise ArchiveError(
            f"the snapshot's schema revision {staged_revision!r} differs from the manifest's"
        )
    counts = _staged_counts(staged_db)
    wanted = manifest.get("counts", {})
    mismatched = {k: (counts.get(k), v) for k, v in wanted.items() if counts.get(k) != v}
    if mismatched:
        raise ArchiveError(f"row counts differ from the manifest: {mismatched}")
    try:
        report = _finish_restore(staging, run.archive_path, manifest, revision, counts, run.migrate)
        _settle(staged_db)
    except (RestoreError, OSError, ArchiveError, SnapshotError):
        raise
    except Exception as exc:  # sqlite3 / SQLAlchemy: the staged catalog does not check out
        raise RestoreError(
            f"checking the restored catalog failed ({type(exc).__name__}: {exc}); nothing was "
            "changed",
            code="check_failed",
        ) from exc
    _pause_point("staged")
    warnings = [f"image {p['storage_key']}: {p['problem']}" for p in report.image_problems]
    aside = data_dir / f"{journal.PREVIOUS_PREFIX}{secrets.token_hex(6)}"
    kept, earlier_asides, earlier_staging = _carried(run, aside)
    # From here to the end, a signal is recorded, not acted on: the journal's window (started ->
    # completed) is never cut by SIGINT, SIGTERM or SIGHUP.
    defer_signals()
    try:
        entry = journal.mark_started(
            data_dir,
            op=run.op,
            archive=str(run.archive_path),
            archive_sha256=run.sha256,
            aside=aside.name,
            staging=staging.name,
            kept=kept,
            earlier_asides=earlier_asides,
            earlier_staging=earlier_staging,
            origins=_still_there(data_dir, run.prior.origins),
            replaced=_replaced(run),
        )
    except journal.StartedNotUndone as exc:
        # The answer must agree with the journal: it says started, so this is unfinished (77).
        raise RestoreError(
            f"{exc}. Nothing in the catalog was changed, but the app will not start until a "
            "restore completes: run the same restore again",
            code="incomplete",
            touched=True,
        ) from exc
    except OSError as exc:
        obstruction = journal.journal_obstruction(data_dir)
        raise RestoreError(
            f"cannot write the restore journal {journal.journal_path(data_dir)}: {exc}"
            f"{_permission_hint(data_dir, exc)}; nothing was changed"
            + (f". {obstruction}" if obstruction else ""),
            code="cannot_prepare",
        ) from exc
    _pause_point("started")
    _swap(staging, data_dir, aside, entry)
    _pause_point("swapped")
    try:
        trash, kept_now = _clear_replaced(data_dir, aside, run, warnings, entry)
    except OSError as exc:  # after the swap: never "nothing was changed"
        raise RestoreError(
            "the restored catalog is in place, but what it replaced could not be cleared away "
            f"({exc}){_permission_hint(data_dir, exc)}; nothing set aside was deleted. Run the "
            "same restore again",
            code="incomplete",
            touched=True,
        ) from exc
    try:
        journal.mark_completed(
            entry,
            warnings=warnings,
            kept=kept_now,
            origins=_still_there(data_dir, entry.record.get("origins", {})),
        )
    except OSError as exc:
        raise RestoreError(
            "the restored catalog is in place, but the restore journal could not be marked "
            f"completed ({exc}); run the same restore again",
            code="incomplete",
            touched=True,
        ) from exc
    _pause_point("completed")
    if trash is not None:
        shutil.rmtree(trash, ignore_errors=True)
    _sweep_done(data_dir)  # what a restore killed while deleting left; only after completing
    return dataclasses.replace(
        report,
        replaced_existing=run.replacing,
        warnings=tuple(warnings),
        op=run.op,
        kept_aside=tuple(kept_asides(data_dir)),
    )


def _settle(db_file: Path) -> None:
    """Fold the staged database's WAL into the file, so the swap moves one complete file."""
    conn = sqlite3.connect(db_file)
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()


def _swap(staging: Path, data_dir: Path, aside: Path, entry: journal.JournalEntry) -> None:
    """:func:`_swap_in`, made durable. A failure the rollback fully undid puts the journal back
    as it was (refused: ``rolled_back``); anything else leaves it ``started`` (``incomplete``)."""
    try:
        # No restore deletes the aside of a takeover, or of one run without --op (whatever runs
        # next takes over from it): what a failed rollback leaves there is said to be kept.
        kept = aside.name in entry.record.get("kept", []) or entry.record.get("op") is None
        _swap_in(staging, data_dir, aside, kept=kept)
    except RestoreError as exc:  # the rollback itself failed: the catalog is half replaced
        raise RestoreError(str(exc), code="incomplete", touched=True) from exc
    except Exception as exc:
        try:
            journal.revert(entry)
        except OSError as journal_exc:
            raise RestoreError(
                f"restore failed while swapping the catalog in ({exc}); the previous catalog is "
                f"back in place, but the restore journal could not be put back ({journal_exc})",
                code="incomplete",
                touched=True,
            ) from exc
        state = "the previous catalog is back in place; nothing was changed"
        if is_disk_full(exc):
            raise RestoreError(_disk_full_message(exc, state), code="rolled_back") from exc
        raise RestoreError(
            f"restore failed while swapping the catalog in ({exc}); {state}", code="rolled_back"
        ) from exc
    try:
        for directory in (data_dir / "db", data_dir):
            journal.fsync_dir(directory)
    except OSError as exc:
        raise RestoreError(
            f"the restored catalog was moved in, but could not be made durable ({exc}); run the "
            "same restore again",
            code="incomplete",
            touched=True,
        ) from exc


def _unique(*groups: Iterable[str | None]) -> list[str]:
    seen: list[str] = []
    for group in groups:
        for name in group:
            if name and name not in seen:
                seen.append(name)
    return seen


def _carried(run: _Run, aside: Path) -> tuple[list[str], list[str], list[str]]:
    """What the journal carries forward from the unfinished restore this one follows:
    ``(kept, earlier_asides, earlier_staging)`` (names in ``$DATA_DIR``).

    Continuing the same operation: its aside and staging are this one's to clear (as before),
    and what it was keeping stays kept. A takeover keeps every set-aside catalog: the ones the
    journal names, every other ``.restore-previous-*`` there (a journal that cannot be read names
    none; an older version's names only its last), and the one this restore sets aside; it clears
    the earlier staging directories (never the only copy of anything).

    Once a run is a takeover, so is every continuation of it: the journal of a takeover's run
    keeps its own aside, so a continuation finds ``prior.aside`` in ``prior.kept`` and keeps its
    own aside too (a kill between two renames of the swap, or a rollback that put back only
    part, leaves the rest of what was in place for the continuation to set aside).

    A takeover with no unfinished restore recorded (``.restore-previous-*`` there, the journal
    missing or saying none or completed) keeps those folders and its own aside."""
    prior = run.prior
    if prior.state != "started":
        if not run.takeover:
            return [], [], []
        return _unique(_previous_on_disk(run.data_dir), [aside.name]), [], []
    staging = _unique(prior.earlier_staging, [prior.staging])
    if not run.takeover:
        kept = list(prior.kept)
        if prior.aside and prior.aside in prior.kept:  # continuing a takeover
            kept = _unique(kept, [aside.name])
        return kept, _unique(prior.earlier_asides, [prior.aside]), staging
    present = _previous_on_disk(run.data_dir)
    kept = _unique(prior.kept, prior.earlier_asides, [prior.aside], present, [aside.name])
    return kept, [], staging


def _previous_on_disk(data_dir: Path) -> list[str]:
    """The ``.restore-previous-*`` directories in ``data_dir``, by name (``[]`` if unreadable)."""
    try:
        return sorted(
            p.name
            for p in data_dir.iterdir()
            if _PREVIOUS_DIR.fullmatch(p.name) and p.is_dir() and not p.is_symlink()
        )
    except OSError:
        return []


def _still_there(data_dir: Path, origins: dict[str, dict[str, str | None]]) -> dict[str, Any]:
    """The ``origins`` whose folder (``-previous-`` or ``-kept-``) is still in ``data_dir``."""
    return {
        key: origin
        for key, origin in origins.items()
        if any(
            os.path.isdir(path) and not os.path.islink(path)
            for path in (
                data_dir / f"{p}{key}" for p in (journal.PREVIOUS_PREFIX, journal.KEPT_PREFIX)
            )
        )
    }


def _replaced(run: _Run) -> str:
    """What is in place as this run begins (:data:`.journal.REPLACED`)."""
    prior = run.prior
    if prior.unreadable is not None:
        return "unreadable"
    if prior.state == "started":
        return "unfinished"
    return "unrecorded" if run.takeover else "settled"


def _keep(data_dir: Path, name: str, warnings: list[str]) -> str | None:
    """Give a kept catalog its ``.restore-kept-<id>`` name; the name it has now, or ``None`` when
    there is nothing to keep (gone, or empty: removed)."""
    path = data_dir / name
    target = data_dir / journal.kept_name(name)
    if not (path.is_dir() and not path.is_symlink()):
        return target.name if target.is_dir() and not target.is_symlink() else None
    if not _has_content(path):
        with contextlib.suppress(OSError):
            path.rmdir()
            return None
    if path == target:
        return name
    try:
        os.replace(path, target)
    except OSError as exc:
        warnings.append(f"a catalog set aside is kept, not renamed, in {path}: {exc}")
        return name
    return target.name


def _clear_replaced(
    data_dir: Path, aside: Path, run: _Run, warnings: list[str], entry: journal.JournalEntry
) -> tuple[Path | None, list[str]]:
    """Move what the restore replaced into one ``.restore-done-<hex>/`` (by renames, before the
    journal says ``completed``; deleted after): the previous catalog, the replaced catalog's
    ``ai-staging/``, and the directories of earlier runs that did not finish. A catalog the
    journal keeps (a takeover's) is never moved there: it is renamed ``.restore-kept-<id>``
    instead. What cannot be moved stays where it is and becomes a warning. Returns the trash
    directory and the kept names."""
    record = entry.record
    keep = [
        n for n in record.get("kept", []) if _PREVIOUS_DIR.fullmatch(n) or _KEPT_DIR.fullmatch(n)
    ]
    done = data_dir / f".restore-done-{secrets.token_hex(6)}"
    trash: Path | None = done
    try:
        if aside.name in keep:
            make_private_dirs(done)
        else:
            try:
                os.replace(aside, done)
            except FileNotFoundError:
                make_private_dirs(done)
    except OSError as exc:
        warnings.append(f"could not clear away what the restore replaced ({aside}): {exc}")
        trash = None
    extra: list[Path] = []
    if run.replacing:
        extra.append(data_dir / "ai-staging")
    for name in record.get("earlier_asides", []):
        if _PREVIOUS_DIR.fullmatch(name) and name not in keep:
            extra.append(data_dir / name)
    for name in record.get("earlier_staging", []):
        left = data_dir / name
        if (
            (_STAGING_DIR.fullmatch(name) or _BUILDING_DIR.fullmatch(name))
            and left != run.staging
            and not _run_dir_held(left)
        ):
            extra.append(left)
    for path in extra:
        try:
            if trash is not None and path.is_dir() and not path.is_symlink():
                os.replace(path, trash / path.name)
        except OSError as exc:
            warnings.append(f"could not clear away {path}: {exc}")
    kept = [k for k in (_keep(data_dir, name, warnings) for name in keep) if k is not None]
    try:
        journal.fsync_dir(data_dir)
    except OSError as exc:
        warnings.append(f"could not sync {data_dir}: {exc}")
    return trash, kept


def _sweep_done(data_dir: Path) -> None:
    """Delete the ``.restore-done-*`` directories of a restore killed while it deleted them."""
    try:
        entries = list(data_dir.iterdir())
    except OSError:
        return
    for entry in entries:
        if _DONE_DIR.fullmatch(entry.name) and entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry, ignore_errors=True)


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
                    f"Accession version that made it ({manifest.get('app_version')}), or fix "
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
        if current == head_revision():
            with db.write() as session:
                rebuilt = search_index.rebuild(session)
                drift = search_index.find_drift(session)
            if drift:
                raise RestoreError(
                    f"search index still inconsistent after rebuild: {drift[:5]}; nothing was "
                    "changed",
                    code="check_failed",
                )
        else:
            notes.append(
                "schema is behind this version: the search index is rebuilt after the upgrade "
                "(start the app with AUTO_MIGRATE, or run `accession-admin migrate`)"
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
        str(p.get("storage_key")) for p in manifest.get("problems", []) if isinstance(p, dict)
    }
    unexpected = [p for p in problems if p["storage_key"] not in declared]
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
