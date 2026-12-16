"""MCP read-tool completion and write tools against the real app (M6-03, M6-04; api-contract
§13.7, §5-§6).

The official SDK ``Client`` calls the served tools over Streamable HTTP with a real agent token,
as in ``test_mcp.py``. Parity is checked two ways: bodies are compared with the REST route's,
and an ``idempotency_key`` used on one surface replays on the other (same operation, same
fingerprint, so the same command and pipeline). Includes the M0-08 carry-over
``dry_run_requires_review`` over MCP (the REST twin is
``test_proposals_api.py::test_scenario_dry_run_requires_review``).
"""

from __future__ import annotations

import json
import sqlite3
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import jsonschema
import pytest
from fastapi import FastAPI
from mcp.shared.exceptions import MCPError
from sqlalchemy import text

from slipcase.db.session import Database
from slipcase.mcp import TOOL_NAMES, TOOL_SCOPES
from slipcase.mcp.results import absolutize_ui_urls, output_schema
from slipcase.schemas.intake import ResolveResult
from slipcase.schemas.proposals import ProposalFiled, ProposalPage, ProposalView
from tests import live_http
from tests.catalog_support import scenario
from tests.integration.test_mcp import (
    ADMIN,
    EDITOR,
    Live,
    bearer,
    connect,
    rest,
    serve,
    tool_error,
)

CLI_DIR = Path(__file__).resolve().parents[3] / "clients" / "slipcasectl"
if CLI_DIR.is_dir() and str(CLI_DIR) not in sys.path:
    sys.path.insert(0, str(CLI_DIR))

PAPERBACK = "10ca850d-3581-4a2c-8a3a-2c1526195e01"  # VERIFIED, ISBN 9781000000207
PAPERBACK_COPY = "f28b0f84-54fe-4a0b-9426-84ea22bf9152"  # revision 1, notes null
ISBN = {"identifiers": [{"scheme": "ISBN_13", "value": "9781000000207"}]}
AMBIGUOUS_UPC = "087000000193"  # printed on two Releases in the fixture
AVERY = "bfd112fa-1663-41d2-b6b2-59b7ff3cad03"
BLAKE = "d5dc1093-c940-4faf-81b5-8c8dd7fc1aeb"
LES_MAREES = "e710c48f-4381-4e4c-b20e-e6b0fe8f3ffd"  # Avery: open WANT_TO_READ session
NIGHT_FREIGHT = "a192e6cd-127a-48b6-8b58-7bb043631fcd"  # a BOOK Avery has no session on
GLASS_HARBOR = "b60a236f-0ff6-4553-9625-5da8de2ae969"  # a FILM
WRITE_TOOLS = (
    "catalog_add_holding",
    "catalog_update_holding",
    "catalog_create_entry",
    "catalog_record_reading",
    "catalog_record_viewing",
    "catalog_propose_change",
)
REVIEWABLE = ("catalog_add_holding", "catalog_update_holding", "catalog_create_entry")
COUNTED = (
    "works",
    "releases",
    "release_contents",
    "holdings",
    "identifiers",
    "activity_sessions",
    "proposals",
    "proposal_operations",
    "audit_events",
    "idempotency_records",
    "metadata_candidates",
)

WRITER = ["catalog:read", "catalog:write"]
PROPOSER = ["catalog:read", "proposals:write"]
WRITER_PROPOSER = ["catalog:read", "catalog:write", "proposals:write"]
LOGGER = ["catalog:read", "activity:read", "activity:write"]


@pytest.fixture(name="live")
def live_server(app: FastAPI, catalog_db: Database) -> Iterator[Live]:
    """The real app under uvicorn with MCP enabled (as ``test_mcp.live``)."""
    with serve(app, catalog_db) as running:
        yield running


def counts(live: Live) -> dict[str, int]:
    with live.db.read() as s:
        return {t: int(s.execute(text(f"SELECT count(*) FROM {t}")).scalar_one()) for t in COUNTED}


def post(
    live: Live, token: str, path: str, body: Any, *, key: str | None = None, **params: str
) -> httpx.Response:
    headers = bearer(token)
    if key is not None:
        headers["Idempotency-Key"] = key
    return live_http.request("POST", f"{live.url}{path}", json=body, params=params, headers=headers)


def patch(
    live: Live, token: str, path: str, body: Any, *, key: str | None = None, **params: str
) -> httpx.Response:
    headers = bearer(token)
    if key is not None:
        headers["Idempotency-Key"] = key
    return live_http.request(
        "PATCH", f"{live.url}{path}", json=body, params=params, headers=headers
    )


def ok(result: Any) -> dict[str, Any]:
    assert not result.is_error, result.structured_content
    body: dict[str, Any] = result.structured_content
    return body


