"""M5 activity and people commands against ``httpx.MockTransport`` (api-contract section 12)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from tests.test_catalog_commands import TOKEN, WORK, WORK_BODY, Rec, err, ok, run

PERSON = "77aa0000-0000-4000-8000-000000000001"
SESSION = "5e550000-0000-4000-8000-000000000007"


def session(**over: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "id": SESSION,
        "person": {"id": PERSON, "display_name": "Ada"},
        "work": {"id": WORK, "type": "BOOK", "title": "The Lantern Keeper"},
        "activity_type": "READ",
        "state": "COMPLETED",
        "tracking_level": "WORK",
        "started_on": None,
        "completed_on": None,
        "release": None,
        "holding": None,
        "is_current": True,
        "allowed_transitions": [],
        "can_edit": True,
        "revision": 1,
        "ui_url": f"/works/{WORK}",
        "warnings": [],
    }
    body.update(over)
    return body


def open_conflict(state: str = "READING", revision: int = 4) -> dict[str, Any]:
    return {
        "error": {
            "code": "ACTIVE_SESSION_EXISTS",
            "message": "Ada already has an open session for this Work.",
            "details": {
                "session_id": SESSION,
                "state": state,
                "revision": revision,
                "person_id": PERSON,
                "work_id": WORK,
            },
            # The server's real hint (api-contract section 12.4, A7, A25).
            "hint": (
                'To finish or end it, resend with "complete_open": true and a terminal state (or '
                f"PATCH /api/v1/activity-sessions/{SESSION}); or, to record a separate past "
                'session, send "alongside_open": true with a terminal state.'
            ),
            "request_id": "req_1",
        }
    }


class FakeServer:
    """``POST /activity-sessions`` with ``complete_open`` as the server does it (section 12.1
    A25): the first call moves the open session (``200``) and stores the result under the key;
    a retry with the same key replays it; with nothing open a new session is logged (``201``)."""

    def __init__(self) -> None:
        self.open = True
        self.stored: dict[str, httpx.Response] = {}
        self.created = 0
        self.rec = Rec(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "POST", "complete_open never PATCHes"
        key = request.headers["Idempotency-Key"]
        if key in self.stored:
            stored = self.stored[key]
            return httpx.Response(
                stored.status_code, json=stored.json(), headers={"Idempotent-Replayed": "true"}
            )
        body = json.loads(request.content)
        if self.open and body.get("complete_open"):
            self.open = False
            resp = httpx.Response(200, json=session(revision=5, moved_open_session=True))
        else:
            self.created += 1
            resp = httpx.Response(201, json=session(id="new", moved_open_session=False))
        self.stored[key] = resp
        return resp


# --- log-read ----------------------------------------------------------------------------


def test_log_read_sends_no_dates_by_default(capsys: pytest.CaptureFixture[str]) -> None:
    rec = ok(session(), 201)
    assert run(rec, "activity", "log-read", WORK) == 0
    req = rec.last
    assert req.method == "POST" and req.url.path == "/api/v1/activity-sessions"
    assert rec.sent() == {"state": "COMPLETED", "work_id": WORK}
    assert req.headers["Idempotency-Key"]
    assert "dry_run" not in req.url.params
    cap = capsys.readouterr()
    assert "idempotency-key:" in cap.err
    assert "no date" in cap.out
    assert TOKEN not in cap.out + cap.err


def test_log_read_with_everything() -> None:
    rec = ok(session(), 201)
    code = run(
        rec, "activity", "log-read", WORK, "--person", PERSON, "--state", "dnf",
        "--started", "2026-01-02", "--finished", "2026-02-03", "--release", "r1",
        "--holding", "h1", "--idempotency-key", "k-1",
    )  # fmt: skip
    assert code == 0
    assert rec.sent() == {
        "state": "DID_NOT_FINISH",
        "work_id": WORK,
        "person_id": PERSON,
        "started_on": "2026-01-02",
        "completed_on": "2026-02-03",
        "release_id": "r1",
        "holding_id": "h1",
    }
    assert rec.last.headers["Idempotency-Key"] == "k-1"


@pytest.mark.parametrize("command", ["log-read", "log-watch"])
def test_log_takes_the_work_as_an_option_too(command: str) -> None:
    """api-contract section 12.5 CLI table and the plan spell it ``--work <id>`` (R1-02)."""
    rec = ok(session(), 201)
    code = run(
        rec, "activity", command, "--person", PERSON, "--work", WORK, "--state", "completed",
    )  # fmt: skip
    assert code == 0
    assert rec.sent() == {"state": "COMPLETED", "work_id": WORK, "person_id": PERSON}


@pytest.mark.parametrize("command", ["log-read", "log-watch"])
@pytest.mark.parametrize("argv", [["--work", WORK, WORK], []])
def test_log_needs_exactly_one_work(command: str, argv: list[str]) -> None:
    rec = ok(session(), 201)
    assert run(rec, "activity", command, *argv) == 2
    assert rec.requests == []


def test_log_read_dry_run() -> None:
    rec = ok(session(), 201)
    assert run(rec, "activity", "log-read", WORK, "--dry-run") == 0
    assert rec.last.url.params["dry_run"] == "true"


def test_log_read_json_output(capsys: pytest.CaptureFixture[str]) -> None:
    rec = ok(session(), 201)
    assert run(rec, "activity", "log-read", WORK, "--json") == 0
    assert json.loads(capsys.readouterr().out)["id"] == SESSION


@pytest.mark.parametrize(
    "argv",
    [
        ["--started-on", "2026-13-01"],
        ["--started-on", "June 2026"],
        ["--state", "WATCHING"],
        ["--state", "READING", "--completed-on", "2026-01-01"],
        ["--state", "READING", "--complete-open"],
        ["--state", "READING", "--alongside-open"],
        ["--complete-open", "--alongside-open"],
        ["--started-on", "2026-05-02", "--completed-on", "2026-05-01"],
    ],
)
def test_log_read_usage_errors_make_no_request(argv: list[str]) -> None:
    rec = ok(session(), 201)
    assert run(rec, "activity", "log-read", WORK, *argv) == 2
    assert rec.requests == []


def test_log_read_resolves_unique_title() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/search":
            assert request.url.params["q"] == "Lantern"
            assert request.url.params["type"] == "BOOK"
            return httpx.Response(200, json={"items": [{"id": WORK, "title": "L"}], "total": 1})
        return httpx.Response(201, json=session())

    rec = Rec(handler)
    assert run(rec, "activity", "log-read", "Lantern") == 0
    assert rec.sent()["work_id"] == WORK


def test_log_read_ambiguous_title_lists_candidates_and_writes_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    items = [
        {"id": WORK, "type": "BOOK", "title": "Dune", "original_year": 1965},
        {"id": "5c1d0000-0000-4000-8000-000000000002", "type": "BOOK", "title": "Dune Messiah"},
    ]
    rec = ok({"items": items, "total": 2})
    assert run(rec, "activity", "log-read", "Dune") == 2
    assert [r.method for r in rec.requests] == ["GET"]
    err_text = capsys.readouterr().err
    assert "Dune Messiah" in err_text and WORK in err_text and "nothing was written" in err_text


def test_log_read_no_match_is_not_found() -> None:
    rec = ok({"items": [], "total": 0})
    assert run(rec, "activity", "log-read", "Nothing") == 4
    assert [r.method for r in rec.requests] == ["GET"]


def test_log_watch_searches_films_and_tv(capsys: pytest.CaptureFixture[str]) -> None:
    rec = ok(
        session(work={"id": WORK, "type": "TV_SERIES", "title": "Show"}, tracking_level="SERIES"),
        201,
    )
    assert run(rec, "activity", "log-watch", WORK, "--state", "watching") == 0
    assert rec.sent()["state"] == "WATCHING"
    assert "whole series" in capsys.readouterr().out


def test_log_watch_search_filters_types() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["type"] == "FILM,TV_SERIES"
        return httpx.Response(200, json={"items": [], "total": 0})

    assert run(Rec(handler), "activity", "log-watch", "Alien") == 4


@pytest.mark.parametrize("state", ["PAUSED", "READING", "DNF", "WANT_TO_READ"])
def test_log_watch_offers_only_watch_states(state: str) -> None:
    """WATCH has no PAUSED (domain-model §4.5, review R1-05): refused before any request."""
    rec = ok(session(), 201)
    assert run(rec, "activity", "log-watch", WORK, "--state", state) == 2
    assert rec.requests == []


def test_watch_states_match_the_server() -> None:
    from accessionctl.activity_commands import WATCH_STATES

    assert set(WATCH_STATES) == {"PLAN_TO_WATCH", "WATCHING", "COMPLETED", "STOPPED"}


# --- 409 ACTIVE_SESSION_EXISTS -------------------------------------------------------------


def test_log_read_409_without_complete_open_names_the_session(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rec = ok(open_conflict(), 409)
    assert run(rec, "activity", "log-read", WORK) == 5
    assert [r.method for r in rec.requests] == ["POST"]
    text = capsys.readouterr().err
    assert SESSION in text and "READING" in text and "--complete-open" in text
    assert "--alongside-open" in text  # the two ways on (review R1-01)


def test_log_read_409_for_an_open_state_suggests_no_alongside(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rec = ok(open_conflict(), 409)
    assert run(rec, "activity", "log-read", WORK, "--state", "READING") == 5
    text = capsys.readouterr().err
    assert SESSION in text and "--alongside-open" not in text and "--complete-open" not in text


def test_log_read_alongside_open_sends_the_flag_and_never_patches(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rec = ok(session(is_current=False), 201)
    code = run(
        rec, "activity", "log-read", WORK, "--alongside-open", "--finished", "2019-08-01",
    )  # fmt: skip
    assert code == 0
    assert [r.method for r in rec.requests] == ["POST"]
    assert rec.sent() == {
        "state": "COMPLETED",
        "work_id": WORK,
        "completed_on": "2019-08-01",
        "alongside_open": True,
    }
    assert "Session logged." in capsys.readouterr().out


def test_log_watch_alongside_open_with_stopped() -> None:
    rec = ok(session(), 201)
    assert run(rec, "activity", "log-watch", WORK, "--state", "STOPPED", "--alongside-open") == 0
    assert rec.sent() == {"state": "STOPPED", "work_id": WORK, "alongside_open": True}


def test_complete_open_is_one_post_with_the_flag(capsys: pytest.CaptureFixture[str]) -> None:
    rec = ok(session(revision=5, moved_open_session=True), 200)
    code = run(
        rec, "activity", "log-read", WORK, "--complete-open", "--finished", "2026-03-04",
        "--idempotency-key", "k-1",
    )  # fmt: skip
    assert code == 0
    (post,) = rec.requests
    assert post.method == "POST" and post.url.path == "/api/v1/activity-sessions"
    assert post.headers["Idempotency-Key"] == "k-1"
    assert "If-Match" not in post.headers
    assert json.loads(post.content) == {
        "state": "COMPLETED",
        "work_id": WORK,
        "completed_on": "2026-03-04",
        "complete_open": True,
    }
    cap = capsys.readouterr()
    assert "Session moved the open session" in cap.out
    assert ":complete-open" not in cap.err


def test_complete_open_retry_with_the_same_key_logs_no_second_session(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Review R1-03: a retry after a lost response, with the same --idempotency-key, replays
    the stored move instead of finding nothing open and logging a second COMPLETED session."""
    server = FakeServer()
    argv = ("activity", "log-read", WORK, "--complete-open", "--idempotency-key", "k-1")
    assert run(server.rec, *argv) == 0
    assert run(server.rec, *argv) == 0
    assert [(r.method, r.headers["Idempotency-Key"]) for r in server.rec.requests] == [
        ("POST", "k-1"),
        ("POST", "k-1"),
    ]
    assert server.created == 0
    out = capsys.readouterr().out
    assert out.count("Session moved the open session") == 2
    assert "(replayed stored result)" in out


