"""M2 catalog commands: request shape, dry run, error exit codes, repeatable filters.

All against ``httpx.MockTransport``; no server needed. Bodies follow api-contract 8.11-8.25.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from accessionctl import cli

TOKEN = "acc_abcdefghijkl_" + "S" * 43
URL = "https://catalog.example.lan"
ENV = {"ACCESSION_URL": URL, "ACCESSION_TOKEN": TOKEN}

WORK = "5c1d0000-0000-4000-8000-000000000001"
REL = "a41e0000-0000-4000-8000-000000000001"
HOLD = "e93f0000-0000-4000-8000-000000000001"
LOC = "1c000000-0000-4000-8000-000000000002"
PROV = "d1000000-0000-4000-8000-000000000001"
IDENT = "1d000000-0000-4000-8000-000000000002"


class Rec:
    """Routes requests to a handler and records them."""

    def __init__(self, handler: Callable[[httpx.Request], httpx.Response]) -> None:
        self.requests: list[httpx.Request] = []
        self._handler = handler
        self.transport = httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._handler(request)

    @property
    def last(self) -> httpx.Request:
        return self.requests[-1]

    def sent(self) -> Any:
        return json.loads(self.last.content)


def ok(body: Any, status: int = 200, headers: dict[str, str] | None = None) -> Rec:
    return Rec(lambda _r: httpx.Response(status, json=body, headers=headers))


def err(status: int, code: str, **details: Any) -> Rec:
    body = {
        "error": {
            "code": code,
            "message": "boom",
            "details": details,
            "hint": None,
            "request_id": "req_1",
        }
    }
    return ok(body, status)


def run(rec: Rec, *argv: str) -> int:
    return cli.main(list(argv), env=ENV, transport=rec.transport)


def edit_rec(patch_status: int = 200, patch_body: Any = None, revision: int = 3) -> Rec:
    """GET returns ``{revision}``; PATCH returns ``patch_body``."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"id": "x", "revision": revision})
        return httpx.Response(patch_status, json=patch_body if patch_body is not None else {})

    return Rec(handler)


WORK_BODY: dict[str, Any] = {
    "id": WORK,
    "type": "BOOK",
    "title": "The Lantern Keeper",
    "original_year": 1993,
    "metadata_state": "VERIFIED",
    "revision": 4,
    "creators": [{"name": "Mira Example", "role": "AUTHOR", "role_detail": None}],
    "series": [{"name": "Lantern Cycle", "label": "Book 1"}],
    "identifiers": [{"id": IDENT, "scheme": "OPEN_LIBRARY_WORK", "normalized_value": "OL90001W"}],
    "releases": [
        {
            "id": REL,
            "label": "Paperback",
            "owned_holding_count": 1,
            "revision": 2,
            "formats": [{"code": "PAPERBACK", "quantity": 1}],
        }
    ],
    "holdings": [
        {
            "id": HOLD,
            "ownership_kind": "PHYSICAL",
            "status": "OWNED",
            "location": {"id": LOC, "name": "Bookcase 1", "path": ["Office", "Bookcase 1"]},
            "digital_provider": None,
            "revision": 1,
        }
    ],
    "owned_holding_count": 1,
    "owned_formats": ["PAPERBACK"],
    "ui_url": "/works/x",
    "warnings": [{"code": "SERIES_CREATED", "message": "made one", "details": {}}],
}


# ---------- work ----------


def test_work_create_request_shape(capsys: pytest.CaptureFixture[str]) -> None:
    rec = ok(WORK_BODY, 201)
    code = run(
        rec,
        "work",
        "create",
        "--type",
        "book",
        "--title",
        "The Lantern Keeper",
        "--year",
        "1993",
        "--creator",
        "Mira Example:author",
        "--idempotency-key",
        "k-1",
    )
    assert code == 0
    req = rec.last
    assert (req.method, req.url.path, req.url.query) == ("POST", "/api/v1/works", b"")
    assert req.headers["Idempotency-Key"] == "k-1"
    assert "If-Match" not in req.headers
    assert rec.sent() == {
        "type": "BOOK",
        "title": "The Lantern Keeper",
        "original_year": 1993,
        "creators": [{"name": "Mira Example", "role": "AUTHOR"}],
    }
    cap = capsys.readouterr()
    assert "idempotency-key: k-1" in cap.err
    assert "Work created." in cap.out
    assert "Mira Example (AUTHOR)" in cap.out
    assert "warning SERIES_CREATED: made one" in cap.out
    assert HOLD in cap.out


