"""People, users, profile grants and password change over REST (api-contract §12.2-§12.3)."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi import FastAPI

from slipcase.db.session import Database
from tests.auth_helpers import login
from tests.catalog_support import audit_rows
from tests.conftest import SeededUser
from tests.integration.m5_support import (
    API,
    BEN_PASSWORD,
    Household,
    error,
    field_codes,
    household,
    ok,
)

PEOPLE = f"{API}/people"
USERS = f"{API}/users"


@pytest.fixture
def house(app: FastAPI, db: Database, admin: SeededUser) -> Iterator[Household]:
    with household(app, db) as h:
        yield h


def test_profile_switcher_data(house: Household) -> None:
    as_admin = {p["display_name"]: p for p in ok(house.ada.get(PEOPLE))["items"]}
    assert list(as_admin) == ["Ada", "Ben", "Cleo"]
    assert as_admin["Cleo"]["notes"] == "No login."
    assert as_admin["Ben"]["linked_user"] == {"id": house.u_ben, "username": "ben"}
    assert all(p["permission"] == "edit" and p["can_act_for"] for p in as_admin.values())
    as_ben = {p["display_name"]: p for p in ok(house.ben.get(PEOPLE))["items"]}
    assert {n: (p["permission"], p["can_act_for"]) for n, p in as_ben.items()} == {
        "Ada": (None, False),
        "Ben": ("edit", True),
        "Cleo": ("view", False),
    }
    assert all(p["notes"] is None and p["linked_user"] is None for p in as_ben.values())
    me = ok(house.ben.get(f"{API}/auth/me"))
    assert {p["display_name"]: p["permission"] for p in me["profiles"]} == {
        "Ben": "edit",
        "Cleo": "view",
    }


def test_people_writes_are_admin_only_and_never_delete(house: Household, db: Database) -> None:
    assert error(house.ben.post(PEOPLE, {"display_name": "Dee"}), 403)["code"] == (
        "INSUFFICIENT_SCOPE"
    )
    assert field_codes(house.ada.post(PEOPLE, {"display_name": "cleo"})) == ["display_name_taken"]
    dee = ok(house.ada.post(PEOPLE, {"display_name": "Dee"}), 201)
    assert ok(house.ada.post(f"{PEOPLE}?dry_run=true", {"display_name": "Eve"}))["dry_run"]
    url = f"{PEOPLE}/{dee['id']}"
    assert field_codes(house.ada.patch(url, {"notes": "x"}, revision=1)) == [
        "precondition_not_supported"
    ]
    assert field_codes(house.ada.patch(url, {"display_name": "Ben"})) == ["display_name_taken"]
    retired = ok(house.ada.patch(url, {"is_active": False}))
    assert retired["is_active"] is False
    names = {p["display_name"] for p in ok(house.ada.get(PEOPLE))["items"]}
    assert "Dee" not in names and "Eve" not in names
    everyone = ok(house.ada.get(PEOPLE, include_inactive="true"))
    assert "Dee" in {p["display_name"] for p in everyone["items"]}
    assert ok(house.ada.patch(url, {"is_active": False})) == retired
    actions = [r["action"] for r in audit_rows(db) if r["entity_id"] == dee["id"]]
    assert actions == ["person.created", "person.updated"]  # the no-op wrote nothing


def test_user_creation_rules(house: Household, db: Database) -> None:
    base = {"username": "cara", "display_name": "Cara", "password": BEN_PASSWORD, "role": "viewer"}
    assert house.ada.post(USERS, base, headers={"Idempotency-Key": "k1"}).status_code == 422
    assert field_codes(house.ada.post(USERS, {**base, "username": "ben"})) == ["username_taken"]
    assert field_codes(house.ada.post(USERS, {**base, "password": "short"}))[0].startswith(
        "password"
    )
    assert field_codes(house.ada.post(USERS, {**base, "can_review": True})) == [
        "can_review_requires_editor"
    ]
    both = house.ada.post(USERS, {**base, "person_id": house.p_cleo, "create_person": True})
    assert field_codes(both) == ["conflicting_person_link"]
    taken = house.ada.post(USERS, {**base, "person_id": house.p_ben})
    assert field_codes(taken) == ["person_already_linked"]
    cara = ok(house.ada.post(USERS, {**base, "person_id": house.p_cleo}), 201)
    assert cara["person"] == {"id": house.p_cleo, "display_name": "Cleo"}
    assert cara["person_access"] == [
        {"person_id": house.p_cleo, "display_name": "Cleo", "permission": "edit"}
    ]
    assert "password" not in str(cara) and "hash" not in str(cara)
    (row,) = audit_rows(db, action="user.created", entity_id=cara["id"])
    assert BEN_PASSWORD not in str(row) and "argon2" not in str(row)
    assert login(house.ada.client, "cara", BEN_PASSWORD).status_code == 200


def test_grants_replace_and_the_linked_person_keeps_edit(house: Household, db: Database) -> None:
    url = f"{USERS}/{house.u_ben}/person-access"
    drop = house.ada.put(url, {"grants": [{"person_id": house.p_cleo, "permission": "view"}]})
    assert field_codes(drop) == ["linked_person_requires_edit"]
    downgrade = house.ada.put(url, {"grants": [{"person_id": house.p_ben, "permission": "view"}]})
    assert field_codes(downgrade) == ["linked_person_requires_edit"]
    dup = house.ada.put(
        url,
        {
            "grants": [
                {"person_id": house.p_ben, "permission": "edit"},
                {"person_id": house.p_ben, "permission": "view"},
            ]
        },
    )
    assert field_codes(dup) == ["duplicate_person_grant"]
    missing = house.ada.put(
        url,
        {"grants": [{"person_id": "00000000-0000-4000-8000-000000000000", "permission": "view"}]},
    )
    assert error(missing, 404)["details"]["resource_type"] == "person"
    assert error(house.ben.put(url, {"grants": []}), 403)["code"] == "INSUFFICIENT_SCOPE"
    widened = ok(
        house.ada.put(
            url,
            {
                "grants": [
                    {"person_id": house.p_ben, "permission": "edit"},
                    {"person_id": house.p_cleo, "permission": "edit"},
                    {"person_id": house.p_ada, "permission": "view"},
                ]
            },
        )
    )
    assert [g["display_name"] for g in widened["person_access"]] == ["Ada", "Ben", "Cleo"]
    (row,) = [
        r for r in audit_rows(db, action="user.person_access_replaced") if r["after"]["grants"]
    ][-1:]
    assert len(row["after"]["grants"]) == 3
    # Ben now sees Ada's history on his next request.
    ok(house.log(house.ada, work_id=house.atlas, state="READING"), 201)
    assert ok(house.ben.get(f"{API}/activity-sessions", person_id=house.p_ada))["total"] == 1


def test_user_patch_rules(house: Household) -> None:
    ada_url = f"{USERS}/{house.ada.user_id}"
    assert field_codes(house.ada.patch(ada_url, {"role": "editor"})) == ["last_active_admin"]
    assert field_codes(house.ada.patch(ada_url, {"is_active": False})) == ["last_active_admin"]
    ben_url = f"{USERS}/{house.u_ben}"
    assert field_codes(house.ada.patch(ben_url, {"can_review": True})) == [
        "can_review_requires_editor"
    ]
    assert field_codes(house.ada.patch(ben_url, {"role": None})) == ["null_not_allowed"]
    editor = ok(house.ada.patch(ben_url, {"role": "editor", "can_review": True}))
    assert editor["role"] == "editor" and editor["can_review"] is True
    assert field_codes(house.ada.patch(ben_url, {"role": "viewer"})) == [
        "can_review_requires_editor"
    ]
    assert ok(house.ada.patch(ben_url, {"role": "viewer", "can_review": False}))["role"] == "viewer"
    # unlinking keeps the grant as an ordinary row (A3)
    unlinked = ok(house.ada.patch(ben_url, {"person_id": None}))
    assert unlinked["person"] is None
    assert {g["person_id"] for g in unlinked["person_access"]} >= {house.p_ben}
    # disabling ends the user's browser sessions on their next request
    ok(house.ada.patch(ben_url, {"is_active": False}))
    assert error(house.ben.get(f"{API}/auth/me"), 401)["code"] == "UNAUTHENTICATED"
    assert ok(house.ada.get(ben_url))["is_active"] is False
    page = ok(house.ada.get(USERS, include_inactive="false"))
    assert [u["username"] for u in page["items"]] == ["ada"]


def test_password_change(house: Household, db: Database) -> None:
    url = f"{API}/auth/password"
    wrong = house.ben.post(url, {"current_password": "not it at all!!", "new_password": "x" * 20})
    assert field_codes(wrong) == ["invalid_current_password"]
    weak = house.ben.post(url, {"current_password": BEN_PASSWORD, "new_password": "short"})
    assert error(weak, 422)
    keyed = house.ben.post(
        url,
        {"current_password": BEN_PASSWORD, "new_password": "x" * 20},
        headers={"Idempotency-Key": "k"},
    )
    assert field_codes(keyed) == ["idempotency_not_supported"]
    # a second browser session of Ben's, which the change signs out
    other = house._client()
    assert login(other, "ben", BEN_PASSWORD).status_code == 200
    new_password = "an even longer household passphrase"
    r = house.ben.post(url, {"current_password": BEN_PASSWORD, "new_password": new_password})
    assert r.status_code == 204, r.text
    assert ok(house.ben.get(f"{API}/auth/me"))["user"]["username"] == "ben"  # this one stays
    assert other.get(f"{API}/auth/me").status_code == 401
    assert login(other, "ben", BEN_PASSWORD).status_code == 401
    assert login(other, "ben", new_password).status_code == 200
    (row,) = audit_rows(db, action="user.password_changed")
    assert row["entity_id"] == house.u_ben and row["before"] is None and row["after"] is None
    agent = house.agent(sponsor=house.u_ben, scopes=["catalog:read"], grants=[])
    refused = agent.post(url, {"current_password": new_password, "new_password": "y" * 20})
    assert error(refused, 403)["details"]["required_scope"] == "session"


def test_password_change_reserves_before_verifying(
    app: FastAPI, house: Household, monkeypatch: pytest.MonkeyPatch
) -> None:
    from slipcase.api.v1 import people
    from slipcase.security.auth import get_auth_state
    from slipcase.security.passwords import Verification

    calls = []

    def reject(_hash: str, _password: str) -> Verification:
        assert sum(get_auth_state(app).pending_checks.values()) == 2
        calls.append(1)
        return Verification(False)

    monkeypatch.setattr(people, "verify_password", reject)
    body = {"current_password": "test password", "new_password": "another test password"}
    for _ in range(5):
        assert house.ben.post(f"{API}/auth/password", body).status_code == 422
    assert house.ben.post(f"{API}/auth/password", body).status_code == 429
    assert len(calls) == 5
