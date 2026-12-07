"""``accession-admin qr``: the terminal QR code the installer prints for the setup link."""

from __future__ import annotations

import io
import os

import pytest
import segno

from accession.admin import cli
from accession.admin.commands import qr

LINK = "http://192.168.1.20:8080/setup#code=ABCD-EFGH-JKMN"
_DECODE = {" ": (False, False), "▀": (True, False), "▄": (False, True)}
_DECODE["█"] = (True, True)


def _matrix(lines: list[str], *, invert: bool = False) -> list[list[bool]]:
    """Turn half-block lines back into module rows (True = dark)."""
    rows: list[list[bool]] = []
    for line in lines:
        line = line.removeprefix("\x1b[30;107m").removesuffix("\x1b[0m")
        pairs = [_DECODE[ch] for ch in line]
        rows.append([top != invert for top, _ in pairs])
        rows.append([bottom != invert for _, bottom in pairs])
    return rows


def _expected(border: int) -> list[list[bool]]:
    code = segno.make(LINK, error="m", micro=False)
    return [[bool(m) for m in row] for row in code.matrix_iter(scale=1, border=border)]


@pytest.mark.parametrize("border", [1, 2, 4])
def test_half_blocks_encode_exactly_the_segno_matrix_with_its_quiet_zone(border: int) -> None:
    expected = _expected(border)
    got = _matrix(qr.render(LINK, color=False, border=border))
    assert got[: len(expected)] == expected
    # An odd module count is padded with one light row; nothing else is added.
    assert all(not cell for row in got[len(expected) :] for cell in row)
    assert len(got) - len(expected) in (0, 1)
    # The quiet zone is light on every side.
    assert not any(expected[0]) and not any(row[0] or row[-1] for row in expected)


def test_colour_mode_draws_black_on_white_and_resets_every_line() -> None:
    lines = qr.render(LINK, color=True)
    assert all(line.startswith("\x1b[30;107m") and line.endswith("\x1b[0m") for line in lines)
    assert _matrix(lines)[: len(_expected(2))] == _expected(2)


def test_invert_draws_for_a_dark_background() -> None:
    lines = qr.render(LINK, color=False, invert=True)
    assert _matrix(lines, invert=True)[: len(_expected(2))] == _expected(2)
    assert lines[0].strip("█") == "", "the quiet zone is drawn as light blocks"


def test_the_command_needs_no_settings_and_no_database(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def boom() -> None:
        raise AssertionError("qr must not load settings")

    monkeypatch.setattr(cli, "load_settings", boom)
    assert cli.main(["qr", LINK, "--color", "never"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert _matrix(out)[: len(_expected(2))] == _expected(2)


def test_auto_colour_follows_the_terminal() -> None:
    args = cli.build_parser().parse_args(["qr", LINK])
    plain = io.StringIO()
    assert qr.run(args, None, out=plain) == 0
    assert "\x1b[" not in plain.getvalue()

    class Tty(io.StringIO):
        def isatty(self) -> bool:
            return True

    tty = Tty()
    assert qr.run(args, None, out=tty) == 0
    assert "\x1b[30;107m" in tty.getvalue()


def test_a_dash_reads_the_text_from_stdin(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The setup link holds a one-time code: the installer pipes it in, so it is never in the
    # process's arguments (which `ps` shows to every user).
    monkeypatch.setattr("sys.stdin", io.StringIO(LINK + "\n"))
    assert cli.main(["qr", "--color", "never", "-"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert _matrix(out)[: len(_expected(2))] == _expected(2)

    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert cli.main(["qr", "-", "--color", "never"]) == 2
    monkeypatch.setattr("sys.stdin", io.StringIO("x" * (qr.MAX_TEXT + 5)))
    assert cli.main(["qr", "-", "--color", "never"]) == 2
    assert "1 to" in capsys.readouterr().err


def test_empty_or_oversized_text_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["qr", "", "--color", "never"]) == 2
    assert cli.main(["qr", "x" * (qr.MAX_TEXT + 1), "--color", "never"]) == 2
    assert "1 to" in capsys.readouterr().err


def test_the_module_is_registered() -> None:
    assert "accession.admin.commands.qr" in cli.COMMAND_MODULES
    assert os.path.basename(qr.__file__) == "qr.py"
