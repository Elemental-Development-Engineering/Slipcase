"""The restore journal: what the last ``accession-admin restore`` did to this catalog.

``$DATA_DIR/locks/restore-journal.json`` (``0600``), next to the catalog lock: a restore never
replaces ``locks/`` (it swaps only ``db/catalog.sqlite3*`` and ``images/``), a backup or an export
never includes it (an archive holds only the database snapshot, the referenced images and the
exports), and nothing that asks "is this catalog fresh" looks at it (a restore's "a catalog is
already here" check reads ``db/`` and ``images/``; the app's first-run setup reads the database).

A restore writes ``started`` (durably: the file and ``locks/`` are fsynced) immediately before its
first destructive write, and ``completed`` (with the archive's own problems as warnings) once the
restored catalog is durably in place. In between, a server refuses to start
(:data:`EXIT_RESTORE_INCOMPLETE`) and ``backup`` refuses (:data:`EXIT_RESTORE_REFUSED`): the
catalog may be half replaced. The way out is another restore, of the same archive or another.

Reading takes no lock and needs no database. A journal that cannot be read is reported as
``started`` (``unreadable`` says why, ``unreadable_kind`` what kind of problem it is), never as
``none``, so the server and ``backup`` still refuse (fail-safe: they cannot tell whether a
restore was cut off). But it is **not** called an unfinished restore: its messages say "cannot
read the restore journal" and what to do for that kind (:func:`unreadable_message`):
``permission`` (the file, or ``locks/``, cannot be opened: fix the ownership), ``damaged`` (it
opens but is not a journal this version wrote, an empty file included) or ``obstructed``
(something other than a file is where it belongs).

A restore that begins while the journal says ``started`` for another operation, or cannot be
read, *takes over*: it never deletes a catalog set aside (the earlier restore's, or the one its
own swap sets aside). They are listed in ``kept`` and, once it completes, renamed
``.restore-kept-<id>``. The directories of earlier unfinished runs are carried forward
(``earlier_asides``, ``earlier_staging``) so that the restore that completes clears them.
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import re
import secrets
import socket
import stat
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from accession.db.engine import make_private_dirs
from accession.storage import chown_hint

__all__ = [
    "ADMIN_ON_HOST",
    "DOCTOR_ON_HOST",
    "EXIT_RESTORE_INCOMPLETE",
    "EXIT_RESTORE_REFUSED",
    "FORCED_RESTORE",
    "FORCED_RESTORE_HOW",
    "JOURNAL_NAME",
    "KEPT_PREFIX",
    "LIST_BACKUPS",
    "OP_PATTERN",
    "PREVIOUS_PREFIX",
    "REPLACED",
    "STATUS_ON_HOST",
    "Journal",
    "JournalEntry",
    "fate_of_aside",
    "folder_id",
    "journal_path",
    "kept_name",
    "mark_completed",
    "mark_started",
    "obstruction_command",
    "read_journal",
    "revert",
    "unfinished_message",
    "unreadable_message",
    "valid_op",
]

#: ``restore`` refused and changed nothing (``backup`` too, while a restore is unfinished).
EXIT_RESTORE_REFUSED: Final = 76
#: A restore started changing the catalog and did not finish (the server refuses to start).
EXIT_RESTORE_INCOMPLETE: Final = 77

JOURNAL_NAME: Final = "restore-journal.json"
_FORMAT: Final = "accession-restore-journal"
_VERSION: Final = 1
_MAX_BYTES: Final = 1 << 20
#: How a printed command reaches ``$DATA_DIR``: inside the container, as its user, in ``/data``.
RUN_IN_CONTAINER: Final = "docker compose run --rm --no-deps --entrypoint sh accession -c"
#: A restore of a backup by hand, from the compose directory with the app stopped.
FORCED_RESTORE: Final = (
    "docker compose run --rm accession accession-admin restore /backups/NAME --force"
)
#: An admin command run from the compose directory on the host (``accession-admin`` is only in
#: the image): the form the installer's helper rewrites to its pinned one.
ADMIN_ON_HOST: Final = "docker compose run --rm --no-deps accession accession-admin"
STATUS_ON_HOST: Final = f"{ADMIN_ON_HOST} restore --status"
DOCTOR_ON_HOST: Final = f"{ADMIN_ON_HOST} doctor"
#: How to see the names :data:`FORCED_RESTORE`'s ``NAME`` stands for.
LIST_BACKUPS: Final = f"{RUN_IN_CONTAINER} 'ls /backups'"
#: :data:`FORCED_RESTORE` as printed: with where ``NAME`` comes from.
FORCED_RESTORE_HOW: Final = f"`{FORCED_RESTORE}` (NAME: one of the archives `{LIST_BACKUPS}` lists)"

#: ``--op TOKEN``: opaque to the app, chosen by the caller; safe in a file, a label and a shell.
OP_PATTERN: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
#: A catalog a restore set aside (``-previous-``), one a takeover kept (``-kept-``), and what a
#: finished restore replaced, on its way to deletion (``-done-``).
PREVIOUS_PREFIX: Final = ".restore-previous-"
KEPT_PREFIX: Final = ".restore-kept-"
_NAME: Final = re.compile(r"\.restore-(previous|kept)-[0-9a-f]+")
_DONE: Final = re.compile(r"\.restore-done-[0-9a-f]{12}")


def journal_path(data_dir: Path) -> Path:
    return data_dir / "locks" / JOURNAL_NAME


def valid_op(op: str) -> bool:
    return OP_PATTERN.fullmatch(op) is not None


def now_text() -> str:
    """UTC with milliseconds (the window between ``started`` and ``completed`` is short)."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


