from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from slipcasectl import cli
from slipcasectl.client import ApiError, SlipcaseClient

SECRET = "S" * 43
TOKEN = "slp_abcdefghijkl_" + SECRET
URL = "https://catalog.example.lan"
ENV = {"SLIPCASE_URL": URL, "SLIPCASE_TOKEN": TOKEN}

WORK_ID = "5c1d0000-0000-4000-8000-000000000001"
ENTRY = {
    "work": {"mode": "existing", "work_id": WORK_ID},
    "release": {"mode": "existing", "release_id": "a41e0000-0000-4000-8000-000000000001"},
    "holding": {"ownership_kind": "PHYSICAL", "status": "OWNED"},
}
ENTRY_RESULT: dict[str, Any] = {
    "work": {
        "id": WORK_ID,
        "type": "BOOK",
        "title": "The Lantern Keeper",
        "metadata_state": "PROVISIONAL",
        "revision": 1,
        "ui_url": "/works/x",
    },
    "release": {
        "id": "a41e",
        "label": "Paperback",
        "metadata_state": "PROVISIONAL",
        "revision": 1,
        "ui_url": "/releases/a",
    },
    "holding": {
        "id": "1f0b",
        "ownership_kind": "PHYSICAL",
        "status": "OWNED",
        "revision": 1,
        "ui_url": "/holdings/1",
    },
    "created": {"work": False, "release": False, "holding": True},
    "warnings": [{"code": "ALREADY_OWNED", "message": "Already 1 owned.", "details": {"count": 1}}],
}

Handler = Callable[[httpx.Request], httpx.Response]


def error_body(code: str, message: str = "boom", **extra: Any) -> dict[str, Any]:
    # The real envelope always carries details ({} by default), hint (nullable) and request_id.
    error: dict[str, Any] = {
        "code": code,
        "message": message,
        "details": {},
        "hint": None,
        "request_id": "req_42",
    }
    return {"error": {**error, **extra}}


class Recorder:
    def __init__(self, handler: Handler) -> None:
        self.requests: list[httpx.Request] = []
        self._handler = handler
        self.transport = httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._handler(request)


def respond(status: int, body: Any, headers: dict[str, str] | None = None) -> Recorder:
    return Recorder(lambda _r: httpx.Response(status, json=body, headers=headers))


def invoke(
    rec: Recorder,
    *argv: str,
    env: dict[str, str] | None = None,
) -> int:
    return cli.main(list(argv), env=ENV if env is None else env, transport=rec.transport)


# ---------- happy paths ----------


def test_auth_check_human_and_request(capsys: pytest.CaptureFixture[str]) -> None:
    body = {
        "actor": {"kind": "agent", "id": "c2d0", "label": "agent:malcador"},
        "agent": {
            "name": "malcador",
            "sponsor": {"id": "1", "username": "ada"},
            "expires_at": None,
            "default_person_id": "7",
        },
        "user": None,
        "csrf_token": None,
        "effective_scopes": ["catalog:read", "proposals:write"],
        "profiles": [{"person_id": "7", "display_name": "Ada", "permission": "view"}],
    }
    rec = respond(200, body)
    assert invoke(rec, "auth", "check") == 0
    out = capsys.readouterr().out
    assert "agent:malcador" in out
    assert "sponsor: ada" in out
    assert "catalog:read, proposals:write" in out
    req = rec.requests[0]
    assert (req.method, req.url.path) == ("GET", "/api/v1/auth/me")
    assert req.headers["Authorization"] == f"Bearer {TOKEN}"


def test_search_request_shape_and_human(capsys: pytest.CaptureFixture[str]) -> None:
    body = {
        "items": [
            {
                "id": WORK_ID,
                "type": "BOOK",
                "title": "The Lantern Keeper",
                "sort_title": "Lantern Keeper, The",
                "original_year": 1993,
                "metadata_state": "VERIFIED",
                "revision": 1,
                "release_count": 2,
                "owned_holding_count": 3,
                "ui_url": "/works/x",
            }
        ],
        "total": 1,
        "limit": 20,
        "offset": 0,
    }
    rec = respond(200, body)
    assert invoke(rec, "search", "lantern keeper", "--type", "book,film", "--limit", "20") == 0
    params = dict(rec.requests[0].url.params)
    assert params == {"q": "lantern keeper", "type": "BOOK,FILM", "limit": "20"}
    out = capsys.readouterr().out
    assert "The Lantern Keeper (1993)" in out
    assert "1 of 1 results" in out