def meta(result: Any) -> dict[str, Any]:
    """The write result's own ``_meta`` keys (the SDK adds its ``serverInfo``)."""
    assert result.meta is not None
    return {k: v for k, v in dict(result.meta).items() if k in ("status", "idempotent_replayed")}


def same_error(mcp_error: dict[str, Any], rest_body: dict[str, Any]) -> None:
    """The MCP error object is the REST one (request ids differ: one per HTTP request)."""
    assert {**mcp_error, "request_id": None} == {**rest_body["error"], "request_id": None}


def grant(live: Live, token_id: str, person_id: str, permission: str) -> None:
    with live.db.write() as s:
        s.execute(
            text(
                "INSERT INTO agent_token_person_access (token_id, person_id, permission) "
                "VALUES (:t, :p, :perm)"
            ),
            {"t": token_id, "p": person_id, "perm": permission},
        )


def logger_token(live: Live) -> str:
    """May edit Avery only (default person Avery); the sponsor (admin) could see everyone."""

    token, token_id = live.token(LOGGER, sponsor=ADMIN)
    grant(live, token_id, AVERY, "edit")
    with live.db.write() as s:
        s.execute(
            text("UPDATE agent_tokens SET default_person_id = :p WHERE id = :t"),
            {"p": AVERY, "t": token_id},
        )
    return token


def add_args(**extra: Any) -> dict[str, Any]:
    return {"release_id": PAPERBACK, "ownership_kind": "PHYSICAL", **extra}


# --------------------------------------------------------------------------- surface


async def test_write_tools_take_the_mutation_controls_and_the_rest_body(live: Live) -> None:
    token, _ = live.token(WRITER)
    async with connect(live, token) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert list(tools) == list(TOOL_NAMES) and len(tools) == 15
    assert "catalog_approve_proposal" not in tools and not [n for n in tools if "approve" in n]
    for name in WRITE_TOOLS:
        tool = tools[name]
        props = tool.input_schema["properties"]
        assert {"dry_run", "idempotency_key", "review_fallback"} <= set(props), name
        assert tool.input_schema["additionalProperties"] is False, name
        assert tool.annotations is not None and tool.annotations.read_only_hint is False, name
        assert props["review_fallback"]["type"] == ["string", "null"]
        assert props["review_fallback"]["enum"] == ["proposal", None]
    for name in REVIEWABLE:  # REST body or ProposalFiled
        refs = [s["$ref"].rsplit("/", 1)[1] for s in tools[name].output_schema["anyOf"]]
        assert "ProposalFiled" in refs, name
    update = tools["catalog_update_holding"].input_schema
    assert {"holding_id", "expected_revision"} <= set(update["required"])
    propose = tools["catalog_propose_change"].input_schema
    assert {"rationale", "confidence_category", "evidence", "operations"} <= set(
        propose["properties"]
    )
    reading = tools["catalog_record_reading"].input_schema["properties"]
    assert reading["state"]["enum"] == [
        "WANT_TO_READ",
        "READING",
        "PAUSED",
        "COMPLETED",
        "DID_NOT_FINISH",
    ]
    assert "complete_open" in reading and "alongside_open" in reading
    for name in (
        "catalog_resolve_barcode",
        "catalog_list_pending_proposals",
        "catalog_get_proposal",
    ):
        tool = tools[name]
        assert tool.annotations is not None and tool.annotations.read_only_hint is True, name
        assert "dry_run" not in tool.input_schema["properties"], name
    assert tools["catalog_list_pending_proposals"].output_schema == output_schema(ProposalPage)
    assert tools["catalog_get_proposal"].output_schema == output_schema(ProposalView)
    assert tools["catalog_resolve_barcode"].output_schema == output_schema(ResolveResult)


# --------------------------------------------------------------------------- forbidden


async def test_missing_scope_is_insufficient_scope_for_every_write_tool(live: Live) -> None:
    reader, _ = live.token(["catalog:read"])
    before = counts(live)
    args: dict[str, dict[str, Any]] = {
        "catalog_add_holding": add_args(),
        "catalog_update_holding": {
            "holding_id": PAPERBACK_COPY,
            "expected_revision": 1,
            "notes": "x",
        },
        "catalog_create_entry": {
            "release": {"mode": "existing", "release_id": PAPERBACK},
            "holding": {"ownership_kind": "PHYSICAL"},
        },
        "catalog_record_reading": {"work_id": NIGHT_FREIGHT, "state": "COMPLETED"},
        "catalog_record_viewing": {"work_id": GLASS_HARBOR, "state": "COMPLETED"},
        "catalog_propose_change": {"operations": [{"command": "AddHolding"}]},
    }
    async with connect(live, reader) as client:
        for name in WRITE_TOOLS:
            for dry_run in (False, True):
                result = await client.call_tool(name, {**args[name], "dry_run": dry_run})
                error = tool_error(result)
                assert error["code"] == "INSUFFICIENT_SCOPE", name
                assert error["details"]["required_scope"] == TOOL_SCOPES[name], name
    assert counts(live) == before
    # the same refusal as REST
    r = post(live, reader, "/api/v1/holdings", add_args())
    async with connect(live, reader) as client:
        same_error(tool_error(await client.call_tool("catalog_add_holding", add_args())), r.json())