def test_work_create_default_key_is_generated_and_printed(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rec = ok(WORK_BODY, 201)
    assert run(rec, "work", "create", "--set", "type=BOOK", "--set", "title=X") == 0
    key = rec.last.headers["Idempotency-Key"]
    assert len(key) == 36
    assert f"idempotency-key: {key}" in capsys.readouterr().err


def test_work_create_dry_run_param_and_banner(capsys: pytest.CaptureFixture[str]) -> None:
    rec = ok({**WORK_BODY, "dry_run": True, "requires_review": False, "review": None})
    assert run(rec, "work", "create", "--set", "title=X", "--dry-run") == 0
    assert dict(rec.last.url.params) == {"dry_run": "true"}
    assert "DRY RUN: nothing was written" in capsys.readouterr().out


def test_work_create_file_set_precedence_and_json_passthrough(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    f = tmp_path / "w.json"
    f.write_text(json.dumps({"type": "FILM", "title": "From file", "original_year": 2000}))
    rec = ok(WORK_BODY, 201)
    assert (
        run(rec, "work", "create", "--file", str(f), "--title", "Flag", "--set", "title=Set") == 0
    )
    assert rec.sent() == {"type": "FILM", "title": "Set", "original_year": 2000}
    capsys.readouterr()
    assert run(rec, "work", "create", "--file", str(f), "--json") == 0
    assert json.loads(capsys.readouterr().out) == WORK_BODY


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("n=12", 12),
        ("flag=true", True),
        ("t=hello world", "hello world"),
        ('t="1984"', "1984"),
        ('l=[{"name": "A", "role": "AUTHOR"}]', [{"name": "A", "role": "AUTHOR"}]),
        ("e=a=b", "a=b"),
    ],
)
def test_set_value_parsing(raw: str, expected: Any) -> None:
    rec = ok(WORK_BODY, 201)
    assert run(rec, "work", "create", "--set", raw) == 0
    assert next(iter(rec.sent().values())) == expected


