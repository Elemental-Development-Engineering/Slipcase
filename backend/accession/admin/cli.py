"""``accession-admin``: the host operator's command line (plan §13.3, security.md §2).

Subcommands live in modules listed in :data:`COMMAND_MODULES`. Each module exposes::

    def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
        parser = subparsers.add_parser("name", help="...")
        parser.set_defaults(handler=run)

    def run(args: argparse.Namespace, ctx: CliContext) -> int: ...

To add a command (e.g. ``create-admin``, ``tokens``), add its module path to
:data:`COMMAND_MODULES` (or call :func:`register_module` before :func:`main`). Commands that
change canonical data must go through the mutation pipeline as ``ctx.actor``
(``system:admin-cli``); only schema migrations bypass it. The CLI talks to the database
directly because it runs as the host operator inside the container (never as an agent).

Exit status: 0 success, 1 failure, 2 usage or configuration error, 75 when a command that
replaces or migrates the catalog (``restore``, ``restore-snapshot``, ``migrate``) finds another
Accession server or restore using it (:mod:`accession.catalog_lock`). ``restore``,
``restore-snapshot`` and ``backup`` also use 76 (refused, nothing changed) and ``restore`` 77
(started and did not finish): :mod:`accession.services.portability.journal`.

**While a restore is unfinished** (the journal says ``started``) every command that opens the
catalog refuses with 76 before its handler runs (one line naming the way out; with ``--json``,
:func:`accession.admin.output.refusal_view` with ``code: restore_unfinished``). Only the commands
that set ``unfinished_restore_ok`` run: ``restore`` (the way out), ``doctor`` (it says what to
do) and ``backup`` (it refuses by itself, with the same code, except ``--list-kept``); and those
that need no settings at all (``qr``, ``clients``).

**Signals.** :mod:`accession.admin.entry` handles SIGINT, SIGTERM and SIGHUP before the imports.
Here ``restore`` runs inside :func:`~accession.services.portability.restore.signal_guard` (76
``cancelled`` until its journal says ``started``, then deferred); any other command stops with
one line and exit ``128 + signal``, never a traceback. A reader of stdout that has gone (EPIPE)
does not change the exit status: the output is dropped quietly.
"""

from __future__ import annotations

import argparse
import importlib
import io
import logging
import os
import signal
import sqlite3
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import cached_property
from types import FrameType
from typing import Any, Final, TextIO

from sqlalchemy.exc import SQLAlchemyError

from accession import __version__
from accession.admin import entry
from accession.admin.output import OneLineFormatter, emit_json, one_line, refusal_view
from accession.catalog_lock import EXIT_CATALOG_IN_USE, CatalogInUse, CatalogLockError
from accession.config import ConfigError, Settings, load_settings
from accession.db.engine import create_db_engine
from accession.db.readiness import Readiness
from accession.db.session import Database
from accession.security.actor import Actor
from accession.services.pipeline import Pipeline
from accession.services.portability.gate import MaintenanceGate
from accession.services.portability.journal import (
    EXIT_RESTORE_REFUSED,
    read_journal,
    unfinished_message,
)
from accession.storage import chown_hint

__all__ = ["COMMAND_MODULES", "CliContext", "CliError", "build_parser", "main", "register_module"]

COMMAND_MODULES: list[str] = [
    "accession.admin.commands.migrate",
    "accession.admin.commands.base_url",
    "accession.admin.commands.hosts",
    "accession.admin.commands.doctor",
    "accession.admin.commands.snapshot",
    "accession.admin.commands.portability",
    "accession.admin.commands.reindex",
    "accession.admin.commands.create_admin",
    "accession.admin.commands.reset_password",
    "accession.admin.commands.tokens",
    "accession.admin.commands.qr",
    "accession.admin.commands.mcp_switch",
    "accession.admin.commands.clients",
]

CLI_ACTOR_NAME = "admin-cli"