async def test_review_fallback_needs_proposals_write(live: Live) -> None:
    writer, _ = live.token(WRITER)
    async with connect(live, writer) as client:
        # checked in the authorise step, whether or not review turns out to be needed (§6.3)
        result = await client.call_tool(
            "catalog_add_holding", add_args(evidence=ISBN, review_fallback="proposal")
        )
    error = tool_error(result)
    assert error["code"] == "INSUFFICIENT_SCOPE"
    assert error["details"]["required_scope"] == "proposals:write"


async def test_ungranted_person_is_profile_forbidden(live: Live) -> None:
    token = logger_token(live)
    before = counts(live)
    body = {"person_id": BLAKE, "work_id": NIGHT_FREIGHT, "state": "COMPLETED"}
    async with connect(live, token) as client:
        result = await client.call_tool("catalog_record_reading", body)
        dry = await client.call_tool("catalog_record_reading", {**body, "dry_run": True})
        viewing = await client.call_tool(
            "catalog_record_viewing",
            {"person_id": BLAKE, "work_id": GLASS_HARBOR, "state": "STOPPED"},
        )
    error = tool_error(result)
    assert error["code"] == "PROFILE_FORBIDDEN"
    assert tool_error(dry)["code"] == "PROFILE_FORBIDDEN"
    assert tool_error(viewing)["code"] == "PROFILE_FORBIDDEN"
    same_error(error, post(live, token, "/api/v1/activity-sessions", body).json())
    assert counts(live) == before


async def test_revoked_token_cannot_write(live: Live) -> None:
    token, token_id = live.token(WRITER)
    async with connect(live, token) as client:
        dry = await client.call_tool("catalog_add_holding", add_args(evidence=ISBN, dry_run=True))
        assert not dry.is_error, dry.structured_content
        with live.admin_session() as (session, csrf):
            r = session.post(
                f"/api/v1/agent-tokens/{token_id}/revoke", headers={"X-CSRF-Token": csrf}
            )
            assert r.status_code == 200, r.text
        before = counts(live)
        with pytest.raises(MCPError):  # the 401 from the /mcp gate
            await client.call_tool("catalog_add_holding", add_args(evidence=ISBN))
    assert counts(live) == before


# --------------------------------------------------------------------------- parity


async def test_add_holding_body_and_idempotency_are_shared_with_rest(live: Live) -> None:
    token, _ = live.token(WRITER)
    args = add_args(evidence=ISBN, notes="From MCP")
    async with connect(live, token) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
        first = await client.call_tool("catalog_add_holding", {**args, "idempotency_key": "m-1"})
        body = ok(first)
        assert meta(first) == {"status": 201, "idempotent_replayed": False}
        schema = tools["catalog_add_holding"].output_schema
        assert schema is not None
        jsonschema.validate(body, schema)
        holding = rest(live, token, f"/api/v1/holdings/{body['id']}")
        assert {k: v for k, v in body.items() if k != "warnings"} == absolutize_ui_urls(
            holding, live.url
        )
        assert [w["code"] for w in body["warnings"]] == ["ALREADY_OWNED"]

        # REST with the MCP call's key and body replays the MCP result, and vice versa
        r = post(live, token, "/api/v1/holdings", args, key="m-1")
        assert r.status_code == 201 and r.headers["Idempotent-Replayed"] == "true"
        assert absolutize_ui_urls(r.json(), live.url) == body
        r = post(live, token, "/api/v1/holdings", args, key="r-1")
        assert r.status_code == 201, r.text
        replay = await client.call_tool("catalog_add_holding", {**args, "idempotency_key": "r-1"})
        assert ok(replay) == absolutize_ui_urls(r.json(), live.url)
        assert meta(replay) == {"status": 201, "idempotent_replayed": True}


