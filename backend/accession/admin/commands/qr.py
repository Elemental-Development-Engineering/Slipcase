"""``accession-admin qr TEXT``: print a scannable QR code in the terminal.

The installer and the ``accession`` helper (``install.sh``) call it to show the setup link as a
code a phone can scan. Two rows of modules share one text line, drawn with the Unicode
half-block characters, inside a quiet zone.

Colours: by default (``--color auto``) the code is drawn black on white with ANSI colour codes
when standard output is a terminal, so it scans on dark and light themes alike. ``--color
always`` forces that (``docker compose exec -T`` has no terminal, so the installer passes it when
its own output is one); ``--color never`` prints plain characters for a light background, and
``--invert`` swaps them for a dark one. Needs no database and no settings.

``qr -`` reads the text from standard input instead (its first line, at most ``MAX_TEXT``
characters). The installer pipes the setup link in that way: the link holds the one-time setup
code, and a process's arguments are visible to every user of the computer.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Iterable
from typing import Any

import segno

__all__ = ["MAX_TEXT", "register", "render", "run"]

#: A setup link is about 60 characters; this is far above any address the helper prints.
MAX_TEXT = 1024

_BLOCKS = {
    (False, False): " ",
    (True, False): "▀",  # upper half block
    (False, True): "▄",  # lower half block
    (True, True): "█",  # full block
}
_BLACK_ON_WHITE = "\x1b[30;107m"
_RESET = "\x1b[0m"


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser(
        "qr",
        help="print TEXT (for example a setup link) as a QR code in the terminal",
        description="Print TEXT as a QR code drawn with Unicode half blocks.",
    )
    parser.add_argument(
        "text", help="the text to encode, usually a URL; - reads it from standard input"
    )
    parser.add_argument(
        "--color",
        choices=("auto", "always", "never"),
        default="auto",
        help="draw black on white with ANSI colours (auto: when stdout is a terminal)",
    )
    parser.add_argument(
        "--invert",
        action="store_true",
        help="with --color never: draw for a dark terminal background",
    )
    parser.add_argument(
        "--border",
        type=int,
        default=2,
        choices=range(1, 5),
        metavar="{1..4}",
        help="quiet zone in modules (default 2)",
    )
    parser.set_defaults(handler=run, needs_settings=False)


def _rows(text: str, border: int) -> list[list[bool]]:
    code = segno.make(text, error="m", micro=False)
    return [[bool(m) for m in row] for row in code.matrix_iter(scale=1, border=border)]


def render(text: str, *, color: bool, invert: bool = False, border: int = 2) -> list[str]:
    """The QR code as text lines. ``True`` cells are dark modules."""
    rows = _rows(text, border)
    if len(rows) % 2:
        rows.append([False] * len(rows[0]))  # light padding row below the quiet zone
    flip = invert and not color
    lines: list[str] = []
    for top, bottom in zip(rows[0::2], rows[1::2], strict=True):
        cells: Iterable[tuple[bool, bool]] = zip(top, bottom, strict=True)
        line = "".join(_BLOCKS[(t != flip, b != flip)] for t, b in cells)
        lines.append(f"{_BLACK_ON_WHITE}{line}{_RESET}" if color else line)
    return lines


def run(args: argparse.Namespace, _ctx: object = None, out: Any = None) -> int:
    stream = out if out is not None else sys.stdout
    text: str = args.text
    if text == "-":
        text = sys.stdin.readline(MAX_TEXT + 2).rstrip("\r\n")
    if not text or len(text) > MAX_TEXT:
        print(f"error: the text must be 1 to {MAX_TEXT} characters", file=sys.stderr)
        return 2
    color = args.color == "always" or (args.color == "auto" and stream.isatty())
    for line in render(text, color=color, invert=args.invert, border=args.border):
        print(line, file=stream)
    return 0