class CliError(Exception):
    """A user-facing failure: printed without a traceback, exit status ``code`` (default 1)."""

    def __init__(self, message: str, *, code: int = 1, refusal: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        #: With ``--json``: the ``code`` of the refusal object printed on stdout (exit 76).
        self.refusal = refusal


def refuse_if_unfinished(data_dir: Any) -> None:
    """:class:`CliError` (76, ``restore_unfinished``) while ``data_dir``'s restore journal says
    ``started``: the catalog there may be half restored."""
    state = read_journal(data_dir)
    if state.state == "started":
        raise CliError(
            "refused, nothing was changed: " + unfinished_message(data_dir, state),
            code=EXIT_RESTORE_REFUSED,
            refusal="restore_unfinished",
        )


class Interrupted(BaseException):
    """SIGINT, SIGTERM or SIGHUP during a command other than ``restore``."""

    def __init__(self, signum: int) -> None:
        super().__init__(signum)
        self.signum = signum
        self.name = signal.Signals(signum).name


def _interrupt(signum: int, frame: FrameType | None) -> None:
    raise Interrupted(signum)


def _ignore(signum: int, frame: FrameType | None) -> None:
    """After a restore's own handling has ended: the command is done, the process exits."""


class _QuietPipe:
    """A stream whose reader may have gone: EPIPE drops the rest of the output quietly (the file
    descriptor is pointed at /dev/null, so the flush at exit cannot fail either)."""

    def __init__(self, stream: TextIO) -> None:
        self._stream = stream
        self.lost = False

    def write(self, text: str) -> int:
        if not self.lost:
            try:
                return self._stream.write(text)
            except BrokenPipeError:
                self._lose()
        return len(text)

    def flush(self) -> None:
        if not self.lost:
            try:
                self._stream.flush()
            except BrokenPipeError:
                self._lose()

    def _lose(self) -> None:
        self.lost = True
        try:
            devnull = os.open(os.devnull, os.O_WRONLY)
            try:
                os.dup2(devnull, self._stream.fileno())
            finally:
                os.close(devnull)
        except (OSError, ValueError, AttributeError, io.UnsupportedOperation):
            return  # not a real file (a test's capture): the output is dropped anyway

    @property
    def buffer(self) -> _QuietBytes:
        """The binary stream under it (``clients export`` writes a tar archive), as quiet."""
        return _QuietBytes(self)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


class _QuietBytes:
    """The binary buffer of a :class:`_QuietPipe`: EPIPE loses the rest quietly, the same way."""

    def __init__(self, pipe: _QuietPipe) -> None:
        self._pipe = pipe
        self._raw: Any = pipe._stream.buffer

    def write(self, data: bytes) -> int:
        if not self._pipe.lost:
            try:
                return int(self._raw.write(data))
            except BrokenPipeError:
                self._pipe._lose()
        return len(data)

    def flush(self) -> None:
        if not self._pipe.lost:
            try:
                self._raw.flush()
            except BrokenPipeError:
                self._pipe._lose()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._raw, name)


def register_module(module_path: str) -> None:
    if module_path not in COMMAND_MODULES:
        COMMAND_MODULES.append(module_path)


@dataclass
class CliContext:
    settings: Settings
    out: TextIO = field(default_factory=lambda: sys.stdout)
    err: TextIO = field(default_factory=lambda: sys.stderr)

    @cached_property
    def database(self) -> Database:
        return Database(create_db_engine(self.settings.database_path))

    @cached_property
    def actor(self) -> Actor:
        return Actor.system(CLI_ACTOR_NAME)

    def pipeline(self) -> Pipeline:
        db = self.database
        return Pipeline(
            db,
            readiness=Readiness(db.engine, self.settings.data_dir),
            gate=MaintenanceGate(self.settings.data_dir),  # the server's backup gate (M8-02)
        )

    def print(self, *parts: object) -> None:
        print(*parts, file=self.out)

    def close(self) -> None:
        if "database" in self.__dict__:
            self.database.dispose()


def build_parser(modules: Sequence[str] | None = None) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="accession-admin",
        description="Accession host-operator commands. Run inside the container as the app user.",
    )
    parser.add_argument("--version", action="version", version=f"accession {__version__}")
    subparsers = parser.add_subparsers(title="commands", metavar="COMMAND")
    for path in modules if modules is not None else COMMAND_MODULES:
        importlib.import_module(path).register(subparsers)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    handler = getattr(args, "handler", None)
    if handler is None:
        parser.print_help(sys.stderr)
        return 2
    previous = {sig: signal.getsignal(sig) for sig in entry.HANDLED}
    stdout, stderr = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = _QuietPipe(stdout), _QuietPipe(stderr)
    try:
        if getattr(args, "cancellable", False):
            return _run_restore(args, handler)
        for sig in entry.HANDLED:
            signal.signal(sig, _interrupt)
        try:
            return _run(args, handler)
        except (Interrupted, KeyboardInterrupt) as exc:
            signum = exc.signum if isinstance(exc, Interrupted) else int(signal.SIGINT)
            name = signal.Signals(signum).name
            print(f"error: interrupted ({name}); the command did not finish", file=sys.stderr)
            return 128 + signum
    finally:
        entry.finished()
        for flushed in (sys.stdout, sys.stderr):
            flushed.flush()
        sys.stdout, sys.stderr = stdout, stderr
        for sig, handler_was in previous.items():
            signal.signal(sig, handler_was)


def _run_restore(args: argparse.Namespace, handler: Any) -> int:
    """``restore`` inside the restore's signal handling, from before its settings are read: a
    signal is a refusal (76 ``cancelled``) until its journal says ``started``, then deferred."""
    from accession.services.portability.restore import (
        RestoreCancelled,
        defer_signals,
        signal_guard,
    )

    # The guard replaces the entry point's early handlers directly (a signal before it is the
    # early handler's 76, one in it the guard's), and installs _ignore when it ends. A signal
    # while it installs them is raised as it is entered: caught here, around the ``with``.
    try:
        with signal_guard(then=_ignore):
            return _run(args, handler)
    except RestoreCancelled as exc:
        defer_signals()
        return _refused(args, CliError(str(exc), code=EXIT_RESTORE_REFUSED, refusal="cancelled"))