async def test_create_entry_and_propose_change_share_rest_idempotency(live: Live) -> None:
    writer, _ = live.token(WRITER_PROPOSER)
    entry = {
        "release": {"mode": "existing", "release_id": PAPERBACK},
        "holding": {"ownership_kind": "PHYSICAL"},
        "evidence": ISBN,
    }
    proposal = {
        "rationale": "Seen on the shelf photo.",
        "operations": [
            {
                "command": "UpdateHolding",
                "target_entity_type": "holding",
                "target_id": PAPERBACK_COPY,
                "expected_revision": 1,
                "payload": {"notes": "Spine cracked"},
            }
        ],
    }
    async with connect(live, writer) as client:
        created = await client.call_tool(
            "catalog_create_entry", {**entry, "idempotency_key": "e-1"}
        )
        assert meta(created)["status"] == 201
        r = post(live, writer, "/api/v1/catalog-entries", entry, key="e-1")
        assert r.headers["Idempotent-Replayed"] == "true" and absolutize_ui_urls(
            r.json(), live.url
        ) == ok(created)

        filed = await client.call_tool(
            "catalog_propose_change", {**proposal, "idempotency_key": "p-1"}
        )
        body = ok(filed)
        assert body["status"] == "PENDING" and body["origin"] == "DIRECT"
        assert body["submitter"]["kind"] == "agent"
        r = post(live, writer, "/api/v1/proposals", proposal, key="p-1")
        assert (
            r.headers["Idempotent-Replayed"] == "true"
            and absolutize_ui_urls(r.json(), live.url) == body
        )

        # the same key with a different body is the REST IDEMPOTENCY_MISMATCH
        other = {**proposal, "rationale": "Something else."}
        mismatch = tool_error(
            await client.call_tool("catalog_propose_change", {**other, "idempotency_key": "p-1"})
        )
        same_error(mismatch, post(live, writer, "/api/v1/proposals", other, key="p-1").json())
        assert mismatch["code"] == "IDEMPOTENCY_MISMATCH"


async def test_duplicate_call_replays_and_a_changed_body_conflicts(live: Live) -> None:
    token, _ = live.token(WRITER)
    args = add_args(evidence=ISBN, idempotency_key="dup-1")
    async with connect(live, token) as client:
        first = ok(await client.call_tool("catalog_add_holding", args))
        after_first = counts(live)
        again = await client.call_tool("catalog_add_holding", args)
        assert ok(again) == first
        assert meta(again) == {"status": 201, "idempotent_replayed": True}
        assert counts(live) == after_first  # no second copy, no second audit row
        changed = await client.call_tool("catalog_add_holding", {**args, "notes": "different"})
        error = tool_error(changed)
    assert error["code"] == "IDEMPOTENCY_MISMATCH"
    assert set(error["details"]) == {"original_request_id"}
    assert counts(live) == after_first


async def test_update_holding_needs_the_revision_and_review(live: Live) -> None:
    token, _ = live.token(WRITER_PROPOSER)
    async with connect(live, token) as client:
        missing = await client.call_tool(
            "catalog_update_holding", {"holding_id": PAPERBACK_COPY, "notes": "x"}
        )
        assert tool_error(missing)["code"] == "PRECONDITION_REQUIRED"
        stale = await client.call_tool(
            "catalog_update_holding",
            {"holding_id": PAPERBACK_COPY, "expected_revision": 7, "notes": "x"},
        )
        assert tool_error(stale)["code"] == "REVISION_CONFLICT"
        args = {"holding_id": PAPERBACK_COPY, "expected_revision": 1, "notes": "Spine cracked"}
        review = tool_error(await client.call_tool("catalog_update_holding", args))
        rest_review = patch(
            live,
            token,
            f"/api/v1/holdings/{PAPERBACK_COPY}",
            {"expected_revision": 1, "notes": "Spine cracked"},
        )
        assert rest_review.status_code == 403
        same_error(review, rest_review.json())
        assert review["details"]["reasons"] == ["USER_CONFIRMED_FIELD_CHANGE"]
        (operation,) = review["details"]["proposal"]["operations"]
        assert operation["command"] == "UpdateHolding"
        assert operation["target_id"] == PAPERBACK_COPY and operation["expected_revision"] == 1
        # an unknown field is rejected as REST rejects an unknown body field
        typo = tool_error(
            await client.call_tool("catalog_update_holding", {**args, "note": "Spine cracked"})
        )
        assert typo["details"]["errors"][0]["loc"] == ["arguments", "note"]
        assert typo["details"]["errors"][0]["code"] == "extra_forbidden"


# --------------------------------------------------------------------------- dry run