def test_work_show(capsys: pytest.CaptureFixture[str]) -> None:
    body = {
        "id": WORK_ID,
        "type": "BOOK",
        "title": "The Lantern Keeper",
        "original_year": 1993,
        "sort_title": None,
        "description": None,
        "primary_language": None,
        "metadata_state": "VERIFIED",
        "revision": 2,
        "created_at": "2026-11-07T00:00:00.000Z",
        "updated_at": "2026-11-07T00:00:00.000Z",
        "created_by": "agent:malcador",
        "modified_by": "agent:malcador",
        "owned_holding_count": 2,
        "ui_url": "https://x/works/1",
        "releases": [
            {
                "id": "a41e",
                "label": "Paperback",
                "display_name": None,
                "edition_name": "Paperback",
                "release_year": 1994,
                "metadata_state": "VERIFIED",
                "owned_holding_count": 2,
                "revision": 1,
            }
        ],
    }
    rec = respond(200, body)
    assert invoke(rec, "work", "show", WORK_ID) == 0
    assert rec.requests[0].url.path == f"/api/v1/works/{WORK_ID}"
    out = capsys.readouterr().out
    assert "release a41e  Paperback  owned=2" in out


def test_relative_ui_url_resolved_in_human_output_raw_in_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    f = tmp_path / "e.json"
    f.write_text(json.dumps(ENTRY))
    rec = respond(201, ENTRY_RESULT)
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
    rec = respond(200, {"id": WORK_ID, "title": "T", "ui_url": ui_url, "releases": []})
    assert invoke(rec, "work", "show", WORK_ID) == 0
    assert f"url:      {shown}" in capsys.readouterr().out


def test_work_id_is_path_escaped() -> None:
    rec = respond(404, error_body("NOT_FOUND"))
    invoke(rec, "work", "show", "../../admin")
    assert rec.requests[0].url.raw_path.decode() == "/api/v1/works/..%2F..%2Fadmin"


def test_catalog_add_real(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    f = tmp_path / "entry.json"
    f.write_text(json.dumps(ENTRY))
    rec = respond(201, ENTRY_RESULT)
    assert invoke(rec, "catalog", "add", "--file", str(f), "--idempotency-key", "k-1") == 0
    req = rec.requests[0]
    assert (req.method, req.url.path) == ("POST", "/api/v1/catalog-entries")
    assert "dry_run" not in req.url.params
    assert req.headers["Idempotency-Key"] == "k-1"
    assert json.loads(req.content) == ENTRY
    cap = capsys.readouterr()
    assert "Catalog entry added." in cap.out
    assert "warning ALREADY_OWNED" in cap.out
    assert "idempotency-key: k-1" in cap.err


def test_catalog_add_from_stdin(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import io

    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(ENTRY)))
    rec = respond(201, ENTRY_RESULT)
    assert invoke(rec, "catalog", "add", "--file", "-") == 0
    assert json.loads(rec.requests[0].content) == ENTRY
    capsys.readouterr()


# ---------- idempotency and dry run ----------


