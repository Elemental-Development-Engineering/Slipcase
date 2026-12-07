"""What ``accession-admin`` writes for machines: one JSON layout, and one line per message.

The installer's helper is POSIX ``sh`` and reads ``--json`` answers with ``sed`` and ``awk``
(api-contract §15.4, "The `--json` layout"), so the layout is a contract:

* :func:`json_text` is ``json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False)``: one
  object; its keys sorted, one per line at two spaces (``  "key": value,``); a nested object's
  keys and a list's items one per line, two spaces deeper per level; ``[]`` and ``{}`` when empty.
  Strings are UTF-8, not ``\\u``-escaped, except what JSON must escape: ``"``, ``\\`` and every
  control character (a newline is ``\\n``), so **no string ever spans two lines** and every line
  starts with the indentation ``json.dumps`` wrote, never with a string's content. A lone
  surrogate (a file name that is not UTF-8) is written as its ``\\udcXX`` escape, so writing the
  answer can never fail. ``NaN`` and infinities are refused.
* :func:`one_line` makes every human message on stderr one line (``error: …``, log records), so a
  caller that reads stderr and stdout together (``2>&1``) never sees a message line that starts
  like a key line.

Every command whose ``--json`` the helper reads prints through :func:`emit_json`: ``restore``
(also ``--status`` and ``--verify-only``), ``restore-snapshot`` and ``backup`` (also
``--dry-run``, ``--keep [--op]``, ``--list-kept`` and ``--mark-kept``).
"""

from __future__ import annotations

import json
import logging
from typing import Any, Protocol

__all__ = ["OneLineFormatter", "emit_json", "json_text", "one_line", "refusal_view"]


class _Printer(Protocol):
    def print(self, *parts: object) -> None: ...


def json_text(value: Any) -> str:
    """``value`` in the pinned layout (module docstring); no trailing newline."""
    text = json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False)
    # Lone surrogates (os.fsdecode of a non-UTF-8 name) cannot be encoded as UTF-8: write them
    # as the \udcXX escapes JSON already has for them.
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


def emit_json(ctx: _Printer, value: Any) -> None:
    """Print ``value`` (one object) on stdout in the pinned layout."""
    ctx.print(json_text(value))


def refusal_view(code: str, reason: str, **extra: Any) -> dict[str, Any]:
    """The ``--json`` answer of a command refused before it changed anything (exit 76): at
    least ``result`` (``refused``), ``code``, ``reason`` and ``touched`` (``false``)."""
    return {"result": "refused", "code": code, "reason": reason, "touched": False, **extra}


def one_line(text: object) -> str:
    """``text`` on one line: line breaks become the two characters ``\\n``."""
    return (
        str(text)
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
        .replace("\r", "\\n")
        .encode("utf-8", "backslashreplace")
        .decode("utf-8")
    )


class OneLineFormatter(logging.Formatter):
    """A log record (with its traceback, if any) as one line."""

    def format(self, record: logging.LogRecord) -> str:
        return one_line(super().format(record))
