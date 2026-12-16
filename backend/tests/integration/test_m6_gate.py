"""M6 gate and M6-09 agent acceptance scenarios (implementation-plan M6; spec scenario 11).

The reference agent's story, end to end, with a real token issued through the admin API and the
official MCP SDK client over Streamable HTTP against the real app (uvicorn on loopback):

* queries DVD-only films and a person's finished books;
* records an authorized reading (no date invented) and is refused for an ungranted person;
* dry-runs, then adds, a copy with exact-identifier evidence on a VERIFIED Release;
* submits an uncertain media correction directly and through ``review_fallback="proposal"``;
* sees both PENDING, then the sponsor approves one and rejects the other over REST, and the
  agent sees APPROVED / REJECTED;
* the audit log names agent and sponsor for every agent action, and the reviewer plus the
  ``proposal_id`` on what the approval applied (api-contract §13.1 P7);
* the change feed shows the agent's and the human's changes and never ungranted activity.

The smaller parity tests below are the M6 gate: "Human, REST, CLI and MCP read/write the same
authoritative records through identical rules. Uncertain and destructive modifications are
reviewed; no direct DB, filesystem or Docker privileges given to any agent."
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

from slipcase.db.session import Database
from slipcase.mcp.results import absolutize_ui_urls
from tests import live_http
from tests.catalog_support import audit_rows
from tests.factory import FIXTURE_PASSWORD
from tests.image_fixtures import png
from tests.integration import test_mcp
from tests.integration.test_mcp import (
    ADMIN,
    EDITOR,
    Live,
    bearer,
    connect,
    rest,
    tool_error,
)
from tests.integration.test_mcp_writes import counts, meta, ok, patch, post

CLI_DIR = Path(__file__).resolve().parents[3] / "clients" / "slipcasectl"
if CLI_DIR.is_dir() and str(CLI_DIR) not in sys.path:
    sys.path.insert(0, str(CLI_DIR))

live = test_mcp.live  # the live-server fixture of test_mcp, shared by name

AVERY = "bfd112fa-1663-41d2-b6b2-59b7ff3cad03"  # admin_demo's person: NOT granted to the agent
BLAKE = "d5dc1093-c940-4faf-81b5-8c8dd7fc1aeb"  # editor_demo's person: the one grant
LANTERN = "5219cb79-63bf-4387-b55b-91ef576a8e14"  # Blake finished it (2025-03-30)
BORROWED_ATLAS = "d155de4a-9ea2-4add-9d0d-e916a9e1384f"  # a BOOK Blake has no session on
NIGHT_FREIGHT = "a192e6cd-127a-48b6-8b58-7bb043631fcd"
PAPERBACK = "10ca850d-3581-4a2c-8a3a-2c1526195e01"  # VERIFIED, ISBN 9781000000207
PAPERBACK_COPY = "f28b0f84-54fe-4a0b-9426-84ea22bf9152"
GLASS_HARBOR_DVD = "3f1e8858-3972-49ff-b446-3a534762a9f6"  # recorded as DVD; really Blu-ray
GLASS_HARBOR_BLURAY = "e793af02-7be3-4ba0-8b1b-e902149f3e0e"
GLASS_HARBOR_4K = "74dfaf08-5fd7-4595-81be-07ecd31072ee"
BLURAY_COPY = "c9d24a2b-ba24-4a47-a987-280186437340"  # OWNED copy of the Blu-ray Release
ISBN = {"identifiers": [{"scheme": "ISBN_13", "value": "9781000000207"}]}

AGENT_SCOPES = [
    "catalog:read",
    "catalog:write",
    "proposals:write",
    "activity:read",
    "activity:write",
]
CHANGES = "/api/v1/changes"


# --------------------------------------------------------------------------- helpers


def login(live: Live, username: str) -> tuple[httpx.Client, str]:
    client = live_http.client(base_url=live.url, headers={"Origin": live.url})
    r = client.post("/api/v1/auth/login", json={"username": username, "password": FIXTURE_PASSWORD})
    assert r.status_code == 200, r.text
    return client, str(r.json()["csrf_token"])


def issue_agent(
    live: Live,
    *,
    name: str = "malcador",
    scopes: list[str] | None = None,
    grants: list[dict[str, str]] | None = None,
    default_person_id: str | None = BLAKE,
) -> tuple[str, str]:
    """Issue a token through the admin API (as Settings → Agents does): ``(token, token_id)``."""
    body = {
        "name": name,
        "description": "M6 gate agent",
        "sponsor_user_id": EDITOR,  # editor_demo: role editor, can review
        "scopes": scopes or AGENT_SCOPES,
        "person_grants": grants
        if grants is not None
        else [{"person_id": BLAKE, "permission": "edit"}],
        "default_person_id": default_person_id,
        "expires_at": None,
    }
    with live.admin_session() as (session, csrf):
        r = session.post("/api/v1/agent-tokens", json=body, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 201, r.text
    issued = r.json()
    return str(issued["token"]), str(issued["agent_token"]["id"])


def upload_cover(live: Live, token: str) -> httpx.Response:
    return live_http.request(
        "POST",
        f"{live.url}/api/v1/images",
        files={"file": ("cover.png", png(), "image/png")},
        data={"release_id": PAPERBACK, "role": "COVER"},
        headers=bearer(token),
    )


def agent_rows(db: Database, token_id: str) -> list[dict[str, Any]]:
    return audit_rows(db, actor_id=token_id)


def titles_of(body: dict[str, Any]) -> set[str]:
    return {item["title"] for item in body["items"]}


def change_pages(live: Live, token: str, cursor: str | None = None) -> tuple[list[Any], str]:
    items: list[Any] = []
    while True:
        params = {"limit": "200", **({"cursor": cursor} if cursor else {})}
        page = rest(live, token, CHANGES, **params)
        items += page["items"]
        cursor = page["next_cursor"]
        if not page["has_more"]:
            return items, str(cursor)


# --------------------------------------------------------------------------- M6-09 scenario


async def test_m6_09_reference_agent_story(live: Live) -> None:
    token, token_id = issue_agent(live)
    reader, _ = live.token(["catalog:read"], sponsor=ADMIN)  # a bystander for the feed
    _, cursor0 = change_pages(live, token)  # "since" the story begins

    # An ungranted person's activity exists (Avery's, by the admin): the agent must never see it.
    admin, csrf = login(live, "admin_demo")
    r = admin.post(
        "/api/v1/activity-sessions",
        json={"person_id": AVERY, "work_id": NIGHT_FREIGHT, "state": "READING"},
        headers={"X-CSRF-Token": csrf},
    )
    assert r.status_code == 201, r.text
    avery_session = r.json()["id"]

    # The human owns one film on DVD alone and one on DVD and Blu-ray (over REST, as editor_demo).
    editor, editor_csrf = login(live, "editor_demo")
    for title, formats in (
        ("Gate DVD Only", ["DVD"]),
        ("Gate DVD And Blu-ray", ["DVD", "BLU_RAY"]),
    ):
        r = editor.post(
            "/api/v1/catalog-entries",
            json={
                "work": {"mode": "new", "type": "FILM", "title": title, "original_year": 2001},
                "release": {
                    "mode": "new",
                    "display_name": "Disc",
                    "formats": [{"code": code, "quantity": 1} for code in formats],
                },
                "holding": {"ownership_kind": "PHYSICAL", "condition": "GOOD"},
            },
            headers={"X-CSRF-Token": editor_csrf},
        )
        assert r.status_code == 201, r.text
    editor.close()

    async with connect(live, token) as client:
        # --- 1. reads: DVD-only films and Blake's finished books ----------------------------
        films = ok(
            await client.call_tool(
                "catalog_search", {"type": ["FILM"], "owned_formats_only": ["DVD"]}
            )
        )
        assert films == absolutize_ui_urls(
            rest(live, token, "/api/v1/search", type="FILM", owned_formats_only="DVD"), live.url
        )
        assert titles_of(films) == {"Gate DVD Only"}  # not the film owned on DVD and Blu-ray
        assert films["total"] == 1
        dvd_only = ok(await client.call_tool("catalog_search", {"owned_formats_only": ["DVD"]}))
        assert titles_of(dvd_only) == {"Station Nine", "Gate DVD Only"}

        finished = ok(
            await client.call_tool(
                "catalog_query_activity", {"person_id": [BLAKE], "state": ["COMPLETED"]}
            )
        )
        assert {i["work"]["title"] for i in finished["items"]} == {"The Lantern Cartographer"}
        assert {i["person"]["id"] for i in finished["items"]} == {BLAKE}
        assert (
            tool_error(await client.call_tool("catalog_query_activity", {"person_id": [AVERY]}))[
                "code"
            ]
            == "PROFILE_FORBIDDEN"
        )

        # --- 2. authorized reading: no date is invented; an ungranted person is refused -----
        before = counts(live)
        logged_result = await client.call_tool(
            "catalog_record_reading",
            {"work_id": BORROWED_ATLAS, "state": "COMPLETED", "idempotency_key": "g-read-1"},
        )
        logged = ok(logged_result)
        assert meta(logged_result)["status"] == 201
        assert logged["person"]["id"] == BLAKE  # the token's default person
        assert logged["state"] == "COMPLETED"
        assert logged["completed_on"] is None and logged["started_on"] is None
        stored = rest(live, token, f"/api/v1/activity-sessions/{logged['id']}")
        assert stored["completed_on"] is None and stored["started_on"] is None
        assert logged["created_by"] == "agent:malcador"
        assert counts(live)["activity_sessions"] == before["activity_sessions"] + 1
        refused = await client.call_tool(
            "catalog_record_reading",
            {"person_id": AVERY, "work_id": BORROWED_ATLAS, "state": "COMPLETED"},
        )
        assert tool_error(refused)["code"] == "PROFILE_FORBIDDEN"
        assert counts(live)["activity_sessions"] == before["activity_sessions"] + 1
        finished = ok(
            await client.call_tool(
                "catalog_query_activity", {"person_id": [BLAKE], "state": ["COMPLETED"]}
            )
        )
        assert {i["work"]["title"] for i in finished["items"]} == {
            "The Lantern Cartographer",
            "The Borrowed Atlas",
        }

        # --- 3. dry run, then add a copy on a VERIFIED Release with exact-identifier evidence
        add = {"release_id": PAPERBACK, "ownership_kind": "PHYSICAL", "evidence": ISBN}
        before = counts(live)
        dry_result = await client.call_tool(
            "catalog_add_holding", {**add, "dry_run": True, "idempotency_key": "g-add-1"}
        )
        dry = ok(dry_result)
        assert dry["dry_run"] is True and dry["requires_review"] is False
        assert counts(live) == before  # nothing written: no row, no audit, no idempotency key
        added_result = await client.call_tool(
            "catalog_add_holding", {**add, "idempotency_key": "g-add-1"}
        )
        added = ok(added_result)
        assert meta(added_result) == {"status": 201, "idempotent_replayed": False}
        assert added["release"]["id"] == PAPERBACK and added["created_by"] == "agent:malcador"
        assert counts(live)["holdings"] == before["holdings"] + 1

        # --- 4. an uncertain media correction, directly and via review fallback -------------
        correction = {
            "rationale": "The disc and spine of Glass Harbor say Blu-ray; the record says DVD.",
            "confidence_category": None,
            "evidence": {"notes": "Shelf photo, 2026-11-08."},
            "operations": [
                {
                    "command": "UpdateRelease",
                    "target_entity_type": "release",
                    "target_id": GLASS_HARBOR_DVD,
                    "expected_revision": 1,
                    "payload": {"formats": [{"code": "BLU_RAY", "quantity": 1}]},
                }
            ],
        }
        before = counts(live)
        dry_prop = ok(
            await client.call_tool("catalog_propose_change", {**correction, "dry_run": True})
        )
        assert dry_prop["dry_run"] is True
        assert counts(live) == before
        direct_result = await client.call_tool("catalog_propose_change", correction)
        direct = ok(direct_result)
        assert meta(direct_result)["status"] == 201
        assert direct["status"] == "PENDING" and direct["origin"] == "DIRECT"
        assert direct["submitter"]["label"] == "agent:malcador"
        assert direct["sponsor"]["id"] == EDITOR
        assert counts(live)["proposals"] == before["proposals"] + 1
        # the real record is untouched by a proposal
        release = rest(live, token, f"/api/v1/releases/{GLASS_HARBOR_DVD}")
        assert [f["code"] for f in release["formats"]] == ["DVD"]

        move_copy = {
            "holding_id": BLURAY_COPY,
            "expected_revision": 1,
            "release_id": GLASS_HARBOR_4K,  # the copy is really the 4K disc
        }
        bare = tool_error(await client.call_tool("catalog_update_holding", move_copy))
        assert bare["code"] == "REVIEW_REQUIRED"
        assert bare["details"]["reasons"] == ["UNVERIFIED_RELEASE_MAPPING"]
        fallback_result = await client.call_tool(
            "catalog_update_holding", {**move_copy, "review_fallback": "proposal"}
        )
        filed = ok(fallback_result)
        assert meta(fallback_result)["status"] == 202
        assert filed["status"] == "PENDING" and filed["origin"] == "REVIEW_FALLBACK"
        assert filed["reasons"] == ["UNVERIFIED_RELEASE_MAPPING"]
        fallback_id = filed["proposal_id"]
        holding = rest(live, token, f"/api/v1/holdings/{BLURAY_COPY}")
        assert holding["release"]["id"] == GLASS_HARBOR_BLURAY  # not applied

        # --- 5. sees both PENDING ----------------------------------------------------------
        pending = ok(await client.call_tool("catalog_list_pending_proposals", {}))
        assert {p["id"] for p in pending["items"]} == {direct["id"], fallback_id}
        assert {p["status"] for p in pending["items"]} == {"PENDING"}
        for proposal_id in (direct["id"], fallback_id):
            shown = ok(await client.call_tool("catalog_get_proposal", {"proposal_id": proposal_id}))
            assert shown["status"] == "PENDING" and shown["can_decide"] is False
            assert shown["submitter"]["label"] == "agent:malcador"

        # --- 6. the sponsor decides over REST ----------------------------------------------
        sponsor, sponsor_csrf = login(live, "editor_demo")
        headers = {"X-CSRF-Token": sponsor_csrf}
        queue = sponsor.get("/api/v1/proposals", params={"status": "PENDING"}).json()
        assert {p["id"] for p in queue["items"]} == {direct["id"], fallback_id}
        approved = sponsor.post(
            f"/api/v1/proposals/{direct['id']}/approve",
            json={"note": "Checked the disc: Blu-ray."},
            headers=headers,
        )
        assert approved.status_code == 200, approved.text
        assert approved.json()["status"] == "APPROVED"
        rejected = sponsor.post(
            f"/api/v1/proposals/{fallback_id}/reject",
            json={"note": "That copy is the Blu-ray; leave it."},
            headers=headers,
        )
        assert rejected.status_code == 200, rejected.text
        sponsor.close()

        # --- 7. the agent sees the outcome -------------------------------------------------
        shown = ok(await client.call_tool("catalog_get_proposal", {"proposal_id": direct["id"]}))
        assert shown["status"] == "APPROVED"
        assert shown["reviewer"]["label"] == "user:editor_demo"
        assert shown["applied_result"]["operations"][0]["resource_id"] == GLASS_HARBOR_DVD
        shown = ok(await client.call_tool("catalog_get_proposal", {"proposal_id": fallback_id}))
        assert shown["status"] == "REJECTED" and shown["review_note"].startswith("That copy")
        assert ok(await client.call_tool("catalog_list_pending_proposals", {}))["total"] == 0
        release = ok(
            await client.call_tool("catalog_get_release", {"release_id": GLASS_HARBOR_DVD})
        )
        assert [f["code"] for f in release["formats"]] == ["BLU_RAY"]
        holding = ok(await client.call_tool("catalog_get_holding", {"holding_id": BLURAY_COPY}))
        assert holding["release"]["id"] == GLASS_HARBOR_BLURAY  # the rejected one never applied

    # --- 8. audit: every agent action names the agent and its sponsor ------------------------
    mine = agent_rows(live.db, token_id)
    assert {r["action"] for r in mine} >= {
        "activity_session.created",
        "holding.created",
        "proposal.submitted",
    }
    for row in mine:
        assert row["actor_kind"] == "agent" and row["actor_label"] == "agent:malcador", row
        assert row["sponsor_user_id"] == EDITOR, row
        assert row["proposal_id"] is None or row["action"] == "proposal.submitted"
    submitted = [r for r in mine if r["action"] == "proposal.submitted"]
    assert {r["proposal_id"] for r in submitted} == {direct["id"], fallback_id}
    session_row = next(r for r in mine if r["action"] == "activity_session.created")
    assert session_row["person_id"] == BLAKE and session_row["entity_id"] == logged["id"]
    # nothing is attributed to the agent for the refused or dry-run calls
    assert len(mine) == 4  # session, holding and the two proposals
    assert not [r for r in mine if r["person_id"] == AVERY]

    # what approval applied is attributed to the reviewer, with the proposal id (P7)
    applied = audit_rows(live.db, proposal_id=direct["id"])
    by_action = {r["action"]: r for r in applied}
    assert {"release.updated", "proposal.approved", "proposal.submitted"} <= set(by_action)
    for action in ("release.updated", "proposal.approved"):
        row = by_action[action]
        assert row["actor_kind"] == "user" and row["actor_id"] == EDITOR, row
        assert row["actor_label"] == "user:editor_demo" and row["sponsor_user_id"] is None, row
    assert by_action["release.updated"]["entity_id"] == GLASS_HARBOR_DVD
    assert by_action["proposal.submitted"]["actor_label"] == "agent:malcador"
    assert by_action["proposal.submitted"]["sponsor_user_id"] == EDITOR
    decided = audit_rows(live.db, proposal_id=fallback_id)
    assert {r["action"] for r in decided} == {"proposal.submitted", "proposal.rejected"}
    rejection = next(r for r in decided if r["action"] == "proposal.rejected")
    assert rejection["actor_label"] == "user:editor_demo"
    assert not [r for r in decided if r["entity_type"] in ("holding", "release")]

    # --- 9. the change feed: agent and human changes, never ungranted activity ---------------
    items, _ = change_pages(live, token, cursor0)
    actions = {(i["action"], i["actor"]["label"]) for i in items}
    assert ("activity_session.created", "agent:malcador") in actions
    assert ("holding.created", "agent:malcador") in actions
    assert ("proposal.submitted", "agent:malcador") in actions
    assert ("release.updated", "user:editor_demo") in actions
    assert ("proposal.approved", "user:editor_demo") in actions
    assert ("proposal.rejected", "user:editor_demo") in actions
    assert all(i["sponsor"]["id"] == EDITOR for i in items if i["actor"]["kind"] == "agent")
    applied_event = next(i for i in items if i["action"] == "release.updated")
    assert applied_event["proposal_id"] == direct["id"] and applied_event["fields"] == ["formats"]
    # Avery's session was created after the cursor, by the admin, and is not the agent's to see
    assert all(i["person_id"] != AVERY for i in items)
    assert all(i["entity_id"] != avery_session for i in items)
    assert audit_rows(live.db, entity_id=avery_session)  # it is in the log, so the filter works
    # a catalog-only token never sees activity events at all (activity:read is needed)
    seen_by_reader, _ = change_pages(live, reader, cursor0)
    assert not [i for i in seen_by_reader if i["entity_type"] == "activity_session"]
    admin.close()


# --------------------------------------------------------------------------- gate parity


def run_cli(
    live: Live, token: str, capsys: pytest.CaptureFixture[str], *argv: str
) -> tuple[int, str]:
    from slipcasectl import cli

    capsys.readouterr()
    code = cli.main([*argv, "--json"], env={"SLIPCASE_URL": live.url, "SLIPCASE_TOKEN": token})
    captured = capsys.readouterr()
    return code, captured.out + captured.err


def _json_object(text: str) -> dict[str, Any]:
    """The JSON object ``--json`` printed (stderr notes such as the key line come around it)."""
    start = text.index("\n{") + 1 if "\n{" in text else text.index("{")
    body, _ = json.JSONDecoder().raw_decode(text[start:])
    assert isinstance(body, dict)
    return body


async def test_review_required_is_identical_over_rest_mcp_and_cli(
    live: Live, capsys: pytest.CaptureFixture[str]
) -> None:
    token, _ = issue_agent(live)
    body = {"release_id": PAPERBACK, "ownership_kind": "PHYSICAL"}  # no evidence
    before = counts(live)

    over_rest = post(live, token, "/api/v1/holdings", body)
    assert over_rest.status_code == 403, over_rest.text
    rest_error = over_rest.json()["error"]
    async with connect(live, token) as client:
        mcp_error = tool_error(await client.call_tool("catalog_add_holding", body))
    code, output = run_cli(
        live, token, capsys, "holding", "create", "--release", PAPERBACK, "--kind", "PHYSICAL"
    )
    assert code == 7, output  # REVIEW_REQUIRED
    cli_error = _json_object(output)["error"]

    assert rest_error["code"] == "REVIEW_REQUIRED"
    assert rest_error["details"]["reasons"] == ["UNVERIFIED_RELEASE_MAPPING"]
    assert rest_error["details"]["proposal"]["operations"][0]["command"] == "AddHolding"
    for other in (mcp_error, cli_error):
        assert other["code"] == rest_error["code"]
        assert other["details"]["reasons"] == rest_error["details"]["reasons"]
        assert other["details"]["proposal"] == rest_error["details"]["proposal"]
    assert counts(live) == before  # nothing written, nothing filed by any surface

    # with the fallback each surface files a proposal for the same reasons
    filed = post(live, token, "/api/v1/holdings", body, review_fallback="proposal")
    assert filed.status_code == 202, filed.text
    async with connect(live, token) as client:
        via_mcp = ok(
            await client.call_tool("catalog_add_holding", {**body, "review_fallback": "proposal"})
        )
    code, output = run_cli(
        live,
        token,
        capsys,
        "holding",
        "create",
        "--release",
        PAPERBACK,
        "--kind",
        "PHYSICAL",
        "--review-fallback",
        "proposal",
    )
    assert code == 0, output
    via_cli = _json_object(output)
    for surface in (filed.json(), via_mcp, via_cli):
        assert surface["status"] == "PENDING" and surface["origin"] == "REVIEW_FALLBACK"
        assert surface["reasons"] == ["UNVERIFIED_RELEASE_MAPPING"]
    assert counts(live)["proposals"] == before["proposals"] + 3
    assert counts(live)["holdings"] == before["holdings"]


async def test_an_agent_image_delete_is_refused_with_no_proposal(live: Live) -> None:
    token, token_id = issue_agent(live, scopes=[*AGENT_SCOPES, "images:write"])
    upload = upload_cover(live, token)
    assert upload.status_code == 201, upload.text  # adding an image is direct
    image_id = upload.json()["id"]
    before = counts(live)
    async with live_http.async_client(headers=bearer(token)) as http:
        for params in ({}, {"review_fallback": "proposal"}):
            r = await http.delete(f"{live.url}/api/v1/images/{image_id}", params=params)
            assert r.status_code == 403, r.text
            error = r.json()["error"]
            assert error["code"] == "REVIEW_REQUIRED"
            assert error["details"] == {"reasons": ["DESTRUCTIVE_OPERATION"], "proposal": None}
    assert counts(live) == before
    assert rest(live, token, f"/api/v1/images/{image_id}")["id"] == image_id
    assert not [r for r in agent_rows(live.db, token_id) if r["action"] == "image.deleted"]


async def test_a_destructive_holding_change_is_reviewed(
    live: Live, capsys: pytest.CaptureFixture[str]
) -> None:
    token, token_id = issue_agent(live)
    patch_body = {"expected_revision": 1, "status": "LOST"}  # away from OWNED
    before = counts(live)
    over_rest = patch(live, token, f"/api/v1/holdings/{PAPERBACK_COPY}", patch_body)
    assert over_rest.status_code == 403, over_rest.text
    rest_error = over_rest.json()["error"]
    assert rest_error["code"] == "REVIEW_REQUIRED"
    assert rest_error["details"]["reasons"] == ["DESTRUCTIVE_OPERATION"]
    (operation,) = rest_error["details"]["proposal"]["operations"]
    assert operation["command"] == "UpdateHolding" and operation["target_id"] == PAPERBACK_COPY
    async with connect(live, token) as client:
        mcp_error = tool_error(
            await client.call_tool(
                "catalog_update_holding", {"holding_id": PAPERBACK_COPY, **patch_body}
            )
        )
        assert mcp_error["details"] == rest_error["details"]
        # the fallback files it for a human; the copy stays OWNED until one decides
        filed = ok(
            await client.call_tool(
                "catalog_update_holding",
                {"holding_id": PAPERBACK_COPY, **patch_body, "review_fallback": "proposal"},
            )
        )
    assert filed["status"] == "PENDING" and filed["reasons"] == ["DESTRUCTIVE_OPERATION"]
    code, output = run_cli(
        live,
        token,
        capsys,
        "holding",
        "edit",
        PAPERBACK_COPY,
        "--if-match",
        "1",
        "--status",
        "LOST",
    )
    assert code == 7, output
    assert _json_object(output)["error"]["details"] == rest_error["details"]
    counted = counts(live)
    assert counted["holdings"] == before["holdings"]
    assert counted["proposals"] == before["proposals"] + 1
    holding = rest(live, token, f"/api/v1/holdings/{PAPERBACK_COPY}")
    assert holding["status"] == "OWNED" and holding["revision"] == 1
    assert not [r for r in agent_rows(live.db, token_id) if r["action"] == "holding.updated"]
    # a human reviewer deciding it is what changes the record (as the reviewer)
    sponsor, csrf = login(live, "editor_demo")
    approved = sponsor.post(
        f"/api/v1/proposals/{filed['proposal_id']}/approve",
        json={},
        headers={"X-CSRF-Token": csrf},
    )
    assert approved.status_code == 200, approved.text
    sponsor.close()
    assert rest(live, token, f"/api/v1/holdings/{PAPERBACK_COPY}")["status"] == "LOST"
    (row,) = audit_rows(live.db, action="holding.updated", proposal_id=filed["proposal_id"])
    assert row["actor_label"] == "user:editor_demo" and row["actor_kind"] == "user"
