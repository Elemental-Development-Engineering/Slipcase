"""Proposals, review fallback and human review over REST (api-contract §6.2, §13.1-§13.5; M6-04,
M6-05, M6-06), including the M0-08 scenarios ``dry_run_requires_review`` and
``pending_proposal_approval``."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from slipcase.db.session import Database
from slipcase.security.actor import Actor, ActorKind, Role
from tests.catalog_support import (
    ENTRIES,
    HOLDINGS,
    RELEASES,
    WORKS,
    audit_rows,
    fixture_agent,
    fixture_user,
    scalar,
    scenario,
)
from tests.conftest import SetActor
from tests.factory import agent_actor, insert_user, user_actor

API = "/api/v1"
PROPOSALS = f"{API}/proposals"
PAPERBACK = "10ca850d-3581-4a2c-8a3a-2c1526195e01"  # VERIFIED, ISBN 9781000000207
PAPERBACK_COPY = "f28b0f84-54fe-4a0b-9426-84ea22bf9152"  # revision 1, notes null
ISBN = {"identifiers": [{"scheme": "ISBN_13", "value": "9781000000207"}]}
MALCADOR = "02c21244-15e3-4d77-a1fa-ea3205591fec"  # catalog:read + proposals:write
SCRIBE = "3b6f1d2e-8c4a-4f7e-9a2b-5d0c7e1f4a63"  # catalog:read + catalog:write
EDITOR_DEMO = "8c37bddd-3ab0-4816-a725-754c7045fb04"  # editor, can_review; sponsors both
ADMIN_DEMO = "54b5f983-9109-46f6-81d0-7399b176743a"
#: Tables that hold catalog state (a filed proposal must leave them alone).
CATALOG_TABLES = ("works", "releases", "release_contents", "holdings", "identifiers")


def catalog_counts(db: Database) -> dict[str, int]:
    return {t: int(scalar(db, f"SELECT count(*) FROM {t}")) for t in CATALOG_TABLES}


def holding_row(db: Database, holding_id: str = PAPERBACK_COPY) -> dict[str, Any]:
    with db.read() as s:
        row = s.execute(
            text("SELECT notes, revision, modified_by_actor FROM holdings WHERE id = :id"),
            {"id": holding_id},
        )
        return dict(row.one()._mapping)


def scribe_proposer() -> Actor:
    """scribe_demo (a real token row) with ``proposals:write`` added, for review fallback."""
    return Actor.for_agent(
        token_id=SCRIBE,
        name="scribe_demo",
        token_scopes=["catalog:read", "catalog:write", "proposals:write"],
        sponsor_user_id=EDITOR_DEMO,
        sponsor_username="editor_demo",
        sponsor_role=Role.EDITOR,
        sponsor_can_review=True,
    )


def notes_change(notes: str = "Spine cracked", revision: int = 1) -> dict[str, Any]:
    return {
        "rationale": "Seen on the shelf photo.",
        "operations": [
            {
                "command": "UpdateHolding",
                "target_entity_type": "holding",
                "target_id": PAPERBACK_COPY,
                "expected_revision": revision,
                "payload": {"notes": notes},
            }
        ],
    }


def error(r: Any, status: int, code: str) -> dict[str, Any]:
    assert r.status_code == status, r.text
    body: dict[str, Any] = r.json()["error"]
    assert body["code"] == code, body
    return body


def submit(client: TestClient, body: dict[str, Any] | None = None, **headers: str) -> Any:
    r = client.post(PROPOSALS, json=body or notes_change(), headers=headers)
    assert r.status_code == 201, r.text
    return r.json()


@pytest.fixture
def malcador(set_actor: SetActor, catalog_db: Database) -> Actor:
    agent = fixture_agent(MALCADOR)
    set_actor(agent)
    return agent


@pytest.fixture
def reviewer() -> Actor:
    return fixture_user(EDITOR_DEMO)


# --------------------------------------------------------------------------- M0-08 scenarios


def test_scenario_dry_run_requires_review(
    client: TestClient, catalog_db: Database, set_actor: SetActor
) -> None:
    data = scenario("dry_run_requires_review")
    set_actor(fixture_agent(data["agent_token_ids"][0]))
    (release,) = data["release_ids"]
    before = catalog_counts(catalog_db), len(audit_rows(catalog_db))
    body: dict[str, Any] = {
        "release": {"mode": "existing", "release_id": release},
        "holding": {"ownership_kind": "PHYSICAL"},
    }
    r = client.post(ENTRIES, json=body, params={"dry_run": "true"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["dry_run"] is True and out["requires_review"] is True
    review = out["review"]
    assert review["reasons"] == ["UNVERIFIED_RELEASE_MAPPING"]
    assert review["proposal"]["confidence_category"] == "UNVERIFIED_RELEASE"
    assert review["proposal"]["operations"] == [
        {
            "command": "CreateCatalogEntry",
            "target_entity_type": None,
            "target_id": None,
            "expected_revision": None,
            "payload": body,
        }
    ]
    body["evidence"] = ISBN
    proven = client.post(ENTRIES, json=body, params={"dry_run": "true"}).json()
    assert proven["requires_review"] is False and proven["review"] is None
    assert (catalog_counts(catalog_db), len(audit_rows(catalog_db))) == before
    assert scalar(catalog_db, "SELECT count(*) FROM proposals") == 0


def test_scenario_pending_proposal_approval(
    client: TestClient, catalog_db: Database, set_actor: SetActor
) -> None:
    data = scenario("pending_proposal_approval")
    (holding,) = data["holding_ids"]
    set_actor(fixture_agent(data["agent_token_ids"][0]))
    filed = submit(client, notes_change(), **{"Idempotency-Key": "p1"})
    assert filed["status"] == "PENDING" and filed["origin"] == "DIRECT"
    assert filed["submitter"]["label"] == "agent:malcador_demo"
    assert filed["sponsor"] == {"kind": "user", "id": EDITOR_DEMO, "label": "user:editor_demo"}
    assert filed["review_reasons"] == ["USER_CONFIRMED_FIELD_CHANGE"]
    assert filed["can_withdraw"] is True and filed["can_decide"] is False
    (op,) = filed["operations"]
    assert op["diff"] == [
        {"field": "notes", "original": None, "current": None, "proposed": "Spine cracked"}
    ]
    assert op["base_revisions"] == [
        {"entity_type": "holding", "id": holding, "revision": 1, "current_revision": 1}
    ]
    assert holding_row(catalog_db, holding)["revision"] == 1  # nothing applied yet
    (submitted,) = audit_rows(catalog_db, action="proposal.submitted")
    assert submitted["actor_kind"] == "agent" and submitted["sponsor_user_id"] == EDITOR_DEMO

    (sponsor,) = data["user_ids"]
    set_actor(fixture_user(sponsor))  # the sponsor may decide (P9)
    shown = client.get(f"{PROPOSALS}/{filed['id']}")
    assert shown.headers["ETag"] == '"1"' and shown.json()["can_decide"] is True
    r = client.post(
        f"{PROPOSALS}/{filed['id']}/approve",
        json={"note": "Checked"},
        headers={"If-Match": '"1"'},
    )
    assert r.status_code == 200, r.text
    approved = r.json()
    assert approved["status"] == "APPROVED" and approved["review_note"] == "Checked"
    assert approved["reviewer"]["id"] == sponsor and approved["revision"] == 2
    assert approved["operations"][0]["result"]["resource_id"] == holding
    assert approved["applied_result"]["operations"][0]["seq"] == 1
    row = holding_row(catalog_db, holding)
    assert row == {"notes": "Spine cracked", "revision": 2, "modified_by_actor": "user:editor_demo"}
    (updated,) = audit_rows(catalog_db, action="holding.updated")
    assert updated["actor_id"] == sponsor and updated["proposal_id"] == filed["id"]
    (decision,) = audit_rows(catalog_db, action="proposal.approved")
    assert decision["proposal_id"] == filed["id"]
    assert decision["command_id"] == updated["command_id"]  # one transaction
    feed = client.get(f"{API}/changes").json()["items"]
    assert [(e["action"], e["proposal_id"]) for e in feed] == [
        ("proposal.submitted", filed["id"]),
        ("holding.updated", filed["id"]),
        ("proposal.approved", filed["id"]),
    ]
    assert "notes" in feed[1]["fields"] and "Spine cracked" not in str(feed)
    again = client.post(f"{PROPOSALS}/{filed['id']}/approve", json={})
    error(again, 409, "PROPOSAL_NOT_PENDING")


# --------------------------------------------------------------------------- stale and resolutions


def seen_from(view: dict[str, Any]) -> list[dict[str, Any]]:
    """The moved base revisions the review page names, as the UI sends them (``seen_revisions``;
    an unmoved base needs no entry, R4-01)."""
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    for op in view["operations"]:
        for b in op["base_revisions"]:
            if b["current_revision"] is not None and b["current_revision"] != b["revision"]:
                key = (b["entity_type"], b["id"])
                seen.setdefault(
                    key, {"entity_type": key[0], "id": key[1], "revision": b["current_revision"]}
                )
    return list(seen.values())


def load(client: TestClient, proposal_id: str) -> dict[str, Any]:
    r = client.get(f"{PROPOSALS}/{proposal_id}")
    assert r.status_code == 200, r.text
    view: dict[str, Any] = r.json()
    return view


def approve(client: TestClient, proposal_id: str, body: dict[str, Any], status: int = 200) -> Any:
    r = client.post(f"{PROPOSALS}/{proposal_id}/approve", json=body)
    assert r.status_code == status, r.text
    return r.json()


def test_stale_approval_conflicts_stays_pending_then_resolved(
    client: TestClient,
    catalog_db: Database,
    set_actor: SetActor,
    malcador: Actor,
    reviewer: Actor,
) -> None:
    filed = submit(client)
    set_actor(fixture_user(ADMIN_DEMO))  # a human edits the copy first
    r = client.patch(
        f"{HOLDINGS}/{PAPERBACK_COPY}", json={"notes": "Human note"}, headers={"If-Match": '"1"'}
    )
    assert r.status_code == 200, r.text

    set_actor(reviewer)
    view = load(client, filed["id"])
    assert view["stale"] is True
    (op,) = view["operations"]
    assert op["stale"] is True and op["current_revision"] == 2
    assert op["already_applied"] is False
    assert op["diff"][0] == {
        "field": "notes",
        "original": None,
        "current": "Human note",
        "proposed": "Spine cracked",
    }
    listed = client.get(PROPOSALS, params={"status": "PENDING"}).json()
    assert [(p["id"], p["stale"]) for p in listed["items"]] == [(filed["id"], True)]

    # As filed, the moved copy is not among the revisions the reviewer saw: 409, nothing applied.
    details = error(
        client.post(f"{PROPOSALS}/{filed['id']}/approve", json={}), 409, "REVISION_CONFLICT"
    )["details"]
    assert details["operation_seq"] == 1
    assert (details["entity_type"], details["entity_id"]) == ("holding", PAPERBACK_COPY)
    assert (details["expected_revision"], details["current_revision"]) == (1, 2)
    assert load(client, filed["id"])["status"] == "PENDING"
    assert holding_row(catalog_db)["notes"] == "Human note"  # the human edit is never lost

    # The reviewer merges both notes: an edited value, applied against the copy as it is now.
    merged = "Human note; spine cracked"
    out = approve(
        client,
        filed["id"],
        {
            "note": "Merged",
            "seen_revisions": seen_from(view),
            "resolutions": [{"seq": 1, "fields": {"notes": {"edited": merged}}}],
        },
    )
    assert out["status"] == "APPROVED" and out["modified_by_reviewer"] is True
    (decided,) = out["operations"]
    assert decided["expected_revision"] == 1  # the filed operation is kept as filed
    assert decided["diff"][0]["current"] is None  # values only while PENDING
    applied = {
        "seq": 1,
        "status": 200,
        "resource_type": "holding",
        "resource_id": PAPERBACK_COPY,
        "expected_revision": 2,
        "payload": {"notes": merged},
    }
    assert decided["result"] == applied
    assert out["applied_result"] == {
        "operations": [applied],
        "skipped": [],
        "resolutions": [{"seq": 1, "skip": False, "fields": {"notes": {"edited": merged}}}],
    }
    assert holding_row(catalog_db) == {
        "notes": merged,
        "revision": 3,
        "modified_by_actor": "user:editor_demo",
    }
    (decision,) = audit_rows(catalog_db, action="proposal.approved")
    assert decision["after"]["operations"] == [applied]
    assert decision["after"]["resolutions"] == out["applied_result"]["resolutions"]
    assert decision["after"]["seen_revisions"] == seen_from(view)
    assert decision["after"]["modified_by_reviewer"] is True


# --------------------------------------------------------------------------- review fallback


def test_review_fallback_files_a_proposal_202_and_replays(
    client: TestClient, catalog_db: Database, set_actor: SetActor, reviewer: Actor
) -> None:
    set_actor(scribe_proposer())
    before = catalog_counts(catalog_db)
    body = {"release_id": PAPERBACK, "ownership_kind": "PHYSICAL", "notes": "Second copy"}
    params = {"review_fallback": "proposal"}
    headers = {"Idempotency-Key": "fb-1"}
    r = client.post(HOLDINGS, json=body, params=params, headers=headers)
    assert r.status_code == 202, r.text
    filed = r.json()
    assert set(filed) == {"proposal_id", "status", "origin", "reasons", "ui_url", "warnings"}
    assert filed["status"] == "PENDING" and filed["origin"] == "REVIEW_FALLBACK"
    assert filed["reasons"] == ["UNVERIFIED_RELEASE_MAPPING"]
    assert filed["ui_url"].endswith(f"/review/{filed['proposal_id']}")
    assert [w["code"] for w in filed["warnings"]] == ["ALREADY_OWNED"]
    assert r.headers["Location"] == f"{PROPOSALS}/{filed['proposal_id']}"
    assert catalog_counts(catalog_db) == before  # the change itself was rolled back

    replay = client.post(HOLDINGS, json=body, params=params, headers=headers)
    assert replay.status_code == 202 and replay.headers["Idempotent-Replayed"] == "true"
    assert replay.json() == filed
    assert scalar(catalog_db, "SELECT count(*) FROM proposals") == 1

    view = client.get(f"{PROPOSALS}/{filed['proposal_id']}").json()
    assert view["confidence_category"] == "UNVERIFIED_RELEASE"
    assert view["operations"][0]["command"] == "AddHolding"
    assert view["operations"][0]["base_revisions"][0]["entity_type"] == "release"

    set_actor(reviewer)
    approved = client.post(f"{PROPOSALS}/{filed['proposal_id']}/approve", json={})
    assert approved.status_code == 200, approved.text
    created = approved.json()["operations"][0]["result"]["resource_id"]
    shown = client.get(f"{HOLDINGS}/{created}").json()
    assert shown["created_by"] == "user:editor_demo" and shown["notes"] == "Second copy"


def test_without_fallback_review_required_carries_a_submittable_proposal(
    client: TestClient, catalog_db: Database, set_actor: SetActor
) -> None:
    set_actor(scribe_proposer())
    r = client.patch(
        f"{HOLDINGS}/{PAPERBACK_COPY}", json={"notes": "n"}, headers={"If-Match": '"1"'}
    )
    details = error(r, 403, "REVIEW_REQUIRED")["details"]
    resubmit = client.post(PROPOSALS, json=details["proposal"])
    assert resubmit.status_code == 201, resubmit.text
    assert resubmit.json()["operations"][0]["expected_revision"] == 1


def test_human_writes_are_unchanged(
    client: TestClient, catalog_db: Database, set_actor: SetActor
) -> None:
    set_actor(fixture_user(EDITOR_DEMO))
    r = client.post(
        HOLDINGS,
        json={"release_id": PAPERBACK, "ownership_kind": "PHYSICAL"},
        params={"review_fallback": "proposal"},
    )
    assert r.status_code == 201, r.text  # never reviewed, fallback or not
    assert scalar(catalog_db, "SELECT count(*) FROM proposals") == 0


# --------------------------------------------------------------------------- submission


def test_submission_dry_run_files_nothing(
    client: TestClient, catalog_db: Database, malcador: Actor
) -> None:
    r = client.post(PROPOSALS, json=notes_change(), params={"dry_run": "true"})
    assert r.status_code == 200, r.text
    assert r.json()["dry_run"] is True and r.json()["status"] == "PENDING"
    assert scalar(catalog_db, "SELECT count(*) FROM proposals") == 0
    assert audit_rows(catalog_db) == []


def test_submission_validates_each_operation_as_the_submitter(
    client: TestClient, catalog_db: Database, malcador: Actor
) -> None:
    stale = client.post(PROPOSALS, json=notes_change(revision=7))
    details = error(stale, 409, "REVISION_CONFLICT")["details"]
    assert details["operation_seq"] == 1
    invalid = notes_change()
    invalid["operations"][0]["payload"] = {"condition": "MINT-ISH"}
    body = error(client.post(PROPOSALS, json=invalid), 422, "VALIDATION_FAILED")
    assert body["details"]["errors"][0]["loc"][:5] == [
        "body",
        "operations",
        0,
        "payload",
        "condition",
    ]
    missing = notes_change()
    missing["operations"][0]["target_id"] = "00000000-0000-4000-8000-000000000000"
    error(client.post(PROPOSALS, json=missing), 404, "NOT_FOUND")
    not_proposable = {"operations": [{"command": "AcceptCandidate", "payload": {}}]}
    assert client.post(PROPOSALS, json=not_proposable).status_code == 422
    assert scalar(catalog_db, "SELECT count(*) FROM proposals") == 0


def test_later_operations_see_earlier_ones_and_nothing_is_applied(
    client: TestClient,
    catalog_db: Database,
    set_actor: SetActor,
    malcador: Actor,
    reviewer: Actor,
) -> None:
    before = catalog_counts(catalog_db)
    body = {
        "operations": [
            {
                "command": "UpdateHolding",
                "target_entity_type": "holding",
                "target_id": PAPERBACK_COPY,
                "expected_revision": 1,
                "payload": {"notes": "first"},
            },
            {
                "command": "UpdateHolding",
                "target_entity_type": "holding",
                "target_id": PAPERBACK_COPY,
                "expected_revision": 2,  # the staged first operation moved it to 2
                "payload": {"notes": "second"},
            },
        ]
    }
    filed = submit(client, body)
    assert [op["seq"] for op in filed["operations"]] == [1, 2]
    assert catalog_counts(catalog_db) == before and holding_row(catalog_db)["revision"] == 1
    # R1-02: both operations rely on the holding as it was before the proposal (revision 1), the
    # second one's diff is against that state too, and nothing reads as a person's edit.
    assert filed["stale"] is False
    for op in filed["operations"]:
        assert op["stale"] is False
        assert op["base_revisions"] == [
            {"entity_type": "holding", "id": PAPERBACK_COPY, "revision": 1, "current_revision": 1}
        ]
    assert filed["operations"][1]["diff"] == [
        {"field": "notes", "original": None, "current": None, "proposed": "second"}
    ]
    assert filed["operations"][1]["expected_revision"] == 2  # as the client sent it
    set_actor(reviewer)
    r = client.post(f"{PROPOSALS}/{filed['id']}/approve", json={})
    assert r.status_code == 200, r.text
    assert holding_row(catalog_db)["notes"] == "second"
    assert holding_row(catalog_db)["revision"] == 3


def release_row(db: Database, release_id: str = PAPERBACK) -> dict[str, Any]:
    with db.read() as s:
        row = s.execute(
            text("SELECT notes, edition_name, revision FROM releases WHERE id = :id"),
            {"id": release_id},
        )
        return dict(row.one()._mapping)


SHELF_TAG = {"scheme": "CUSTOM", "value": "SHELF-42", "custom_label": "Shelf tag"}


def update_release(revision: int, payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "command": "UpdateRelease",
        "target_entity_type": "release",
        "target_id": PAPERBACK,
        "expected_revision": revision,
        "payload": payload,
    }


def attach_then_update(revision: int) -> dict[str, Any]:
    """[AttachIdentifier R expected n, UpdateRelease R expected n + 1] (R1-02)."""
    attach = {
        "command": "AttachIdentifier",
        "target_entity_type": "release",
        "target_id": PAPERBACK,
        "expected_revision": revision,
        "payload": SHELF_TAG,
    }
    # The attach bumps the Release once, so the update names the revision after it.
    return {"operations": [attach, update_release(revision + 1, {"notes": "Signed copy"})]}


def as_person(set_actor: SetActor) -> None:
    set_actor(fixture_user(ADMIN_DEMO))


def person_patch(client: TestClient, url: str, revision: int, body: dict[str, Any]) -> Any:
    r = client.patch(url, json=body, headers={"If-Match": f'"{revision}"'})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize("explicit", [False, True], ids=["as-filed", "explicit-proposed"])
def test_two_operations_on_one_release_are_not_stale_and_approve(
    client: TestClient,
    catalog_db: Database,
    set_actor: SetActor,
    malcador: Actor,
    reviewer: Actor,
    explicit: bool,
) -> None:
    start = release_row(catalog_db)
    filed = submit(client, attach_then_update(start["revision"]))
    assert filed["stale"] is False
    base = {
        "entity_type": "release",
        "id": PAPERBACK,
        "revision": start["revision"],
        "current_revision": start["revision"],
    }
    assert [op["base_revisions"] for op in filed["operations"]] == [[base], [base]]
    assert [op["stale"] for op in filed["operations"]] == [False, False]
    assert [op["already_applied"] for op in filed["operations"]] == [False, False]
    (notes,) = filed["operations"][1]["diff"]
    assert notes["original"] == notes["current"] == start["notes"]  # no phantom human edit
    listed = client.get(PROPOSALS, params={"status": "PENDING"}).json()["items"]
    assert [(p["id"], p["stale"]) for p in listed] == [(filed["id"], False)]

    set_actor(reviewer)
    view = load(client, filed["id"])
    body: dict[str, Any] = {}
    if explicit:  # what the review UI sends: what it showed, every choice "proposed"
        body = {
            "seen_revisions": seen_from(view),
            "resolutions": [{"seq": 2, "fields": {"notes": "proposed"}}],
        }
    out = approve(client, filed["id"], body)
    assert out["modified_by_reviewer"] is False
    assert [o["expected_revision"] for o in out["applied_result"]["operations"]] == [
        start["revision"],
        start["revision"] + 1,
    ]
    assert release_row(catalog_db) == {
        "notes": "Signed copy",
        "edition_name": start["edition_name"],
        "revision": start["revision"] + 2,
    }


def test_a_person_editing_between_filing_and_approval_needs_the_revision_seen(
    client: TestClient,
    catalog_db: Database,
    set_actor: SetActor,
    malcador: Actor,
    reviewer: Actor,
) -> None:
    start = release_row(catalog_db)
    filed = submit(client, attach_then_update(start["revision"]))
    identifiers = int(scalar(catalog_db, "SELECT count(*) FROM identifiers"))
    as_person(set_actor)
    person_patch(client, f"{RELEASES}/{PAPERBACK}", start["revision"], {"notes": "Human note"})

    set_actor(reviewer)
    view = load(client, filed["id"])
    assert view["stale"] is True and [op["stale"] for op in view["operations"]] == [True, True]
    (moved,) = view["moved_bases"]  # the target of both: the field diffs show it
    assert moved["operation_seqs"] == [1, 2] and moved["needs_acknowledgement"] is False
    details = error(
        client.post(f"{PROPOSALS}/{filed['id']}/approve", json={}), 409, "REVISION_CONFLICT"
    )["details"]
    assert details["operation_seq"] == 1
    assert (details["expected_revision"], details["current_revision"]) == (
        start["revision"],
        start["revision"] + 1,
    )
    assert release_row(catalog_db)["notes"] == "Human note"
    assert int(scalar(catalog_db, "SELECT count(*) FROM identifiers")) == identifiers

    # Seen at the revision the person left, the reviewer takes the proposed notes: the server
    # counts the revisions itself (attach then update), so no revision arithmetic is sent.
    body = {
        "seen_revisions": seen_from(view),
        "resolutions": [{"seq": 2, "fields": {"notes": "proposed"}}],
    }
    out = approve(client, filed["id"], body)
    assert [o["expected_revision"] for o in out["applied_result"]["operations"]] == [
        start["revision"] + 1,
        start["revision"] + 2,
    ]
    assert release_row(catalog_db)["notes"] == "Signed copy"
    assert release_row(catalog_db)["revision"] == start["revision"] + 3
    assert int(scalar(catalog_db, "SELECT count(*) FROM identifiers")) == identifiers + 1


def test_a_person_edit_after_the_page_loaded_is_409_and_nothing_is_applied(
    client: TestClient,
    catalog_db: Database,
    set_actor: SetActor,
    malcador: Actor,
    reviewer: Actor,
) -> None:
    """The reviewer decided against what they saw; a newer edit is never silently overwritten."""
    start = release_row(catalog_db)
    filed = submit(client, attach_then_update(start["revision"]))
    identifiers = int(scalar(catalog_db, "SELECT count(*) FROM identifiers"))
    as_person(set_actor)
    person_patch(client, f"{RELEASES}/{PAPERBACK}", start["revision"], {"notes": "Human note"})
    set_actor(reviewer)
    view = load(client, filed["id"])  # the reviewer's page, at start + 1

    as_person(set_actor)  # ... and the person edits again before the reviewer presses Approve
    person_patch(client, f"{RELEASES}/{PAPERBACK}", start["revision"] + 1, {"notes": "Again"})
    set_actor(reviewer)
    r = client.post(f"{PROPOSALS}/{filed['id']}/approve", json={"seen_revisions": seen_from(view)})
    details = error(r, 409, "REVISION_CONFLICT")["details"]
    assert (details["entity_type"], details["entity_id"]) == ("release", PAPERBACK)
    assert (details["expected_revision"], details["current_revision"]) == (
        start["revision"] + 1,
        start["revision"] + 2,
    )
    assert details["current"]["notes"] == "Again"
    assert release_row(catalog_db) == {
        "notes": "Again",
        "edition_name": start["edition_name"],
        "revision": start["revision"] + 2,
    }
    assert int(scalar(catalog_db, "SELECT count(*) FROM identifiers")) == identifiers
    assert load(client, filed["id"])["status"] == "PENDING"
    assert audit_rows(catalog_db, action="proposal.approved") == []


def notes_then_edition(revision: int) -> dict[str, Any]:
    """[UpdateRelease notes expected n, UpdateRelease edition_name expected n + 1] (R2-01)."""
    return {
        "operations": [
            update_release(revision, {"notes": "Signed"}),
            update_release(revision + 1, {"edition_name": "Second printing"}),
        ]
    }


@pytest.mark.parametrize(
    ("person_notes", "resolutions", "reason"),
    [
        ("Signed", [], "NO_CHANGE"),
        ("Human note", [{"seq": 1, "fields": {"notes": "current"}}], "KEPT_CURRENT"),
    ],
    ids=["person-made-change-1", "reviewer-keeps-change-1"],
)
def test_a_change_after_a_no_op_or_kept_one_still_applies(
    client: TestClient,
    catalog_db: Database,
    set_actor: SetActor,
    malcador: Actor,
    reviewer: Actor,
    person_notes: str,
    resolutions: list[dict[str, Any]],
    reason: str,
) -> None:
    """R2-01, R3-04: change 1 no longer runs (a person already made it, or the reviewer kept the
    person's value), and change 2 still applies against the record as it is."""
    start = release_row(catalog_db)
    filed = submit(client, notes_then_edition(start["revision"]))
    as_person(set_actor)
    person_patch(client, f"{RELEASES}/{PAPERBACK}", start["revision"], {"notes": person_notes})

    set_actor(reviewer)
    view = load(client, filed["id"])
    assert [o["already_applied"] for o in view["operations"]] == [person_notes == "Signed", False]
    body = {"seen_revisions": seen_from(view), "resolutions": resolutions}
    out = approve(client, filed["id"], body)
    assert out["modified_by_reviewer"] is bool(resolutions)
    assert out["applied_result"]["skipped"] == [{"seq": 1, "reason": reason}]
    assert [(o["seq"], o["expected_revision"], o["payload"]) for o in out["operations"][1:]] == [
        (2, start["revision"] + 1, {"edition_name": "Second printing"})
    ]
    assert out["operations"][1]["result"]["expected_revision"] == start["revision"] + 1
    assert out["operations"][0]["result"] == {"seq": 1, "reason": reason}
    # One person edit and one applied update: each bumped the Release exactly once.
    assert release_row(catalog_db) == {
        "notes": person_notes,
        "edition_name": "Second printing",
        "revision": start["revision"] + 2,
    }


@pytest.mark.parametrize(
    ("resolutions", "final", "bumps"),
    [
        ([], "start", 2),
        ([{"seq": 2, "skip": True}], "Temp", 1),
        ([{"seq": 2, "fields": {"notes": {"edited": "Final"}}}], "Final", 2),
        ([{"seq": 1, "skip": True}], "start", 0),  # change 2 then equals the record: NO_CHANGE
    ],
    ids=["as-filed", "skip-2", "edit-2", "skip-1"],
)
def test_a_revert_within_one_proposal_ends_where_the_reviewer_chose(
    client: TestClient,
    catalog_db: Database,
    set_actor: SetActor,
    malcador: Actor,
    reviewer: Actor,
    resolutions: list[dict[str, Any]],
    final: str,
    bumps: int,
) -> None:
    """R3-01 (i): [notes="Temp", notes=<what it was>]. Change 2 equals the value before the
    proposal, but not the value change 1 leaves, so it is not a no-op and is never dropped."""
    start = release_row(catalog_db)
    ops = [
        update_release(start["revision"], {"notes": "Temp"}),
        update_release(start["revision"] + 1, {"notes": start["notes"]}),
    ]
    filed = submit(client, {"operations": ops})
    set_actor(reviewer)
    view = load(client, filed["id"])
    # Change 2's value is what the record has now, but change 1 sets that field first.
    assert view["operations"][1]["diff"][0]["current"] == start["notes"]
    assert [o["already_applied"] for o in view["operations"]] == [False, False]
    approve(client, filed["id"], {"seen_revisions": seen_from(view), "resolutions": resolutions})
    expected = start["notes"] if final == "start" else final
    after = release_row(catalog_db)
    assert after["notes"] == expected
    assert after["revision"] == start["revision"] + bumps  # R4-03: proves what actually ran


def test_a_repeated_field_on_a_moved_work_still_applies_the_rest(
    client: TestClient,
    catalog_db: Database,
    set_actor: SetActor,
    malcador: Actor,
    reviewer: Actor,
) -> None:
    """R3-01 (ii): [title=S, title=S, description=d] on a Work a person has since edited (another
    field): change 2 changes nothing once change 1 ran, and change 3 still applies."""
    as_person(set_actor)
    created = client.post(
        WORKS, json={"type": "BOOK", "title": "X", "metadata_state": "PROVISIONAL"}
    )
    assert created.status_code == 201, created.text
    work = created.json()
    rev = work["revision"]

    def update(revision: int, payload: dict[str, Any]) -> dict[str, Any]:
        return {
            "command": "UpdateWork",
            "target_entity_type": "work",
            "target_id": work["id"],
            "expected_revision": revision,
            "payload": payload,
        }

    set_actor(fixture_agent(MALCADOR))
    ops = [update(rev, {"title": "S"}), update(rev + 1, {"title": "S"})]
    filed = submit(client, {"operations": [*ops, update(rev + 1, {"description": "d"})]})
    as_person(set_actor)
    person_patch(client, f"{WORKS}/{work['id']}", rev, {"original_year": 1999})

    set_actor(reviewer)
    view = load(client, filed["id"])
    assert [o["stale"] for o in view["operations"]] == [True, True, True]
    out = approve(client, filed["id"], {"seen_revisions": seen_from(view)})
    assert out["applied_result"]["skipped"] == [{"seq": 2, "reason": "NO_CHANGE"}]
    assert [(o["seq"], o["expected_revision"]) for o in out["applied_result"]["operations"]] == [
        (1, rev + 1),
        (3, rev + 2),
    ]
    after = client.get(f"{WORKS}/{work['id']}").json()
    assert (after["title"], after["description"], after["original_year"]) == ("S", "d", 1999)
    assert after["revision"] == rev + 3


def test_an_attach_a_person_already_made_is_skipped_and_the_update_applies(
    client: TestClient,
    catalog_db: Database,
    set_actor: SetActor,
    malcador: Actor,
    reviewer: Actor,
) -> None:
    """R3-02: the view shows the attach as already done (``current`` = ``proposed``), and the
    server skips it instead of counting it."""
    start = release_row(catalog_db)
    filed = submit(client, attach_then_update(start["revision"]))
    as_person(set_actor)
    r = client.post(f"{RELEASES}/{PAPERBACK}/identifiers", json=SHELF_TAG)
    assert r.status_code == 201, r.text
    identifiers = int(scalar(catalog_db, "SELECT count(*) FROM identifiers"))

    set_actor(reviewer)
    view = load(client, filed["id"])
    attach, notes = view["operations"]
    assert attach["diff"] == [
        {"field": "identifiers", "original": None, "current": SHELF_TAG, "proposed": SHELF_TAG}
    ]
    assert (attach["already_applied"], notes["already_applied"]) == (True, False)
    resolutions = [{"seq": 2, "fields": {"notes": "proposed"}}]
    body = {"seen_revisions": seen_from(view), "resolutions": resolutions}
    out = approve(client, filed["id"], body)
    assert out["status"] == "APPROVED" and out["modified_by_reviewer"] is False
    assert out["applied_result"]["skipped"] == [{"seq": 1, "reason": "ALREADY_ATTACHED"}]
    assert [o["expected_revision"] for o in out["applied_result"]["operations"]] == [
        start["revision"] + 1
    ]
    assert release_row(catalog_db)["notes"] == "Signed copy"
    assert release_row(catalog_db)["revision"] == start["revision"] + 2
    assert int(scalar(catalog_db, "SELECT count(*) FROM identifiers")) == identifiers
    (decision,) = audit_rows(catalog_db, action="proposal.approved")
    assert decision["after"]["skipped"] == [{"seq": 1, "reason": "ALREADY_ATTACHED"}]
    assert decision["after"]["resolutions"] == [
        {"seq": 2, "skip": False, "fields": {"notes": "proposed"}}
    ]
    assert [o["seq"] for o in decision["after"]["operations"]] == [2]
    assert "1 of 2 skipped" in decision["summary"]


def test_a_delete_a_person_already_made_is_skipped(
    client: TestClient,
    catalog_db: Database,
    set_actor: SetActor,
    malcador: Actor,
    reviewer: Actor,
) -> None:
    as_person(set_actor)
    r = client.post(f"{RELEASES}/{PAPERBACK}/identifiers", json=SHELF_TAG)
    assert r.status_code == 201, r.text
    identifier = r.json()["identifier"]["id"]
    start = release_row(catalog_db)
    delete = {
        "command": "DeleteIdentifier",
        "target_entity_type": "identifier",
        "target_id": identifier,
        "expected_revision": start["revision"],
        "payload": {},
    }
    set_actor(fixture_agent(MALCADOR))
    filed = submit(client, {"operations": [delete]})
    as_person(set_actor)
    assert client.delete(f"/api/v1/identifiers/{identifier}").status_code in (200, 204)

    set_actor(reviewer)
    view = load(client, filed["id"])
    (op,) = view["operations"]
    assert op["already_applied"] is True and op["diff"][0]["current"] is None
    out = approve(client, filed["id"], {"seen_revisions": seen_from(view)})
    assert out["applied_result"]["skipped"] == [{"seq": 1, "reason": "ALREADY_DELETED"}]
    assert release_row(catalog_db)["revision"] == start["revision"] + 1  # the person's delete


def narrow_reviewer() -> Actor:
    """A reviewer holding ``proposals:approve`` but not ``catalog:write`` (no shipped role is
    like this; the check must not depend on that, R4-05)."""
    return Actor(
        kind=ActorKind.USER,
        id=EDITOR_DEMO,
        label="user:editor_demo",
        scopes=frozenset({"catalog:read", "proposals:write", "proposals:approve"}),
        user_id=EDITOR_DEMO,
        username="editor_demo",
        role=Role.EDITOR,
        can_review=True,
        auth_method="session",
    )


@pytest.mark.parametrize("skip", ["ALREADY_DELETED", "NO_CHANGE", "APPLIED"])
def test_r4_05_reviewer_scopes_are_checked_before_a_skip_is_decided(
    client: TestClient,
    catalog_db: Database,
    set_actor: SetActor,
    malcador: Actor,
    skip: str,
) -> None:
    """R4-05 (M6 review, M8 hardening): an operation that would be skipped as ALREADY_DELETED or
    NO_CHANGE still needs the reviewer's scopes, so the approval is 403 and nothing changes; an
    operation that would apply is refused the same way (security.md §3)."""
    as_person(set_actor)
    if skip == "ALREADY_DELETED":
        r = client.post(f"{RELEASES}/{PAPERBACK}/identifiers", json=SHELF_TAG)
        assert r.status_code == 201, r.text
        identifier = r.json()["identifier"]["id"]
        op = {
            "command": "DeleteIdentifier",
            "target_entity_type": "identifier",
            "target_id": identifier,
            "expected_revision": release_row(catalog_db)["revision"],
            "payload": {},
        }
    else:
        notes = "Signed copy" if skip == "NO_CHANGE" else "Proposed note"
        op = update_release(release_row(catalog_db)["revision"], {"notes": notes})
    set_actor(fixture_agent(MALCADOR))
    filed = submit(client, {"operations": [op]})
    as_person(set_actor)
    if skip == "ALREADY_DELETED":
        assert client.delete(f"/api/v1/identifiers/{identifier}").status_code in (200, 204)
    elif skip == "NO_CHANGE":
        start = release_row(catalog_db)
        person_patch(client, f"{RELEASES}/{PAPERBACK}", start["revision"], {"notes": "Signed copy"})
    set_actor(fixture_user(EDITOR_DEMO))
    view = load(client, filed["id"])
    before = release_row(catalog_db), len(audit_rows(catalog_db))

    set_actor(narrow_reviewer())
    r = client.post(f"{PROPOSALS}/{filed['id']}/approve", json={"seen_revisions": seen_from(view)})
    details = error(r, 403, "INSUFFICIENT_SCOPE")["details"]
    assert details["required_scope"] == "catalog:write" and details["operation_seq"] == 1
    assert (release_row(catalog_db), len(audit_rows(catalog_db))) == before
    set_actor(fixture_user(EDITOR_DEMO))
    assert load(client, filed["id"])["status"] == "PENDING"
    # a reviewer with the scope gets the skip, as before
    out = approve(client, filed["id"], {"seen_revisions": seen_from(view)})
    if skip == "APPLIED":
        assert out["applied_result"]["skipped"] == []
        assert release_row(catalog_db)["notes"] == "Proposed note"
    else:
        assert out["applied_result"]["skipped"] == [{"seq": 1, "reason": skip}]


def test_keeping_the_current_value_leaves_the_person_edit(
    client: TestClient,
    catalog_db: Database,
    set_actor: SetActor,
    malcador: Actor,
    reviewer: Actor,
) -> None:
    start = release_row(catalog_db)
    payload = {"notes": "Signed", "edition_name": "Second printing"}
    filed = submit(client, {"operations": [update_release(start["revision"], payload)]})
    as_person(set_actor)
    person_patch(client, f"{RELEASES}/{PAPERBACK}", start["revision"], {"notes": "Human note"})

    set_actor(reviewer)
    view = load(client, filed["id"])
    url = f"{PROPOSALS}/{filed['id']}/approve"
    keep_all = {"seq": 1, "fields": {"notes": "current", "edition_name": "current"}}
    for nothing in ([keep_all], [{"seq": 1, "skip": True}]):
        body = {"seen_revisions": seen_from(view), "resolutions": nothing}
        assert (
            error(client.post(url, json=body), 422, "VALIDATION_FAILED")["details"]["errors"][0][
                "code"
            ]
            == "nothing_to_apply"
        )
    resolutions = [{"seq": 1, "fields": {"notes": "current"}}]
    out = approve(
        client, filed["id"], {"seen_revisions": seen_from(view), "resolutions": resolutions}
    )
    assert out["modified_by_reviewer"] is True
    assert out["applied_result"]["operations"][0]["payload"] == {"edition_name": "Second printing"}
    assert release_row(catalog_db) == {
        "notes": "Human note",
        "edition_name": "Second printing",
        "revision": start["revision"] + 2,
    }


def test_resolutions_must_name_the_proposal(
    client: TestClient,
    catalog_db: Database,
    set_actor: SetActor,
    malcador: Actor,
    reviewer: Actor,
) -> None:
    start = release_row(catalog_db)
    filed = submit(client, attach_then_update(start["revision"]))
    set_actor(reviewer)
    url = f"{PROPOSALS}/{filed['id']}/approve"
    cases = [
        ({"resolutions": [{"seq": 3}]}, "unknown_operation"),
        ({"resolutions": [{"seq": 2}, {"seq": 2}]}, "duplicate_operation"),
        ({"resolutions": [{"seq": 2, "fields": {"edition_name": "proposed"}}]}, "unknown_field"),
        (
            {"resolutions": [{"seq": 1, "fields": {"value": "current"}}]},
            "resolution_not_applicable",
        ),
        ({"operations": attach_then_update(start["revision"])["operations"]}, "extra_forbidden"),
        ({"acknowledged_base_revisions": []}, "extra_forbidden"),
        ({"resolutions": [{"seq": 2, "fields": {"notes": "mine"}}]}, None),
    ]
    for body, code in cases:
        details = error(client.post(url, json=body), 422, "VALIDATION_FAILED")["details"]
        if code is not None:
            assert details["errors"][0]["code"] == code, body
    # An edited value the command rejects is its 422, located in the operation's payload.
    bad = {"resolutions": [{"seq": 2, "fields": {"notes": {"edited": "x" * 5000}}}]}
    details = error(client.post(url, json=bad), 422, "VALIDATION_FAILED")["details"]
    assert details["operation_seq"] == 2
    assert details["errors"][0]["loc"][:5] == ["body", "operations", 1, "payload", "notes"]
    assert release_row(catalog_db) == start
    assert load(client, filed["id"])["status"] == "PENDING"


def add_copy() -> dict[str, Any]:
    """An AddHolding on PAPERBACK: the Release is a base, but not the operation's target."""
    return {
        "operations": [
            {
                "command": "AddHolding",
                "payload": {"release_id": PAPERBACK, "ownership_kind": "PHYSICAL"},
            }
        ]
    }


def test_a_stale_create_shows_what_moved_and_needs_it_seen(
    client: TestClient,
    catalog_db: Database,
    set_actor: SetActor,
    malcador: Actor,
    reviewer: Actor,
) -> None:
    start = release_row(catalog_db)
    filed = submit(client, add_copy())
    assert filed["moved_bases"] == []
    holdings = int(scalar(catalog_db, "SELECT count(*) FROM holdings"))
    as_person(set_actor)  # a person corrects the Release the copy goes on
    notes = {"notes": "Actually the 2nd printing"}
    person_patch(client, f"{RELEASES}/{PAPERBACK}", start["revision"], notes)
    now = start["revision"] + 1

    set_actor(reviewer)
    url = f"{PROPOSALS}/{filed['id']}/approve"
    view = load(client, filed["id"])
    assert view["stale"] is True
    (moved,) = view["moved_bases"]
    assert moved == {
        "entity_type": "release",
        "id": PAPERBACK,
        "revision": start["revision"],
        "current_revision": now,
        "operation_seqs": [1],
        "needs_acknowledgement": True,
        "ui_url": moved["ui_url"],
    }
    assert moved["ui_url"].endswith(f"/releases/{PAPERBACK}")

    # As filed (the moved Release not named), or named at a revision it has since moved past:
    # 409, nothing applied (R1-15).
    old = [{"entity_type": "release", "id": PAPERBACK, "revision": start["revision"]}]
    for body in ({}, {"seen_revisions": old}):
        details = error(client.post(url, json=body), 409, "REVISION_CONFLICT")["details"]
        assert (details["entity_type"], details["entity_id"]) == ("release", PAPERBACK)
        assert (details["expected_revision"], details["current_revision"]) == (
            start["revision"],
            now,
        )
    assert int(scalar(catalog_db, "SELECT count(*) FROM holdings")) == holdings
    assert load(client, filed["id"])["status"] == "PENDING"

    seen = [{"entity_type": "release", "id": PAPERBACK, "revision": now}]
    assert seen_from(view) == seen
    out = approve(client, filed["id"], {"note": "Checked", "seen_revisions": seen})
    assert out["status"] == "APPROVED" and out["moved_bases"] == []
    assert int(scalar(catalog_db, "SELECT count(*) FROM holdings")) == holdings + 1
    (decision,) = audit_rows(catalog_db, action="proposal.approved")
    assert decision["after"]["seen_revisions"] == seen


def test_an_edited_stale_create_applies_the_reviewer_value(
    client: TestClient,
    catalog_db: Database,
    set_actor: SetActor,
    malcador: Actor,
    reviewer: Actor,
) -> None:
    start = release_row(catalog_db)
    body = add_copy()
    body["operations"][0]["payload"]["notes"] = "Agent note"
    filed = submit(client, body)
    as_person(set_actor)
    person_patch(client, f"{RELEASES}/{PAPERBACK}", start["revision"], {"notes": "Corrected"})
    set_actor(reviewer)
    view = load(client, filed["id"])
    resolutions = [{"seq": 1, "fields": {"notes": {"edited": "Reviewer's note"}}}]
    out = approve(
        client, filed["id"], {"seen_revisions": seen_from(view), "resolutions": resolutions}
    )
    assert out["modified_by_reviewer"] is True
    (applied,) = out["applied_result"]["operations"]
    assert applied["status"] == 201 and applied["expected_revision"] is None
    assert holding_row(catalog_db, applied["resource_id"])["notes"] == "Reviewer's note"


def test_an_agent_whose_sponsor_cannot_write_cannot_propose(
    client: TestClient, catalog_db: Database, set_actor: SetActor
) -> None:
    viewer = insert_user(catalog_db, "vic", Role.VIEWER)
    set_actor(
        agent_actor(
            viewer, "vic", scopes=("catalog:read", "proposals:write"), sponsor_role="viewer"
        )
    )
    r = client.post(PROPOSALS, json=notes_change())
    assert error(r, 403, "INSUFFICIENT_SCOPE")["details"]["required_scope"] == "proposals:write"


# --------------------------------------------------------------------------- authz


def test_tokens_never_decide(
    client: TestClient, catalog_db: Database, set_actor: SetActor, malcador: Actor
) -> None:
    filed = submit(client)
    for action in ("approve", "reject"):
        r = client.post(f"{PROPOSALS}/{filed['id']}/{action}", json={})
        assert error(r, 403, "INSUFFICIENT_SCOPE")["details"]["required_scope"] == (
            "proposals:approve"
        )
    set_actor(scribe_proposer())  # another agent: cannot see it (P10)
    error(client.get(f"{PROPOSALS}/{filed['id']}"), 404, "NOT_FOUND")
    assert client.get(PROPOSALS).json()["items"] == []


def test_a_non_reviewer_sees_only_their_own(
    client: TestClient, catalog_db: Database, set_actor: SetActor, malcador: Actor
) -> None:
    filed = submit(client)
    editor = insert_user(catalog_db, "eddie", Role.EDITOR)
    set_actor(user_actor(editor, "eddie", Role.EDITOR))
    error(client.get(f"{PROPOSALS}/{filed['id']}"), 404, "NOT_FOUND")
    error(client.post(f"{PROPOSALS}/{filed['id']}/approve", json={}), 403, "INSUFFICIENT_SCOPE")
    own = submit(client, notes_change("mine"))
    assert [p["id"] for p in client.get(PROPOSALS).json()["items"]] == [own["id"]]
    set_actor(fixture_user(EDITOR_DEMO))
    every = client.get(PROPOSALS, params={"sort": "created_at"}).json()
    assert [p["id"] for p in every["items"]] == [filed["id"], own["id"]] and every["total"] == 2
    assert client.get(PROPOSALS, params={"mine": "true"}).json()["items"] == []
    filtered = client.get(PROPOSALS, params={"command": "UpdateHolding", "origin": "DIRECT"})
    assert filtered.json()["total"] == 2
    error(client.get(PROPOSALS, params={"status": "STALE"}), 422, "VALIDATION_FAILED")


def test_self_decisions_and_break_glass(
    client: TestClient, catalog_db: Database, set_actor: SetActor
) -> None:
    set_actor(fixture_user(EDITOR_DEMO))
    own = submit(client)
    assert own["can_decide"] is False and own["can_withdraw"] is True
    error(client.post(f"{PROPOSALS}/{own['id']}/approve", json={}), 403, "SELF_APPROVAL_FORBIDDEN")
    error(client.post(f"{PROPOSALS}/{own['id']}/reject", json={}), 403, "SELF_APPROVAL_FORBIDDEN")
    r = client.post(f"{PROPOSALS}/{own['id']}/approve", json={"break_glass": True, "note": "x"})
    assert error(r, 422, "VALIDATION_FAILED")["details"]["reason"] == "break_glass_not_allowed"
    withdrawn = client.post(f"{PROPOSALS}/{own['id']}/withdraw", json={"note": "oops"})
    assert withdrawn.status_code == 200 and withdrawn.json()["status"] == "WITHDRAWN"
    assert withdrawn.json()["withdrawn_at"] is not None
    # Decided: 409 PROPOSAL_NOT_PENDING comes before the self-decision check (R1-16).
    for action in ("approve", "reject"):
        r = client.post(f"{PROPOSALS}/{own['id']}/{action}", json={})
        assert error(r, 409, "PROPOSAL_NOT_PENDING")["details"]["status"] == "WITHDRAWN"

    set_actor(fixture_user(ADMIN_DEMO))
    mine = submit(client, notes_change("admin"))
    url = f"{PROPOSALS}/{mine['id']}/approve"
    r = client.post(url, json={"break_glass": True})
    assert error(r, 422, "VALIDATION_FAILED")["details"]["reason"] == "break_glass_requires_note"
    r = client.post(url, json={"break_glass": True, "note": "Nobody else is home"})
    assert r.status_code == 200, r.text
    assert r.json()["break_glass"] is True and r.json()["status"] == "APPROVED"


def test_reject_and_withdraw(
    client: TestClient,
    catalog_db: Database,
    set_actor: SetActor,
    malcador: Actor,
    reviewer: Actor,
) -> None:
    first, second = submit(client), submit(client, notes_change("other"))
    set_actor(reviewer)
    r = client.post(f"{PROPOSALS}/{second['id']}/withdraw", json={})
    assert error(r, 403, "INSUFFICIENT_SCOPE")["details"]["required_scope"] == "submitter"
    error(
        client.post(f"{PROPOSALS}/{first['id']}/reject", headers={"If-Match": '"9"'}, json={}),
        409,
        "REVISION_CONFLICT",
    )
    rejected = client.post(f"{PROPOSALS}/{first['id']}/reject", json={"note": "No"})
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["status"] == "REJECTED" and rejected.json()["review_note"] == "No"
    set_actor(fixture_agent(MALCADOR))
    withdrawn = client.post(f"{PROPOSALS}/{second['id']}/withdraw", json={})
    assert withdrawn.status_code == 200 and withdrawn.json()["status"] == "WITHDRAWN"
    assert holding_row(catalog_db)["revision"] == 1
    actions = [r["action"] for r in audit_rows(catalog_db)]
    assert actions == [
        "proposal.submitted",
        "proposal.submitted",
        "proposal.rejected",
        "proposal.withdrawn",
    ]


@pytest.mark.parametrize(
    ("status", "decide", "retry"),
    [
        ("REJECTED", "reject", "approve"),
        ("REJECTED", "reject", "reject"),
        ("REJECTED", "reject", "withdraw"),
        ("APPROVED", "approve", "reject"),
        ("APPROVED", "approve", "withdraw"),
        ("WITHDRAWN", "withdraw", "withdraw"),
    ],
)
def test_terminal_proposal_transitions_are_refused(
    client: TestClient,
    catalog_db: Database,
    set_actor: SetActor,
    malcador: Actor,
    reviewer: Actor,
    status: str,
    decide: str,
    retry: str,
) -> None:
    filed = submit(client)
    url = f"{PROPOSALS}/{filed['id']}"
    set_actor(malcador if decide == "withdraw" else reviewer)
    decided = client.post(f"{url}/{decide}", json={})
    assert decided.status_code == 200, decided.text
    assert decided.json()["status"] == status

    set_actor(malcador if retry == "withdraw" else reviewer)
    before = load(client, filed["id"])
    audit_before = audit_rows(catalog_db)
    holding_before = holding_row(catalog_db)
    response = client.post(f"{url}/{retry}", json={})
    assert error(response, 409, "PROPOSAL_NOT_PENDING")["details"]["status"] == status
    assert load(client, filed["id"]) == before
    assert audit_rows(catalog_db) == audit_before
    assert holding_row(catalog_db) == holding_before


def test_an_inactive_submitter_blocks_approval(
    client: TestClient,
    catalog_db: Database,
    set_actor: SetActor,
    malcador: Actor,
    reviewer: Actor,
) -> None:
    filed = submit(client)
    with catalog_db.write() as s:
        s.execute(
            text(
                "UPDATE agent_tokens SET revoked_at = '2026-11-08T00:00:00.000Z', "
                "revoked_by_user_id = :u WHERE id = :id"
            ),
            {"u": ADMIN_DEMO, "id": MALCADOR},
        )
    set_actor(reviewer)
    r = client.post(f"{PROPOSALS}/{filed['id']}/approve", json={})
    error(r, 409, "PROPOSAL_SUBMITTER_INACTIVE")
    assert client.get(f"{PROPOSALS}/{filed['id']}").json()["status"] == "PENDING"


def test_approval_dry_run_rolls_back(
    client: TestClient,
    catalog_db: Database,
    set_actor: SetActor,
    malcador: Actor,
    reviewer: Actor,
) -> None:
    before = holding_row(catalog_db)
    filed = submit(client)
    set_actor(reviewer)
    edited = [{"seq": 1, "fields": {"notes": {"edited": "Reviewer's note"}}}]
    for body in ({}, {"resolutions": edited}):
        r = client.post(f"{PROPOSALS}/{filed['id']}/approve", json=body, params={"dry_run": "true"})
        assert r.status_code == 200, r.text
        assert r.json()["dry_run"] is True and r.json()["status"] == "APPROVED"
        assert r.json()["modified_by_reviewer"] is bool(body)
        assert client.get(f"{PROPOSALS}/{filed['id']}").json()["status"] == "PENDING"
        assert holding_row(catalog_db) == before
    assert audit_rows(catalog_db, action="proposal.approved") == []


def test_a_proposal_relying_on_more_than_100_records_can_be_approved(
    client: TestClient, catalog_db: Database, set_actor: SetActor
) -> None:
    """R4-01: three box sets of 40 existing Works each rely on 120 records. A person edits every
    Work after filing, so all 120 must be named in ``seen_revisions``; the cap fits any proposal."""
    as_person(set_actor)
    works: list[dict[str, Any]] = []
    for i in range(120):
        r = client.post(
            WORKS, json={"type": "BOOK", "title": f"Box {i}", "metadata_state": "PROVISIONAL"}
        )
        assert r.status_code == 201, r.text
        works.append(r.json())
    ops = [
        {
            "command": "AddRelease",
            "payload": {
                "display_name": f"Box set {k}",
                "contents": [{"work_id": w["id"]} for w in works[k * 40 : (k + 1) * 40]],
            },
        }
        for k in range(3)
    ]
    set_actor(fixture_agent(MALCADOR))
    filed = submit(client, {"operations": ops})
    as_person(set_actor)
    for w in works:
        person_patch(client, f"{WORKS}/{w['id']}", w["revision"], {"description": "edited"})
    set_actor(fixture_user(EDITOR_DEMO))
    view = load(client, filed["id"])
    seen = seen_from(view)
    assert len(seen) == 120
    approve(client, filed["id"], {"seen_revisions": seen[:100]}, status=409)  # all must be named
    out = approve(client, filed["id"], {"seen_revisions": seen})
    assert out["status"] == "APPROVED" and len(out["applied_result"]["operations"]) == 3


def test_an_unmoved_base_edited_after_the_page_loaded_is_409(
    client: TestClient,
    catalog_db: Database,
    set_actor: SetActor,
    malcador: Actor,
    reviewer: Actor,
) -> None:
    """R4-01 verification: nothing had moved when the reviewer looked, so the UI names no base;
    a person's edit after that still blocks approval (an unnamed base is held to its filed
    revision) and nothing is applied."""
    start = release_row(catalog_db)
    filed = submit(client, attach_then_update(start["revision"]))
    set_actor(reviewer)
    view = load(client, filed["id"])
    assert seen_from(view) == []
    as_person(set_actor)
    person_patch(client, f"{RELEASES}/{PAPERBACK}", start["revision"], {"notes": "Human"})
    set_actor(reviewer)
    r = client.post(f"{PROPOSALS}/{filed['id']}/approve", json={"seen_revisions": seen_from(view)})
    error(r, 409, "REVISION_CONFLICT")
    assert release_row(catalog_db)["notes"] == "Human"
    assert load(client, filed["id"])["status"] == "PENDING"
