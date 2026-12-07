"""M5 gate, scripted through REST (implementation-plan M5):

"Two people log the same book, one rereads it, an unowned book is logged, and no person sees or
edits ungranted history" — plus "a scoped token handles only permitted people".

Everything runs over HTTP with real browser sessions (cookie + CSRF) and a real bearer token, so
profile grants are recomputed per request as in production. The household is domain-model §8.6:
Ada (admin), Ben (viewer: edit Ben, view Cleo) and Cleo (no login).
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI

from accession.db.session import Database
from tests.auth_helpers import TOKENS
from tests.catalog_support import audit_rows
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


def _people(page: dict[str, Any]) -> set[str]:
    return {item["person"]["id"] for item in page["items"]}


def test_two_people_log_the_same_book(house: Household, db: Database) -> None:
    ada = ok(
        house.log(
            house.ada,
            work_id=house.lantern,
            state="COMPLETED",
            started_on="2025-03-02",
            completed_on="2025-03-20",
            holding_id=house.lantern_copy,
        ),
        201,
    )
    # Ben sends no person_id: his linked person is the default (§12.1 A13).
    ben = ok(
        house.log(house.ben, work_id=house.lantern, state="READING", started_on="2026-11-01"), 201
    )
    assert ada["person"]["id"] == house.p_ada and ben["person"]["id"] == house.p_ben
    assert ada["release"]["id"] == house.lantern_release  # taken from the copy (INV-17)
    assert ada["holding"]["id"] == house.lantern_copy
    assert ben["release"] is None and ben["holding"] is None
    assert ada["is_current"] and ben["is_current"]
    assert ben["allowed_transitions"] == ["PAUSED", "COMPLETED", "DID_NOT_FINISH"]

    work = ok(house.ada.get(f"{API}/works/{house.lantern}"))
    entries = {e["person"]["display_name"]: e for e in work["activity"]}
    assert set(entries) == {"Ada", "Ben"}
    assert entries["Ada"]["completed_count"] == 1
    assert entries["Ada"]["last_completed_on"] == "2025-03-20"
    assert entries["Ben"]["current_session"]["state"] == "READING"

    rows = audit_rows(db, action="activity_session.created")
    assert {(r["person_id"], r["work_id"]) for r in rows} == {
        (house.p_ada, house.lantern),
        (house.p_ben, house.lantern),
    }


def test_one_person_rereads_it_and_history_is_preserved(house: Household) -> None:
    first = ok(
        house.log(
            house.ada,
            work_id=house.lantern,
            state="COMPLETED",
            started_on="2025-03-02",
            completed_on="2025-03-20",
        ),
        201,
    )
    reread = ok(house.log(house.ada, work_id=house.lantern, state="READING"), 201)
    # A second open session for the same Work is refused, naming the open one.
    again = error(house.log(house.ada, work_id=house.lantern, state="READING"), 409)
    assert again["code"] == "ACTIVE_SESSION_EXISTS"
    assert again["details"]["session_id"] == reread["id"]
    assert again["details"]["revision"] == 1

    # One-click complete: PATCH state with If-Match; no date is invented.
    done = ok(house.ada.patch(f"{SESSIONS}/{reread['id']}", {"state": "COMPLETED"}, revision=1))
    assert done["state"] == "COMPLETED" and done["completed_on"] is None
    assert done["started_on"] is None and done["revision"] == 2
    assert done["allowed_transitions"] == []
    # Terminal is final: the reread cannot be reopened, only a new session started.
    refused = house.ada.patch(f"{SESSIONS}/{reread['id']}", {"state": "READING"}, revision=2)
    assert field_codes(refused) == ["invalid_state_transition"]

    timeline = ok(house.ada.get(SESSIONS, person_id=house.p_ada, work_id=house.lantern))
    assert [s["id"] for s in timeline["items"]] == [reread["id"], first["id"]]
    assert [s["is_current"] for s in timeline["items"]] == [True, False]
    original = ok(house.ada.get(f"{SESSIONS}/{first['id']}"))
    assert original["completed_on"] == "2025-03-20" and original["revision"] == 1

    work = ok(house.ada.get(f"{API}/works/{house.lantern}"))
    (entry,) = work["activity"]
    assert entry["session_count"] == 2 and entry["completed_count"] == 2
    assert entry["last_completed_on"] == "2025-03-20"  # the undated reread adds no date


def test_an_unowned_book_is_logged(house: Household) -> None:
    work = ok(house.ben.get(f"{API}/works/{house.atlas}"))
    assert work["releases"] == [] and work["holdings"] == []
    wanted = ok(house.log(house.ben, work_id=house.atlas, state="WANT_TO_READ"), 201)
    assert wanted["release"] is None and wanted["holding"] is None
    assert wanted["allowed_transitions"] == ["READING", "COMPLETED"]
    reading = ok(
        house.ben.patch(
            f"{SESSIONS}/{wanted['id']}",
            {"state": "READING", "started_on": "2026-11-02"},
            revision=1,
        )
    )
    assert reading["state"] == "READING" and reading["started_on"] == "2026-11-02"
    current = ok(house.ben.get(SESSIONS, state="READING", current="true"))
    assert [s["work"]["id"] for s in current["items"]] == [house.atlas]
    page = ok(house.ben.get(f"{API}/people/{house.p_ben}/activity"))
    assert page["summary"]["current"]["reading"] == 1
    assert page["permission"] == "edit"


def test_no_person_sees_or_edits_ungranted_history(house: Household) -> None:
    ada_s = ok(house.log(house.ada, work_id=house.lantern, state="READING"), 201)
    cleo_s = ok(
        house.log(house.ada, person_id=house.p_cleo, work_id=house.lantern, state="PAUSED"), 201
    )
    ben_s = ok(house.log(house.ben, work_id=house.lantern, state="READING"), 201)

    # Ben (edit Ben, view Cleo, nothing on Ada) ...
    ben = house.ben
    # ... cannot see Ada's session: 404, never 403, so existence does not leak (A5)
    assert error(ben.get(f"{SESSIONS}/{ada_s['id']}"), 404)["code"] == "NOT_FOUND"
    # ... nor her page, her list, or a search on her history
    assert error(ben.get(f"{API}/people/{house.p_ada}/activity"), 403)["code"] == (
        "PROFILE_FORBIDDEN"
    )
    assert error(ben.get(SESSIONS, person_id=house.p_ada), 403)["code"] == "PROFILE_FORBIDDEN"
    assert error(ben.get(f"{API}/search", activity_person_id=house.p_ada), 403)["code"] == (
        "PROFILE_FORBIDDEN"
    )
    # ... and cross-person reads silently leave her out
    assert _people(ok(ben.get(SESSIONS))) == {house.p_ben, house.p_cleo}
    work = ok(ben.get(f"{API}/works/{house.lantern}"))
    assert {e["person"]["id"]: e["permission"] for e in work["activity"]} == {
        house.p_ben: "edit",
        house.p_cleo: "view",
    }
    # ... cannot edit Ada's session (not even learn it exists) or write for her
    assert error(ben.patch(f"{SESSIONS}/{ada_s['id']}", {"state": "PAUSED"}, revision=1), 404)
    assert (
        error(house.log(ben, person_id=house.p_ada, work_id=house.atlas, state="READING"), 403)[
            "code"
        ]
        == "PROFILE_FORBIDDEN"
    )
    # ... sees Cleo's (view) but cannot change it or log for her
    seen = ok(ben.get(f"{SESSIONS}/{cleo_s['id']}"))
    assert seen["can_edit"] is False
    forbidden = ben.patch(f"{SESSIONS}/{cleo_s['id']}", {"state": "READING"}, revision=1)
    assert error(forbidden, 403)["code"] == "PROFILE_FORBIDDEN"
    assert (
        error(house.log(ben, person_id=house.p_cleo, work_id=house.atlas, state="READING"), 403)[
            "code"
        ]
        == "PROFILE_FORBIDDEN"
    )
    # ... and still edits his own
    assert ok(ben.patch(f"{SESSIONS}/{ben_s['id']}", {"state": "PAUSED"}, revision=1))["can_edit"]
    # Nothing Ben was refused changed anything.
    assert ok(house.ada.get(f"{SESSIONS}/{ada_s['id']}"))["revision"] == 1
    assert ok(house.ada.get(f"{SESSIONS}/{cleo_s['id']}"))["state"] == "PAUSED"

    # Revoking the view grant hides Cleo from Ben on his next request.
    ok(
        house.ada.put(
            f"{API}/users/{house.u_ben}/person-access",
            {"grants": [{"person_id": house.p_ben, "permission": "edit"}]},
        )
    )
    assert error(ben.get(f"{SESSIONS}/{cleo_s['id']}"), 404)["code"] == "NOT_FOUND"
    assert _people(ok(ben.get(SESSIONS))) == {house.p_ben}


def test_a_scoped_token_handles_only_permitted_people(house: Household) -> None:
    cleo_s = ok(
        house.log(house.ada, person_id=house.p_cleo, work_id=house.lantern, state="READING"), 201
    )
    ada_s = ok(house.log(house.ada, work_id=house.atlas, state="READING"), 201)
    # Ben's agent may handle Ben only (his sponsor can also view Cleo; the token cannot).
    agent = house.agent(
        sponsor=house.u_ben,
        scopes=["catalog:read", "activity:read", "activity:write"],
        grants=[{"person_id": house.p_ben, "permission": "edit"}],
        default_person_id=house.p_ben,
    )
    logged = ok(
        house.log(agent, work_id=house.atlas, state="COMPLETED", completed_on="2026-10-30"), 201
    )
    assert logged["person"]["id"] == house.p_ben  # the token's default person
    assert logged["created_by"] == "agent:malcador"
    assert _people(ok(agent.get(SESSIONS))) == {house.p_ben}
    work = ok(agent.get(f"{API}/works/{house.lantern}"))
    assert all(e["person"]["id"] == house.p_ben for e in work["activity"])
    for other in (cleo_s, ada_s):
        assert error(agent.get(f"{SESSIONS}/{other['id']}"), 404)["code"] == "NOT_FOUND"
        assert error(agent.patch(f"{SESSIONS}/{other['id']}", {"state": "PAUSED"}, revision=1), 404)
    for person in (house.p_cleo, house.p_ada):
        assert error(agent.get(f"{API}/people/{person}/activity"), 403)["code"] == (
            "PROFILE_FORBIDDEN"
        )
        refused = house.log(agent, person_id=person, work_id=house.lantern, state="READING")
        assert error(refused, 403)["code"] == "PROFILE_FORBIDDEN"
    # A view-only grant reads but never writes.
    viewer = house.agent(
        sponsor=house.u_ben,
        scopes=["activity:read", "activity:write"],
        grants=[{"person_id": house.p_ben, "permission": "view"}],
        name="reader",
    )
    assert _people(ok(viewer.get(SESSIONS))) == {house.p_ben}
    refused = house.log(viewer, person_id=house.p_ben, work_id=house.lantern, state="READING")
    assert error(refused, 403)["code"] == "PROFILE_FORBIDDEN"
    # A token with no grants handles nobody, even with an admin sponsor (§12.1 A4).
    nobody = house.agent(
        sponsor=house.ada.user_id, scopes=["activity:read"], grants=[], name="nobody"
    )
    assert ok(nobody.get(SESSIONS))["total"] == 0
    # Tokens are never admin or proposals:approve.
    for scope in ("admin", "proposals:approve"):
        body = {
            "name": f"root-{scope}",
            "sponsor_user_id": house.ada.user_id,
            "scopes": [scope],
            "person_grants": [],
        }
        assert house.ada.post(TOKENS, body).status_code == 422