@dataclass(frozen=True)
class Journal:
    """The journal as read: ``state`` is ``none`` (no restore recorded), ``started`` or
    ``completed``. ``unreadable`` is set (and ``state`` is ``started``) when the file exists but
    cannot be read or parsed."""

    state: str = "none"
    op: str | None = None
    archive: str | None = None
    archive_sha256: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    warnings: list[str] = field(default_factory=list)
    #: Names (in ``$DATA_DIR``) of the started restore's directories: the catalog it set aside,
    #: and its staging directory. A later restore of the same operation that completes removes
    #: them (unless ``kept`` names the aside).
    aside: str | None = None
    staging: str | None = None
    #: Set-aside catalogs no restore deletes (a takeover's: module docstring); after
    #: ``completed``, their ``.restore-kept-<id>`` names.
    kept: list[str] = field(default_factory=list)
    #: The asides and staging directories of earlier runs that did not finish, carried forward.
    earlier_asides: list[str] = field(default_factory=list)
    earlier_staging: list[str] = field(default_factory=list)
    unreadable: str | None = None
    #: With ``unreadable``: ``permission``, ``damaged`` or ``obstructed`` (module docstring).
    unreadable_kind: str | None = None
    #: What each set-aside catalog is, by its folder's ``<id>`` (the hex after ``-previous-`` /
    #: ``-kept-``): ``{op, archive, at, replaced}``, the run that set it aside (its ``--op`` or
    #: ``None`` for one run by hand, its archive, when it began) and what was in place then
    #: (:data:`REPLACED`). Carried from run to run for every such folder still there.
    origins: dict[str, dict[str, str | None]] = field(default_factory=dict)
    path: str = ""

    def view(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "op": self.op,
            "archive": self.archive,
            "archive_sha256": self.archive_sha256,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "warnings": list(self.warnings),
            "unreadable": self.unreadable,
            "readable": self.unreadable is None,
            "unreadable_kind": self.unreadable_kind,
            "journal": self.path,
        }


def _str(record: dict[str, Any], key: str) -> str | None:
    value = record.get(key)
    return value if isinstance(value, str) else None


def _strs(record: dict[str, Any], key: str) -> list[str]:
    """A list of names (an older journal has none: ``[]``; anything else is ignored)."""
    value = record.get(key)
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


#: What was in place when a run set a catalog aside: ``settled`` (the journal said no restore
#: was unfinished: the catalog as it was before), ``unfinished`` (it said one was: what that
#: restore had left in place), ``unreadable`` (it could not be read: either of those) or
#: ``unrecorded`` (it recorded no unfinished restore, yet a set-aside catalog was there: either).
REPLACED: Final = ("settled", "unfinished", "unreadable", "unrecorded")
_ID: Final = re.compile(r"[0-9a-f]+")


def folder_id(name: str) -> str | None:
    """The ``<id>`` of a ``.restore-previous-<id>`` or ``.restore-kept-<id>`` name."""
    return name.rsplit("-", 1)[1] if _NAME.fullmatch(name) else None