async def test_dry_run_writes_nothing_and_consumes_no_key(live: Live) -> None:
    writer, _ = live.token(WRITER_PROPOSER)
    logger = logger_token(live)
    before = counts(live)
    calls: list[tuple[str, str, dict[str, Any]]] = [
        (writer, "catalog_add_holding", add_args(evidence=ISBN)),
        (writer, "catalog_add_holding", add_args()),  # would need review
        (
            writer,
            "catalog_update_holding",
            {"holding_id": PAPERBACK_COPY, "expected_revision": 1, "status": "LOST"},
        ),
        (
            writer,
            "catalog_create_entry",
            {
                "release": {"mode": "existing", "release_id": PAPERBACK},
                "holding": {"ownership_kind": "PHYSICAL"},
            },
        ),
        (
            writer,
            "catalog_propose_change",
            {
                "operations": [
                    {
                        "command": "AddHolding",
                        "payload": {"release_id": PAPERBACK, "ownership_kind": "PHYSICAL"},
                    }
                ]
            },
        ),
        (logger, "catalog_record_reading", {"work_id": NIGHT_FREIGHT, "state": "COMPLETED"}),
        (logger, "catalog_record_viewing", {"work_id": GLASS_HARBOR, "state": "PLAN_TO_WATCH"}),
        (
            logger,
            "catalog_record_reading",
            {"work_id": LES_MAREES, "state": "COMPLETED", "complete_open": True},
        ),
    ]
    for token, name, args in calls:
        async with connect(live, token) as client:
            result = await client.call_tool(
                name, {**args, "dry_run": True, "idempotency_key": f"dry-{name}"}
            )
        body = ok(result)
        assert body["dry_run"] is True, name
        assert meta(result)["status"] == 200, name
    assert counts(live) == before  # no rows, no audit, no idempotency record
    async with connect(live, writer) as client:
        real = await client.call_tool(
            "catalog_add_holding",
            {**add_args(evidence=ISBN), "idempotency_key": "dry-catalog_add_holding"},
        )
    assert meta(real) == {"status": 201, "idempotent_replayed": False}  # the key was not used


# --------------------------------------------------------------------------- review required


async def test_review_required_carries_a_submittable_proposal(live: Live) -> None:
    token, _ = live.token(WRITER_PROPOSER, sponsor=EDITOR)
    before = counts(live)
    async with connect(live, token) as client:
        error = tool_error(await client.call_tool("catalog_add_holding", add_args()))
        assert error["code"] == "REVIEW_REQUIRED"
        assert error["details"]["reasons"] == ["UNVERIFIED_RELEASE_MAPPING"]
        assert counts(live) == before  # nothing written, nothing filed
        same_error(error, post(live, token, "/api/v1/holdings", add_args()).json())

        proposal = error["details"]["proposal"]
        filed = await client.call_tool("catalog_propose_change", proposal)  # passed unchanged
        body = ok(filed)
        assert meta(filed)["status"] == 201
        assert body["status"] == "PENDING" and body["origin"] == "DIRECT"
        assert body["review_reasons"] == ["UNVERIFIED_RELEASE_MAPPING"]
        assert [op["command"] for op in body["operations"]] == ["AddHolding"]

        shown = ok(await client.call_tool("catalog_get_proposal", {"proposal_id": body["id"]}))
        assert shown == absolutize_ui_urls(
            rest(live, token, f"/api/v1/proposals/{body['id']}"), live.url
        )
        pending = ok(await client.call_tool("catalog_list_pending_proposals", {}))
        assert pending == absolutize_ui_urls(
            rest(live, token, "/api/v1/proposals", status="PENDING", mine="true"), live.url
        )
        assert [p["id"] for p in pending["items"]] == [body["id"]]
    after = counts(live)
    assert after["holdings"] == before["holdings"] and after["proposals"] == before["proposals"] + 1


async def test_review_fallback_files_the_proposal(live: Live) -> None:
    token, _ = live.token(WRITER_PROPOSER, sponsor=EDITOR)
    before = counts(live)
    args = add_args(review_fallback="proposal", idempotency_key="rf-1")
    async with connect(live, token) as client:
        result = await client.call_tool("catalog_add_holding", args)
        body = ok(result)
        assert meta(result) == {"status": 202, "idempotent_replayed": False}
        filed = ProposalFiled.model_validate(body)
        assert filed.status == "PENDING" and filed.origin == "REVIEW_FALLBACK"
        assert filed.reasons == ["UNVERIFIED_RELEASE_MAPPING"]
        assert filed.ui_url.endswith(f"/review/{filed.proposal_id}")
        # a retry replays the 202 with the same proposal (never a second one)
        again = await client.call_tool("catalog_add_holding", args)
        assert ok(again) == body and meta(again)["idempotent_replayed"] is True
        # REST with the same key and query replays it too
        r = post(
            live,
            token,
            "/api/v1/holdings",
            add_args(),
            key="rf-1",
            review_fallback="proposal",
        )
        assert r.status_code == 202 and absolutize_ui_urls(r.json(), live.url) == body
        shown = ok(
            await client.call_tool("catalog_get_proposal", {"proposal_id": filed.proposal_id})
        )
        assert shown["origin"] == "REVIEW_FALLBACK" and shown["status"] == "PENDING"
    after = counts(live)
    assert after["holdings"] == before["holdings"]
    assert after["proposals"] == before["proposals"] + 1


