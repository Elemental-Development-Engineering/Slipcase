"""The ``accession-admin`` entry point: signal handling first, then the slow imports.

Python's start-up and the CLI's imports take a second or two. A signal in that time used to give
a ``KeyboardInterrupt`` traceback (exit 130), and SIGTERM to a process that is PID 1 in its
container (``docker compose run``) was ignored. So the very first thing done here, before any
heavy import, is to handle SIGINT, SIGTERM and SIGHUP: until the command has loaded, a signal
ends it at once, with one line on stderr and nothing changed:

* ``restore`` (any form): exit ``76``, and with ``--json`` the refusal object on stdout
  (``code: cancelled``, ``touched: false``, with ``archive`` and ``op`` as given);
* any other command: exit ``128 + the signal's number`` (130, 143, 129).

Once :func:`accession.admin.cli.main` runs it installs the command's own handling (for
``restore``, :func:`accession.services.portability.restore.signal_guard`), and when it is done
it calls :func:`finished`: from then on a signal is ignored, so a command that completed is never
reported as cancelled while the process exits.

Only light modules are imported here (``accession.admin.output`` uses the standard library only).
"""

from __future__ import annotations

import os
import signal
import sys
from collections.abc import Sequence
from types import FrameType
from typing import Any

from accession.admin.output import json_text, one_line, refusal_view

__all__ = ["HANDLED", "finished", "install_early_handlers", "main"]

HANDLED = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
#: ``restore`` options that take a value (so the value is not taken for the archive).
_RESTORE_VALUED = ("--op", "--expect-sha256", "--data-dir")

_done = False


def finished() -> None:
    """The command has run: a signal from now on is ignored (the process is exiting)."""
    global _done
    _done = True


def _command(argv: Sequence[str]) -> str | None:
    return next((a for a in argv if not a.startswith("-")), None)


def _restore_facts(argv: Sequence[str]) -> dict[str, Any]:
    """``archive``, ``op`` (and ``verified`` for ``--verify-only``) as given to ``restore``."""
    facts: dict[str, Any] = {
        "archive": None,
        "op": None,
        "already_completed": False,
        "warnings": [],
    }
    rest = list(argv[argv.index("restore") + 1 :])
    while rest:
        token = rest.pop(0)
        name, _, inline = token.partition("=")
        if name in _RESTORE_VALUED:
            value = inline if inline else (rest.pop(0) if rest else None)
            if name == "--op":
                facts["op"] = value
        elif token == "--verify-only":  # noqa: S105 - an option, not a secret
            facts["verified"] = False
        elif not token.startswith("-") and facts["archive"] is None:
            facts["archive"] = token
    return facts


def _write(fd: int, text: str) -> None:
    data = text.encode("utf-8", "backslashreplace")
    while data:
        try:
            written = os.write(fd, data)
        except OSError:
            return  # nobody reads it any more
        data = data[written:]


def install_early_handlers(argv: Sequence[str]) -> None:
    """Handle :data:`HANDLED` until the command has loaded (module docstring)."""
    command = _command(argv)
    wants_json = "--json" in argv

    def early(signum: int, frame: FrameType | None) -> None:
        if _done:
            return
        name = signal.Signals(signum).name
        if command == "restore":
            reason = f"interrupted ({name}) before the restore began; nothing was changed"
            if wants_json:
                view = refusal_view("cancelled", reason, **_restore_facts(argv))
                _write(1, json_text(view) + "\n")
            _write(2, f"error: {reason}\n")
            os._exit(76)
        what = one_line(command or "the command")
        _write(2, f"error: interrupted ({name}) before {what} began; nothing was done\n")
        os._exit(128 + signum)

    for sig in HANDLED:
        signal.signal(sig, early)


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    install_early_handlers(args)
    from accession.admin.cli import main as cli_main  # the slow part

    return cli_main(args)


if __name__ == "__main__":
    raise SystemExit(main())