def _origins(record: dict[str, Any]) -> dict[str, dict[str, str | None]]:
    """``origins`` as written (an older journal has none: ``{}``; anything malformed is left
    out, so that folder's origin reads as unknown)."""
    value = record.get("origins")
    if not isinstance(value, dict):
        return {}
    found: dict[str, dict[str, str | None]] = {}
    for key, origin in value.items():
        if not (isinstance(key, str) and _ID.fullmatch(key) and isinstance(origin, dict)):
            continue
        if origin.get("replaced") not in REPLACED:
            continue
        found[key] = {
            k: (v if isinstance(v, str) else None)
            for k, v in ((k, origin.get(k)) for k in ("op", "archive", "at", "replaced"))
        }
    return found


def _cannot(path: Path, what: str, exc: OSError) -> Journal:
    if exc.errno in (errno.EACCES, errno.EPERM):
        kind = "permission"
    elif exc.errno in (errno.ELOOP, errno.EISDIR, errno.ENOTDIR):
        kind = "obstructed"
    else:
        kind = "damaged"
    reason = f"{what}: {exc.strerror or exc}"
    return Journal("started", unreadable=reason, unreadable_kind=kind, path=str(path))


def read_journal(data_dir: Path) -> Journal:
    """The journal of ``data_dir``; never raises (see the module docstring)."""
    path = journal_path(data_dir)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return Journal(path=str(path))
    except OSError as exc:  # locks/ cannot be searched (EACCES): permission
        return _cannot(path, "cannot open it", exc)
    if not stat.S_ISREG(info.st_mode):
        what = "a directory" if stat.S_ISDIR(info.st_mode) else "not a regular file"
        return Journal(
            "started", unreadable=f"it is {what}", unreadable_kind="obstructed", path=str(path)
        )
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return Journal(path=str(path))
    except OSError as exc:
        return _cannot(path, "cannot open it", exc)
    try:
        with os.fdopen(fd, "rb") as handle:
            data = handle.read(_MAX_BYTES + 1)
    except OSError as exc:
        return _cannot(path, "cannot read it", exc)
    try:
        if len(data) > _MAX_BYTES:
            raise ValueError("implausibly large")
        record = json.loads(data.decode("utf-8"))
        if not isinstance(record, dict) or record.get("format") != _FORMAT:
            raise ValueError("not a restore journal")
        state = record.get("state")
        if state not in ("started", "completed"):
            raise ValueError(f"unknown state {state!r}")
        warnings = record.get("warnings", [])
        if not isinstance(warnings, list) or not all(isinstance(w, str) for w in warnings):
            raise ValueError("malformed warnings")
    except (ValueError, UnicodeDecodeError) as exc:
        reason = "it is empty" if not data else f"it is damaged ({exc})"
        return Journal("started", unreadable=reason, unreadable_kind="damaged", path=str(path))
    return Journal(
        state=str(state),
        op=_str(record, "op"),
        archive=_str(record, "archive"),
        archive_sha256=_str(record, "archive_sha256"),
        started_at=_str(record, "started_at"),
        finished_at=_str(record, "finished_at"),
        warnings=list(warnings),
        aside=_str(record, "aside"),
        staging=_str(record, "staging"),
        kept=_strs(record, "kept"),
        earlier_asides=_strs(record, "earlier_asides"),
        earlier_staging=_strs(record, "earlier_staging"),
        origins=_origins(record),
        path=str(path),
    )


