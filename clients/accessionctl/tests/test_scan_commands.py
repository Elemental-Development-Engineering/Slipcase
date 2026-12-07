"""M3 scan commands against ``httpx.MockTransport`` (api-contract section 9)."""

from __future__ import annotations

import io
import json
from typing import Any

import httpx
import pytest

from accessionctl import cli
from tests.test_catalog_commands import ENV, LOC, REL, WORK, Rec, ok, run

RESOLVE = "/api/v1/intake/resolve"
BATCH = "/api/v1/intake/resolve-batch"
COMMIT = "/api/v1/intake/commit"


def result(raw: str, status: str = "OWNED", *, matches: list[dict[str, Any]] | None = None) -> Any:
    if matches is None:
        matches = (
            [
                {
                    "kind": "RELEASE",
                    "release_id": REL,
                    "work_ids": [WORK],
                    "label": "DVD",
                    "metadata_state": "VERIFIED",
                    "confidence": "EXACT_IDENTIFIER",
                    "owned_holding_count": 2,
                    "ui_url": f"/releases/{REL}",
                }
            ]
            if status != "NONE"
            else []
        )
    return {
        "input": {"raw": raw, "symbology": None, "addon": None, "media_hint": None, "scheme": None},
        "classification": {
            "input_scheme": "EAN_13",
            "scheme": "UPC_A",
            "normalized_value": "099999000016",
            "validation_state": "VALID",
            "isbn_10": None,
        },
        "normalized_identifiers": [],
        "match_status": status,
        "matches": matches,
        "candidates": [],
        "needs_review": False,
        "warnings": [{"code": "TRY_INSIDE_ISBN", "message": "Try inside.", "details": {}}],
    }


def invalid(i: int = 0) -> Any:
    return {
        "error": {
            "code": "INVALID_IDENTIFIER",
            "message": "The check digit is wrong.",
            "details": {"expected_check_digit": "8", "loc": ["body", "codes", i, "raw_code"]},
            "hint": None,
            "request_id": "req_1",
        }
    }


def batch_rec() -> Rec:
    """Echo: a code ending in 9 is invalid, ending in 0 is OWNED, otherwise NONE."""

    def handler(request: httpx.Request) -> httpx.Response:
        codes = json.loads(request.content)["codes"]
        out = []
        for i, c in enumerate(codes):
            raw = c["raw_code"]
            out.append(
                invalid(i)
                if raw.endswith("9")
                else result(raw, "OWNED" if raw.endswith("0") else "NONE")
            )
        return httpx.Response(200, json={"results": out})

    return Rec(handler)


# ---------- scan resolve (single) ----------


def test_resolve_single_request_and_output(capsys: pytest.CaptureFixture[str]) -> None:
    rec = ok(result("0099999000016"))
    code = run(
        rec,
        "scan",
        "resolve",
        "0099999000016",
        "--symbology",
        "EAN_13",
        "--hint",
        "book",
        "--scheme",
        "custom",
        "--addon",
        "12345",
    )
    assert code == 0
    assert rec.last.url.path == RESOLVE
    assert rec.last.method == "POST"
    assert rec.sent() == {
        "raw_code": "0099999000016",
        "symbology": "EAN_13",
        "scheme": "CUSTOM",
        "addon": "12345",
        "media_hint": "BOOK",
    }
    assert "idempotency-key" not in {h.lower() for h in rec.last.headers}
    out = capsys.readouterr().out
    assert "UPC_A 099999000016" in out
    assert "match status: OWNED" in out
    assert "DVD" in out and WORK in out and "EXACT_IDENTIFIER" in out
    assert f"https://catalog.example.lan/releases/{REL}" in out
    assert "warning TRY_INSIDE_ISBN: Try inside." in out


def test_resolve_none_exits_zero(capsys: pytest.CaptureFixture[str]) -> None:
    assert run(ok(result("1", "NONE")), "scan", "resolve", "1") == 0
    assert "no matches" in capsys.readouterr().out