async def test_scenario_dry_run_requires_review_over_mcp(live: Live) -> None:
    """M0-08 carry-over: the REST scenario ``dry_run_requires_review`` through the MCP tool."""
    data = scenario("dry_run_requires_review")
    (release,) = data["release_ids"]
    token, _ = live.token(WRITER, sponsor=EDITOR)  # as scribe_demo: catalog:read + write
    before = counts(live)
    body: dict[str, Any] = {
        "release": {"mode": "existing", "release_id": release},
        "holding": {"ownership_kind": "PHYSICAL"},
    }
    async with connect(live, token) as client:
        result = await client.call_tool("catalog_create_entry", {**body, "dry_run": True})
        out = ok(result)
        assert meta(result)["status"] == 200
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
        rest_out = post(live, token, "/api/v1/catalog-entries", body, dry_run="true").json()
        assert rest_out["review"] == review and rest_out["requires_review"] is True
        proven = ok(
            await client.call_tool(
                "catalog_create_entry", {**body, "evidence": ISBN, "dry_run": True}
            )
        )
        assert proven["requires_review"] is False and proven["review"] is None
    assert counts(live) == before


# --------------------------------------------------------------------------- activity


async def test_record_reading_matches_rest_and_completes_the_open_session(live: Live) -> None:
    token = logger_token(live)
    async with connect(live, token) as client:
        logged = await client.call_tool(
            "catalog_record_reading",
            {"work_id": NIGHT_FREIGHT, "state": "COMPLETED", "idempotency_key": "a-1"},
        )
        body = ok(logged)
        assert meta(logged)["status"] == 201
        assert body["person"]["id"] == AVERY  # the token's default person
        assert body["completed_on"] is None and body["started_on"] is None  # never invented
        assert body == absolutize_ui_urls(
            {
                **rest(live, token, f"/api/v1/activity-sessions/{body['id']}"),
                "warnings": [],
                "moved_open_session": False,
            },
            live.url,
        )
        r = post(
            live,
            token,
            "/api/v1/activity-sessions",
            {"work_id": NIGHT_FREIGHT, "state": "COMPLETED"},
            key="a-1",
        )
        assert (
            r.headers["Idempotent-Replayed"] == "true"
            and absolutize_ui_urls(r.json(), live.url) == body
        )

        # Avery has an open WANT_TO_READ session on Les Marées Lentes
        conflict = tool_error(
            await client.call_tool(
                "catalog_record_reading", {"work_id": LES_MAREES, "state": "COMPLETED"}
            )
        )
        assert conflict["code"] == "ACTIVE_SESSION_EXISTS"
        open_id = conflict["details"]["session_id"]
        same_error(
            conflict,
            post(
                live,
                token,
                "/api/v1/activity-sessions",
                {"work_id": LES_MAREES, "state": "COMPLETED"},
            ).json(),
        )
        sessions = counts(live)["activity_sessions"]
        args = {
            "work_id": LES_MAREES,
            "state": "COMPLETED",
            "complete_open": True,
            "idempotency_key": "a-2",
        }
        done = await client.call_tool("catalog_record_reading", args)
        finished = ok(done)
        assert meta(done) == {"status": 200, "idempotent_replayed": False}
        assert finished["id"] == open_id and finished["state"] == "COMPLETED"
        assert finished["completed_on"] is None and finished["moved_open_session"] is True
        assert counts(live)["activity_sessions"] == sessions  # moved, not added
        # a retry replays the move instead of logging a second session
        again = await client.call_tool("catalog_record_reading", args)
        assert ok(again) == finished and meta(again)["idempotent_replayed"] is True
        assert counts(live)["activity_sessions"] == sessions

        # alongside_open logs a separate session; a non-terminal state cannot complete_open
        bad = tool_error(
            await client.call_tool(
                "catalog_record_reading",
                {"work_id": LES_MAREES, "state": "READING", "complete_open": True},
            )
        )
        assert bad["details"]["errors"][0]["code"] == "complete_open_requires_terminal_state"
        both = tool_error(
            await client.call_tool(
                "catalog_record_reading",
                {
                    "work_id": LES_MAREES,
                    "state": "COMPLETED",
                    "complete_open": True,
                    "alongside_open": True,
                },
            )
        )
        assert both["details"]["errors"][0]["code"] == "complete_open_excludes_alongside_open"