def test_complete_open_with_nothing_open_logs_a_session(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rec = ok(session(moved_open_session=False), 201)
    assert run(rec, "activity", "log-read", WORK, "--complete-open") == 0
    assert rec.sent() == {"state": "COMPLETED", "work_id": WORK, "complete_open": True}
    assert "Session logged." in capsys.readouterr().out


def test_complete_open_illegal_move_is_the_servers_422_with_a_hint(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A planned session only completes (section 4.5): the server refuses the move."""
    rec = err(
        422,
        "VALIDATION_FAILED",
        errors=[
            {
                "loc": ["body", "state"],
                "code": "invalid_state_transition",
                "message": "From WANT_TO_READ the session can move to READING, COMPLETED, "
                "not DID_NOT_FINISH.",
            }
        ],
    )
    assert run(rec, "activity", "log-read", WORK, "--state", "DNF", "--complete-open") == 6
    assert [r.method for r in rec.requests] == ["POST"]
    assert "--alongside-open" in capsys.readouterr().err


def test_complete_open_sends_no_dates_unless_given() -> None:
    rec = ok(session(moved_open_session=True), 200)
    assert run(rec, "activity", "log-read", WORK, "--complete-open") == 0
    assert rec.sent() == {"state": "COMPLETED", "work_id": WORK, "complete_open": True}


def test_complete_open_dry_run() -> None:
    rec = ok(session(moved_open_session=True, dry_run=True), 200)
    assert run(rec, "activity", "log-read", WORK, "--complete-open", "--dry-run") == 0
    (post,) = rec.requests
    assert post.url.params["dry_run"] == "true"


# --- errors ------------------------------------------------------------------------------


def test_profile_forbidden_is_auth_exit_with_clear_message(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rec = err(403, "PROFILE_FORBIDDEN")
    assert run(rec, "activity", "log-read", WORK, "--person", PERSON) == 3
    text = capsys.readouterr().err
    assert "PROFILE_FORBIDDEN" in text and "people list" in text


def test_date_in_future_is_validation_exit() -> None:
    assert run(err(422, "date_in_future"), "activity", "log-read", WORK) == 6


def test_person_required_is_validation_exit(capsys: pytest.CaptureFixture[str]) -> None:
    assert run(err(422, "person_required"), "activity", "log-read", WORK) == 6
    assert "person_required" in capsys.readouterr().err


def test_show_404() -> None:
    rec = err(404, "NOT_FOUND")
    assert run(rec, "activity", "show", SESSION) == 4
    assert rec.last.url.path == f"/api/v1/activity-sessions/{SESSION}"


# --- list / show / update / summary / people ----------------------------------------------


def test_list_params(capsys: pytest.CaptureFixture[str]) -> None:
    page = {"items": [session(started_on="2026-01-01")], "total": 1, "limit": 5, "offset": 0}
    rec = ok(page)
    code = run(
        rec, "activity", "list", "--person", PERSON, "--work", WORK, "--state", "reading,paused",
        "--state", "dnf", "--work-type", "book", "--current", "--completed-year", "2026",
        "--sort=-started_on", "--limit", "5", "--offset", "10",
    )  # fmt: skip
    assert code == 0
    q = dict(rec.last.url.params)
    assert q == {
        "person_id": PERSON,
        "work_id": WORK,
        "state": "READING,PAUSED,DID_NOT_FINISH",
        "work_type": "BOOK",
        "current": "true",
        "completed_year": "2026",
        "sort": "-started_on",
        "limit": "5",
        "offset": "10",
    }
    out = capsys.readouterr().out
    assert SESSION in out and "1 of 1 sessions" in out


def test_list_without_filters_sends_none() -> None:
    rec = ok({"items": [], "total": 0, "limit": 50, "offset": 0})
    assert run(rec, "activity", "list") == 0
    assert dict(rec.last.url.params) == {}


def test_list_bad_state_is_usage() -> None:
    rec = ok({"items": [], "total": 0})
    assert run(rec, "activity", "list", "--state", "bogus") == 2
    assert rec.requests == []


def test_show(capsys: pytest.CaptureFixture[str]) -> None:
    rec = ok(session(state="READING", allowed_transitions=["PAUSED", "COMPLETED"]))
    assert run(rec, "activity", "show", SESSION) == 0
    out = capsys.readouterr().out
    assert "Ada" in out and "READING" in out and "PAUSED, COMPLETED" in out
    assert "https://catalog.example.lan/works/" in out


def test_update_requires_if_match_or_latest(capsys: pytest.CaptureFixture[str]) -> None:
    rec = ok(session())
    assert run(rec, "activity", "update", SESSION, "--state", "completed") == 2
    assert rec.requests == []
    assert "--if-match" in capsys.readouterr().err


def test_update_with_if_match() -> None:
    rec = ok(session(revision=3))
    code = run(
        rec, "activity", "update", SESSION, "--state", "completed", "--finished", "2026-05-05",
        "--if-match", "2",
    )  # fmt: skip
    assert code == 0
    assert rec.last.method == "PATCH"
    assert rec.last.headers["If-Match"] == '"2"'
    assert rec.sent() == {"state": "COMPLETED", "completed_on": "2026-05-05"}


def test_update_latest_fetches_revision_first() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=session(revision=9))
        return httpx.Response(200, json=session(revision=10))

    rec = Rec(handler)
    assert run(rec, "activity", "update", SESSION, "--started-on", "2026-01-01", "--latest") == 0
    assert [r.method for r in rec.requests] == ["GET", "PATCH"]
    assert rec.last.headers["If-Match"] == '"9"'


def test_update_clear_sends_null_and_nothing_to_change_is_usage() -> None:
    rec = ok(session())
    assert (
        run(rec, "activity", "update", SESSION, "--clear", "completed_on", "--if-match", "1") == 0
    )
    assert rec.sent() == {"completed_on": None}
    assert run(rec, "activity", "update", SESSION, "--if-match", "1") == 2


def test_update_stale_revision_exits_5() -> None:
    assert (
        run(
            err(409, "REVISION_CONFLICT"),
            "activity",
            "update",
            SESSION,
            "--state",
            "paused",
            "--if-match",
            "1",
        )
        == 5
    )


def test_update_dry_run() -> None:
    rec = ok(session())
    assert (
        run(rec, "activity", "update", SESSION, "--state", "paused", "--if-match", "1", "--dry-run")
        == 0
    )
    assert rec.last.url.params["dry_run"] == "true"


def test_update_403_when_view_only() -> None:
    rec = err(403, "PROFILE_FORBIDDEN")
    assert run(rec, "activity", "update", SESSION, "--state", "paused", "--if-match", "1") == 3


def test_set_state_reads_revision() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=session(revision=2))

    rec = Rec(handler)
    assert run(rec, "activity", "set-state", SESSION, "--state", "paused") == 0
    assert [r.method for r in rec.requests] == ["GET", "PATCH"]
    assert rec.sent() == {"state": "PAUSED"}


SUMMARY = {
    "person": {"id": PERSON, "display_name": "Ada"},
    "permission": "edit",
    "summary": {
        "year": 2026,
        "today": "2026-11-07",
        "current": {"reading": 2, "paused": 0},
        "completed_this_year": {"read": 7, "watch": 3},
        "session_count": 20,
    },
    "items": [],
    "total": 20,
}


def test_summary_with_person(capsys: pytest.CaptureFixture[str]) -> None:
    rec = ok(SUMMARY)
    assert run(rec, "activity", "summary", "--person", PERSON) == 0
    assert rec.last.url.path == f"/api/v1/people/{PERSON}/activity"
    out = capsys.readouterr().out
    assert "reading=2" in out and "read=7" in out


def test_summary_defaults_to_token_default_person() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/auth/me":
            return httpx.Response(200, json={"agent": {"default_person_id": PERSON}})
        return httpx.Response(200, json=SUMMARY)

    rec = Rec(handler)
    assert run(rec, "activity", "summary") == 0
    assert rec.last.url.path == f"/api/v1/people/{PERSON}/activity"


def test_summary_without_any_person_is_usage() -> None:
    rec = ok({"actor": {}, "profiles": [], "effective_scopes": []})
    assert run(rec, "activity", "summary") == 2


def test_summary_forbidden_person() -> None:
    assert run(err(403, "PROFILE_FORBIDDEN"), "activity", "summary", "--person", PERSON) == 3


def test_people_list(capsys: pytest.CaptureFixture[str]) -> None:
    page = {
        "items": [
            {"id": PERSON, "display_name": "Ada", "permission": "edit", "can_act_for": True,
             "is_active": True},
            {"id": "p2", "display_name": "Ben", "permission": "view", "can_act_for": False,
             "is_active": False},
        ],
        "total": 2,
        "limit": 50,
        "offset": 0,
    }  # fmt: skip
    rec = ok(page)
    assert run(rec, "people", "list", "--include-inactive") == 0
    assert rec.last.url.params["include_inactive"] == "true"
    out = capsys.readouterr().out
    assert "Ada" in out and "yes" in out and "no" in out and "inactive" in out


# --- work detail -------------------------------------------------------------------------


def test_work_show_prints_activity_block(capsys: pytest.CaptureFixture[str]) -> None:
    body = {
        **WORK_BODY,
        "activity": [
            {
                "person": {"id": PERSON, "display_name": "Ada"},
                "permission": "edit",
                "activity_type": "READ",
                "current_session": session(state="READING", started_on="2026-10-01"),
                "session_count": 2,
                "completed_count": 1,
                "last_completed_on": "2025-03-20",
            }
        ],
    }
    assert run(ok(body), "work", "show", WORK) == 0
    out = capsys.readouterr().out
    assert "activity:" in out and "Ada: READING" in out and "last_completed=2025-03-20" in out


def test_work_show_without_activity_prints_no_block(capsys: pytest.CaptureFixture[str]) -> None:
    assert run(ok({**WORK_BODY, "activity": None}), "work", "show", WORK) == 0
    assert "activity" not in capsys.readouterr().out