def test_resolve_json_is_the_body(capsys: pytest.CaptureFixture[str]) -> None:
    body = result("1", "KNOWN_RELEASE")
    assert run(ok(body), "scan", "resolve", "1", "--json") == 0
    assert json.loads(capsys.readouterr().out) == body


def test_resolve_invalid_identifier_exit_6_shows_check_digit(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rec = Rec(lambda _r: httpx.Response(400, json=invalid()))
    assert run(rec, "scan", "resolve", "099999000105") == 6
    assert "expected check digit: 8" in capsys.readouterr().err


def test_resolve_needs_code_or_file(capsys: pytest.CaptureFixture[str]) -> None:
    rec = ok({})
    assert run(rec, "scan", "resolve") == 2
    assert run(rec, "scan", "resolve", "1", "--file", "x") == 2
    assert run(rec, "scan", "resolve", "1", "--hint", "movie") == 2
    assert rec.requests == []


# ---------- scan resolve --file ----------


def test_file_batch_table_in_order_exit_6_on_error(
    tmp_path: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    f = tmp_path / "codes.txt"
    f.write_text("# header\n\n1230\n  1239  \n5551,film\n")
    rec = batch_rec()
    assert run(rec, "scan", "resolve", "--file", str(f), "--hint", "BOOK") == 6
    assert [r.url.path for r in rec.requests] == [BATCH]
    assert rec.sent()["codes"] == [
        {"raw_code": "1230", "media_hint": "BOOK"},
        {"raw_code": "1239", "media_hint": "BOOK"},
        {"raw_code": "5551", "media_hint": "FILM"},
    ]
    cap = capsys.readouterr()
    rows = [line for line in cap.out.splitlines() if line[:1].isdigit() and "codes," not in line]
    assert [r.split()[:2] for r in rows] == [["3", "1230"], ["4", "1239"], ["5", "5551"]]
    assert "OWNED" in rows[0] and "DVD owned=2" in rows[0]
    assert "INVALID_IDENTIFIER (expected check digit 8)" in rows[1]
    assert "NONE" in rows[2]
    assert "3 codes, 1 with errors" in cap.out
    assert "1 of 3 codes could not be resolved" in cap.err


def test_file_all_resolved_exit_0(tmp_path: Any) -> None:
    f = tmp_path / "c.txt"
    f.write_text("10\n11\n")
    assert run(batch_rec(), "scan", "resolve", "--file", str(f)) == 0


def test_file_51_codes_is_two_calls_merged_json(
    tmp_path: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    f = tmp_path / "c.txt"
    f.write_text("\n".join(f"{i:03d}0" for i in range(51)))
    rec = batch_rec()
    assert run(rec, "scan", "resolve", "--file", str(f), "--json") == 0
    assert [len(json.loads(r.content)["codes"]) for r in rec.requests] == [50, 1]
    results = json.loads(capsys.readouterr().out)["results"]
    assert len(results) == 51
    assert [r["input"]["raw"] for r in results] == [f"{i:03d}0" for i in range(51)]


def test_file_json_with_errors_prints_all_and_exits_6(
    tmp_path: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    f = tmp_path / "c.txt"
    f.write_text("10\n19\n20\n")
    assert run(batch_rec(), "scan", "resolve", "--file", str(f), "--json") == 6
    results = json.loads(capsys.readouterr().out)["results"]
    assert [("error" in r) for r in results] == [False, True, False]


def test_file_from_stdin(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("10\n11,tv_series\n"))
    rec = batch_rec()
    assert run(rec, "scan", "resolve", "--file", "-") == 0
    assert rec.sent()["codes"][1] == {"raw_code": "11", "media_hint": "TV_SERIES"}


@pytest.mark.parametrize(
    "text",
    ["", "# only a comment\n\n", "10,movie\n", "10,film,extra\n", "x" * 65 + "\n"],
)
def test_file_bad_input_is_usage_error_without_network(tmp_path: Any, text: str) -> None:
    f = tmp_path / "c.txt"
    f.write_text(text)
    rec = batch_rec()
    assert run(rec, "scan", "resolve", "--file", str(f)) == 2
    assert rec.requests == []


def test_file_missing_and_addon_are_usage_errors(tmp_path: Any) -> None:
    rec = batch_rec()
    assert run(rec, "scan", "resolve", "--file", str(tmp_path / "nope")) == 2
    f = tmp_path / "c.txt"
    f.write_text("10\n")
    assert run(rec, "scan", "resolve", "--file", str(f), "--addon", "12") == 2
    assert rec.requests == []


def test_file_batch_performs_no_writes(tmp_path: Any) -> None:
    f = tmp_path / "c.txt"
    f.write_text("\n".join(str(i) for i in range(120)))
    rec = batch_rec()
    run(rec, "scan", "resolve", "--file", str(f))
    assert len(rec.requests) == 3
    assert {(r.method, r.url.path) for r in rec.requests} == {("POST", BATCH)}
    for r in rec.requests:
        assert "idempotency-key" not in {h.lower() for h in r.headers}
        assert not r.url.query


def test_file_request_level_422_exits_6(tmp_path: Any) -> None:
    f = tmp_path / "c.txt"
    f.write_text("10\n")
    err = {
        "error": {"code": "VALIDATION_FAILED", "message": "bad", "details": {}, "request_id": "r"}
    }
    assert run(ok(err, 422), "scan", "resolve", "--file", str(f), "--scheme", "bogus") == 6


# ---------- scan add ----------

COMMITTED = {
    "work": {"id": WORK, "ui_url": "/works/w"},
    "release": {"id": REL, "ui_url": "/releases/r"},
    "holding": {"id": "h1", "ui_url": "/holdings/h"},
    "identifier": {
        "id": "i1",
        "scheme": "UPC_A",
        "normalized_value": "099999000108",
        "validation_state": "VALID",
    },
    "created": {
        "work": True,
        "release": True,
        "holding": True,
        "additional_works": [],
        "identifier": True,
    },
    "warnings": [{"code": "UPC_A_AS_EAN13", "message": "msg", "details": {}}],
}


def test_add_new_work_new_release_body_and_output(capsys: pytest.CaptureFixture[str]) -> None:
    rec = ok(COMMITTED, 201)
    code = run(
        rec,
        "scan",
        "add",
        "0099999000108",
        "--symbology",
        "ean_13",
        "--hint",
        "film",
        "--work-type",
        "film",
        "--work-title",
        "Harbor Lights",
        "--work-year",
        "2001",
        "--creator",
        "Ada:director",
        "--format",
        "DVD:2",
        "--release-display-name",
        "DVD",
        "--location",
        LOC,
        "--condition",
        "good",
        "--idempotency-key",
        "k-1",
    )
    assert code == 0
    assert rec.last.url.path == COMMIT and rec.last.url.query == b""
    assert rec.last.headers["Idempotency-Key"] == "k-1"
    assert rec.sent() == {
        "work": {
            "mode": "new",
            "type": "FILM",
            "title": "Harbor Lights",
            "original_year": 2001,
            "creators": [{"name": "Ada", "role": "DIRECTOR"}],
        },
        "release": {
            "mode": "new",
            "display_name": "DVD",
            "formats": [{"code": "DVD", "quantity": 2}],
        },
        "holding": {"location_id": LOC, "condition": "GOOD"},
        "scan": {"raw_code": "0099999000108", "symbology": "ean_13", "media_hint": "FILM"},
    }
    cap = capsys.readouterr()
    assert "idempotency-key: k-1" in cap.err
    assert "identifier UPC_A 099999000108  stored  [VALID]" in cap.out
    assert "warning UPC_A_AS_EAN13" in cap.out
    assert "idempotency key: k-1" in cap.out


def test_add_defaults_physical_holding_and_generated_key(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rec = ok(COMMITTED, 201)
    assert run(rec, "scan", "add", "9780306406157", "--work-type", "book", "--work-title", "T") == 0
    sent = rec.sent()
    assert sent["holding"] == {"ownership_kind": "PHYSICAL"}
    assert sent["release"] == {"mode": "new"}
    assert sent["scan"] == {"raw_code": "9780306406157"}
    key = rec.last.headers["Idempotency-Key"]
    assert f"idempotency-key: {key}" in capsys.readouterr().err


def test_add_existing_work_and_release_flags() -> None:
    rec = ok(COMMITTED, 201)
    assert (
        run(
            rec,
            "scan",
            "add",
            "1",
            "--work-id",
            WORK,
            "--release-id",
            REL,
            "--no-holding",
            "--accept-invalid",
            "--acknowledge-duplicates",
            "--source",
            "manual_entry",
            "--addon",
            "12",
        )
        == 0
    )
    assert rec.sent() == {
        "work": {"mode": "existing", "work_id": WORK},
        "release": {"mode": "existing", "release_id": REL},
        "acknowledge_duplicates": True,
        "scan": {"raw_code": "1", "addon": "12", "source": "MANUAL_ENTRY", "accept_invalid": True},
    }


def test_add_dry_run_and_file_base(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    f = tmp_path / "e.json"
    f.write_text(json.dumps({"work": {"mode": "new", "type": "BOOK", "title": "X"}}))
    dry = {**COMMITTED, "dry_run": True, "requires_review": False, "review": None}
    rec = ok(dry, 200)
    assert (
        run(
            rec,
            "scan",
            "add",
            "1",
            "--file",
            str(f),
            "--set",
            'holding={"notes": "n"}',
            "--dry-run",
        )
        == 0
    )
    assert rec.last.url.query == b"dry_run=true"
    assert rec.sent()["work"] == {"mode": "new", "type": "BOOK", "title": "X"}
    assert rec.sent()["holding"] == {"notes": "n"}
    out = capsys.readouterr().out
    assert "DRY RUN" in out and "would store" in out


@pytest.mark.parametrize(
    "argv",
    [
        ["--work-id", WORK, "--work-title", "T"],
        ["--release-id", REL, "--format", "DVD"],
        ["--no-holding", "--location", LOC],
        ["--hint", "movie"],
    ],
)
def test_add_conflicting_flags_are_usage_errors(argv: list[str]) -> None:
    rec = ok(COMMITTED, 201)
    assert run(rec, "scan", "add", "1", *argv) == 2
    assert rec.requests == []


def test_add_replayed_is_reported(capsys: pytest.CaptureFixture[str]) -> None:
    rec = ok(COMMITTED, 201, {"Idempotent-Replayed": "true"})
    assert run(rec, "scan", "add", "1", "--work-title", "T", "--idempotency-key", "k") == 0
    assert "replayed" in capsys.readouterr().out


def test_add_possible_duplicate_exit_5_with_hint(capsys: pytest.CaptureFixture[str]) -> None:
    body = {
        "error": {
            "code": "POSSIBLE_DUPLICATE",
            "message": "A release with this identifier already exists.",
            "details": {
                "matches": [
                    {
                        "release_id": REL,
                        "work_ids": [WORK],
                        "scheme": "UPC_A",
                        "normalized_value": "099999000078",
                        "owned_count": 1,
                    }
                ]
            },
            "hint": "server hint",
            "request_id": "req_9",
        }
    }
    assert run(ok(body, 409), "scan", "add", "99", "--work-title", "T") == 5
    err = capsys.readouterr().err
    assert "POSSIBLE_DUPLICATE" in err
    assert f"existing release {REL}" in err
    assert "--release-id" in err and "--acknowledge-duplicates" in err


def test_add_invalid_identifier_exit_6(capsys: pytest.CaptureFixture[str]) -> None:
    assert run(ok(invalid(), 400), "scan", "add", "1") == 6
    assert "expected check digit: 8" in capsys.readouterr().err
    assert "token" not in cli.main.__doc__.lower() if cli.main.__doc__ else True


def test_scan_never_puts_token_in_argv() -> None:
    assert ENV["ACCESSION_TOKEN"].startswith("acc_")
    assert run(ok({}), "scan", "resolve", "1", "--token", "x") == 2