async def test_complete_open_keeps_what_the_call_leaves_null(live: Live) -> None:
    """Review R1-01: on a create ``null`` means "not given", so ``complete_open`` with
    ``started_on: null`` (and other nulls) never clears what a person recorded on the open
    session; the dates the call gives are set, and a retry replays the one move."""
    token = logger_token(live)
    with live.db.write() as s:
        s.execute(
            text(
                "UPDATE activity_sessions SET state = 'READING', started_on = '2026-01-02', "
                "external_reference_url = 'https://example.org/les-marees' "
                "WHERE work_id = :w AND person_id = :p AND state = 'WANT_TO_READ'"
            ),
            {"w": LES_MAREES, "p": AVERY},
        )
    args = {
        "work_id": LES_MAREES,
        "state": "COMPLETED",
        "complete_open": True,
        "started_on": None,
        "completed_on": "2026-11-01",
        "release_id": None,
        "holding_id": None,
        "external_reference_url": None,
        "idempotency_key": "finish-les-marees",
    }
    sessions = counts(live)["activity_sessions"]
    async with connect(live, token) as client:
        done = await client.call_tool("catalog_record_reading", args)
        body = ok(done)
        assert meta(done) == {"status": 200, "idempotent_replayed": False}
        assert body["state"] == "COMPLETED" and body["moved_open_session"] is True
        assert body["started_on"] == "2026-01-02"  # kept, not cleared
        assert body["completed_on"] == "2026-11-01"  # given, so set
        assert body["external_reference_url"] == "https://example.org/les-marees"
        again = await client.call_tool("catalog_record_reading", args)
        assert ok(again) == body and meta(again) == {"status": 200, "idempotent_replayed": True}
    assert counts(live)["activity_sessions"] == sessions  # moved once, never added


def test_cli_complete_open_retry_with_the_same_key_logs_once(
    live: Live, capsys: pytest.CaptureFixture[str]
) -> None:
    """Review R1-03 against the real server: ``slipcasectl activity log-read --complete-open``
    retried with the same ``--idempotency-key`` (a lost response) replays the move instead of
    logging a second COMPLETED session."""
    from slipcasectl import cli

    token = logger_token(live)
    env = {"SLIPCASE_URL": live.url, "SLIPCASE_TOKEN": token}
    argv = [
        "activity", "log-read", "--work", LES_MAREES, "--state", "completed",
        "--complete-open", "--idempotency-key", "cli-finish-1", "--json",
    ]  # fmt: skip
    before = counts(live)["activity_sessions"]
    capsys.readouterr()
    assert cli.main(argv, env=env) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["moved_open_session"] is True and first["state"] == "COMPLETED"
    assert cli.main(argv, env=env) == 0  # the retry
    assert json.loads(capsys.readouterr().out) == first
    assert counts(live)["activity_sessions"] == before
    with live.db.read() as s:
        states = s.execute(
            text("SELECT state FROM activity_sessions WHERE work_id = :w AND person_id = :p"),
            {"w": LES_MAREES, "p": AVERY},
        ).scalars()
        assert sorted(states) == ["COMPLETED"]


async def test_record_tools_keep_to_their_activity_type(live: Live) -> None:
    token = logger_token(live)
    before = counts(live)
    async with connect(live, token) as client:
        film = tool_error(
            await client.call_tool(
                "catalog_record_reading", {"work_id": GLASS_HARBOR, "state": "COMPLETED"}
            )
        )
        book = tool_error(
            await client.call_tool(
                "catalog_record_viewing", {"work_id": NIGHT_FREIGHT, "state": "COMPLETED"}
            )
        )
        state = tool_error(
            await client.call_tool(
                "catalog_record_viewing", {"work_id": GLASS_HARBOR, "state": "READING"}
            )
        )
        watched = await client.call_tool(
            "catalog_record_viewing", {"work_id": GLASS_HARBOR, "state": "COMPLETED"}
        )
    assert film["details"]["errors"][0]["code"] == "work_type_mismatch"
    assert "catalog_record_viewing" in film["details"]["errors"][0]["message"]
    assert book["details"]["errors"][0]["code"] == "work_type_mismatch"
    assert state["details"]["errors"][0] == {
        "loc": ["arguments", "state"],
        "code": "invalid_state",
        "message": "Use one of PLAN_TO_WATCH, WATCHING, COMPLETED, STOPPED.",
    }
    body = ok(watched)
    assert body["activity_type"] == "WATCH" and body["state"] == "COMPLETED"
    assert counts(live)["activity_sessions"] == before["activity_sessions"] + 1


# --------------------------------------------------------------------------- reads (M6-03)


