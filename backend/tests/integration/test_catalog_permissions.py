"""Catalog permission matrix (security.md §3, §10 M1) and the review hook (ADR-0006 §4).

Humans: viewer reads only; editor and admin write. Agents: effective scope = token scopes ∩
sponsor. M6 registers ``CatalogReviewPolicy`` and the ``ProposalFiler`` (api-contract §13.2):
without EXACT_IDENTIFIER evidence every agent catalog write needs review. The ``m1_hook`` test
injects ``NeverRequireReview`` to keep the pipeline's no-review path covered.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from accession.db.session import Database
from accession.domain.catalog_review import CatalogReviewPolicy
from accession.domain.review import NeverRequireReview
from accession.security.actor import Actor, Role
from accession.services.pipeline import get_pipeline, set_review_policy
from accession.services.proposals import ProposalFiler
from tests.catalog_support import (
    ENTRIES,
    HOLDINGS,
    RELEASES,
    SEARCH,
    WORKS,
    audit_rows,
    fixture_agent,
    new_entry,
    snapshot,
)
from tests.conftest import SeededUser, SetActor
from tests.factory import agent_actor, insert_user, user_actor

LANTERN = "5219cb79-63bf-4387-b55b-91ef576a8e14"
PAPERBACK = "10ca850d-3581-4a2c-8a3a-2c1526195e01"  # VERIFIED
NIGHT_FREIGHT_MM = "da64b10f-a2a8-4bb1-b5af-dbad01094a18"  # PROVISIONAL
PAPERBACK_COPY = "f28b0f84-54fe-4a0b-9426-84ea22bf9152"
WRITER_TOKEN = "3b6f1d2e-8c4a-4f7e-9a2b-5d0c7e1f4a63"  # scribe_demo, sponsor editor_demo
EDITOR_DEMO = "8c37bddd-3ab0-4816-a725-754c7045fb04"

READS = [
    ("GET", WORKS),
    ("GET", f"{WORKS}/{LANTERN}"),
    ("GET", f"{RELEASES}/{PAPERBACK}"),
    ("GET", f"{HOLDINGS}/{PAPERBACK_COPY}"),
    ("GET", SEARCH),
]


def _writes() -> list[tuple[str, str, dict[str, Any], dict[str, str]]]:
    if1 = {"If-Match": '"1"'}
    return [
        ("POST", ENTRIES, new_entry(), {}),
        ("POST", HOLDINGS, {"release_id": PAPERBACK, "ownership_kind": "PHYSICAL"}, {}),
        ("PATCH", f"{WORKS}/{LANTERN}", {"description": "d"}, if1),
        ("PATCH", f"{RELEASES}/{PAPERBACK}", {"notes": "n"}, if1),
        ("PATCH", f"{HOLDINGS}/{PAPERBACK_COPY}", {"notes": "n"}, if1),
    ]


def test_m6_registers_the_catalog_review_policy_and_the_proposal_filer(app: FastAPI) -> None:
    pipeline = get_pipeline(app)
    assert isinstance(pipeline.review_policy, CatalogReviewPolicy)
    assert isinstance(pipeline.proposal_filer, ProposalFiler)


def test_anonymous_gets_401_everywhere(client: TestClient, catalog_db: Database) -> None:
    for method, url in READS:
        assert client.request(method, url).status_code == 401
    before = snapshot(catalog_db)
    for method, url, body, headers in _writes():
        r = client.request(method, url, json=body, headers=headers)
        assert r.status_code == 401
        assert r.json()["error"]["details"] == {"reason": "missing"}
    assert snapshot(catalog_db) == before


def test_viewer_reads_but_cannot_write(
    client: TestClient, catalog_db: Database, set_actor: SetActor
) -> None:
    viewer = insert_user(catalog_db, "vic", Role.VIEWER)
    set_actor(user_actor(viewer, "vic", Role.VIEWER))
    for method, url in READS:
        assert client.request(method, url).status_code == 200, url
    before = snapshot(catalog_db)
    for method, url, body, headers in _writes():
        r = client.request(method, url, json=body, headers=headers)
        assert r.status_code == 403
        assert r.json()["error"]["code"] == "INSUFFICIENT_SCOPE"
        assert r.json()["error"]["details"]["required_scope"] == "catalog:write"
    assert snapshot(catalog_db) == before


@pytest.mark.parametrize("role", [Role.EDITOR, Role.ADMIN])
def test_editor_and_admin_write_without_review(
    client: TestClient, catalog_db: Database, set_actor: SetActor, role: Role
) -> None:
    user = insert_user(catalog_db, f"u-{role.value}", role)
    set_actor(user_actor(user, f"u-{role.value}", role))
    for method, url, body, headers in _writes():
        r = client.request(method, url, json=body, headers=headers)
        assert r.status_code in (200, 201), (url, r.text)
    assert len({r["command_id"] for r in audit_rows(catalog_db)}) == 5


def test_agent_scope_is_limited_by_its_sponsor(
    client: TestClient, catalog_db: Database, set_actor: SetActor
) -> None:
    viewer = insert_user(catalog_db, "vic", Role.VIEWER)
    set_actor(agent_actor(viewer, "vic", sponsor_role=Role.VIEWER))  # token asks catalog:write
    r = client.post(HOLDINGS, json={"release_id": PAPERBACK, "ownership_kind": "PHYSICAL"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "INSUFFICIENT_SCOPE"
    assert client.get(f"{WORKS}/{LANTERN}").status_code == 200


# --------------------------------------------------------------------------- agents


@pytest.fixture
def writer(set_actor: SetActor, catalog_db: Database) -> Actor:
    agent = fixture_agent(WRITER_TOKEN)
    set_actor(agent)
    return agent


@pytest.fixture
def m6_policy(app: FastAPI) -> None:
    set_review_policy(app, CatalogReviewPolicy())


def test_agent_with_catalog_write_writes_directly_under_the_m1_hook(
    app: FastAPI, client: TestClient, catalog_db: Database, writer: Actor
) -> None:
    set_review_policy(app, NeverRequireReview())
    for method, url, body, headers in _writes():
        before = snapshot(catalog_db)
        dry = client.request(method, url, json=body, headers=headers, params={"dry_run": "true"})
        assert dry.status_code == 200, (url, dry.text)
        out = dry.json()
        assert out["dry_run"] is True and out["requires_review"] is False and out["review"] is None
        assert snapshot(catalog_db) == before
        r = client.request(method, url, json=body, headers=headers)
        assert r.status_code in (200, 201), (url, r.text)
        assert "requires_review" not in r.json()
    rows = audit_rows(catalog_db)
    assert {r["actor_kind"] for r in rows} == {"agent"}
    assert {r["sponsor_user_id"] for r in rows} == {EDITOR_DEMO}


# --------------------------------------------------------------- M6 policy, injected explicitly


def _review(r: Any) -> dict[str, Any]:
    assert r.status_code == 403, r.text
    error: dict[str, Any] = r.json()["error"]
    assert error["code"] == "REVIEW_REQUIRED"
    assert error["hint"].startswith("POST details.proposal to /api/v1/proposals")
    return error["details"]


def test_agent_copy_add_to_verified_release_needs_review_without_identifier_evidence(
    client: TestClient, catalog_db: Database, writer: Actor, m6_policy: None
) -> None:
    before = snapshot(catalog_db)
    body = {"release_id": PAPERBACK, "ownership_kind": "PHYSICAL", "notes": "Second copy"}
    details = _review(client.post(HOLDINGS, json=body, headers={"Idempotency-Key": "a1"}))
    assert details["reasons"] == ["UNVERIFIED_RELEASE_MAPPING"]
    proposal = details["proposal"]
    assert proposal["confidence_category"] == "UNVERIFIED_RELEASE"
    assert proposal["evidence"] == {} and proposal["rationale"] is None
    assert proposal["operations"] == [
        {
            "command": "AddHolding",
            "target_entity_type": None,
            "target_id": None,
            "expected_revision": None,
            "payload": body,
        }
    ]
    assert snapshot(catalog_db) == before  # staged writes rolled back; no audit, no key record


def test_agent_dry_run_reports_requires_review(
    client: TestClient, catalog_db: Database, writer: Actor, m6_policy: None
) -> None:
    before = snapshot(catalog_db)
    body = {
        "release": {"mode": "existing", "release_id": PAPERBACK},
        "holding": {"ownership_kind": "PHYSICAL"},
    }
    r = client.post(
        ENTRIES, json=body, params={"dry_run": "true"}, headers={"Idempotency-Key": "d1"}
    )
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["dry_run"] is True and out["requires_review"] is True
    assert out["review"]["reasons"] == ["UNVERIFIED_RELEASE_MAPPING"]
    assert out["review"]["proposal"]["operations"][0]["command"] == "CreateCatalogEntry"
    assert out["review"]["proposal"]["operations"][0]["payload"] == body
    assert out["created"] == {
        "work": False,
        "release": False,
        "holding": True,
        "additional_works": [],
    }
    assert [w["code"] for w in out["warnings"]] == ["ALREADY_OWNED"]
    assert snapshot(catalog_db) == before


@pytest.mark.parametrize(
    ("method", "url", "body", "reasons", "target"),
    [
        ("POST", ENTRIES, new_entry(), ["UNVERIFIED_RELEASE_MAPPING"], None),
        (
            "POST",
            HOLDINGS,
            {"release_id": NIGHT_FREIGHT_MM, "ownership_kind": "PHYSICAL"},
            ["UNVERIFIED_RELEASE_MAPPING"],
            None,
        ),
        (
            "PATCH",
            f"{WORKS}/{LANTERN}",
            {"description": "d"},
            ["USER_CONFIRMED_FIELD_CHANGE"],
            ("work", LANTERN),
        ),
        (
            "PATCH",
            f"{RELEASES}/{PAPERBACK}",
            {"notes": "n"},
            ["USER_CONFIRMED_FIELD_CHANGE"],
            ("release", PAPERBACK),
        ),
        (
            "PATCH",
            f"{HOLDINGS}/{PAPERBACK_COPY}",
            {"status": "LOST"},
            ["DESTRUCTIVE_OPERATION"],
            ("holding", PAPERBACK_COPY),
        ),
        (
            "PATCH",
            f"{HOLDINGS}/{PAPERBACK_COPY}",
            {"release_id": "c42f58f4-2497-4b2c-9a44-9f547018da2b", "notes": "moved"},
            ["UNVERIFIED_RELEASE_MAPPING", "USER_CONFIRMED_FIELD_CHANGE"],
            ("holding", PAPERBACK_COPY),
        ),
    ],
)
def test_every_agent_catalog_write_needs_review_under_the_m6_policy(
    m6_policy: None,
    client: TestClient,
    catalog_db: Database,
    writer: Actor,
    method: str,
    url: str,
    body: dict[str, Any],
    reasons: list[str],
    target: tuple[str, str] | None,
) -> None:
    before = snapshot(catalog_db)
    headers = {"If-Match": '"1"'} if method == "PATCH" else {}
    details = _review(client.request(method, url, json=body, headers=headers))
    assert details["reasons"] == reasons
    op = details["proposal"]["operations"][0]
    if target is None:
        assert op["target_id"] is None and op["expected_revision"] is None
    else:
        assert (op["target_entity_type"], op["target_id"]) == target
        assert op["expected_revision"] == 1  # INV-28: an update names the revision it expects
        assert op["payload"] == body
    assert snapshot(catalog_db) == before


def test_invalid_agent_change_reports_its_invariant_error_not_review(
    client: TestClient, writer: Actor, m6_policy: None
) -> None:
    body = {"release_id": PAPERBACK, "ownership_kind": "OWNED_FILE", "condition": "GOOD"}
    r = client.post(HOLDINGS, json=body)
    assert r.status_code == 422
    r = client.post(HOLDINGS, json=body, params={"dry_run": "true"})
    assert r.status_code == 422  # a dry run reports the error too, never requires_review
    r = client.patch(f"{WORKS}/{LANTERN}", json={"title": "x"}, headers={"If-Match": '"9"'})
    assert r.status_code == 409  # the revision precondition precedes the review policy


def test_review_fallback_needs_proposals_write(
    client: TestClient, catalog_db: Database, set_actor: SetActor, editor: SeededUser
) -> None:
    set_actor(agent_actor(editor.id, editor.username, scopes=("catalog:read", "catalog:write")))
    body = {"release_id": PAPERBACK, "ownership_kind": "PHYSICAL"}
    r = client.post(HOLDINGS, json=body, params={"review_fallback": "proposal"})
    assert r.status_code == 403
    assert r.json()["error"]["details"]["required_scope"] == "proposals:write"


def test_review_fallback_without_a_proposal_filer_still_returns_review_required(
    app: FastAPI,
    client: TestClient,
    catalog_db: Database,
    set_actor: SetActor,
    editor: SeededUser,
    m6_policy: None,
) -> None:
    """With no ``ProposalFiler`` registered the 403 stands (the pipeline's own fallback)."""
    get_pipeline(app).proposal_filer = None
    set_actor(
        agent_actor(
            editor.id, editor.username, scopes=("catalog:read", "catalog:write", "proposals:write")
        )
    )
    before = snapshot(catalog_db)
    body = {"release_id": PAPERBACK, "ownership_kind": "PHYSICAL"}
    _review(client.post(HOLDINGS, json=body, params={"review_fallback": "proposal"}))
    assert snapshot(catalog_db) == before


def test_agent_unknown_reference_is_404_before_review(
    client: TestClient, writer: Actor, m6_policy: None
) -> None:
    r = client.post(
        HOLDINGS,
        json={"release_id": "00000000-0000-4000-8000-000000000000", "ownership_kind": "PHYSICAL"},
    )
    assert r.status_code == 404


def test_agent_reads_are_not_reviewed(client: TestClient, writer: Actor, m6_policy: None) -> None:
    for method, url in READS:
        assert client.request(method, url).status_code == 200


def test_system_actor_is_not_reviewed(
    client: TestClient, catalog_db: Database, set_actor: SetActor, m6_policy: None
) -> None:
    set_actor(Actor.system("admin-cli", scopes=("catalog:read", "catalog:write")))
    r = client.post(HOLDINGS, json={"release_id": PAPERBACK, "ownership_kind": "PHYSICAL"})
    assert r.status_code == 201
    assert r.json()["created_by"] == "system:admin-cli"


def test_editor_demo_fixture_is_the_writer_sponsor(writer: Actor) -> None:
    assert writer.sponsor_user_id == EDITOR_DEMO
    assert {"catalog:read", "catalog:write"} <= writer.scopes