def fsync_dir(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _encode(record: dict[str, Any]) -> bytes:
    return json.dumps(record, indent=2, sort_keys=True, ensure_ascii=False).encode("utf-8") + b"\n"


def _write(data_dir: Path, record: dict[str, Any]) -> None:
    """Replace the journal with ``record``: a new file written and fsynced, renamed over the old
    one, then ``locks/`` fsynced. A reader sees the old record or the new one."""
    path = journal_path(data_dir)
    make_private_dirs(path.parent)
    tmp = path.with_name(f".{JOURNAL_NAME}.{secrets.token_hex(4)}")
    data = _encode(record)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
    fsync_dir(path.parent)


@dataclass
class JournalEntry:
    """A restore's own record, from :func:`mark_started` to :func:`mark_completed` (or
    :func:`revert` after a rollback that put everything back)."""

    data_dir: Path
    record: dict[str, Any]
    #: The journal's bytes before this restore wrote ``started`` (``None``: there was none).
    previous: bytes | None


def mark_started(
    data_dir: Path,
    *,
    op: str | None,
    archive: str,
    archive_sha256: str | None,
    aside: str | None = None,
    staging: str | None = None,
    kept: list[str] | None = None,
    earlier_asides: list[str] | None = None,
    earlier_staging: list[str] | None = None,
    origins: dict[str, dict[str, str | None]] | None = None,
    replaced: str = "settled",
) -> JournalEntry:
    """Write ``started`` durably; call it immediately before the first destructive write.

    ``origins`` (carried from the journal before) gains ``aside``'s: this run, and ``replaced``
    (:data:`REPLACED`), what is in place as it begins.

    ``OSError`` when it cannot: the journal is then as it was (when only the final ``fsync``
    failed, after the rename, it is put back). :class:`StartedNotUndone` when it says ``started``
    and could not be put back: the caller must answer as for an unfinished restore."""
    path = journal_path(data_dir)
    try:
        previous: bytes | None = path.read_bytes()
    except OSError:
        previous = None
    started_at = now_text()
    known = dict(origins or {})
    own = folder_id(aside) if aside else None
    if own is not None:
        known[own] = {"op": op, "archive": archive, "at": started_at, "replaced": replaced}
    record: dict[str, Any] = {
        "format": _FORMAT,
        "format_version": _VERSION,
        "state": "started",
        "op": op,
        "archive": archive,
        "archive_sha256": archive_sha256,
        "origins": known,
        "started_at": started_at,
        "finished_at": None,
        "warnings": [],
        "aside": aside,
        "staging": staging,
        "kept": list(kept or []),
        "earlier_asides": list(earlier_asides or []),
        "earlier_staging": list(earlier_staging or []),
        "pid": os.getpid(),
        "host": socket.gethostname(),
    }
    try:
        _write(data_dir, record)
    except OSError as exc:
        _undo_started(data_dir, record, previous, exc)
        raise
    return JournalEntry(data_dir, record, previous)


class StartedNotUndone(Exception):
    """The journal says ``started`` (written, not made durable) and could not be put back."""


def _says(path: Path, record: dict[str, Any]) -> bool:
    try:
        return path.read_bytes() == _encode(record)
    except OSError:
        return False


def _undo_started(
    data_dir: Path, record: dict[str, Any], previous: bytes | None, cause: OSError
) -> None:
    """After a failed :func:`mark_started`: if the rename happened (the ``fsync`` after it
    failed), put the previous journal back; :class:`StartedNotUndone` if it still says ours."""
    path = journal_path(data_dir)
    if not _says(path, record):
        return  # not renamed in: the journal is as it was
    try:
        revert(JournalEntry(data_dir, record, previous))
    except OSError as exc:
        if _says(path, record):
            raise StartedNotUndone(
                f"the restore journal {path} says started but could not be made durable "
                f"({cause}) or put back ({exc})"
            ) from cause


def mark_completed(
    entry: JournalEntry,
    *,
    warnings: list[str],
    kept: list[str] | None = None,
    origins: dict[str, dict[str, str | None]] | None = None,
) -> None:
    """Write ``completed`` durably, once the restored catalog is durably in place; ``kept`` names
    the ``.restore-kept-<id>`` directories it left (not deleted: a takeover's), ``origins`` what
    each kept folder there is (the ones still there)."""
    entry.record = {
        **entry.record,
        "origins": dict(entry.record.get("origins", {}) if origins is None else origins),
        "state": "completed",
        "finished_at": now_text(),
        "warnings": list(warnings),
        "aside": None,
        "staging": None,
        "kept": list(kept or []),
        "earlier_asides": [],
        "earlier_staging": [],
    }
    _write(entry.data_dir, entry.record)


def revert(entry: JournalEntry) -> None:
    """Put the journal back as it was before :func:`mark_started` (after a rollback that put the
    previous catalog back completely). The previous bytes are written back as they were."""
    path = journal_path(entry.data_dir)
    if entry.previous is None:
        path.unlink(missing_ok=True)
        fsync_dir(path.parent)
        return
    tmp = path.with_name(f".{JOURNAL_NAME}.{secrets.token_hex(4)}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(entry.previous)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
    fsync_dir(path.parent)


def journal_obstruction(data_dir: Path) -> str | None:
    """Why the journal cannot be replaced (something other than a file is where it belongs),
    with what to remove; ``None`` when nothing is in the way."""
    found = _in_the_way(journal_path(data_dir))
    if found is None:
        return None
    where, what, rm = found
    previous = _previous_dirs(data_dir)
    keeps = (
        f": it keeps {', '.join(previous)} (renamed {KEPT_PREFIX}<id>) and the catalog in place "
        "too, and deletes neither"
        if previous
        else ""
    )
    return (
        f"{where} is {what}, so no restore can record itself in the restore journal. With the "
        f"app stopped, remove it ({RUN_IN_CONTAINER} '{rm} {where}'), then run the restore "
        f"again{keeps}"
    )


def obstruction_command(data_dir: Path) -> str | None:
    """The command that removes what is in the journal's way (:func:`_in_the_way`), or
    ``None``."""
    found = _in_the_way(journal_path(data_dir))
    return None if found is None else f"{RUN_IN_CONTAINER} '{found[2]} {found[0]}'"


def _in_the_way(path: Path) -> tuple[Path, str, str] | None:
    """What is where the journal at ``path`` belongs, and is not it: ``locks/`` itself when that
    is not a directory (a file, or a link that leads to none), else the journal's own path when
    that is not a file. ``(path, what it is, the rm command for it)``; ``None`` if nothing is."""
    parent = path.parent
    if not os.path.isdir(parent):  # follows links: a link to a directory is not in the way
        if not os.path.lexists(parent):
            return None
        what = "a link that leads to no directory" if parent.is_symlink() else "not a directory"
        return parent, what, "rm"
    try:
        info = path.lstat()
    except OSError:
        return None
    if stat.S_ISREG(info.st_mode):
        return None
    if stat.S_ISDIR(info.st_mode):
        return path, "a directory", "rm -r"
    return path, "not a regular file", "rm"


def kept_name(name: str) -> str:
    """The name a set-aside catalog is kept under once a takeover completes."""
    if name.startswith(PREVIOUS_PREFIX):
        return KEPT_PREFIX + name[len(PREVIOUS_PREFIX) :]
    return name


def _is_dir(path: Path) -> bool:
    try:
        return path.is_dir() and not path.is_symlink()
    except OSError:
        return False


def _done_dirs(data_dir: Path) -> list[str]:
    try:
        names = sorted(p.name for p in data_dir.iterdir() if _DONE.fullmatch(p.name))
    except OSError:
        return []
    return [name for name in names if _is_dir(data_dir / name)]


def _on_disk(data_dir: Path, journal: Journal) -> list[str]:
    """What the journal's set-aside catalogs are now, read from ``data_dir`` (a kill may have
    come after a rename the journal does not record yet)."""
    said: list[str] = []
    aside = journal.aside if journal.aside and _NAME.fullmatch(journal.aside) else None
    if aside is not None and aside not in journal.kept:
        if _is_dir(data_dir / aside):
            said.append(
                f"Do not delete {aside} in it by hand: it holds the catalog as it was before that "
                f"restore. {fate_of_aside(journal, aside)}"
            )
        elif done := _done_dirs(data_dir):
            said.append(
                f"{aside} is no longer there: that restore had put the restored catalog in place "
                f"and moved what it replaced into {', '.join(done)} to be deleted, and was "
                "stopped before it recorded that it completed. A restore that completes deletes "
                + ("it." if len(done) == 1 else "them.")
            )
    for name in journal.kept:
        if not _NAME.fullmatch(name):
            continue
        here = next((n for n in (name, kept_name(name)) if _is_dir(data_dir / n)), None)
        if here is not None:
            said.append(
                f"{here} holds a catalog, or part of one, that a restore set aside: no restore "
                f"deletes it (the one that completes leaves it as {kept_name(name)})."
            )
    return said


def fate_of_aside(journal: Journal, aside: str) -> str:
    """What the next restore does with the unfinished restore's own aside (one it does not keep):
    the same ``--op`` again finishes that restore and deletes it; anything else takes over and
    keeps it. Without an ``--op`` there is no "same" restore: every restore keeps it."""
    kept = kept_name(aside)
    if journal.op is None:
        return (
            f"That restore was run without --op, so no restore continues it: running it again, "
            f"or restoring another backup, leaves {aside}, renamed {kept}, and does not delete "
            "it."
        )
    return (
        f"Running that restore again (the same --op {journal.op}) finishes it and deletes "
        f"{aside}; restoring another backup over it leaves it, renamed {kept}, and does not "
        "delete it."
    )


def _previous_dirs(data_dir: Path) -> list[str]:
    try:
        names = sorted(p.name for p in data_dir.iterdir() if p.name.startswith(PREVIOUS_PREFIX))
    except OSError:
        return []
    return [name for name in names if _NAME.fullmatch(name) and _is_dir(data_dir / name)]


def unreadable_message(data_dir: Path, journal: Journal) -> str:
    """One line for a journal that cannot be read: why, and what to do for that kind. It never
    says the catalog is part-restored, and restoring a backup is not the first thing it offers:
    an unreadable journal is far more often a permission problem than a restore cut off."""
    path = journal.path
    head = f"cannot read the restore journal {path}: {journal.unreadable}."
    previous = _previous_dirs(data_dir)
    if journal.unreadable_kind == "permission":
        fix = f"{chown_hint(data_dir)}. Then check again with `{STATUS_ON_HOST}`"
        held = (
            "Until the journal can be read, the app does not start and no backup is made, "
            "because neither can tell whether a restore was cut off."
        )
        if not previous:
            return (
                f"{head} This is a permission problem in the data directory, not a sign that a "
                f"restore was cut off: {fix}. {held}"
            )
        return (
            f"{head} This is a permission problem in the data directory: {fix}; once the journal "
            "can be read, it says whether a restore was cut off. The data directory also holds "
            f"{', '.join(previous)}, set aside by a restore: leave the journal and those folders "
            f"as they are (`{DOCTOR_ON_HOST}` says what to do with each). {held}"
        )
    if previous:
        cleared = obstruction_command(data_dir) if journal.unreadable_kind == "obstructed" else None
        remove = f", remove what is in the journal's way (`{cleared}`)" if cleared else ""
        return (
            f"{head} The data directory holds {', '.join(previous)}, so a restore may have been "
            "cut off: leave those folders. To go on, keep a copy of each "
            f"(`{DOCTOR_ON_HOST}` gives the command){remove}, then, with the app stopped, "
            f"restore a backup: {FORCED_RESTORE_HOW}. That restore keeps them (renamed "
            f"{KEPT_PREFIX}<id>) and the catalog in place too; it deletes neither."
        )
    where, rm = Path(path), "rm"
    if journal.unreadable_kind == "obstructed":
        found = _in_the_way(where)
        where, rm = (found[0], found[2]) if found is not None else (where, "rm -r")
    what = (
        "Something other than the journal is where it belongs"
        if journal.unreadable_kind == "obstructed"
        else "It is not a journal this version wrote"
    )
    remove = "remove it" if str(where) == path else f"remove {where}"
    return (
        f"{head} {what}. A restore was probably not in progress: the data directory holds no "
        f".restore-previous-* folder. With the app stopped, {remove} ({RUN_IN_CONTAINER} "
        f"'{rm} {where}'), then check again with `{DOCTOR_ON_HOST}`. Until then the app "
        "does not start and no backup is made."
    )


def unfinished_message(data_dir: Path, journal: Journal | None = None) -> str:
    """One line: a restore did not finish, what its set-aside catalogs are now, and the ways out
    (the server, ``backup``, ``doctor`` and the refused commands say it)."""
    journal = journal if journal is not None else read_journal(data_dir)
    if journal.unreadable is not None:
        return unreadable_message(data_dir, journal)
    parts = [f"started {journal.started_at}"]
    if journal.archive:
        parts.append(f"archive {journal.archive}")
    if journal.op:
        parts.append(f"op {journal.op}")
    head = (
        f"a restore into {data_dir} did not finish ({', '.join(parts)}), so the catalog may "
        "be half restored."
    )
    said = _on_disk(data_dir, journal)
    # What each restore does with the set-aside catalogs is said once: by _on_disk when it names
    # them, otherwise by the general sentence.
    general = (
        []
        if said
        else [
            "Another backup restored over it does not delete the catalog from before the "
            "interrupted restore: it is left in the data directory in a folder named "
            f"{KEPT_PREFIX}<id>, not deleted, and doctor reports it."
        ]
    )
    return " ".join(
        [
            head,
            *said,
            "The way out is to run the restore again, or to restore another backup: with the "
            "installer's helper, `rollback --finish` or `rollback --undo` (after an update), or "
            f"`restore NAME`; or directly, with the app stopped, {FORCED_RESTORE_HOW}.",
            *general,
        ]
    )
