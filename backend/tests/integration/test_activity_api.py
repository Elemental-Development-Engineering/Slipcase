"""Activity sessions over REST (api-contract §12.4-§12.5): validation, the pipeline (dry run,
idempotency, audit, revisions), filters and summaries, INV-17/INV-24 and search filters.

The grant matrix and the gate clauses are in ``test_m5_gate``.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from datetime import date, timedelta
from typing import Any

import pytest
from fastapi import FastAPI

from accession.db.session import Database
from accession.errors import AppError
from accession.schemas.search import SearchQuery
from accession.security.actor import Actor
from accession.services import search as search_service
from accession.services.catalog.views import UiLinks
from tests.catalog_support import audit_rows, fts_rows, new_entry, snapshot
from tests.conftest import SeededUser
from tests.integration.m5_support import (
    API,
    SESSIONS,
    Household,
    error,
    field_codes,
    household,
    ok,
)


@pytest.fixture
def house(app: FastAPI, db: Database, admin: SeededUser) -> Iterator[Household]:
    with household(app, db) as h:
        yield h


# --------------------------------------------------------------------------- create rules


def test_create_validation(house: Household) -> None:
    ada = house.ada
    log = house.log
    assert field_codes(log(ada, work_id=house.lantern, state="WATCHING")) == [
        "state_not_valid_for_work_type"
    ]
    assert field_codes(
        log(ada, work_id=house.lantern, state="READING", completed_on="2026-01-01")
    ) == ["completed_on_requires_terminal_state"]
    assert field_codes(
        log(ada, work_id=house.lantern, state="WANT_TO_READ", started_on="2026-01-01")
    ) == ["started_on_not_allowed_for_planned_state"]
    assert field_codes(
        log(
            ada,
            work_id=house.lantern,
            state="COMPLETED",
            started_on="2026-02-01",
            completed_on="2026-01-01",
        )
    ) == ["completed_before_started"]
    future = (date.today() + timedelta(days=5)).isoformat()
    assert field_codes(log(ada, work_id=house.lantern, state="READING", started_on=future)) == [
        "date_in_future"
    ]
    # activity_type is derived, never sent (A12); unknown fields are refused
    assert (
        ada.post(
            SESSIONS, {"work_id": house.lantern, "state": "READING", "activity_type": "READ"}
        ).status_code
        == 422
    )
    assert error(log(ada, work_id="00000000-0000-4000-8000-000000000000", state="READING"), 404)
    url = log(ada, work_id=house.lantern, state="READING", external_reference_url="ftp://x")
    assert error(url, 422)["details"]["errors"][0]["loc"] == ["body", "external_reference_url"]


def test_context_rules_inv17(house: Household) -> None:
    ada = house.ada
    other = ok(ada.post(f"{API}/catalog-entries", new_entry("Other Book")), 201)
    wrong_release = house.log(
        ada, work_id=house.lantern, state="READING", release_id=other["release"]["id"]
    )
    assert field_codes(wrong_release) == ["release_does_not_contain_work"]
    mismatch = house.log(
        ada,
        work_id=house.lantern,
        state="READING",
        holding_id=house.lantern_copy,
        release_id=other["release"]["id"],
    )
    assert field_codes(mismatch) == ["release_does_not_match_holding"]
    by_copy = ok(
        house.log(ada, work_id=house.lantern, state="READING", holding_id=house.lantern_copy), 201
    )
    assert by_copy["release"]["id"] == house.lantern_release
    assert by_copy["holding"] == {
        "id": house.lantern_copy,
        "ownership_kind": "PHYSICAL",
        "status": "OWNED",
    }


def test_person_resolution(house: Household) -> None:
    # An agent without a default person must say whose activity it is (A13).
    agent = house.agent(
        sponsor=house.ada.user_id,
        scopes=["activity:write", "activity:read"],
        grants=[{"person_id": house.p_cleo, "permission": "edit"}],
    )
    assert field_codes(house.log(agent, work_id=house.atlas, state="READING")) == [
        "person_required"
    ]
    made = ok(house.log(agent, person_id=house.p_cleo, work_id=house.atlas, state="READING"), 201)
    assert made["person"]["display_name"] == "Cleo"
    unknown = house.log(
        house.ada,
        person_id="00000000-0000-4000-8000-000000000000",
        work_id=house.atlas,
        state="READING",
    )
    assert error(unknown, 404)["details"]["resource_type"] == "person"


def test_any_create_while_open_is_409_unless_alongside_open(house: Household) -> None:
    """A7 (review R1-01): a terminal create no longer slips past the open session and hides it."""
    ben = house.ben
    reading = ok(house.log(ben, work_id=house.lantern, state="READING"), 201)
    for state in ("COMPLETED", "DID_NOT_FINISH", "READING", "PAUSED", "WANT_TO_READ"):
        refused = error(house.log(ben, work_id=house.lantern, state=state), 409)
        assert refused["code"] == "ACTIVE_SESSION_EXISTS"
        assert refused["details"] == {
            "session_id": reading["id"],
            "state": "READING",
            "revision": 1,
            "person_id": house.p_ben,
            "work_id": house.lantern,
        }
        assert '"alongside_open": true' in refused["hint"]
    # Only one session may be open: alongside_open is for a separate terminal session.
    assert field_codes(
        house.log(ben, work_id=house.lantern, state="PAUSED", alongside_open=True)
    ) == ["alongside_open_requires_terminal_state"]

    # A separate past read, undated: it is logged, and the open session stays current/visible.
    past = ok(house.log(ben, work_id=house.lantern, state="COMPLETED", alongside_open=True), 201)
    assert past["state"] == "COMPLETED" and past["is_current"] is False
    assert ok(ben.get(f"{SESSIONS}/{reading['id']}"))["is_current"] is True
    summary = ok(ben.get(f"{API}/people/{house.p_ben}/activity"))["summary"]
    assert summary["current"]["reading"] == 1 and summary["session_count"] == 2
    current = ok(ben.get(SESSIONS, work_id=house.lantern, current="true"))
    assert [s["id"] for s in current["items"]] == [reading["id"]]
    entry = ok(ben.get(f"{API}/works/{house.lantern}"))["activity"][0]
    assert entry["current_session"]["id"] == reading["id"] and entry["completed_count"] == 1
    found = ok(ben.get(f"{API}/search", activity_person_id=house.p_ben, activity_state="READING"))
    assert [w["id"] for w in found["items"]] == [house.lantern]
    # The open session still blocks a second open one, and alongside_open on a terminal create
    # with no open session is harmless.
    assert error(house.log(ben, work_id=house.lantern, state="READING"), 409)
    ok(house.log(ben, work_id=house.atlas, state="COMPLETED", alongside_open=True), 201)


# --------------------------------------------------------------------------- complete_open (A25)


def _sessions(house: Household, work_id: str, person_id: str) -> list[dict[str, Any]]:
    page = ok(house.ada.get(SESSIONS, work_id=work_id, person_id=person_id))
    items: list[dict[str, Any]] = page["items"]
    return items


def test_complete_open_moves_the_open_session_and_keeps_what_was_not_sent(
    house: Household, db: Database
) -> None:
    """A25 (review R1-01/R1-03): one POST moves the open session to the terminal state, along a
    legal move, setting only the fields given; a null is "not given", never "clear"."""
    ben = house.ben
    reading = ok(
        house.log(
            ben,
            work_id=house.lantern,
            state="READING",
            started_on="2026-01-02",
            holding_id=house.lantern_copy,
            external_reference_url="https://example.org/lantern",
        ),
        201,
    )
    assert reading["moved_open_session"] is False
    hint = error(house.log(ben, work_id=house.lantern, state="COMPLETED"), 409)["hint"]
    assert '"complete_open": true' in hint
    moved = house.log(
        ben,
        work_id=house.lantern,
        state="COMPLETED",
        complete_open=True,
        completed_on="2026-02-03",
        started_on=None,
        holding_id=None,
        release_id=None,
        external_reference_url=None,
    )
    body = ok(moved, 200)
    assert "Location" not in moved.headers
    assert body["id"] == reading["id"] and body["moved_open_session"] is True
    assert body["state"] == "COMPLETED" and body["revision"] == 2
    assert body["started_on"] == "2026-01-02"  # null: kept
    assert body["completed_on"] == "2026-02-03"  # given: set
    assert body["holding"]["id"] == house.lantern_copy
    assert body["release"]["id"] == house.lantern_release
    assert body["external_reference_url"] == "https://example.org/lantern"
    assert [s["id"] for s in _sessions(house, house.lantern, house.p_ben)] == [reading["id"]]
    (row,) = audit_rows(db, action="activity_session.updated")
    assert row["before"] == {"state": "READING", "completed_on": None}
    assert "READING → COMPLETED" in row["summary"] and row["person_id"] == house.p_ben

    # A date the caller gives overwrites the stored one (it is a move, then a correction).
    paused = ok(house.log(ben, work_id=house.atlas, state="PAUSED", started_on="2026-01-05"), 201)
    ended = ok(
        house.log(
            ben,
            work_id=house.atlas,
            state="DID_NOT_FINISH",
            complete_open=True,
            started_on="2026-01-04",
        )
    )
    assert ended["id"] == paused["id"] and ended["state"] == "DID_NOT_FINISH"
    assert ended["started_on"] == "2026-01-04" and ended["completed_on"] is None
    # Rules are checked against the resulting row: a completion before the stored start fails.
    ok(house.log(ben, work_id=house.atlas, state="READING", started_on="2026-03-01"), 201)
    assert field_codes(
        house.log(
            ben,
            work_id=house.atlas,
            state="COMPLETED",
            complete_open=True,
            completed_on="2026-02-01",
        )
    ) == ["completed_before_started"]


def test_complete_open_retry_with_the_same_key_replays_the_move(
    house: Household, db: Database
) -> None:
    """Review R1-03: the move is stored under the request's one idempotency record, so a retry
    after a lost response replays it instead of logging a second COMPLETED session."""
    ada = house.ada
    open_session = ok(house.log(ada, work_id=house.atlas, state="READING"), 201)
    body = {"work_id": house.atlas, "state": "COMPLETED", "complete_open": True}
    key = {"Idempotency-Key": "finish-atlas-1"}
    before = snapshot(db)
    dry = ok(ada.post(f"{SESSIONS}?dry_run=true", body, headers=key))
    assert dry["dry_run"] is True and dry["id"] == open_session["id"]
    assert dry["state"] == "COMPLETED" and dry["moved_open_session"] is True
    assert snapshot(db) == before  # nothing written, the key not consumed
    first = ada.post(SESSIONS, body, headers=key)
    assert first.status_code == 200 and first.json()["id"] == open_session["id"]
    for _ in range(2):
        replay = ada.post(SESSIONS, body, headers=key)
        assert replay.status_code == 200 and replay.json() == first.json()
        assert replay.headers["Idempotent-Replayed"] == "true"
    stored = _sessions(house, house.atlas, house.p_ada)
    assert [(s["id"], s["state"]) for s in stored] == [(open_session["id"], "COMPLETED")]
    assert len(audit_rows(db, action="activity_session.updated")) == 1
    assert len(audit_rows(db, action="activity_session.created")) == 1
    # The same key with another body is a mismatch, not a new write.
    other = ada.post(SESSIONS, {**body, "completed_on": "2026-03-01"}, headers=key)
    assert error(other, 409)["code"] == "IDEMPOTENCY_MISMATCH"
    # Without the key, a second "finish it" finds nothing open and logs a new session (reread).
    reread = ok(ada.post(SESSIONS, body), 201)
    assert reread["moved_open_session"] is False and reread["id"] != open_session["id"]


def test_complete_open_rules(house: Household) -> None:
    """No open session: create as usual (201). Terminal state only, never with alongside_open,
    the edit grant on the person, and only along a legal move."""
    ben = house.ben
    created = house.log(ben, work_id=house.atlas, state="COMPLETED", complete_open=True)
    assert ok(created, 201)["moved_open_session"] is False
    assert created.headers["Location"] == f"{SESSIONS}/{created.json()['id']}"

    ok(house.log(ben, work_id=house.lantern, state="WANT_TO_READ"), 201)
    assert field_codes(
        house.log(ben, work_id=house.lantern, state="READING", complete_open=True)
    ) == ["complete_open_requires_terminal_state"]
    assert field_codes(
        house.log(
            ben, work_id=house.lantern, state="COMPLETED", complete_open=True, alongside_open=True
        )
    ) == ["complete_open_excludes_alongside_open"]
    # WANT_TO_READ may move to READING or COMPLETED only (domain-model §4.5).
    illegal = error(
        house.log(ben, work_id=house.lantern, state="DID_NOT_FINISH", complete_open=True), 422
    )
    (issue,) = illegal["details"]["errors"]
    assert issue["code"] == "invalid_state_transition" and issue["loc"] == ["body", "state"]
    assert [s["state"] for s in _sessions(house, house.lantern, house.p_ben)] == ["WANT_TO_READ"]
    # Ben may view Cleo but not edit her: 403 before anything is looked at.
    ok(house.log(house.ada, person_id=house.p_cleo, work_id=house.lantern, state="READING"), 201)
    refused = house.log(
        ben, person_id=house.p_cleo, work_id=house.lantern, state="COMPLETED", complete_open=True
    )
    assert error(refused, 403)["code"] == "PROFILE_FORBIDDEN"
    assert [s["state"] for s in _sessions(house, house.lantern, house.p_cleo)] == ["READING"]
    assert field_codes(
        house.log(ben, work_id=house.lantern, state="COMPLETED", complete_open="yes")
    ) == ["bool_type"]


def test_inactive_person_keeps_history_but_takes_no_new_activity(house: Household) -> None:
    session = ok(
        house.log(house.ada, person_id=house.p_cleo, work_id=house.atlas, state="READING"), 201
    )
    ok(house.ada.patch(f"{API}/people/{house.p_cleo}", {"is_active": False}))
    assert field_codes(
        house.log(house.ada, person_id=house.p_cleo, work_id=house.lantern, state="READING")
    ) == ["person_inactive"]
    patch = house.ada.patch(f"{SESSIONS}/{session['id']}", {"state": "PAUSED"}, revision=1)
    assert field_codes(patch) == ["person_inactive"]
    assert ok(house.ben.get(f"{SESSIONS}/{session['id']}"))["state"] == "READING"
    # Read-only means read-only: no edit affordance for any client (R2-01).
    got = ok(house.ben.get(f"{SESSIONS}/{session['id']}"))
    assert got["can_edit"] is False
    entries = ok(house.ben.get(f"{API}/works/{house.atlas}"))["activity"]
    cleo = next(e for e in entries if e["person"]["id"] == house.p_cleo)
    assert cleo["is_active"] is False
    assert cleo["current_session"]["can_edit"] is False


def test_tv_is_series_level_and_films_are_watched(house: Household) -> None:
    tv = ok(house.ada.post(f"{API}/works", {"type": "TV_SERIES", "title": "Station Nine"}), 201)
    film = ok(house.ada.post(f"{API}/works", {"type": "FILM", "title": "Paper Lanterns"}), 201)
    watched = ok(house.log(house.ada, work_id=tv["id"], state="COMPLETED"), 201)
    assert watched["activity_type"] == "WATCH" and watched["tracking_level"] == "SERIES"
    assert not {"season", "episode", "seasons", "episodes"} & set(watched)
    seen = ok(house.log(house.ada, work_id=film["id"], state="PLAN_TO_WATCH"), 201)
    assert seen["tracking_level"] == "WORK"
    assert seen["allowed_transitions"] == ["WATCHING", "COMPLETED"]
    assert field_codes(house.log(house.ada, work_id=film["id"], state="READING")) == [
        "state_not_valid_for_work_type"
    ]


# --------------------------------------------------------------------------- pipeline


def test_concurrent_creates_for_one_person_and_work_open_exactly_one(
    house: Household, db: Database
) -> None:
    """INV-31 under a race (review R1-09): N simultaneous POSTs of an open session for the same
    person and Work give exactly one 201; the rest are 409 ACTIVE_SESSION_EXISTS naming it."""
    agent = house.agent(
        sponsor=house.ada.user_id,
        scopes=["activity:read", "activity:write"],
        grants=[{"person_id": house.p_cleo, "permission": "edit"}],
        default_person_id=house.p_cleo,
    )
    states = ["READING", "WANT_TO_READ", "PAUSED", "READING", "WANT_TO_READ", "READING"]
    barrier = threading.Barrier(len(states))
    results: list[tuple[int, dict[str, Any]]] = []

    def post(state: str) -> None:
        barrier.wait()
        r = house.log(agent, work_id=house.atlas, state=state)
        results.append((r.status_code, r.json()))

    threads = [threading.Thread(target=post, args=(s,)) for s in states]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(code for code, _ in results) == [201] + [409] * (len(states) - 1), results
    (winner,) = [body for code, body in results if code == 201]
    for code, body in results:
        if code == 409:
            assert body["error"]["code"] == "ACTIVE_SESSION_EXISTS"
            assert body["error"]["details"]["session_id"] == winner["id"]
    stored = ok(house.ada.get(SESSIONS, work_id=house.atlas, person_id=house.p_cleo))
    assert [s["id"] for s in stored["items"]] == [winner["id"]]
    assert len(audit_rows(db, action="activity_session.created")) == 1


def test_dry_run_idempotency_and_audit(house: Household, db: Database) -> None:
    body = {"work_id": house.atlas, "state": "COMPLETED", "completed_on": "2026-03-01"}
    before = snapshot(db)
    dry = ok(house.ada.post(f"{SESSIONS}?dry_run=true", body))
    assert dry["dry_run"] is True and dry["state"] == "COMPLETED"
    assert snapshot(db) == before
    first = house.ada.post(SESSIONS, body, headers={"Idempotency-Key": "log-atlas-1"})
    assert first.status_code == 201
    assert first.headers["Location"] == f"/api/v1/activity-sessions/{first.json()['id']}"
    replay = house.ada.post(SESSIONS, body, headers={"Idempotency-Key": "log-atlas-1"})
    assert replay.status_code == 201 and replay.json() == first.json()
    assert replay.headers["Idempotent-Replayed"] == "true"
    (row,) = audit_rows(db, action="activity_session.created")
    assert row["person_id"] == house.p_ada and row["work_id"] == house.atlas
    assert row["entity_id"] == first.json()["id"]
    assert row["after"]["state"] == "COMPLETED" and row["after"]["started_on"] is None


def test_activity_never_touches_the_search_index(house: Household, db: Database) -> None:
    before = fts_rows(db)
    made = ok(house.log(house.ada, work_id=house.lantern, state="READING"), 201)
    ok(house.ada.patch(f"{SESSIONS}/{made['id']}", {"state": "COMPLETED"}, revision=1))
    assert fts_rows(db) == before  # INV-34


def test_patch_preconditions_no_op_and_corrections(house: Household, db: Database) -> None:
    made = ok(house.log(house.ada, work_id=house.atlas, state="READING"), 201)
    url = f"{SESSIONS}/{made['id']}"
    assert error(house.ada.patch(url, {"state": "PAUSED"}), 428)["code"] == "PRECONDITION_REQUIRED"
    stale = error(house.ada.patch(url, {"state": "PAUSED"}, revision=7), 409)
    assert stale["code"] == "REVISION_CONFLICT" and stale["details"]["current"]["id"] == made["id"]
    same = ok(house.ada.patch(url, {"state": "READING"}, revision=1))
    assert same["revision"] == 1
    assert audit_rows(db, action="activity_session.updated") == []
    assert field_codes(house.ada.patch(url, {}, revision=1)) == ["nothing_to_do"]
    assert field_codes(house.ada.patch(url, {"state": None}, revision=1)) == ["null_not_allowed"]
    done = ok(
        house.ada.patch(url, {"state": "COMPLETED", "completed_on": "2026-04-02"}, revision=1)
    )
    assert done["revision"] == 2
    # Corrections stay possible on a terminal session (A10), audited with before/after.
    fixed = ok(house.ada.patch(url, {"started_on": "2026-03-30"}, revision=2))
    assert fixed["state"] == "COMPLETED" and fixed["started_on"] == "2026-03-30"
    bad = house.ada.patch(url, {"started_on": "2026-05-01"}, revision=3)
    assert field_codes(bad) == ["completed_before_started"]
    rows = audit_rows(db, action="activity_session.updated")
    assert [r["before"] for r in rows] == [
        {"completed_on": None, "state": "READING"},
        {"started_on": None},
    ]
    assert "READING → COMPLETED" in rows[0]["summary"]
    assert {r["person_id"] for r in rows} == {house.p_ada}
    etag = house.ada.get(url)
    assert etag.headers["ETag"] == '"3"'


# --------------------------------------------------------------------------- lists and summaries


def test_filters_sorts_and_summary(house: Household) -> None:
    ada = house.ada
    this_year = date.today().year
    ok(
        house.log(
            ada,
            work_id=house.lantern,
            state="COMPLETED",
            started_on=f"{this_year - 1}-12-20",
            completed_on=f"{this_year}-01-05",
        ),
        201,
    )
    ok(house.log(ada, work_id=house.lantern, state="READING"), 201)
    ok(house.log(ada, work_id=house.atlas, state="COMPLETED"), 201)  # undated: not "this year"
    film = ok(ada.post(f"{API}/works", {"type": "FILM", "title": "Paper Lanterns"}), 201)
    ok(
        house.log(ada, work_id=film["id"], state="COMPLETED", completed_on=f"{this_year}-01-02"),
        201,
    )

    done = ok(ada.get(SESSIONS, state="COMPLETED", completed_year=str(this_year)))
    assert done["total"] == 2
    reading = ok(ada.get(SESSIONS, state="READING", current="true"))
    assert [s["work"]["id"] for s in reading["items"]] == [house.lantern]
    older = ok(ada.get(SESSIONS, work_id=house.lantern, current="false"))
    assert [s["state"] for s in older["items"]] == ["COMPLETED"]
    films = ok(ada.get(SESSIONS, work_type="FILM"))
    assert films["total"] == 1 and films["items"][0]["activity_type"] == "WATCH"
    by_completed = ok(ada.get(SESSIONS, sort="-completed_on"))
    assert by_completed["items"][-1]["completed_on"] is None  # nulls last
    assert field_codes(
        ada.get(SESSIONS, completed_year=str(this_year), completed_from="2026-01-01")
    ) == ["conflicting_filters"]
    assert field_codes(ada.get(SESSIONS, started_from="2026-02-01", started_to="2026-01-01")) == [
        "invalid_date_range"
    ]
    assert ada.get(SESSIONS, person="x").status_code == 422  # extra="forbid"

    page = ok(ada.get(f"{API}/people/{house.p_ada}/activity", state="READING"))
    assert page["total"] == 1  # the page is filtered ...
    summary = page["summary"]  # ... the summary never is
    assert summary["year"] == this_year and summary["session_count"] == 4
    assert summary["current"]["reading"] == 1
    assert summary["completed_this_year"] == {"read": 1, "watch": 1}
    assert page["ui_url"].endswith(f"/activity?person={house.p_ada}")
    assert error(ada.get(f"{API}/people/00000000-0000-4000-8000-000000000000/activity"), 404)


def test_activity_needs_its_scopes(house: Household) -> None:
    reader = house.agent(
        sponsor=house.u_ben,
        scopes=["catalog:read"],
        grants=[{"person_id": house.p_ben, "permission": "edit"}],
        name="catalog-only",
    )
    assert error(reader.get(SESSIONS), 403)["code"] == "INSUFFICIENT_SCOPE"
    refused = house.log(reader, work_id=house.atlas, state="READING")
    assert error(refused, 403)["code"] == "INSUFFICIENT_SCOPE"
    work = ok(reader.get(f"{API}/works/{house.atlas}"))
    assert work["activity"] is None  # no activity:read, no history (A15)
    search = reader.get(f"{API}/search", activity_person_id=house.p_ben)
    assert error(search, 403)["code"] == "INSUFFICIENT_SCOPE"


def test_write_only_token_reads_back_only_its_own_writes_for_that_person(
    house: Household,
) -> None:
    """A24 (review R1-06): activity:write + edit, without activity:read, sees exactly what it
    wrote for that person and the conflicting open session; it lists and GETs nothing."""
    writer = house.agent(
        sponsor=house.ada.user_id,
        scopes=["catalog:read", "activity:write"],
        grants=[{"person_id": house.p_cleo, "permission": "edit"}],
        default_person_id=house.p_cleo,
        name="write-only",
    )
    # Someone else's history on the same Work, and an older one of Cleo's, exist already.
    bens = ok(house.log(house.ben, work_id=house.lantern, state="COMPLETED"), 201)
    older = ok(
        house.log(house.ada, person_id=house.p_cleo, work_id=house.atlas, state="COMPLETED"), 201
    )

    made = ok(house.log(writer, work_id=house.lantern, state="READING"), 201)
    assert made["person"]["id"] == house.p_cleo and made["state"] == "READING"
    # The 409 names Cleo's open session: id, state, revision, person and Work, nothing more.
    conflict = error(house.log(writer, work_id=house.lantern, state="COMPLETED"), 409)
    assert conflict["details"] == {
        "session_id": made["id"],
        "state": "READING",
        "revision": 1,
        "person_id": house.p_cleo,
        "work_id": house.lantern,
    }
    # A stale PATCH returns the session it was writing; a good one returns the result.
    stale = error(writer.patch(f"{SESSIONS}/{made['id']}", {"state": "PAUSED"}, revision=9), 409)
    assert stale["code"] == "REVISION_CONFLICT"
    assert stale["details"]["current"]["id"] == made["id"]
    assert stale["details"]["current"]["person"]["id"] == house.p_cleo
    done = ok(writer.patch(f"{SESSIONS}/{made['id']}", {"state": "COMPLETED"}, revision=1))
    assert done["id"] == made["id"] and done["state"] == "COMPLETED"
    bodies = json.dumps([made, conflict, stale, done])
    assert bens["id"] not in bodies and older["id"] not in bodies  # nothing else leaks

    # No read path: lists, one session, the person page, Work detail and search all refuse.
    for path in (SESSIONS, f"{SESSIONS}/{made['id']}", f"{API}/people/{house.p_cleo}/activity"):
        assert error(writer.get(path), 403)["code"] == "INSUFFICIENT_SCOPE", path
    assert ok(writer.get(f"{API}/works/{house.lantern}"))["activity"] is None
    search = writer.get(f"{API}/search", activity_person_id=house.p_cleo)
    assert error(search, 403)["code"] == "INSUFFICIENT_SCOPE"
    # Another person's session is not even confirmed to exist, and nobody else can be written.
    assert error(writer.patch(f"{SESSIONS}/{bens['id']}", {"state": "PAUSED"}, revision=1), 404)
    other = house.log(writer, person_id=house.p_ben, work_id=house.atlas, state="READING")
    assert error(other, 403)["code"] == "PROFILE_FORBIDDEN"


def test_write_responses_carry_no_history(house: Household) -> None:
    ok(house.log(house.ada, work_id=house.lantern, state="READING"), 201)
    patched = ok(house.ada.patch(f"{API}/works/{house.lantern}", {"description": "x"}, revision=1))
    assert patched["activity"] is None
    assert ok(house.ada.get(f"{API}/works/{house.lantern}"))["revision"] == 2


# --------------------------------------------------------------------------- search


def test_search_by_person_and_current_state(house: Household) -> None:
    ok(
        house.log(house.ben, work_id=house.lantern, state="COMPLETED", completed_on="2025-01-01"),
        201,
    )
    ok(house.log(house.ben, work_id=house.lantern, state="READING"), 201)  # reread is current
    ok(house.log(house.ben, work_id=house.atlas, state="WANT_TO_READ"), 201)
    ids = lambda r: {i["id"] for i in ok(r)["items"]}  # noqa: E731
    ben = house.ben
    assert ids(ben.get(f"{API}/search", activity_person_id=house.p_ben)) == {
        house.lantern,
        house.atlas,
    }
    assert ids(
        ben.get(f"{API}/search", activity_person_id=house.p_ben, activity_state="READING")
    ) == {house.lantern}
    # COMPLETED is no longer Ben's current status for the lantern book (INV-18)
    assert (
        ids(ben.get(f"{API}/search", activity_person_id=house.p_ben, activity_state="COMPLETED"))
        == set()
    )
    assert field_codes(ben.get(f"{API}/search", activity_state="READING")) == [
        "activity_person_required"
    ]
    assert ids(ben.get(f"{API}/search", activity_person_id=house.p_cleo)) == set()


def test_search_service_checks_the_activity_grant_itself(house: Household, db: Database) -> None:
    """INV-34 (review R1-04): the service refuses an ungranted activity filter even when no
    route checked it first (another caller, such as MCP or a future route)."""
    ok(house.log(house.ada, person_id=house.p_cleo, work_id=house.atlas, state="READING"), 201)
    links = UiLinks(None)
    query = SearchQuery.model_validate({"activity_person_id": house.p_cleo})
    ben_view = Actor.for_user(
        user_id=house.u_ben, username="ben", role="viewer", person_access={house.p_cleo: "view"}
    )
    stranger = Actor.for_user(
        user_id=house.u_ben, username="ben", role="viewer", person_access={house.p_ben: "edit"}
    )
    no_scope = Actor.for_agent(
        token_id="t1",
        name="malcador",
        token_scopes=["catalog:read"],
        sponsor_user_id=house.ada.user_id,
        sponsor_username="ada",
        sponsor_role="admin",
        token_grants={house.p_cleo: "view"},
    )
    with db.read() as session:
        found = search_service.search(session, links, query, ben_view)
        assert [w["id"] for w in found["items"]] == [house.atlas]
        with pytest.raises(AppError) as forbidden:
            search_service.search(session, links, query, stranger)
        assert (forbidden.value.status, forbidden.value.code) == (403, "PROFILE_FORBIDDEN")
        with pytest.raises(AppError) as scope:
            search_service.resolve_query(session, query, no_scope)
        assert (scope.value.status, scope.value.code) == (403, "INSUFFICIENT_SCOPE")


# --------------------------------------------------------------------------- INV-17 / INV-24


def test_moving_a_copy_moves_the_edition_context(house: Household, db: Database) -> None:
    ada = house.ada
    session = ok(
        house.log(ada, work_id=house.lantern, state="READING", holding_id=house.lantern_copy), 201
    )
    # a second Release of the same Work
    second = ok(
        ada.post(
            f"{API}/releases",
            {"display_name": "Hardcover", "contents": [{"work_id": house.lantern}]},
        ),
        201,
    )
    moved = ada.patch(
        f"{API}/holdings/{house.lantern_copy}", {"release_id": second["id"]}, revision=1
    )
    assert moved.status_code == 200, moved.text
    after = ok(ada.get(f"{SESSIONS}/{session['id']}"))
    assert after["release"]["id"] == second["id"] and after["revision"] == 2
    (row,) = [
        r
        for r in audit_rows(db, action="activity_session.updated")
        if r["entity_id"] == session["id"]
    ]
    assert row["after"] == {"release_id": second["id"]}
    # a Release without the Work cannot take the copy while the session names it
    other = ok(ada.post(f"{API}/catalog-entries", new_entry("Other Book", with_holding=False)), 201)
    stranded = ada.patch(
        f"{API}/holdings/{house.lantern_copy}", {"release_id": other["release"]["id"]}, revision=2
    )
    assert field_codes(stranded) == ["holding_referenced_by_activity_for_other_work"]


def test_stranded_copy_error_names_no_session_or_person(house: Household) -> None:
    """security.md T13 (review R1-07): a catalog editor without profile grants learns only that
    some history names the copy, never whose or which sessions."""
    session = ok(
        house.log(house.ben, work_id=house.lantern, state="READING", holding_id=house.lantern_copy),
        201,
    )
    editor = house.agent(
        sponsor=house.ada.user_id, scopes=["catalog:read", "catalog:write"], grants=[]
    )
    other = ok(
        house.ada.post(f"{API}/catalog-entries", new_entry("Other Book", with_holding=False)), 201
    )
    refused = editor.patch(
        f"{API}/holdings/{house.lantern_copy}", {"release_id": other["release"]["id"]}, revision=1
    )
    body = error(refused, 422)
    assert body["details"]["reason"] == "holding_referenced_by_activity_for_other_work"
    assert set(body["details"]) == {"errors", "reason", "holding_id", "release_id"}
    assert body["details"]["holding_id"] == house.lantern_copy
    assert body["details"]["release_id"] == other["release"]["id"]
    text = refused.text
    for secret in (session["id"], house.p_ben, "Ben"):
        assert secret not in text


def test_release_contents_and_work_type_are_guarded(house: Household) -> None:
    ada = house.ada
    combo = ok(
        ada.post(
            f"{API}/releases",
            {
                "display_name": "Two-book set",
                "contents": [{"work_id": house.lantern}, {"work_id": house.atlas}],
            },
        ),
        201,
    )
    ok(house.log(ada, work_id=house.atlas, state="READING", release_id=combo["id"]), 201)
    dropped = ada.patch(
        f"{API}/releases/{combo['id']}", {"contents": [{"work_id": house.lantern}]}, revision=1
    )
    assert field_codes(dropped) == ["release_content_referenced_by_activity"]
    retype = ada.patch(f"{API}/works/{house.atlas}", {"type": "FILM"}, revision=1)
    assert "work_type_change_blocked" in field_codes(retype)