def test_generated_idempotency_key_is_uuid_printed_and_sent(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    f = tmp_path / "e.json"
    f.write_text(json.dumps(ENTRY))
    rec = respond(201, ENTRY_RESULT)
    assert invoke(rec, "catalog", "add", "--file", str(f), "--json") == 0
    key = rec.requests[0].headers["Idempotency-Key"]
    assert re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[0-9a-f]{4}-[0-9a-f]{12}", key)
    cap = capsys.readouterr()
    assert f"idempotency-key: {key}" in cap.err
    assert key not in cap.out  # --json stdout is the API body only


def test_key_reuse_across_dry_run_and_real(tmp_path: Path) -> None:
    f = tmp_path / "e.json"
    f.write_text(json.dumps(ENTRY))
    rec = respond(200, {**ENTRY_RESULT, "dry_run": True, "requires_review": False, "review": None})
    assert (
        invoke(rec, "catalog", "add", "--file", str(f), "--dry-run", "--idempotency-key", "K") == 0
    )
    rec2 = respond(201, ENTRY_RESULT)
    assert invoke(rec2, "catalog", "add", "--file", str(f), "--idempotency-key", "K") == 0
    assert rec.requests[0].headers["Idempotency-Key"] == "K"
    assert rec2.requests[0].headers["Idempotency-Key"] == "K"
    assert rec.requests[0].content == rec2.requests[0].content


def test_dry_run_request_shape_and_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    f = tmp_path / "e.json"
    f.write_text(json.dumps(ENTRY))
    rec = respond(200, {**ENTRY_RESULT, "dry_run": True, "requires_review": False, "review": None})
    assert invoke(rec, "catalog", "add", "--file", str(f), "--dry-run") == 0
    req = rec.requests[0]
    assert dict(req.url.params) == {"dry_run": "true"}
    out = capsys.readouterr().out
    assert "DRY RUN: nothing was written." in out
    assert "would create" in out


def test_dry_run_requires_review_is_reported_with_exit_zero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    f = tmp_path / "e.json"
    f.write_text(json.dumps(ENTRY))
    body = {
        **ENTRY_RESULT,
        "dry_run": True,
        "requires_review": True,
        "review": {"reasons": ["UNVERIFIED_RELEASE_MAPPING"], "proposal": {}},
    }
    assert invoke(respond(200, body), "catalog", "add", "--file", str(f), "--dry-run") == 0
    assert "requires review: UNVERIFIED_RELEASE_MAPPING" in capsys.readouterr().out


def test_replayed_result_noted(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    f = tmp_path / "e.json"
    f.write_text(json.dumps(ENTRY))
    rec = respond(201, ENTRY_RESULT, {"Idempotent-Replayed": "true"})
    assert invoke(rec, "catalog", "add", "--file", str(f)) == 0
    assert "replayed stored result" in capsys.readouterr().out


def test_invalid_idempotency_key_is_usage_error(tmp_path: Path) -> None:
    f = tmp_path / "e.json"
    f.write_text(json.dumps(ENTRY))
    rec = respond(201, ENTRY_RESULT)
    assert invoke(rec, "catalog", "add", "--file", str(f), "--idempotency-key", "has space") == 2
    assert rec.requests == []


# ---------- --json stability ----------


def test_json_output_is_stable_and_equals_api_body(capsys: pytest.CaptureFixture[str]) -> None:
    body = {"z": 1, "actor": {"label": "agent:m", "kind": "agent", "id": "1"}, "a": [3, 1]}
    outs = []
    for _ in range(2):
        assert invoke(respond(200, body), "auth", "check", "--json") == 0
        outs.append(capsys.readouterr().out)
    assert outs[0] == outs[1]
    assert json.loads(outs[0]) == body
    assert outs[0].index('"a"') < outs[0].index('"z"')  # sorted keys


def test_json_output_preserves_unicode(capsys: pytest.CaptureFixture[str]) -> None:
    body = {"items": [{"title": "Amélie"}], "total": 1, "limit": 50, "offset": 0}
    assert invoke(respond(200, body), "search", "x", "--json") == 0
    assert "Amélie" in capsys.readouterr().out


# ---------- errors and exit codes ----------


@pytest.mark.parametrize(
    ("status", "code", "expected"),
    [
        (401, "UNAUTHENTICATED", 3),
        (403, "INSUFFICIENT_SCOPE", 3),
        (404, "NOT_FOUND", 4),
        (409, "REVISION_CONFLICT", 5),
        (428, "PRECONDITION_REQUIRED", 5),
        (400, "INVALID_IDENTIFIER", 6),
        (422, "VALIDATION_FAILED", 6),
        (403, "REVIEW_REQUIRED", 7),
        (500, "INTERNAL_ERROR", 8),
        (503, "SCHEMA_NOT_READY", 8),
        (429, "RATE_LIMITED", 9),
        (413, "REQUEST_TOO_LARGE", 1),
    ],
)
def test_error_status_to_exit_code(
    status: int, code: str, expected: int, capsys: pytest.CaptureFixture[str]
) -> None:
    rec = respond(status, error_body(code, "it broke", hint="try again"))
    assert invoke(rec, "auth", "check") == expected
    cap = capsys.readouterr()
    assert cap.out == ""
    assert f"error {code}: it broke" in cap.err
    assert "request id: req_42" in cap.err
    assert "hint: try again" in cap.err


def test_error_json_goes_to_stderr_as_contract_body(capsys: pytest.CaptureFixture[str]) -> None:
    body = error_body("NOT_FOUND", "no such work")
    assert invoke(respond(404, body), "work", "show", WORK_ID, "--json") == 4
    cap = capsys.readouterr()
    assert cap.out == ""
    assert json.loads(cap.err) == body


def test_review_required_shows_reasons_and_json_has_proposal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    f = tmp_path / "e.json"
    f.write_text(json.dumps(ENTRY))
    body = error_body(
        "REVIEW_REQUIRED",
        "This change needs human review.",
        details={"reasons": ["COVERAGE_CLAIM"], "proposal": {"operations": []}},
    )
    assert invoke(respond(403, body), "catalog", "add", "--file", str(f)) == 7
    assert "review reasons: COVERAGE_CLAIM" in capsys.readouterr().err
    assert invoke(respond(403, body), "catalog", "add", "--file", str(f), "--json") == 7
    assert json.loads(capsys.readouterr().err.splitlines()[-1])["error"]["details"]["proposal"] == {
        "operations": []
    }


@pytest.mark.parametrize("reason", ["revoked", "invalid"])
def test_bearer_401_shows_reason(reason: str, capsys: pytest.CaptureFixture[str]) -> None:
    body = error_body(
        "UNAUTHENTICATED",
        "This token is no longer usable.",
        details={"reason": reason},
        hint="Ask an administrator for a new token.",
    )
    rec = respond(401, body, {"WWW-Authenticate": "Bearer"})
    assert invoke(rec, "auth", "check") == 3
    report = capsys.readouterr()
    assert f"reason: {reason}" in report.err
    assert TOKEN not in report.out + report.err


def test_insufficient_scope_shows_required_scope(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    f = tmp_path / "e.json"
    f.write_text(json.dumps(ENTRY))
    body = error_body(
        "INSUFFICIENT_SCOPE",
        "This action requires the catalog:write capability.",
        details={"required_scope": "catalog:write", "effective_scopes": ["catalog:read"]},
    )
    assert invoke(respond(403, body), "catalog", "add", "--file", str(f)) == 3
    assert "required scope: catalog:write" in capsys.readouterr().err


def test_unknown_search_type_is_validation_error(capsys: pytest.CaptureFixture[str]) -> None:
    body = error_body(
        "VALIDATION_FAILED",
        details={
            "errors": [
                {"loc": ["query", "type"], "code": "invalid_type", "message": "Unknown work type."}
            ]
        },
    )
    rec = respond(422, body)
    assert invoke(rec, "search", "x", "--type", "movie") == 6
    assert rec.requests[0].url.params["type"] == "MOVIE"
    assert "invalid_type" in capsys.readouterr().err


def test_validation_errors_are_listed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    f = tmp_path / "e.json"
    f.write_text(json.dumps(ENTRY))
    body = error_body(
        "VALIDATION_FAILED",
        "The request is not valid.",
        details={
            "errors": [{"loc": ["body", "work", "title"], "code": "missing", "message": "Required"}]
        },
    )
    assert invoke(respond(422, body), "catalog", "add", "--file", str(f)) == 6
    assert "body.work.title: Required (missing)" in capsys.readouterr().err


def test_idempotency_mismatch_is_conflict(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    f = tmp_path / "e.json"
    f.write_text(json.dumps(ENTRY))
    rec = respond(409, error_body("IDEMPOTENCY_MISMATCH", "key reused"))
    assert invoke(rec, "catalog", "add", "--file", str(f)) == 5
    assert "IDEMPOTENCY_MISMATCH" in capsys.readouterr().err


def test_rate_limit_shows_retry_after(capsys: pytest.CaptureFixture[str]) -> None:
    rec = respond(429, error_body("RATE_LIMITED"), {"Retry-After": "12"})
    assert invoke(rec, "auth", "check") == 9
    assert "retry after: 12s" in capsys.readouterr().err


def test_non_contract_error_body(capsys: pytest.CaptureFixture[str]) -> None:
    rec = Recorder(lambda _r: httpx.Response(502, text="<html>bad gateway</html>"))
    assert invoke(rec, "auth", "check") == 8
    assert "error HTTP_502" in capsys.readouterr().err


def test_unreachable_server_is_exit_8_without_token(capsys: pytest.CaptureFixture[str]) -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"refused for {request.headers['Authorization']}")

    assert invoke(Recorder(boom), "auth", "check") == 8
    err = capsys.readouterr().err
    assert "CLIENT_TRANSPORT_ERROR" in err
    assert TOKEN not in err


def test_success_with_non_json_body_is_exit_1(capsys: pytest.CaptureFixture[str]) -> None:
    rec = Recorder(lambda _r: httpx.Response(200, text="hello"))
    assert invoke(rec, "auth", "check") == 1
    assert "CLIENT_INVALID_RESPONSE" in capsys.readouterr().err


def test_redirect_is_not_followed(capsys: pytest.CaptureFixture[str]) -> None:
    rec = Recorder(lambda _r: httpx.Response(302, headers={"Location": "https://evil.example/"}))
    assert invoke(rec, "auth", "check") == 1
    assert len(rec.requests) == 1
    capsys.readouterr()


def test_control_characters_in_server_text_are_neutralised(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rec = respond(404, error_body("NOT_FOUND", "bad \x1b[31mred\x1b[0m"))
    invoke(rec, "auth", "check")
    assert "\x1b" not in capsys.readouterr().err


# ---------- usage and config ----------


def test_missing_url_is_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    rec = respond(200, {})
    assert invoke(rec, "auth", "check", env={"SLIPCASE_TOKEN": TOKEN}) == 2
    out = capsys.readouterr().err
    assert "--api-url" in out and "SLIPCASE_URL" in out
    assert rec.requests == []


def test_missing_token_is_auth_error(capsys: pytest.CaptureFixture[str]) -> None:
    rec = respond(200, {})
    assert invoke(rec, "auth", "check", env={"SLIPCASE_URL": URL}) == 3
    assert "SLIPCASE_TOKEN" in capsys.readouterr().err
    assert rec.requests == []


@pytest.mark.parametrize("flag", ["--api-url", "--url"])
def test_url_flag_overrides_env(flag: str) -> None:
    rec = respond(200, {"actor": {}})
    assert invoke(rec, "auth", "check", flag, "https://other.example") == 0
    assert rec.requests[0].url.host == "other.example"


def test_help_mentions_api_url(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["auth", "check", "--help"])
    out = capsys.readouterr().out
    assert "--api-url" in out
    assert "--url" in out


def test_url_with_credentials_rejected(capsys: pytest.CaptureFixture[str]) -> None:
    rec = respond(200, {})
    assert invoke(rec, "auth", "check", "--url", "https://u:p@host.example") == 2
    assert "credentials" in capsys.readouterr().err


def test_token_file(tmp_path: Path) -> None:
    tf = tmp_path / "tok"
    tf.write_text(TOKEN + "\n")
    tf.chmod(0o600)
    rec = respond(200, {"actor": {}})
    assert invoke(rec, "auth", "check", "--token-file", str(tf), env={"SLIPCASE_URL": URL}) == 0
    assert rec.requests[0].headers["Authorization"] == f"Bearer {TOKEN}"


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_token_file_world_readable_warns_without_leaking(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tf = tmp_path / "tok"
    tf.write_text(TOKEN)
    tf.chmod(0o644)
    rec = respond(200, {"actor": {}})
    assert invoke(rec, "auth", "check", "--token-file", str(tf), env={"SLIPCASE_URL": URL}) == 0
    err = capsys.readouterr().err
    assert "accessible by other users" in err
    assert TOKEN not in err


def test_token_flag_value_is_not_accepted(capsys: pytest.CaptureFixture[str]) -> None:
    rec = respond(200, {})
    assert invoke(rec, "auth", "check", "--token", TOKEN) == 2
    assert TOKEN not in capsys.readouterr().out
    assert rec.requests == []


def test_bad_json_file_is_usage_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    f = tmp_path / "e.json"
    f.write_text("{nope")
    rec = respond(201, ENTRY_RESULT)
    assert invoke(rec, "catalog", "add", "--file", str(f)) == 2
    assert "not valid JSON" in capsys.readouterr().err
    assert rec.requests == []


def test_non_object_json_is_usage_error(tmp_path: Path) -> None:
    f = tmp_path / "e.json"
    f.write_text("[1]")
    assert invoke(respond(201, {}), "catalog", "add", "--file", str(f)) == 2


def test_missing_file_is_usage_error() -> None:
    assert invoke(respond(201, {}), "catalog", "add", "--file", "/nonexistent/x.json") == 2


def test_help_documents_exit_codes(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["catalog", "add", "--help"], env=ENV) == 0
    assert "review required" in capsys.readouterr().out
    assert cli.main([], env=ENV) == 2
    capsys.readouterr()


# ---------- plain-http warning ----------


@pytest.mark.parametrize(
    ("url", "warns"),
    [
        ("http://catalog.lan:8080", True),
        ("http://192.168.1.20", True),
        ("http://localhost:8080", False),
        ("http://127.0.0.1:8080", False),
        ("http://[::1]:8080", False),
        ("https://catalog.example.lan", False),
    ],
)
def test_plain_http_warning(url: str, warns: bool, capsys: pytest.CaptureFixture[str]) -> None:
    rec = respond(200, {"actor": {}})
    env = {"SLIPCASE_URL": url, "SLIPCASE_TOKEN": TOKEN}
    assert invoke(rec, "auth", "check", env=env) == 0  # warning only, request still sent
    err = capsys.readouterr().err
    assert ("plain http" in err) is warns
    assert len(rec.requests) == 1


# ---------- token never printed ----------


def test_verbose_redacts_authorization_and_token_never_appears(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    f = tmp_path / "e.json"
    f.write_text(json.dumps(ENTRY))
    rec = respond(201, ENTRY_RESULT, {"Set-Cookie": "slipcase_session=SECRETVAL"})
    assert invoke(rec, "catalog", "add", "--file", str(f), "--verbose", "--json") == 0
    cap = capsys.readouterr()
    assert "authorization: [redacted]" in cap.err.lower()
    assert "SECRETVAL" not in cap.err
    assert TOKEN not in cap.err + cap.out
    assert "S" * 43 not in cap.err + cap.out


def test_token_never_printed_on_errors(capsys: pytest.CaptureFixture[str]) -> None:
    rec = respond(401, error_body("UNAUTHENTICATED", f"bad credential {TOKEN}"))
    assert invoke(rec, "auth", "check", "--verbose") == 3
    cap = capsys.readouterr()
    assert TOKEN not in cap.err + cap.out


# ---------- token validation and redaction ----------


BAD_TOKENS = {
    "inner_newline_comment": TOKEN + "\n# note",
    "non_ascii": "slp_abcdefghijkl_" + "é" * 43,
    "space_inside": TOKEN[:20] + " " + TOKEN[21:],
    "tab_inside": TOKEN[:20] + "\t" + TOKEN[21:],
    "short": "slp_abcdefghijkl_short",
    "uppercase_public": "slp_ABCDEFGHIJKL_" + SECRET,
    "no_prefix": "abcdefghijkl_" + SECRET,
    "trailing_junk": TOKEN + "x",
}
LEAK_PARTS = ("S" * 10, "é", "abcdefghijkl", "ABCDEFGHIJKL", "short")


@pytest.mark.parametrize("name", list(BAD_TOKENS))
def test_malformed_env_token_is_exit_3_and_never_echoed(
    name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    rec = respond(200, {})
    env = {"SLIPCASE_URL": URL, "SLIPCASE_TOKEN": BAD_TOKENS[name]}
    assert invoke(rec, "auth", "check", env=env) == 3
    cap = capsys.readouterr()
    assert rec.requests == []
    assert "SLIPCASE_TOKEN" in cap.err
    assert "slp_<12" in cap.err
    for part in LEAK_PARTS:
        assert part not in cap.err + cap.out


@pytest.mark.parametrize("name", list(BAD_TOKENS))
def test_malformed_token_file_is_exit_3_and_never_echoed(
    name: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tf = tmp_path / "tok"
    tf.write_text(BAD_TOKENS[name] + "\n", encoding="utf-8")
    tf.chmod(0o600)
    rec = respond(200, {})
    assert invoke(rec, "auth", "check", "--token-file", str(tf), env={"SLIPCASE_URL": URL}) == 3
    cap = capsys.readouterr()
    assert rec.requests == []
    assert "token file" in cap.err or "--token-file" in cap.err
    for part in LEAK_PARTS:
        assert part not in cap.err + cap.out


def test_token_file_rejects_a_comment_line_without_echoing_the_token(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tf = tmp_path / "tok"
    tf.write_text(TOKEN + "\n# note\n")
    tf.chmod(0o600)
    rec = respond(200, {})
    assert invoke(rec, "auth", "check", "--token-file", str(tf), env={"SLIPCASE_URL": URL}) == 3
    cap = capsys.readouterr()
    assert "exactly one token line" in cap.err
    assert SECRET not in cap.err + cap.out
    assert rec.requests == []


def test_token_file_tolerates_surrounding_blank_lines(tmp_path: Path) -> None:
    tf = tmp_path / "tok"
    tf.write_text(f"\n  {TOKEN}  \r\n\n")
    tf.chmod(0o600)
    rec = respond(200, {"actor": {}})
    assert invoke(rec, "auth", "check", "--token-file", str(tf), env={"SLIPCASE_URL": URL}) == 0
    assert rec.requests[0].headers["Authorization"] == f"Bearer {TOKEN}"


def test_empty_token_file_is_exit_3(tmp_path: Path) -> None:
    tf = tmp_path / "tok"
    tf.write_text("\n")
    assert invoke(respond(200, {}), "auth", "check", "--token-file", str(tf)) == 3


def test_scrub_covers_repr_bytes_and_secret_part_forms() -> None:
    odd = "slp_abcdefghijkl_" + "ab\nc" + "é" * 4 + "Z" * 35  # invalid token: defence in depth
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
    with SlipcaseClient(URL, odd) as client:
        for form in forms:
            scrubbed = client._scrub(f"Illegal header value {form} end")
            assert "Z" * 10 not in scrubbed
            assert "slp_abcdefghijkl" not in scrubbed


def test_illegal_header_value_error_text_is_scrubbed() -> None:
    """Library-level repro: h11 echoes the repr-escaped header value in its error."""
    bad = TOKEN + "\n# note"

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.LocalProtocolError(f"Illegal header value {request.headers['Authorization']!r}")

    client = SlipcaseClient(URL, bad, transport=httpx.MockTransport(boom))
    with client, pytest.raises(ApiError) as info:
        client.request("GET", "/api/v1/auth/me")
    assert info.value.__cause__ is None
    assert SECRET not in info.value.message
    assert TOKEN not in info.value.message


def test_non_ascii_token_never_reaches_a_traceback() -> None:
    token = "slp_abcdefghijkl_" + "é" * 43
    client = SlipcaseClient(URL, token, transport=respond(200, {}).transport)
    with client, pytest.raises(ApiError) as info:
        client.request("GET", "/x")
    assert info.value.code == "CLIENT_TRANSPORT_ERROR"
    assert "é" not in info.value.message


def test_secret_part_with_underscores_is_fully_scrubbed() -> None:
    secret = "AbCdEfGhIjKlMnOpQrStUvWx_yz0123456789_abcde"
    assert len(secret) == 43
    token = f"slp_abcdefghijkl_{secret}"
    client = SlipcaseClient("http://127.0.0.1:1", token)
    scrubbed = client._scrub(f"secret only: {secret}; full {token}")
    assert secret not in scrubbed and "_abcde" not in scrubbed
    assert "yz0123456789" not in scrubbed