async def test_resolve_barcode_matches_rest_and_keeps_ambiguity(live: Live) -> None:
    token, _ = live.token(["catalog:read"])
    before = counts(live)
    async with connect(live, token) as client:
        isbn = await client.call_tool("catalog_resolve_barcode", {"raw_code": "978-1-00-000020-7"})
        ambiguous = await client.call_tool("catalog_resolve_barcode", {"raw_code": AMBIGUOUS_UPC})
        bad = await client.call_tool("catalog_resolve_barcode", {"raw_code": "9780000000001"})
        typo = await client.call_tool("catalog_resolve_barcode", {"code": AMBIGUOUS_UPC})
    for result, code in ((isbn, "978-1-00-000020-7"), (ambiguous, AMBIGUOUS_UPC)):
        body = ok(result)
        jsonschema.validate(body, output_schema(ResolveResult))
        assert body == absolutize_ui_urls(
            post(live, token, "/api/v1/intake/resolve", {"raw_code": code}).json(), live.url
        )
    labels = [m.get("label") for m in ok(ambiguous)["matches"] if m["kind"] == "RELEASE"]
    assert len(labels) == 2 and all(labels), ok(ambiguous)["matches"]
    error = tool_error(bad)
    assert error["code"] == "INVALID_IDENTIFIER"
    rest_bad = post(live, token, "/api/v1/intake/resolve", {"raw_code": "9780000000001"})
    same_error(error, rest_bad.json())
    assert tool_error(typo)["details"]["errors"][0]["loc"][0] == "arguments"
    assert counts(live) == before  # a read


async def test_proposal_reads_show_only_the_tokens_own(live: Live) -> None:
    mine, _ = live.token(PROPOSER)
    other, _ = live.token(PROPOSER)
    reader, _ = live.token(["catalog:read"])
    proposal = {
        "rationale": "Seen on the shelf photo.",
        "operations": [
            {
                "command": "UpdateHolding",
                "target_entity_type": "holding",
                "target_id": PAPERBACK_COPY,
                "expected_revision": 1,
                "payload": {"notes": "Spine cracked"},
            }
        ],
    }
    async with connect(live, mine) as client:
        # P4: proposals:write stands in for catalog:write when the sponsor holds it
        filed = ok(await client.call_tool("catalog_propose_change", proposal))
        pending = ok(await client.call_tool("catalog_list_pending_proposals", {}))
        assert [p["id"] for p in pending["items"]] == [filed["id"]]
        withdrawn = post(live, mine, f"/api/v1/proposals/{filed['id']}/withdraw", {})
        assert withdrawn.status_code == 200, withdrawn.text
        assert ok(await client.call_tool("catalog_list_pending_proposals", {}))["total"] == 0
        shown = ok(await client.call_tool("catalog_get_proposal", {"proposal_id": filed["id"]}))
        assert shown["status"] == "WITHDRAWN"
    async with connect(live, other) as client:
        assert ok(await client.call_tool("catalog_list_pending_proposals", {}))["total"] == 0
        hidden = tool_error(
            await client.call_tool("catalog_get_proposal", {"proposal_id": filed["id"]})
        )
        assert hidden["code"] == "NOT_FOUND"
    async with connect(live, reader) as client:
        for name, args in (
            ("catalog_list_pending_proposals", {}),
            ("catalog_get_proposal", {"proposal_id": filed["id"]}),
        ):
            error = tool_error(await client.call_tool(name, args))
            assert error["code"] == "INSUFFICIENT_SCOPE", name
            assert error["details"]["required_scope"] == "proposals:write", name
        unknown = await client.call_tool("catalog_list_pending_proposals", {"status": "APPROVED"})
        assert tool_error(unknown)["details"]["errors"][0]["code"] == "extra_forbidden"


# --------------------------------------------------------------------------- busy database


async def test_a_busy_database_is_the_same_503_as_a_tool_error(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy.exc import OperationalError

    from slipcase.services.pipeline import Pipeline

    writer, _ = live.token(WRITER)

    def locked(*_args: Any, **_kwargs: Any) -> Any:
        raise OperationalError(
            "BEGIN IMMEDIATE", None, sqlite3.OperationalError("database is locked")
        )

    before = counts(live)
    with monkeypatch.context() as patched:
        patched.setattr(Pipeline, "run", locked)
        r = post(live, writer, "/api/v1/holdings", add_args(), key="busy-mcp")
        async with connect(live, writer) as client:
            error = tool_error(await client.call_tool("catalog_add_holding", add_args()))
    assert r.status_code == 503 and r.headers["Retry-After"] == "1"
    assert error["code"] == "STORAGE_UNAVAILABLE"
    assert error["details"] == {"reason": "database_busy"}
    assert error["code"] == r.json()["error"]["code"]
    assert error["details"] == r.json()["error"]["details"]
    assert "locked" not in json.dumps(error)
    assert counts(live) == before
