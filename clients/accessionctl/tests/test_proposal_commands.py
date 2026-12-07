"""M6 proposal and change-feed commands, and --review-fallback, against httpx.MockTransport."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from accessionctl import proposal_commands
from accessionctl.client import AccessionClient, ApiError
from tests.test_catalog_commands import HOLD, REL, TOKEN, URL, WORK, Rec, err, ok, run

PID = "6a0d0000-0000-4000-8000-000000000001"
PROPOSAL_CREATE: dict[str, Any] = {
    "rationale": "The disc says Blu-ray.",
    "operations": [
        {
            "command": "UpdateRelease",
            "target_entity_type": "release",
            "target_id": REL,
            "expected_revision": 3,
            "payload": {"formats": [{"code": "BLU_RAY", "quantity": 1}]},
        }
    ],
}
FILED: dict[str, Any] = {
    "proposal_id": PID,
    "status": "PENDING",
    "origin": "REVIEW_FALLBACK",
    "reasons": ["UNVERIFIED_RELEASE_MAPPING"],
    "ui_url": "/review/" + PID,
    "warnings": [],
}
VIEW: dict[str, Any] = {
    "id": PID,
    "status": "PENDING",
    "origin": "DIRECT",
    "submitter": {"kind": "agent", "id": "x", "label": "agent:malcador"},
    "sponsor": {"kind": "user", "id": "y", "label": "user:ben"},
    "rationale": "The disc says Blu-ray.",
    "review_reasons": ["USER_CONFIRMED_FIELD_CHANGE"],
    "operations": [
        {
            "seq": 1,
            "command": "UpdateRelease",
            "target_entity_type": "release",
            "target_id": REL,
            "expected_revision": 3,
            "current_revision": 4,
            "stale": True,
            "diff": [
                {
                    "field": "formats",
                    "original": [{"code": "DVD", "quantity": 1}],
                    "current": [{"code": "DVD", "quantity": 2}],
                    "proposed": [{"code": "BLU_RAY", "quantity": 1}],
                }
            ],
        }
    ],
    "stale": True,
    "revision": 1,
    "ui_url": "/review/" + PID,
}
REVIEW_REQUIRED = {
    "error": {
        "code": "REVIEW_REQUIRED",
        "message": "needs review",
        "details": {"reasons": ["UNVERIFIED_RELEASE_MAPPING"], "proposal": PROPOSAL_CREATE},
        "hint": None,
        "request_id": "req_1",
    }
}


def write_json(tmp_path: Path, body: Any) -> str:
    path = tmp_path / "p.json"
    path.write_text(json.dumps(body))
    return str(path)


# --- proposal create -----------------------------------------------------------------------


def test_proposal_create_posts_details_proposal_unchanged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rec = ok(VIEW, 201)
    assert run(rec, "proposal", "create", "--file", write_json(tmp_path, PROPOSAL_CREATE)) == 0
    req = rec.last
    assert (req.method, req.url.path, req.url.query) == ("POST", "/api/v1/proposals", b"")
    assert rec.sent() == PROPOSAL_CREATE
    assert req.headers["Idempotency-Key"]
    out = capsys.readouterr().out
    assert PID in out and "PENDING" in out
    assert TOKEN not in out


def test_proposal_create_dry_run_and_key(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rec = ok(VIEW, 200)
    code = run(
        rec,
        "proposal",
        "create",
        "--file",
        write_json(tmp_path, PROPOSAL_CREATE),
        "--dry-run",
        "--idempotency-key",
        "k-9",
    )
    assert code == 0
    assert rec.last.url.params["dry_run"] == "true"
    assert rec.last.headers["Idempotency-Key"] == "k-9"
    assert "DRY RUN" in capsys.readouterr().out


def test_proposal_create_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    import io

    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(PROPOSAL_CREATE)))
    rec = ok(VIEW, 201)
    assert run(rec, "proposal", "create", "--file", "-") == 0
    assert rec.sent() == PROPOSAL_CREATE


def test_proposal_create_bad_file_is_usage_error(tmp_path: Path) -> None:
    rec = ok(VIEW, 201)
    assert run(rec, "proposal", "create", "--file", str(tmp_path / "missing.json")) == 2
    assert not rec.requests


def test_proposal_create_validation_error_exits_6(tmp_path: Path) -> None:
    rec = err(422, "command_not_proposable")
    assert run(rec, "proposal", "create", "--file", write_json(tmp_path, PROPOSAL_CREATE)) == 6


def test_proposal_create_json_mode(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rec = ok(VIEW, 201)
    assert (
        run(rec, "proposal", "create", "--file", write_json(tmp_path, PROPOSAL_CREATE), "--json")
        == 0
    )
    assert json.loads(capsys.readouterr().out)["id"] == PID


# --- proposal list / show / withdraw -------------------------------------------------------


def test_proposal_list_filters_and_paging(capsys: pytest.CaptureFixture[str]) -> None:
    page = {
        "items": [
            {
                "id": PID,
                "status": "PENDING",
                "commands": ["UpdateRelease"],
                "operation_count": 1,
                "stale": True,
                "rationale": "why",
                "submitter": {"label": "agent:malcador"},
            }
        ],
        "total": 1,
        "limit": 10,
        "offset": 5,
    }
    rec = ok(page)
    code = run(
        rec, "proposal", "list", "--status", "pending", "--status", "approved,rejected",
        "--mine", "--limit", "10", "--offset", "5",
    )  # fmt: skip
    assert code == 0
    q = rec.last.url.params
    assert rec.last.url.path == "/api/v1/proposals"
    assert q["status"] == "PENDING,APPROVED,REJECTED"
    assert (q["mine"], q["limit"], q["offset"]) == ("true", "10", "5")
    out = capsys.readouterr().out
    assert PID in out and "UpdateRelease" in out and "STALE" in out


def test_proposal_list_defaults_send_no_filters() -> None:
    rec = ok({"items": [], "total": 0, "limit": 50, "offset": 0})
    assert run(rec, "proposal", "list") == 0
    assert rec.last.url.query == b""


def test_proposal_list_rejects_unknown_status() -> None:
    rec = ok({})
    assert run(rec, "proposal", "list", "--status", "maybe") == 2
    assert not rec.requests


def test_proposal_show_renders_diff(capsys: pytest.CaptureFixture[str]) -> None:
    rec = ok(VIEW)
    assert run(rec, "proposal", "show", PID) == 0
    assert (rec.last.method, rec.last.url.path) == ("GET", f"/api/v1/proposals/{PID}")
    out = capsys.readouterr().out
    for needle in (
        "PENDING",
        "STALE",
        "USER_CONFIRMED_FIELD_CHANGE",
        "UpdateRelease",
        "formats",
        "original",
        "current",
        "proposed",
        "BLU_RAY",
        "expected 3, now 4",
        "/review/" + PID,
    ):
        assert needle in out, needle


def test_proposal_show_not_found_exits_4() -> None:
    assert run(err(404, "NOT_FOUND"), "proposal", "show", PID) == 4


def test_proposal_withdraw_sends_if_match(capsys: pytest.CaptureFixture[str]) -> None:
    rec = ok({**VIEW, "status": "WITHDRAWN"})
    assert run(rec, "proposal", "withdraw", PID, "--expected-revision", "2", "--note", "oops") == 0
    req = rec.last
    assert (req.method, req.url.path) == ("POST", f"/api/v1/proposals/{PID}/withdraw")
    assert req.headers["If-Match"] == '"2"'
    assert req.headers["Idempotency-Key"]
    assert rec.sent() == {"note": "oops"}
    assert "withdrawn" in capsys.readouterr().out.lower()


def test_proposal_withdraw_plain_has_no_precondition() -> None:
    rec = ok({**VIEW, "status": "WITHDRAWN"})
    assert run(rec, "proposal", "withdraw", PID, "--dry-run") == 0
    assert "If-Match" not in rec.last.headers
    assert rec.last.url.params["dry_run"] == "true"
    assert rec.sent() == {}


def test_proposal_withdraw_conflict_exits_5() -> None:
    assert run(err(409, "PROPOSAL_NOT_PENDING"), "proposal", "withdraw", PID) == 5


# --- changes -------------------------------------------------------------------------------

EVENT = {
    "id": "ae11",
    "occurred_at": "2026-11-08T10:05:00.000Z",
    "action": "release.updated",
    "entity_type": "release",
    "entity_id": REL,
    "actor": {"kind": "user", "id": "u", "label": "user:ben"},
    "proposal_id": PID,
    "summary": "Release updated: formats",
}


def test_changes_one_page_prints_next_cursor(capsys: pytest.CaptureFixture[str]) -> None:
    rec = ok({"items": [EVENT], "next_cursor": "YzE6MTI4", "has_more": True})
    code = run(
        rec, "changes", "--cursor", "C0", "--limit", "20",
        "--entity-type", "holding,release", "--work-id", WORK,
    )  # fmt: skip
    assert code == 0
    q = rec.last.url.params
    assert rec.last.url.path == "/api/v1/changes"
    assert (q["cursor"], q["limit"], q["entity_type"], q["work_id"]) == (
        "C0", "20", "holding,release", WORK,
    )  # fmt: skip
    out = capsys.readouterr().out
    assert "release.updated" in out and "next cursor: YzE6MTI4" in out and "more available" in out


def test_changes_json_is_the_body(capsys: pytest.CaptureFixture[str]) -> None:
    rec = ok({"items": [], "next_cursor": "C1", "has_more": False})
    assert run(rec, "changes", "--json") == 0
    assert json.loads(capsys.readouterr().out)["next_cursor"] == "C1"
    assert rec.last.url.query == b""


def test_changes_invalid_cursor_exits_6(capsys: pytest.CaptureFixture[str]) -> None:
    rec = err(422, "invalid_cursor")
    assert run(rec, "changes", "--cursor", "garbage") == 6
    assert "invalid_cursor" in capsys.readouterr().err


def test_changes_invalid_cursor_while_following_exits_6() -> None:
    assert run(err(422, "invalid_cursor"), "changes", "--follow", "--cursor", "x") == 6


def test_changes_limit_out_of_range_is_usage_error() -> None:
    assert run(ok({}), "changes", "--limit", "500") == 2
    assert run(ok({}), "changes", "--interval", "2") == 2
    assert run(ok({}), "changes", "--follow", "--interval", "0") == 2


def follow_rec(pages: list[dict[str, Any]]) -> Rec:
    """Serve ``pages`` in order; a further request is a test bug."""
    it = iter(pages)
    return Rec(lambda _r: httpx.Response(200, json=next(it)))


def test_follow_uses_returned_cursor_and_ctrl_c_exits_0(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rec = follow_rec(
        [
            {"items": [EVENT], "next_cursor": "C1", "has_more": True},  # drains without sleeping
            {"items": [{**EVENT, "id": "ae12"}], "next_cursor": "C2", "has_more": False},
            {"items": [], "next_cursor": "C2", "has_more": False},
        ]
    )
    sleeps: list[float] = []

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 3:
            raise KeyboardInterrupt

    monkeypatch.setattr(proposal_commands, "_sleep", fake_sleep)
    assert run(rec, "changes", "--follow", "--interval", "0.5") == 0
    assert [r.url.params.get("cursor") for r in rec.requests] == [None, "C1", "C2"]
    assert sleeps == [proposal_commands.PAGE_DELAY, 0.5, 0.5]
    cap = capsys.readouterr()
    assert cap.out.count("release.updated") == 2
    assert "resume with: --cursor C2" in cap.err
    assert "Traceback" not in cap.err


def test_follow_interrupt_during_request_exits_0(capsys: pytest.CaptureFixture[str]) -> None:
    def boom(_r: httpx.Request) -> httpx.Response:
        raise KeyboardInterrupt

    assert run(Rec(boom), "changes", "--follow") == 0
    assert "Traceback" not in capsys.readouterr().err


def test_follow_json_is_ndjson(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rec = follow_rec(
        [{"items": [EVENT, {**EVENT, "id": "ae12"}], "next_cursor": "C1", "has_more": False}]
    )

    def stop(_s: float) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(proposal_commands, "_sleep", stop)
    assert run(rec, "changes", "--follow", "--json", "--cursor", "C0") == 0
    lines = capsys.readouterr().out.splitlines()
    assert [json.loads(line)["id"] for line in lines] == ["ae11", "ae12"]
    assert rec.requests[0].url.params["cursor"] == "C0"


def _flaky(first: httpx.Response, page: dict[str, Any]) -> Rec:
    calls = iter([first, httpx.Response(200, json=page)])
    return Rec(lambda _r: next(calls))


def _stop_after_first_poll(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    sleeps: list[float] = []

    def fake(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise KeyboardInterrupt

    monkeypatch.setattr(proposal_commands, "_sleep", fake)
    return sleeps


def test_follow_recovers_from_503_maintenance(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sleeps = _stop_after_first_poll(monkeypatch)
    down = httpx.Response(
        503, json={"error": {"code": "MAINTENANCE_IN_PROGRESS", "message": "m", "request_id": "r"}}
    )
    rec = _flaky(down, {"items": [EVENT], "next_cursor": "C1", "has_more": False})
    assert run(rec, "changes", "--follow", "--interval", "3") == 0
    assert sleeps == [1.0, 3.0]
    cap = capsys.readouterr()
    assert cap.out.count("release.updated") == 1
    assert cap.err.count("retrying in") == 1
    assert "resume with: --cursor C1" in cap.err


def test_follow_honours_retry_after_on_429(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sleeps = _stop_after_first_poll(monkeypatch)
    limited = httpx.Response(
        429,
        headers={"Retry-After": "7"},
        json={"error": {"code": "RATE_LIMITED", "message": "m", "request_id": "r"}},
    )
    rec = _flaky(limited, {"items": [], "next_cursor": "C9", "has_more": False})
    assert run(rec, "changes", "--follow", "--cursor", "C0") == 0
    assert sleeps[0] == 7.0
    assert "retrying in 7s" in capsys.readouterr().err


def test_follow_retries_network_errors_with_growing_backoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleeps = _stop_after_first_poll(monkeypatch)
    n = {"i": 0}

    def handler(_r: httpx.Request) -> httpx.Response:
        n["i"] += 1
        if n["i"] <= 2:
            raise httpx.ConnectError("down")
        return httpx.Response(200, json={"items": [], "next_cursor": "C", "has_more": False})

    sleeps_seen = sleeps
    assert run(Rec(handler), "changes", "--follow") == 0
    assert sleeps_seen[:2] == [1.0, 2.0]


@pytest.mark.parametrize(
    ("status", "code", "exit_code"), [(401, "UNAUTHENTICATED", 3), (422, "invalid_cursor", 6)]
)
def test_follow_non_retryable_prints_cursor_and_exits(
    status: int, code: str, exit_code: int, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(err(status, code), "changes", "--follow", "--cursor", "C5") == exit_code
    assert "resume with: --cursor C5" in capsys.readouterr().err


# R2-03: Retry-After of 0 or below cannot spin, a non-finite one falls back to the backoff, and
# a request that could not be built is not retried at all.


def _limited(retry_after: str) -> ApiError:
    return ApiError(429, "RATE_LIMITED", "m", retry_after=retry_after)


@pytest.mark.parametrize(
    ("retry_after", "failures", "delay"),
    [
        ("7", 1, 7.0),
        ("0", 1, proposal_commands.RETRY_BASE),
        ("-30", 1, proposal_commands.RETRY_BASE),
        ("0.01", 1, proposal_commands.RETRY_BASE),
        ("100000", 1, proposal_commands.RETRY_AFTER_CAP),
        ("nan", 3, 4.0),
        ("inf", 3, 4.0),
        ("-inf", 2, 2.0),
        ("Wed, 21 Oct 2026 07:28:00 GMT", 2, 2.0),
    ],
)
def test_retry_delay_is_bounded_and_finite(retry_after: str, failures: int, delay: float) -> None:
    assert proposal_commands._retry_delay(_limited(retry_after), failures) == delay


@pytest.mark.parametrize("retry_after", ["0", "-5", "nan"])
def test_follow_with_a_degenerate_retry_after_waits_and_recovers(
    retry_after: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sleeps = _stop_after_first_poll(monkeypatch)
    limited = httpx.Response(
        429,
        headers={"Retry-After": retry_after},
        json={"error": {"code": "RATE_LIMITED", "message": "m", "request_id": "r"}},
    )
    rec = _flaky(limited, {"items": [], "next_cursor": "C9", "has_more": False})
    assert run(rec, "changes", "--follow", "--cursor", "C0") == 0
    assert sleeps[0] == proposal_commands.RETRY_BASE
    assert "retrying in 1s" in capsys.readouterr().err


def test_a_request_that_cannot_be_built_is_not_retried(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(proposal_commands, "_sleep", sleeps.append)
    calls: list[str] = []

    def unbuildable(_client: Any, path: str, _params: Any) -> Any:
        # What AccessionClient.request raises when httpx cannot build the request (the CLI's
        # token check keeps a bad header from getting this far, so it is injected here).
        calls.append(path)
        raise ApiError(0, "CLIENT_TRANSPORT_ERROR", "could not build request: X", sent=False)

    monkeypatch.setattr(proposal_commands.operations, "read", unbuildable)
    assert run(Rec(lambda _r: httpx.Response(500)), "changes", "--follow", "--cursor", "C3") == 8
    assert sleeps == [] and len(calls) == 1
    err_text = capsys.readouterr().err
    assert "retrying" not in err_text and "resume with: --cursor C3" in err_text


def test_only_a_build_failure_is_marked_unsent() -> None:
    def down(_r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    up = AccessionClient(URL, TOKEN, transport=httpx.MockTransport(down))
    with up, pytest.raises(ApiError) as sent:
        up.request("GET", "/api/v1/changes")
    # httpx cannot encode a non-ASCII token as a header, so the request is never built.
    bad = AccessionClient(URL, "acc_abcdefghijkl_" + chr(0xE9) * 43)
    with bad, pytest.raises(ApiError) as unsent:
        bad.request("GET", "/api/v1/changes")
    assert (sent.value.status, sent.value.sent) == (0, True)
    assert (unsent.value.status, unsent.value.sent) == (0, False)
    assert proposal_commands._retryable(sent.value)
    assert not proposal_commands._retryable(unsent.value)


# --- --review-fallback ---------------------------------------------------------------------

RELEASE_EDIT = ["release", "edit", REL, "--if-match", "3", "--set", 'formats=[{"code":"BLU_RAY"}]']


@pytest.mark.parametrize(
    ("argv", "method", "path"),
    [
        (["work", "create", "--type", "book", "--title", "T"], "POST", "/api/v1/works"),
        (["work", "edit", WORK, "--if-match", "1", "--title", "T"], "PATCH", f"/api/v1/works/{WORK}"),  # noqa: E501
        (["release", "create", "--set", f"work_id={WORK}"], "POST", "/api/v1/releases"),
        (RELEASE_EDIT, "PATCH", f"/api/v1/releases/{REL}"),
        (["holding", "create", "--set", f"release_id={REL}"], "POST", "/api/v1/holdings"),
        (["holding", "edit", HOLD, "--if-match", "1", "--notes", "n"], "PATCH", f"/api/v1/holdings/{HOLD}"),  # noqa: E501
        (
            ["identifier", "attach", "--release", REL, "--scheme", "ISBN_13", "--value", "9780306406157"],  # noqa: E501
            "POST",
            f"/api/v1/releases/{REL}/identifiers",
        ),
        (["identifier", "delete", "1d000000-0000-4000-8000-000000000002"], "DELETE",
         "/api/v1/identifiers/1d000000-0000-4000-8000-000000000002"),
    ],
)  # fmt: skip
def test_review_fallback_files_a_proposal(
    argv: list[str], method: str, path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    rec = ok(FILED, 202, {"Location": f"/api/v1/proposals/{PID}"})
    assert run(rec, *argv, "--review-fallback", "proposal") == 0
    assert (rec.last.method, rec.last.url.path) == (method, path)
    assert rec.last.url.params["review_fallback"] == "proposal"
    out = capsys.readouterr().out
    assert PID in out and "PENDING" in out and "/review/" + PID in out


def test_review_fallback_json_prints_the_body(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rec = ok(FILED, 202)
    entry = tmp_path / "e.json"
    entry.write_text(json.dumps({"work": {"type": "BOOK", "title": "T"}}))
    assert (
        run(rec, "catalog", "add", "--file", str(entry), "--review-fallback", "proposal", "--json")
        == 0
    )
    assert rec.last.url.params["review_fallback"] == "proposal"
    assert json.loads(capsys.readouterr().out) == FILED


def test_review_fallback_with_dry_run_sends_both(tmp_path: Path) -> None:
    rec = ok(FILED, 202)
    assert run(rec, "work", "create", "--title", "T", "--type", "book", "--dry-run",
               "--review-fallback", "proposal") == 0  # fmt: skip
    assert rec.last.url.params["dry_run"] == "true"
    assert rec.last.url.params["review_fallback"] == "proposal"


def test_scan_add_review_fallback(capsys: pytest.CaptureFixture[str]) -> None:
    rec = ok(FILED, 202)
    code = run(rec, "scan", "add", "9780306406157", "--work-type", "BOOK", "--work-title", "T",
               "--review-fallback", "proposal")  # fmt: skip
    assert code == 0, capsys.readouterr()
    assert rec.last.url.path == "/api/v1/intake/commit"
    assert rec.last.url.params["review_fallback"] == "proposal"
    assert PID in capsys.readouterr().out


def test_no_flag_sends_no_review_fallback_param() -> None:
    rec = ok({"id": WORK, "type": "BOOK", "title": "T", "revision": 1}, 201)
    assert run(rec, "work", "create", "--title", "T", "--type", "book") == 0
    assert "review_fallback" not in rec.last.url.params


def test_review_required_exits_7_and_explains_both_ways(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rec = ok(REVIEW_REQUIRED, 403)
    assert run(rec, *RELEASE_EDIT) == 7
    assert "review_fallback" not in rec.last.url.params
    err_text = capsys.readouterr().err
    assert "--review-fallback proposal" in err_text
    assert "proposal create --file" in err_text
    assert "UNVERIFIED_RELEASE_MAPPING" in err_text


def test_review_required_json_proposal_roundtrips_into_proposal_create(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(ok(REVIEW_REQUIRED, 403), *RELEASE_EDIT, "--json") == 7
    saved = json.loads(capsys.readouterr().err.splitlines()[-1])["error"]["details"]["proposal"]
    rec = ok(VIEW, 201)
    assert run(rec, "proposal", "create", "--file", write_json(tmp_path, saved)) == 0
    assert rec.sent() == PROPOSAL_CREATE


def test_token_never_printed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run(ok(VIEW), "proposal", "show", PID, "--verbose")
    cap = capsys.readouterr()
    assert TOKEN not in cap.out + cap.err
