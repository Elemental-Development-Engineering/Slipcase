"""M1 review round 1: R1-05 (token validation/scrubbing), R1-06 (--api-url), R1-22 (ui_url)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from accessionctl import cli
from accessionctl.client import AccessionClient, ApiError

TOKEN = "acc_abcdefghijkl_" + "S" * 43
SECRET = "S" * 43
URL = "https://catalog.example.lan"
ENV = {"ACCESSION_URL": URL, "ACCESSION_TOKEN": TOKEN}
WORK_ID = "5c1d0000-0000-4000-8000-000000000001"


def respond(status: int, body: Any) -> httpx.MockTransport:
    return httpx.MockTransport(lambda _r: httpx.Response(status, json=body))


class Rec:
    def __init__(self, status: int, body: Any) -> None:
        self.requests: list[httpx.Request] = []
        self.status, self.body = status, body
        self.transport = httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status, json=self.body)


def invoke(rec: Rec, *argv: str, env: dict[str, str] | None = None) -> int:
    return cli.main(list(argv), env=ENV if env is None else env, transport=rec.transport)


# ---------- R1-05 ----------

BAD_TOKENS = {
    "inner_newline_comment": TOKEN + "\n# note",
    "non_ascii": "acc_abcdefghijkl_" + "é" * 43,
    "space_inside": TOKEN[:20] + " " + TOKEN[21:],
    "tab_inside": TOKEN[:20] + "\t" + TOKEN[21:],
    "short": "acc_abcdefghijkl_short",
    "uppercase_public": "acc_ABCDEFGHIJKL_" + SECRET,
    "no_prefix": "abcdefghijkl_" + SECRET,
    "trailing_junk": TOKEN + "x",
}
LEAK_PARTS = ("S" * 10, "é", "abcdefghijkl", "ABCDEFGHIJKL", "short")


@pytest.mark.parametrize("name", list(BAD_TOKENS))
def test_malformed_env_token_is_exit_3_and_never_echoed(
    name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    rec = Rec(200, {})
    env = {"ACCESSION_URL": URL, "ACCESSION_TOKEN": BAD_TOKENS[name]}
    assert invoke(rec, "auth", "check", env=env) == 3
    cap = capsys.readouterr()
    assert rec.requests == []
    assert "ACCESSION_TOKEN" in cap.err
    assert "acc_<12" in cap.err
    for part in LEAK_PARTS:
        assert part not in cap.err + cap.out


@pytest.mark.parametrize("name", list(BAD_TOKENS))
def test_malformed_token_file_is_exit_3_and_never_echoed(
    name: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tf = tmp_path / "tok"
    tf.write_text(BAD_TOKENS[name] + "\n", encoding="utf-8")
    tf.chmod(0o600)
    rec = Rec(200, {})
    assert invoke(rec, "auth", "check", "--token-file", str(tf), env={"ACCESSION_URL": URL}) == 3
    cap = capsys.readouterr()
    assert rec.requests == []
    assert "token file" in cap.err or "--token-file" in cap.err
    for part in LEAK_PARTS:
        assert part not in cap.err + cap.out


def test_reviewer_repro_token_file_with_comment_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tf = tmp_path / "tok"
    tf.write_text(TOKEN + "\n# note\n")
    tf.chmod(0o600)
    rec = Rec(200, {})
    assert invoke(rec, "auth", "check", "--token-file", str(tf), env={"ACCESSION_URL": URL}) == 3
    cap = capsys.readouterr()
    assert "exactly one token line" in cap.err
    assert SECRET not in cap.err + cap.out
    assert rec.requests == []


def test_token_file_tolerates_surrounding_blank_lines(tmp_path: Path) -> None:
    tf = tmp_path / "tok"
    tf.write_text(f"\n  {TOKEN}  \r\n\n")
    tf.chmod(0o600)
    rec = Rec(200, {"actor": {}})
    assert invoke(rec, "auth", "check", "--token-file", str(tf), env={"ACCESSION_URL": URL}) == 0
    assert rec.requests[0].headers["Authorization"] == f"Bearer {TOKEN}"


def test_empty_token_file_is_exit_3(tmp_path: Path) -> None:
    tf = tmp_path / "tok"
    tf.write_text("\n")
    assert invoke(Rec(200, {}), "auth", "check", "--token-file", str(tf)) == 3


def test_scrub_covers_repr_bytes_and_secret_part_forms() -> None:
    odd = "acc_abcdefghijkl_" + "ab\nc" + "é" * 4 + "Z" * 35  # invalid token: defence in depth
    secret = odd.rsplit("_", 1)[-1]
    forms = [
        odd,
        repr(odd),
        repr(odd.encode()),
        odd.encode("unicode_escape").decode(),
        json.dumps(odd),
        secret,
        repr(secret),
    ]
    with AccessionClient(URL, odd) as client:
        for form in forms:
            scrubbed = client._scrub(f"Illegal header value {form} end")
            assert "Z" * 10 not in scrubbed
            assert "acc_abcdefghijkl" not in scrubbed


def test_illegal_header_value_error_text_is_scrubbed() -> None:
    """Library-level repro: h11 echoes the repr-escaped header value in its error."""
    bad = TOKEN + "\n# note"

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.LocalProtocolError(f"Illegal header value {request.headers['Authorization']!r}")

    client = AccessionClient(URL, bad, transport=httpx.MockTransport(boom))
    with client, pytest.raises(ApiError) as info:
        client.request("GET", "/api/v1/auth/me")
    assert info.value.__cause__ is None
    assert SECRET not in info.value.message
    assert TOKEN not in info.value.message


def test_non_ascii_token_never_reaches_a_traceback() -> None:
    token = "acc_abcdefghijkl_" + "é" * 43
    client = AccessionClient(URL, token, transport=respond(200, {}))
    with client, pytest.raises(ApiError) as info:
        client.request("GET", "/x")
    assert info.value.code == "CLIENT_TRANSPORT_ERROR"
    assert "é" not in info.value.message


# ---------- R1-06 ----------


@pytest.mark.parametrize("flag", ["--api-url", "--url"])
def test_api_url_flag_and_url_alias(flag: str) -> None:
    rec = Rec(200, {"actor": {}})
    assert invoke(rec, "auth", "check", flag, "https://other.example") == 0
    assert rec.requests[0].url.host == "other.example"


def test_help_mentions_api_url(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["auth", "check", "--help"])
    out = capsys.readouterr().out
    assert "--api-url" in out
    assert "--url" in out


def test_missing_url_message_names_api_url(capsys: pytest.CaptureFixture[str]) -> None:
    assert invoke(Rec(200, {}), "auth", "check", env={"ACCESSION_TOKEN": TOKEN}) == 2
    assert "--api-url" in capsys.readouterr().err


# ---------- R1-22 ----------

_ENTRY = {
    "work": {"mode": "existing", "work_id": WORK_ID},
    "release": {"mode": "existing", "release_id": "a41e0000-0000-4000-8000-000000000001"},
    "holding": {"ownership_kind": "PHYSICAL", "status": "OWNED"},
}
_RESULT = {
    "work": {"id": WORK_ID, "ui_url": "/works/x"},
    "release": {"id": "r", "ui_url": "/releases/a"},
    "holding": {"id": "h", "ui_url": "/holdings/1"},
    "created": {"work": False, "release": False, "holding": True},
}


def test_relative_ui_url_resolved_in_human_output_raw_in_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    f = tmp_path / "e.json"
    f.write_text(json.dumps(_ENTRY))
    rec = Rec(201, _RESULT)
    assert (
        invoke(rec, "catalog", "add", "--file", str(f), "--api-url", "http://h.example:8080/") == 0
    )
    out = capsys.readouterr().out
    assert "http://h.example:8080/works/x" in out
    assert "http://h.example:8080/releases/a" in out
    assert "http://h.example:8080/holdings/1" in out

    assert invoke(rec, "catalog", "add", "--file", str(f), "--json") == 0
    raw = json.loads(capsys.readouterr().out)
    assert raw["work"]["ui_url"] == "/works/x"


@pytest.mark.parametrize(
    ("ui_url", "shown"),
    [("/works/1", f"{URL}/works/1"), ("https://x/w/1", "https://x/w/1")],
)
def test_work_show_ui_url(ui_url: str, shown: str, capsys: pytest.CaptureFixture[str]) -> None:
    rec = Rec(200, {"id": WORK_ID, "title": "T", "ui_url": ui_url, "releases": []})
    assert invoke(rec, "work", "show", WORK_ID) == 0
    assert f"url:      {shown}" in capsys.readouterr().out


def test_secret_part_with_underscores_is_fully_scrubbed() -> None:
    """R2-01: the 43-char secret is base64url and may contain "_"."""
    from accessionctl.client import AccessionClient

    secret = "AbCdEfGhIjKlMnOpQrStUvWx_yz0123456789_abcde"
    assert len(secret) == 43
    token = f"acc_abcdefghijkl_{secret}"
    client = AccessionClient("http://127.0.0.1:1", token)
    scrubbed = client._scrub(f"secret only: {secret}; full {token}")
    assert secret not in scrubbed and "_abcde" not in scrubbed
    assert "yz0123456789" not in scrubbed