def test_null_is_never_sent_implicitly(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rec = ok(WORK_BODY)
    assert run(rec, "work", "edit", WORK, "--set", "description=null", "--if-match", "1") == 2
    assert "--clear description" in capsys.readouterr().err
    f = tmp_path / "p.json"
    f.write_text('{"sort_title": null}')
    assert run(rec, "work", "edit", WORK, "--file", str(f), "--if-match", "1") == 2
    assert rec.requests == []  # rejected before any request


def test_set_without_equals_and_empty_edit_are_usage_errors() -> None:
    rec = ok(WORK_BODY)
    assert run(rec, "work", "create", "--set", "title") == 2
    assert run(rec, "work", "edit", WORK) == 2
    assert rec.requests == []


def test_creator_needs_role() -> None:
    rec = ok(WORK_BODY)
    assert run(rec, "work", "create", "--creator", "Nobody") == 2
    assert rec.requests == []


def test_work_edit_without_if_match_or_latest_is_usage_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rec = edit_rec(patch_body=WORK_BODY)
    assert run(rec, "work", "edit", WORK, "--title", "New") == 2
    err_text = capsys.readouterr().err
    assert "--if-match" in err_text
    assert f"work show {WORK} --json | jq .revision" in err_text
    assert rec.requests == []  # no network call at all


@pytest.mark.parametrize(
    ("resource", "rid"),
    [("release", REL), ("holding", HOLD), ("location", LOC), ("provider", PROV)],
)
def test_every_revisioned_edit_requires_if_match(resource: str, rid: str) -> None:
    rec = edit_rec()
    assert run(rec, resource, "edit", rid, "--set", "notes=x") == 2
    assert rec.requests == []


def test_if_match_and_latest_are_mutually_exclusive() -> None:
    rec = edit_rec()
    assert run(rec, "work", "edit", WORK, "--title", "x", "--if-match", "1", "--latest") == 2
    assert rec.requests == []


def test_work_edit_latest_fetches_revision() -> None:
    rec = edit_rec(patch_body=WORK_BODY)
    assert run(rec, "work", "edit", WORK, "--title", "New", "--latest") == 0
    get, patch = rec.requests
    assert (get.method, get.url.path) == ("GET", f"/api/v1/works/{WORK}")
    assert (patch.method, patch.url.path) == ("PATCH", f"/api/v1/works/{WORK}")
    assert patch.headers["If-Match"] == '"3"'
    assert "Idempotency-Key" in patch.headers
    assert json.loads(patch.content) == {"title": "New"}


@pytest.mark.parametrize("given", ["7", '"7"', 'W/"7"'])
def test_work_edit_explicit_if_match_skips_fetch(given: str) -> None:
    rec = edit_rec(patch_body=WORK_BODY)
    assert run(rec, "work", "edit", WORK, "--year", "1994", "--if-match", given) == 0
    assert [r.method for r in rec.requests] == ["PATCH"]
    assert rec.last.headers["If-Match"] == '"7"'


def test_bad_if_match_is_usage_error() -> None:
    rec = edit_rec()
    assert run(rec, "work", "edit", WORK, "--title", "x", "--if-match", "abc") == 2
    assert rec.requests == []


def test_work_edit_clear_sends_explicit_null() -> None:
    rec = edit_rec(patch_body=WORK_BODY)
    assert run(rec, "work", "edit", WORK, "--clear", "sort_title", "--if-match", "1") == 0
    assert rec.sent() == {"sort_title": None}


def test_set_and_clear_same_field_conflict() -> None:
    rec = edit_rec()
    assert run(rec, "work", "edit", WORK, "--set", "sort_title=a", "--clear", "sort_title") == 2


def test_work_edit_dry_run() -> None:
    rec = edit_rec(patch_body={**WORK_BODY, "dry_run": True, "requires_review": False})
    assert run(rec, "work", "edit", WORK, "--title", "x", "--dry-run", "--if-match", "3") == 0
    assert dict(rec.last.url.params) == {"dry_run": "true"}


def test_stale_revision_is_conflict_exit_5(capsys: pytest.CaptureFixture[str]) -> None:
    rec = err(409, "REVISION_CONFLICT", current_revision=5)
    assert run(rec, "work", "edit", WORK, "--title", "x", "--if-match", "1") == 5
    assert "REVISION_CONFLICT" in capsys.readouterr().err


def test_precondition_required_is_exit_5() -> None:
    assert (
        run(
            err(428, "PRECONDITION_REQUIRED"),
            "work",
            "edit",
            WORK,
            "--title",
            "x",
            "--if-match",
            "1",
        )
        == 5
    )


def test_validation_error_lists_fields(capsys: pytest.CaptureFixture[str]) -> None:
    errors = [
        {"loc": ["body", "creators", 0, "role"], "code": "invalid_enum", "message": "bad role"},
        {"loc": ["body", "title"], "code": "too_short", "message": "empty"},
    ]
    rec = err(422, "VALIDATION_FAILED", errors=errors)
    assert run(rec, "work", "create", "--set", "title=") == 6
    out = capsys.readouterr().err
    assert "body.creators.0.role: bad role (invalid_enum)" in out
    assert "body.title: empty (too_short)" in out


def test_possible_duplicate_is_exit_5_and_json_error(capsys: pytest.CaptureFixture[str]) -> None:
    rec = err(409, "POSSIBLE_DUPLICATE", matches=[{"release_id": REL}])
    assert run(rec, "release", "create", "--work", WORK, "--json") == 5
    assert (
        json.loads(capsys.readouterr().err.splitlines()[-1])["error"]["code"]
        == "POSSIBLE_DUPLICATE"
    )


def test_work_show_m2_human(capsys: pytest.CaptureFixture[str]) -> None:
    rec = ok(WORK_BODY)
    assert run(rec, "work", "show", WORK) == 0
    assert rec.last.url.path == f"/api/v1/works/{WORK}"
    out = capsys.readouterr().out
    assert "Mira Example (AUTHOR)" in out
    assert "Lantern Cycle Book 1" in out
    assert "formats:  PAPERBACK" in out
    assert "Office / Bookcase 1" in out
    assert f"identifier OPEN_LIBRARY_WORK OL90001W  id={IDENT}" in out


def test_work_releases_query(capsys: pytest.CaptureFixture[str]) -> None:
    page = {
        "items": [
            {
                "id": REL,
                "label": "Paperback",
                "release_year": 1994,
                "formats": [{"code": "PAPERBACK", "quantity": 1}],
                "owned_holding_count": 2,
                "revision": 2,
            }
        ],
        "total": 1,
        "limit": 10,
        "offset": 0,
    }
    rec = ok(page)
    assert run(rec, "work", "releases", WORK, "--sort=-release_year", "--limit", "10") == 0
    assert rec.last.url.path == f"/api/v1/works/{WORK}/releases"
    assert dict(rec.last.url.params) == {"sort": "-release_year", "limit": "10"}
    out = capsys.readouterr().out
    assert REL in out and "PAPERBACK" in out and "1 of 1 releases" in out


# ---------- release ----------


def test_release_create_combo(capsys: pytest.CaptureFixture[str]) -> None:
    rec = ok(
        {"id": REL, "label": "Blu-ray + DVD", "revision": 1, "formats": [], "ui_url": "/r"}, 201
    )
    code = run(
        rec,
        "release",
        "create",
        "--work",
        WORK,
        "--format",
        "blu_ray",
        "--format",
        "DVD:2",
        "--display-name",
        "Combo",
        "--metadata-state",
        "verified",
        "--acknowledge-duplicates",
    )
    assert code == 0
    assert rec.last.url.path == "/api/v1/releases"
    assert rec.sent() == {
        "display_name": "Combo",
        "metadata_state": "VERIFIED",
        "acknowledge_duplicates": True,
        "contents": [{"work_id": WORK, "content_role": "MAIN"}],
        "formats": [{"code": "BLU_RAY"}, {"code": "DVD", "quantity": 2}],
    }
    assert "Release created." in capsys.readouterr().out


def test_release_work_role_suffix() -> None:
    rec = ok({"id": REL}, 201)
    assert run(rec, "release", "create", "--work", f"{WORK}:bonus") == 0
    assert rec.sent()["contents"] == [{"work_id": WORK, "content_role": "BONUS"}]


def test_release_edit_replaces_formats() -> None:
    rec = edit_rec(patch_body={"id": REL, "revision": 4})
    assert run(rec, "release", "edit", REL, "--format", "DVD", "--if-match", "3") == 0
    assert rec.requests[0].url.path == f"/api/v1/releases/{REL}"
    assert rec.last.headers["If-Match"] == '"3"'
    assert rec.sent() == {"formats": [{"code": "DVD"}]}


def test_release_holdings_repeatable_filters() -> None:
    rec = ok({"items": [], "total": 0, "limit": 50, "offset": 0})
    code = run(
        rec,
        "release",
        "holdings",
        REL,
        "--status",
        "owned",
        "--status",
        "lost",
        "--ownership-kind",
        "physical,owned_file",
    )
    assert code == 0
    assert rec.last.url.path == f"/api/v1/releases/{REL}/holdings"
    assert dict(rec.last.url.params) == {
        "status": "OWNED,LOST",
        "ownership_kind": "PHYSICAL,OWNED_FILE",
    }


# ---------- holding ----------


def test_holding_create_with_location(capsys: pytest.CaptureFixture[str]) -> None:
    body = {
        "id": HOLD,
        "release": {"id": REL, "label": "DVD"},
        "ownership_kind": "PHYSICAL",
        "status": "OWNED",
        "location": {"id": LOC, "name": "Shelf", "path": ["Office", "Shelf"]},
        "revision": 1,
        "ui_url": "/holdings/x",
    }
    rec = ok(body, 201)
    assert (
        run(rec, "holding", "create", "--release", REL, "--kind", "physical", "--location", LOC)
        == 0
    )
    assert rec.last.url.path == "/api/v1/holdings"
    assert rec.sent() == {"release_id": REL, "ownership_kind": "PHYSICAL", "location_id": LOC}
    out = capsys.readouterr().out
    assert "Holding created." in out and "Office / Shelf" in out


def test_holding_move_and_kind_change() -> None:
    rec = edit_rec(patch_body={"id": HOLD, "revision": 4})
    code = run(
        rec,
        "holding",
        "edit",
        HOLD,
        "--kind",
        "owned_file",
        "--provider",
        PROV,
        "--clear",
        "location_id",
        "--if-match",
        "1",
    )
    assert code == 0
    assert rec.last.url.path == f"/api/v1/holdings/{HOLD}"
    assert rec.sent() == {
        "ownership_kind": "OWNED_FILE",
        "digital_provider_id": PROV,
        "location_id": None,
    }


def test_holding_show() -> None:
    rec = ok({"id": HOLD, "release": {"id": REL, "label": "DVD"}, "works": []})
    assert run(rec, "holding", "show", HOLD) == 0
    assert rec.last.url.path == f"/api/v1/holdings/{HOLD}"


# ---------- identifiers ----------


def test_identifier_attach_release() -> None:
    body = {
        "identifier": {"id": IDENT, "scheme": "ISBN_13", "normalized_value": "9780000000026"},
        "owner": {"kind": "RELEASE", "id": REL, "revision": 3, "ui_url": "/r"},
        "created": True,
        "warnings": [],
    }
    rec = ok(body, 201)
    code = run(
        rec,
        "identifier",
        "attach",
        "--release",
        REL,
        "--scheme",
        "ean_13",
        "--value",
        "9780000000026",
        "--symbology",
        "ean_13",
        "--addon",
        "52495",
        "--accept-invalid",
    )
    assert code == 0
    assert rec.last.url.path == f"/api/v1/releases/{REL}/identifiers"
    assert "If-Match" not in rec.last.headers  # optional on attach, never auto-fetched
    assert len(rec.requests) == 1
    assert rec.sent() == {
        "scheme": "EAN_13",
        "value": "9780000000026",
        "symbology": "EAN_13",
        "addon": "52495",
        "accept_invalid": True,
    }


def test_identifier_attach_work_with_if_match_and_dry_run() -> None:
    rec = ok({"identifier": {}, "owner": {}, "created": False, "warnings": []})
    code = run(
        rec,
        "identifier",
        "attach",
        "--work",
        WORK,
        "--scheme",
        "OPEN_LIBRARY_WORK",
        "--value",
        "OL90001W",
        "--if-match",
        "4",
        "--dry-run",
    )
    assert code == 0
    assert rec.last.url.path == f"/api/v1/works/{WORK}/identifiers"
    assert rec.last.headers["If-Match"] == '"4"'
    assert dict(rec.last.url.params) == {"dry_run": "true"}
    assert "accept_invalid" not in rec.sent()


def test_identifier_already_attached_banner(capsys: pytest.CaptureFixture[str]) -> None:
    rec = ok({"identifier": {}, "owner": {}, "created": False, "warnings": []})
    args = ["identifier", "attach", "--release", REL, "--scheme", "CUSTOM", "--value", "x"]
    assert run(rec, *args) == 0
    assert "Identifier already attached; nothing was written." in capsys.readouterr().out


def test_identifier_attach_requires_exactly_one_owner() -> None:
    rec = ok({})
    assert run(rec, "identifier", "attach", "--scheme", "CUSTOM", "--value", "x") == 2
    both = ["--release", REL, "--work", WORK, "--scheme", "CUSTOM", "--value", "x"]
    assert run(rec, "identifier", "attach", *both) == 2


def test_invalid_identifier_is_exit_6(capsys: pytest.CaptureFixture[str]) -> None:
    rec = err(400, "INVALID_IDENTIFIER", expected_check_digit="8", loc=["body", "value"])
    code = run(rec, "identifier", "attach", "--release", REL, "--scheme", "UPC_A", "--value", "1")
    assert code == 6
    assert "INVALID_IDENTIFIER" in capsys.readouterr().err


def test_identifier_delete() -> None:
    body = {"identifier": {"id": IDENT}, "owner": {"kind": "WORK", "id": WORK, "revision": 5}}
    rec = ok(body)
    assert (
        run(rec, "identifier", "delete", IDENT, "--if-match", "4", "--idempotency-key", "d1") == 0
    )
    req = rec.last
    assert (req.method, req.url.path) == ("DELETE", f"/api/v1/identifiers/{IDENT}")
    assert req.headers["Idempotency-Key"] == "d1" and req.headers["If-Match"] == '"4"'
    assert req.content == b""


def test_identifier_delete_missing_is_exit_4() -> None:
    assert run(err(404, "NOT_FOUND"), "identifier", "delete", IDENT) == 4


def test_identifier_lookup(capsys: pytest.CaptureFixture[str]) -> None:
    body = {
        "input": {},
        "classification": {
            "scheme": "UPC_A",
            "normalized_value": "099999000016",
            "validation_state": "VALID",
        },
        "matches": [
            {
                "kind": "RELEASE",
                "release_id": REL,
                "work_ids": [WORK],
                "label": "DVD",
                "owned_holding_count": 2,
                "metadata_state": "VERIFIED",
            }
        ],
        "warnings": [],
    }
    rec = ok(body)
    code = run(
        rec,
        "identifier",
        "lookup",
        "--scheme",
        "ean_13",
        "--value",
        "0099999000016",
        "--symbology",
        "ean_13",
    )
    assert code == 0
    assert rec.last.url.path == "/api/v1/identifiers/lookup"
    assert dict(rec.last.url.params) == {
        "scheme": "EAN_13",
        "value": "0099999000016",
        "symbology": "EAN_13",
    }
    out = capsys.readouterr().out
    assert "UPC_A 099999000016" in out and REL in out
    assert run(ok({**body, "matches": []}), "identifier", "lookup", "--value", "1") == 0
    assert "no matches" in capsys.readouterr().out


# ---------- formats ----------


def test_format_create_and_edit_have_no_preconditions() -> None:
    created = {
        "code": "CUSTOM_LASERDISC",
        "display_name": "LaserDisc",
        "kind": "PHYSICAL",
        "warnings": [],
    }
    rec = ok(created, 201)
    code = run(
        rec,
        "format",
        "create",
        "--code",
        "custom_laserdisc",
        "--display-name",
        "LaserDisc",
        "--kind",
        "physical",
        "--sort-order",
        "95",
    )
    assert code == 0
    assert rec.last.url.path == "/api/v1/media-formats"
    assert rec.sent() == {
        "code": "CUSTOM_LASERDISC",
        "display_name": "LaserDisc",
        "kind": "PHYSICAL",
        "sort_order": 95,
    }
    rec = ok(created)
    assert run(rec, "format", "edit", "CUSTOM_LASERDISC", "--sort-order", "96") == 0
    assert [r.method for r in rec.requests] == ["PATCH"]  # no revision to fetch
    assert "If-Match" not in rec.last.headers
    assert rec.sent() == {"sort_order": 96}


def test_format_builtin_immutable_is_exit_6() -> None:
    rec = err(
        422,
        "VALIDATION_FAILED",
        errors=[{"loc": ["path", "code"], "code": "built_in_format_immutable", "message": "no"}],
    )
    assert run(rec, "format", "edit", "DVD", "--display-name", "x") == 6


def test_format_list_and_show(capsys: pytest.CaptureFixture[str]) -> None:
    page = {
        "items": [
            {
                "code": "DVD",
                "display_name": "DVD",
                "kind": "PHYSICAL",
                "built_in": True,
                "sort_order": 50,
                "release_count": 3,
            }
        ],
        "total": 1,
        "limit": 50,
        "offset": 0,
    }
    rec = ok(page)
    assert run(rec, "format", "list", "--kind", "physical", "--built-in", "true") == 0
    assert dict(rec.last.url.params) == {"kind": "PHYSICAL", "built_in": "true"}
    assert "built-in" in capsys.readouterr().out
    rec = ok(page["items"][0])
    assert run(rec, "format", "show", "DVD") == 0
    assert rec.last.url.path == "/api/v1/media-formats/DVD"


# ---------- locations ----------


def _loc(name: str, depth: int, parent: str | None = None) -> dict[str, Any]:
    return {
        "id": f"id-{name}",
        "name": name,
        "parent_id": parent,
        "depth": depth,
        "path": [name],
        "holding_count": 1,
        "total_holding_count": 2,
        "revision": 1,
    }


def test_location_list_is_a_tree(capsys: pytest.CaptureFixture[str]) -> None:
    page = {
        "items": [_loc("Office", 1), _loc("Bookcase", 2), _loc("Shelf", 3)],
        "total": 3,
        "limit": 50,
        "offset": 0,
    }
    rec = ok(page)
    assert run(rec, "location", "list") == 0
    assert rec.last.url.params.get("parent_id") is None
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("Office")
    assert lines[1].startswith("  Bookcase")
    assert lines[2].startswith("    Shelf")
    assert "holdings=1/2" in lines[0]
    assert run(rec, "location", "list", "--parent", "root", "--limit", "5") == 0
    assert dict(rec.last.url.params) == {"parent_id": "root", "limit": "5"}


def test_location_create_and_move() -> None:
    rec = ok(_loc("Shelf 3", 3), 201)
    assert (
        run(rec, "location", "create", "--name", "Shelf 3", "--parent", LOC, "--sort-order", "2")
        == 0
    )
    assert rec.sent() == {"name": "Shelf 3", "parent_id": LOC, "sort_order": 2}
    rec = edit_rec(patch_body=_loc("Shelf 3", 1), revision=6)
    assert run(rec, "location", "edit", LOC, "--clear", "parent_id", "--if-match", "6") == 0
    assert rec.last.headers["If-Match"] == '"6"'
    assert rec.sent() == {"parent_id": None}


def test_location_cycle_is_exit_6() -> None:
    rec = err(
        422,
        "VALIDATION_FAILED",
        errors=[{"loc": ["body", "parent_id"], "code": "location_cycle", "message": "cycle"}],
    )
    assert run(rec, "location", "edit", LOC, "--parent", "x", "--if-match", "1") == 6


def test_location_show(capsys: pytest.CaptureFixture[str]) -> None:
    body = {
        **_loc("Bookcase 1", 2),
        "path": ["Office", "Bookcase 1"],
        "children": [{"id": "c1", "name": "Shelf"}],
    }
    rec = ok(body)
    assert run(rec, "location", "show", LOC) == 0
    out = capsys.readouterr().out
    assert "Office / Bookcase 1" in out and "child c1  Shelf" in out


# ---------- providers and series ----------


def test_provider_commands() -> None:
    body = {"id": PROV, "label": "Home NAS", "kind": "LOCAL_STORAGE", "revision": 1}
    rec = ok(body, 201)
    code = run(rec, "provider", "create", "--label", "Home NAS", "--kind", "local_storage")
    assert code == 0
    assert rec.last.url.path == "/api/v1/digital-providers"
    assert rec.sent() == {"label": "Home NAS", "kind": "LOCAL_STORAGE"}
    rec = edit_rec(patch_body=body)
    assert (
        run(rec, "provider", "edit", PROV, "--website-url", "https://x.invalid", "--if-match", "1")
        == 0
    )
    assert [r.method for r in rec.requests] == ["PATCH"]
    assert rec.requests[0].url.path == f"/api/v1/digital-providers/{PROV}"
    assert rec.last.headers["If-Match"] == '"1"'
    rec = ok({"items": [body], "total": 1, "limit": 50, "offset": 0})
    assert run(rec, "provider", "list", "--kind", "storefront") == 0
    assert dict(rec.last.url.params) == {"kind": "STOREFRONT"}
    assert run(ok(body), "provider", "show", PROV) == 0


def test_series_list(capsys: pytest.CaptureFixture[str]) -> None:
    page = {
        "items": [{"id": "s1", "name": "Lantern Cycle", "kind": "BOOK_SERIES", "member_count": 2}],
        "total": 1,
        "limit": 50,
        "offset": 0,
    }
    rec = ok(page)
    assert run(rec, "series", "list", "--q", "lant", "--kind", "book_series", "--offset", "0") == 0
    assert rec.last.url.path == "/api/v1/series-groups"
    assert dict(rec.last.url.params) == {"q": "lant", "kind": "BOOK_SERIES", "offset": "0"}
    assert "Lantern Cycle" in capsys.readouterr().out


# ---------- search ----------


def test_search_every_filter() -> None:
    rec = ok({"items": [], "total": 0, "limit": 50, "offset": 0})
    code = run(
        rec,
        "search",
        "lantern",
        "--type",
        "film",
        "--type",
        "book",
        "--metadata-state",
        "verified,provisional",
        "--format",
        "dvd",
        "--format",
        "blu_ray",
        "--ownership-kind",
        "physical",
        "--location",
        LOC,
        "--owned",
        "true",
        "--missing",
        "identifiers",
        "--missing",
        "formats",
        "--year-from",
        "1990",
        "--year-to",
        "2000",
        "--creator",
        "mira",
        "--series",
        "s1",
        "--identifier",
        "9780000000026",
        "--sort=-year",
        "--limit",
        "5",
        "--offset",
        "10",
    )
    assert code == 0
    assert rec.last.url.path == "/api/v1/search"
    assert dict(rec.last.url.params) == {
        "q": "lantern",
        "type": "FILM,BOOK",
        "metadata_state": "VERIFIED,PROVISIONAL",
        "format": "DVD,BLU_RAY",
        "ownership_kind": "PHYSICAL",
        "location_id": LOC,
        "owned": "true",
        "missing": "identifiers,formats",
        "year_from": "1990",
        "year_to": "2000",
        "creator": "mira",
        "series_id": "s1",
        "identifier": "9780000000026",
        "sort": "-year",
        "limit": "5",
        "offset": "10",
    }


def test_search_owned_formats_only_without_query(capsys: pytest.CaptureFixture[str]) -> None:
    page = {
        "items": [
            {
                "id": WORK,
                "type": "FILM",
                "title": "Orchard Field",
                "original_year": None,
                "release_count": 1,
                "owned_holding_count": 1,
                "creators": [{"name": "Noor Example", "role": "DIRECTOR"}],
                "owned_formats": ["DVD"],
                "matched_on": [],
            }
        ],
        "total": 1,
        "limit": 50,
        "offset": 0,
    }
    rec = ok(page)
    code = run(
        rec,
        "search",
        "--type",
        "film",
        "--owned-formats-only",
        "dvd",
        "--owned-formats-only",
        "blu_ray",
    )
    assert code == 0
    assert dict(rec.last.url.params) == {"type": "FILM", "owned_formats_only": "DVD,BLU_RAY"}
    out = capsys.readouterr().out
    assert "formats=DVD" in out and "by Noor Example" in out


def test_search_provider_filter_and_conflict_exit_6(capsys: pytest.CaptureFixture[str]) -> None:
    rec = err(
        422,
        "VALIDATION_FAILED",
        errors=[{"loc": ["query", "format"], "code": "conflicting_filters", "message": "either"}],
    )
    code = run(rec, "search", "--format", "dvd", "--owned-formats-only", "dvd", "--provider", PROV)
    assert code == 6
    assert dict(rec.last.url.params)["digital_provider_id"] == PROV
    assert "conflicting_filters" in capsys.readouterr().err


def test_search_rejects_bad_owned_value() -> None:
    assert run(ok({}), "search", "--owned", "maybe") == 2


# ---------- reference data and agent guide ----------


def test_reference_data(capsys: pytest.CaptureFixture[str]) -> None:
    body = {
        "actor": {"kind": "agent", "label": "agent:malcador"},
        "work_types": [{"code": "BOOK"}],
        "media_formats": [{"code": "DVD", "kind": "PHYSICAL", "display_name": "DVD"}],
        "locations": [{"id": LOC, "path": ["Office", "Bookcase 1"]}],
        "digital_providers": [{"id": PROV, "label": "Home NAS", "kind": "LOCAL_STORAGE"}],
        "people": [{"id": "p1", "display_name": "Ada", "permission": "view"}],
        "defaults": {"person_id": "p1"},
        "enums": {"cuts": ["THEATRICAL", "EXTENDED"]},
    }
    rec = ok(body)
    assert run(rec, "reference-data") == 0
    assert rec.last.url.path == "/api/v1/reference-data"
    out = capsys.readouterr().out
    assert "Office / Bookcase 1" in out and "cuts: THEATRICAL, EXTENDED" in out


def test_agent_guide_prints_markdown(capsys: pytest.CaptureFixture[str]) -> None:
    md = "# Agent guide\n\nUse `reference-data` first.\n"
    rec = Rec(lambda _r: httpx.Response(200, text=md, headers={"Content-Type": "text/markdown"}))
    assert run(rec, "agent-guide") == 0
    assert rec.last.url.path == "/api/v1/agent-guide"
    assert "text/markdown" in rec.last.headers["Accept"]
    assert capsys.readouterr().out == md


def test_agent_guide_auth_error_is_exit_3() -> None:
    assert run(err(401, "UNAUTHENTICATED"), "agent-guide") == 3


# ---------- cross-cutting ----------


def test_catalog_add_shows_additional_works(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    entry = tmp_path / "e.json"
    entry.write_text(json.dumps({"work": {"mode": "new", "type": "FILM", "title": "Starfall"}}))
    body = {
        "work": {"id": "w1", "ui_url": "/w"},
        "additional_works": [{"id": "w2", "ui_url": "/w2"}, {"id": "w3", "ui_url": "/w3"}],
        "release": {"id": "r1", "ui_url": "/r"},
        "holding": {"id": "h1", "ui_url": "/h"},
        "created": {
            "work": True,
            "release": True,
            "holding": True,
            "additional_works": [True, False],
        },
        "warnings": [],
    }
    rec = ok(body, 201)
    assert run(rec, "catalog", "add", "--file", str(entry)) == 0
    out = capsys.readouterr().out
    assert "work+" in out and "w2  created" in out and "w3  existing" in out


def test_ids_are_path_escaped() -> None:
    rec = err(404, "NOT_FOUND")
    run(rec, "location", "show", "../../admin")
    assert rec.last.url.raw_path.decode() == "/api/v1/locations/..%2F..%2Fadmin"


def test_token_never_leaks_in_output(capsys: pytest.CaptureFixture[str]) -> None:
    rec = ok(WORK_BODY, 201)
    run(rec, "work", "create", "--set", "title=X", "--verbose")
    cap = capsys.readouterr()
    assert TOKEN not in cap.out + cap.err


def test_missing_token_for_new_commands_is_exit_3() -> None:
    rec = ok({})
    code = cli.main(["series", "list"], env={"ACCESSION_URL": URL}, transport=rec.transport)
    assert code == 3
    assert rec.requests == []