def _refused(args: argparse.Namespace, exc: CliError) -> int:
    print(f"error: {one_line(exc)}", file=sys.stderr)
    if exc.refusal is not None and getattr(args, "json", False):
        extra: dict[str, Any] = {}
        if hasattr(args, "archive"):  # restore
            archive = args.archive
            extra = {
                "archive": None if archive is None else str(archive),
                "op": args.op,
                "already_completed": False,
                "warnings": [],
            }
            if getattr(args, "verify_only", False):
                extra["verified"] = False
        emit_json(_Stdout(), refusal_view(exc.refusal, str(exc), **extra))
    return exc.code


class _Stdout:
    def print(self, *parts: object) -> None:
        print(*parts)


def _run(args: argparse.Namespace, handler: Any) -> int:
    if not getattr(args, "needs_settings", True):
        # A pure utility (``qr``): no settings, no database, so it works on any configuration.
        return int(handler(args, None))
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    stderr_log = logging.StreamHandler()  # one line per record (accession.admin.output)
    stderr_log.setFormatter(OneLineFormatter("%(levelname)s %(message)s"))
    logging.basicConfig(level=logging.WARNING, handlers=[stderr_log])
    ctx = CliContext(settings)
    try:
        if not getattr(args, "unfinished_restore_ok", False):
            refuse_if_unfinished(settings.data_dir)
        return int(handler(args, ctx))
    except CliError as exc:
        return _refused(args, exc)
    except CatalogLockError as exc:
        print(f"error: {one_line(exc)}", file=sys.stderr)
        return 1
    except CatalogInUse as exc:
        print(f"error: {one_line(exc)}", file=sys.stderr)
        return EXIT_CATALOG_IN_USE
    except (PermissionError, sqlite3.Error, SQLAlchemyError) as exc:
        print(f"error: {one_line(cannot_use(settings, exc))}", file=sys.stderr)
        return 1
    finally:
        ctx.close()


#: SQLite's primary result codes for a database it may not open or write (the ownership or
#: mode of the data directory: the chown fixes it) and for one that is not a sound database.
_SQLITE_ACCESS: Final = frozenset({3, 8, 14})  # PERM, READONLY, CANTOPEN
_SQLITE_DAMAGED: Final = frozenset({11, 26})  # CORRUPT, NOTADB
_ACCESS_TEXT: Final = ("unable to open database file", "readonly database", "permission")
_DAMAGED_TEXT: Final = ("malformed", "not a database")


def database_problem(exc: BaseException) -> str | None:
    """What a database error says about the file: ``access`` (it may not be opened or written:
    a permission or read-only problem), ``damaged`` (it is not a sound SQLite database), or
    ``None`` (anything else: a bug or another fault, never called either)."""
    raw = getattr(exc, "orig", None) or exc
    if isinstance(raw, PermissionError):
        return "access"
    if not isinstance(raw, sqlite3.Error):
        return None
    code = getattr(raw, "sqlite_errorcode", None)
    text = str(raw).lower()
    if isinstance(code, int):
        if code & 0xFF in _SQLITE_ACCESS:
            return "access"
        if code & 0xFF in _SQLITE_DAMAGED:
            return "damaged"
        return None
    if any(t in text for t in _ACCESS_TEXT):
        return "access"
    if any(t in text for t in _DAMAGED_TEXT):
        return "damaged"
    return None


def cannot_use(settings: Settings, exc: BaseException) -> str:
    """One line for an error the CLI and doctor answer without a traceback: a file under the data
    directory that cannot be used (a permission error, or a database SQLite may not open or
    write: what, and the chown), a damaged database (what it is, and the way back: a backup),
    or any other database error (as it is: not called a permission problem)."""
    if isinstance(exc, PermissionError):
        where = exc.filename or settings.data_dir
        return (
            f"permission denied: {where} ({exc.strerror}). The data directory (or part of it) "
            f"is not the container user's: {chown_hint(settings.data_dir)}"
        )
    detail = getattr(exc, "orig", None) or exc
    problem = database_problem(exc)
    if problem == "access":
        return (
            f"cannot use the database {settings.database_path}: {detail}. If the data "
            f"directory's owner or mode changed: {chown_hint(settings.data_dir)}"
        )
    if problem == "damaged":
        return (
            f"the database {settings.database_path} is damaged ({detail}): SQLite cannot read "
            "it as a sound database, and changing its owner or mode does not help. With the app "
            "stopped, restore a backup (docs/deployment.md §6, Restore)"
        )
    return f"database error ({type(detail).__name__}): {detail}"


if __name__ == "__main__":
    # ``python -m accession.admin.cli``: run the imported module's main, so the commands'
    # ``CliError`` (imported from ``accession.admin.cli``) is the class caught there.
    from accession.admin.cli import main as _main

    raise SystemExit(_main())
