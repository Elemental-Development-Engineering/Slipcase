"""Spec §12 acceptance scenarios that no earlier gate test ran end to end (M8-10).

``docs/acceptance.md`` maps all eighteen scenarios to their evidence; the tests here close the
parts that could be automated but were only covered in pieces. Each test is named
``test_scenario_NN_*`` after its scenario so the traceability is mechanical
(``tests/unit/test_acceptance_doc.py`` checks that every name the doc cites exists).

* 01: scan an ISBN, see the Open Library edition, correct a field, add to a shelf, scan again and
  see "Already owned" with an "Add another copy" path (REST, mocked Open Library upstream);
* 02: an unknown barcode, manual provisional entry with the code preserved, found again by the
  identifier (search and resolve);
* 10: "Which of my films are only on DVD?" and "Which books have I finished this year?" answered
  identically over the official MCP SDK client, REST and the CLI against a live server;
* 13: a restart keeps the catalog, holdings, activity and photo bytes; the backup of the restarted
  instance restores them into a clean one;
* 14: providers and AI off: manual cataloging, search and reading history all work, nothing leaves;
* 15: invalid token, read-only token and repeated/concurrent idempotent commits over REST, MCP and
  the CLI;
* 18: the Settings → Agents snippet, pasted into the official MCP SDK client with only the token
  env var filled in, completes a search, a dry-run add and a proposal.

Device, host and live-service parts of each scenario are V-items in docs/verification-pending.md.
"""

from __future__ import annotations

import json
import re
import threading
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from accession.config import Settings
from accession.db.session import Database
from accession.main import create_app
from accession.security.actor import StaticActorResolver, set_actor_resolver
from accession.services.portability.archive import create_backup
from accession.services.portability.export import EXPORT_TABLES
from accession.services.portability.gate import MaintenanceGate
from accession.services.portability.restore import restore_archive
from tests.conftest import SeededUser, SetActor
from tests.factory import make_settings
from tests.integration import test_mcp
from tests.integration.m2_api import location
from tests.integration.test_m4_gate import _install
from tests.integration.test_m6_gate import (
    BLAKE,
    BORROWED_ATLAS,
    GLASS_HARBOR_DVD,
    PAPERBACK,
    _json_object,
    issue_agent,
    login,
    run_cli,
)
from tests.integration.test_m6_gate import (
    ISBN as PAPERBACK_EVIDENCE,
)
from tests.integration.test_mcp import Live, connect, rest, tool_error
from tests.integration.test_mcp_writes import counts, meta, ok, post
from tests.integration.test_provider_adapters import ISBN, Upstream
from tests.portability_support import RichCatalog, build_rich_catalog, table_rows

live = test_mcp.live  # the live-server fixture (uvicorn on loopback over the catalog fixture)

API = "/api/v1"


@pytest.fixture
def as_editor(set_actor: SetActor, editor: SeededUser) -> SeededUser:
    set_actor(editor.actor)
    return editor


def _resolve(client: TestClient, raw: str, symbology: str, hint: str) -> dict[str, Any]:
    r = client.post(
        f"{API}/intake/resolve", json={"raw_code": raw, "symbology": symbology, "media_hint": hint}
    )
    assert r.status_code == 200, r.text
    return dict(r.json())


def _commit(client: TestClient, body: dict[str, Any], key: str) -> dict[str, Any]:
    r = client.post(f"{API}/intake/commit", json=body, headers={"Idempotency-Key": key})
    assert r.status_code == 201, r.text
    return dict(r.json())


# --------------------------------------------------------------------------- scenario 1


def test_scenario_01_book_barcode_edition_shelf_and_already_owned(
    app: FastAPI, client: TestClient, db: Database, as_editor: SeededUser
) -> None:
    upstream = Upstream()
    _install(app, db, upstream, ("openlibrary",))
    shelf = location(client, "Bookcase 2")
    scan = {"raw_code": ISBN, "symbology": "EAN_13", "media_hint": "BOOK"}

    # 1. First scan: no local copy; Open Library offers the exact edition.
    first = _resolve(client, ISBN, "EAN_13", "BOOK")
    assert first["match_status"] == "CANDIDATES" and first["matches"] == []
    (candidate,) = first["candidates"]
    assert candidate["provider"] == "openlibrary"
    assert candidate["candidate_kind"] == "WORK_AND_RELEASE"
    assert candidate["confidence_category"] == "EXACT_IDENTIFIER"
    suggested_title = candidate["suggested"]["work.title"]["value"]

    # 2. The person corrects the title, keeps the provider's creators and publisher, picks a shelf.
    corrected = f"{suggested_title}: A Novel"
    created = _commit(
        client,
        {
            "work": {"mode": "new", "type": "BOOK", "title": corrected},
            "release": {"mode": "new", "formats": [{"code": "PAPERBACK", "quantity": 1}]},
            "holding": {"ownership_kind": "PHYSICAL", "location_id": shelf},
            "scan": scan,
            "candidate_id": candidate["id"],
            "confirmed_fields": ["work.creators", "release.publisher_or_studio"],
        },
        "scenario-01-first",
    )
    release_id = created["release"]["id"]
    work = client.get(f"{API}/works/{created['work']['id']}").json()
    release = client.get(f"{API}/releases/{release_id}").json()
    assert work["title"] == corrected
    assert [c["name"] for c in work["creators"]] == ["Mira Example"]
    assert release["publisher_or_studio"] == "Lantern Press"
    assert ISBN in {i["normalized_value"] for i in release["identifiers"]}
    holding = client.get(f"{API}/holdings/{created['holding']['id']}").json()
    assert holding["location"]["id"] == shelf

    # 3. Scan again: "Already owned" (a local exact match with one copy), no provider round trip.
    asked = len(upstream.requests)
    again = _resolve(client, ISBN, "EAN_13", "BOOK")
    assert again["match_status"] == "OWNED" and again["candidates"] == []
    (match,) = again["matches"]
    assert match["release_id"] == release_id and match["owned_holding_count"] == 1
    assert len(upstream.requests) == asked

    # 4. "Add another copy": a second Holding of the same Release, not a second Release.
    _commit(
        client,
        {
            "release": {"mode": "existing", "release_id": release_id},
            "holding": {"ownership_kind": "PHYSICAL", "location_id": shelf},
            "scan": scan,
        },
        "scenario-01-second",
    )
    (match,) = _resolve(client, ISBN, "EAN_13", "BOOK")["matches"]
    assert match["owned_holding_count"] == 2
    detail = client.get(f"{API}/works/{created['work']['id']}").json()
    assert [r["id"] for r in detail["releases"]] == [release_id]
    assert detail["owned_holding_count"] == 2


# --------------------------------------------------------------------------- scenario 2


def test_scenario_02_unknown_barcode_manual_provisional_found_by_identifier(
    client: TestClient, as_editor: SeededUser
) -> None:
    code = "099999000092"  # check-digit-valid UPC-A that nothing knows
    unknown = _resolve(client, code, "UPC_A", "FILM")
    assert unknown["match_status"] == "NONE"
    assert unknown["matches"] == [] and unknown["candidates"] == []

    created = _commit(
        client,
        {
            "work": {"mode": "new", "type": "FILM", "title": "Harbor Lights at Dusk"},
            "release": {"mode": "new", "formats": [{"code": "DVD", "quantity": 1}]},
            "holding": {"ownership_kind": "PHYSICAL"},
            "scan": {"raw_code": code, "symbology": "UPC_A", "media_hint": "FILM"},
        },
        "scenario-02",
    )
    release = client.get(f"{API}/releases/{created['release']['id']}").json()
    assert release["metadata_state"] == "PROVISIONAL"
    (stored,) = release["identifiers"]
    assert (stored["raw_value"], stored["normalized_value"], stored["source"]) == (
        code,
        code,
        "OPTICAL_SCAN",
    )
    # no invented source data: nothing on the Work or Release claims a provider
    work = client.get(f"{API}/works/{created['work']['id']}").json()
    for record in (work, release):
        assert all(
            (entry or {}).get("source") != "PROVIDER"
            for entry in (record["field_provenance"] or {}).values()
        )

    # found again by the identifier: search filter, free text, and the next scan
    by_filter = client.get(f"{API}/search", params={"identifier": code}).json()
    assert [w["id"] for w in by_filter["items"]] == [created["work"]["id"]]
    by_text = client.get(f"{API}/search", params={"q": code}).json()
    assert created["work"]["id"] in {w["id"] for w in by_text["items"]}
    rescanned = _resolve(client, code, "UPC_A", "FILM")
    assert rescanned["match_status"] == "OWNED"
    assert rescanned["matches"][0]["release_id"] == created["release"]["id"]


# --------------------------------------------------------------------------- scenario 10


def _titles(body: dict[str, Any]) -> set[str]:
    return {item["title"] for item in body["items"]}


async def test_scenario_10_agent_answers_dvd_only_and_finished_this_year(
    live: Live, capsys: pytest.CaptureFixture[str]
) -> None:
    year = date.today().year
    editor, csrf = login(live, "editor_demo")
    for title, formats in (("S10 DVD Only", ["DVD"]), ("S10 DVD And 4K", ["DVD", "UHD_4K_BLURAY"])):
        r = editor.post(
            f"{API}/catalog-entries",
            json={
                "work": {"mode": "new", "type": "FILM", "title": title},
                "release": {
                    "mode": "new",
                    "formats": [{"code": c, "quantity": 1} for c in formats],
                },
                "holding": {"ownership_kind": "PHYSICAL"},
            },
            headers={"X-CSRF-Token": csrf},
        )
        assert r.status_code == 201, r.text
    # Blake finished one book this year; the fixture's other finished book was last year.
    r = editor.post(
        f"{API}/activity-sessions",
        json={
            "person_id": BLAKE,
            "work_id": BORROWED_ATLAS,
            "state": "COMPLETED",
            "completed_on": f"{year}-01-01",
        },
        headers={"X-CSRF-Token": csrf},
    )
    assert r.status_code == 201, r.text
    editor.close()

    token, _ = issue_agent(
        live,
        name="s10-reader",
        scopes=["catalog:read", "activity:read"],
        grants=[{"person_id": BLAKE, "permission": "view"}],
    )
    films_query = {"type": ["FILM"], "owned_formats_only": ["DVD"]}
    books_query = {
        "person_id": [BLAKE],
        "work_type": ["BOOK"],
        "state": ["COMPLETED"],
        "completed_year": year,
    }
    async with connect(live, token) as client:
        films_mcp = ok(await client.call_tool("catalog_search", films_query))
        books_mcp = ok(await client.call_tool("catalog_query_activity", books_query))

    films_rest = rest(live, token, f"{API}/search", type="FILM", owned_formats_only="DVD")
    books_rest = rest(
        live,
        token,
        f"{API}/activity-sessions",
        person_id=BLAKE,
        work_type="BOOK",
        state="COMPLETED",
        completed_year=str(year),
    )
    code, out = run_cli(
        live, token, capsys, "search", "--type", "FILM", "--owned-formats-only", "DVD"
    )
    assert code == 0, out
    films_cli = _json_object(out)
    code, out = run_cli(
        live,
        token,
        capsys,
        "activity",
        "list",
        "--person",
        BLAKE,
        "--work-type",
        "BOOK",
        "--state",
        "COMPLETED",
        "--completed-year",
        str(year),
    )
    assert code == 0, out
    books_cli = _json_object(out)

    assert _titles(films_mcp) == {"S10 DVD Only"}  # not the film also owned in 4K
    assert _titles(films_rest) == _titles(films_cli) == _titles(films_mcp)
    assert films_mcp["total"] == films_rest["total"] == films_cli["total"] == 1

    def finished(page: dict[str, Any]) -> set[str]:
        return {i["work"]["title"] for i in page["items"]}

    assert finished(books_mcp) == {"The Borrowed Atlas"}  # last year's read is not listed
    assert finished(books_rest) == finished(books_cli) == finished(books_mcp)
    assert {i["person"]["id"] for i in books_mcp["items"]} == {BLAKE}


# --------------------------------------------------------------------------- scenario 13


def _all_rows(db_path: Path) -> dict[str, Any]:
    return {spec.name: table_rows(db_path, spec.name) for spec in EXPORT_TABLES}


def test_scenario_13_restart_keeps_everything_and_its_backup_restores_cleanly(
    app: FastAPI,
    client: TestClient,
    db: Database,
    settings: Settings,
    set_actor: SetActor,
    admin: SeededUser,
    tmp_path: Path,
) -> None:
    set_actor(admin.actor)
    rich: RichCatalog = build_rich_catalog(app, client, db, settings, admin)
    image_id = rich.image_ids[0]
    before_rows = _all_rows(settings.database_path)
    assert before_rows["holdings"] and before_rows["activity_sessions"]
    before_variant = client.get(f"{API}/images/{image_id}/variant/1200").content
    before_view = client.get(f"{API}/images/{image_id}").json()

    # Restart: a new app process over the same data directory.
    restarted = create_app(settings, web_dir=settings.data_dir / "no-web")
    set_actor_resolver(restarted, StaticActorResolver(admin.actor))
    with TestClient(restarted, base_url="http://localhost:8080") as again:
        assert again.get("/readyz").status_code == 200
        assert _all_rows(settings.database_path) == before_rows
        assert again.get(f"{API}/images/{image_id}/variant/1200").content == before_variant
        assert again.get(f"{API}/images/{image_id}").json() == before_view  # master sha256 too
        assert again.get(f"{API}/activity-sessions").json()["total"] == len(
            before_rows["activity_sessions"]
        )

    # The restarted instance's backup restores catalog, holdings, activity and photos elsewhere.
    archive = create_backup(
        settings,
        gate=MaintenanceGate(settings.data_dir),
        retention=7,
        trigger="manual",
        created_by="user:ada",
    ).path
    clean = make_settings(tmp_path / "clean")
    report = restore_archive(archive, clean.data_dir)
    assert report.image_problems == ()
    assert _all_rows(clean.database_path) == before_rows
    fresh = create_app(clean, web_dir=clean.data_dir / "no-web")
    set_actor_resolver(fresh, StaticActorResolver(admin.actor))
    with TestClient(fresh, base_url="http://localhost:8080") as restored:
        assert restored.get(f"{API}/images/{image_id}/variant/1200").content == before_variant
        assert restored.get(f"{API}/images/{image_id}").json()["sha256"] == before_view["sha256"]


# --------------------------------------------------------------------------- scenario 14


def test_scenario_14_no_providers_or_ai_manual_search_and_history_work(
    app: FastAPI, client: TestClient, db: Database, set_actor: SetActor, admin: SeededUser
) -> None:
    set_actor(admin.actor)
    upstream = Upstream()
    _install(app, db, upstream, ())  # every provider disabled
    assert app.state.settings.ai_enabled is False  # AI is off by default

    status = client.get(f"{API}/ai/status").json()
    assert status["enabled"] is False and status["usable"] is False, status
    asked = client.post(f"{API}/ai/analyses", json={"description": "a book", "send_to_ai": True})
    assert asked.status_code == 503 and asked.json()["error"]["code"] == "AI_UNAVAILABLE"

    # manual cataloging, including a scanned code with no provider to ask
    scanned = _resolve(client, ISBN, "EAN_13", "BOOK")
    assert scanned["match_status"] == "NONE" and scanned["candidates"] == []
    created = _commit(
        client,
        {
            "work": {"mode": "new", "type": "BOOK", "title": "Offline Orchard"},
            "release": {"mode": "new", "formats": [{"code": "HARDCOVER", "quantity": 1}]},
            "holding": {"ownership_kind": "PHYSICAL"},
            "scan": {"raw_code": ISBN, "symbology": "EAN_13", "media_hint": "BOOK"},
        },
        "scenario-14",
    )
    work_id = created["work"]["id"]
    # search
    assert [
        w["id"] for w in client.get(f"{API}/search", params={"q": "Offline"}).json()["items"]
    ] == [work_id]
    # reading history
    person = client.post(f"{API}/people", json={"display_name": "Offline Reader"})
    assert person.status_code == 201, person.text
    person_id = person.json()["id"]
    logged = client.post(
        f"{API}/activity-sessions",
        json={"person_id": person_id, "work_id": work_id, "state": "COMPLETED"},
    )
    assert logged.status_code == 201, logged.text
    history = client.get(f"{API}/activity-sessions", params={"person_id": person_id}).json()
    assert [s["work"]["id"] for s in history["items"]] == [work_id]
    assert upstream.requests == []  # nothing left the building


# --------------------------------------------------------------------------- scenario 15


async def test_scenario_15_invalid_and_read_tokens_and_idempotent_commits(
    live: Live, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = "acc_aaaaaaaaaaaa_" + "A" * 43
    # an invalid token reads nothing: REST, MCP (HTTP gate) and the CLI
    rest(live, bad, f"{API}/works", expect=401)
    assert test_mcp.post_mcp(live, Authorization=f"Bearer {bad}").status_code == 401
    code, out = run_cli(live, bad, capsys, "search", "Lantern")
    assert code == 3, out
    assert bad not in out

    # a read-scoped token mutates nothing: REST, MCP and the CLI
    reader, _ = live.token(["catalog:read"])
    add = {"release_id": PAPERBACK, "ownership_kind": "PHYSICAL", "evidence": PAPERBACK_EVIDENCE}
    before = counts(live)
    refused = post(live, reader, f"{API}/holdings", add, key="s15-read")
    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "INSUFFICIENT_SCOPE"
    async with connect(live, reader) as client:
        error = tool_error(await client.call_tool("catalog_add_holding", add))
    assert error["code"] == "INSUFFICIENT_SCOPE"
    code, out = run_cli(
        live, reader, capsys, "holding", "create", "--release", PAPERBACK, "--kind", "PHYSICAL"
    )
    assert code == 3, out
    assert counts(live) == before

    # identical idempotent calls add one copy: sequential, concurrent, and replayed over MCP
    writer, _ = issue_agent(live, name="s15-writer")
    first = post(live, writer, f"{API}/holdings", add, key="s15-one")
    assert first.status_code == 201, first.text
    replay = post(live, writer, f"{API}/holdings", add, key="s15-one")
    assert replay.status_code == 201 and replay.json()["id"] == first.json()["id"]
    assert counts(live)["holdings"] == before["holdings"] + 1

    results: list[httpx.Response] = []

    def fire() -> None:
        results.append(post(live, writer, f"{API}/holdings", add, key="s15-concurrent"))

    threads = [threading.Thread(target=fire) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    created = {r.json()["id"] for r in results if r.status_code == 201}
    assert len(created) == 1, [(r.status_code, r.text[:200]) for r in results]
    assert all(r.status_code in (201, 409) for r in results), [r.status_code for r in results]
    assert counts(live)["holdings"] == before["holdings"] + 2

    async with connect(live, writer) as client:
        args = {**add, "idempotency_key": "s15-mcp"}
        one = await client.call_tool("catalog_add_holding", args)
        two = await client.call_tool("catalog_add_holding", args)
    assert ok(one)["id"] == ok(two)["id"]
    assert meta(two)["idempotent_replayed"] is True
    assert counts(live)["holdings"] == before["holdings"] + 3


# --------------------------------------------------------------------------- scenario 18


def _resolve_env(value: Any, env: dict[str, str]) -> Any:
    """What an MCP client does with ``${VAR}`` references in a pasted config."""
    if isinstance(value, str):
        return re.sub(r"\$\{(\w+)\}", lambda m: env[m.group(1)], value)
    if isinstance(value, dict):
        return {k: _resolve_env(v, env) for k, v in value.items()}
    return value


async def test_scenario_18_pasted_snippet_search_dry_run_add_and_proposal(live: Live) -> None:
    # The administrator creates the agent in Settings (the same admin API the page calls) ...
    with live.admin_session() as (session, csrf):
        issued = session.post(
            f"{API}/agent-tokens",
            json={
                "name": "s18-fresh-agent",
                "description": "scenario 18",
                "sponsor_user_id": test_mcp.EDITOR,
                "scopes": ["catalog:read", "catalog:write", "proposals:write"],
                "person_grants": [],
                "default_person_id": None,
                "expires_at": None,
            },
            headers={"X-CSRF-Token": csrf},
        )
        assert issued.status_code == 201, issued.text
        token = issued.json()["token"]
        token_id = issued.json()["agent_token"]["id"]
        snippets = session.get(f"{API}/agent-tokens/{token_id}/snippets").json()["snippets"]
    by_kind = {s["kind"]: s["text"] for s in snippets}
    assert token not in json.dumps(snippets)

    # ... and pastes the generated MCP config into an MCP client; only the env var is filled in.
    entry = json.loads(by_kind["mcp_json_http"])["mcpServers"]["accession"]
    config = _resolve_env(entry, {"ACCESSION_TOKEN": token})
    (include,) = re.findall(r"include: \[([^\]]*)\]", by_kind["hermes_http"])
    allowlist = {name.strip() for name in include.split(",")}

    async with (
        httpx2.AsyncClient(headers=config["headers"], timeout=10) as http,
        Client(streamable_http_client(config["url"], http_client=http)) as client,
    ):
        tools = {t.name: t for t in (await client.list_tools()).tools}
        assert set(tools) >= allowlist
        assert all(tools[name].description for name in allowlist)
        guide = (await client.read_resource("accession://agent-guide")).contents[0]
        assert "dry_run" in getattr(guide, "text", "")

        # a search ...
        found = ok(await client.call_tool("catalog_search", {"identifier": "9781000000207"}))
        (work,) = found["items"]
        detail = ok(await client.call_tool("catalog_get_work", {"work_id": work["id"]}))
        assert PAPERBACK in {r["id"] for r in detail["releases"]}

        # ... a dry-run add (validated, nothing written) ...
        before = counts(live)
        dry_result = await client.call_tool(
            "catalog_add_holding",
            {
                "release_id": PAPERBACK,
                "ownership_kind": "PHYSICAL",
                "evidence": PAPERBACK_EVIDENCE,
                "dry_run": True,
            },
        )
        dry = ok(dry_result)
        assert dry["dry_run"] is True and dry["requires_review"] is False
        assert counts(live) == before

        # ... and a proposal for an uncertain correction, which lands in the review queue.
        release = ok(
            await client.call_tool("catalog_get_release", {"release_id": GLASS_HARBOR_DVD})
        )
        proposal_result = await client.call_tool(
            "catalog_propose_change",
            {
                "rationale": "The spine says Blu-ray; the record says DVD.",
                "evidence": {"notes": "Seen on the shelf."},
                "operations": [
                    {
                        "command": "UpdateRelease",
                        "target_entity_type": "release",
                        "target_id": GLASS_HARBOR_DVD,
                        "expected_revision": release["revision"],
                        "payload": {"formats": [{"code": "BLU_RAY", "quantity": 1}]},
                    }
                ],
                "idempotency_key": "s18-proposal",
            },
        )
        proposal = ok(proposal_result)
        assert meta(proposal_result)["status"] == 201
        assert proposal["status"] == "PENDING"
        assert proposal["submitter"]["label"] == "agent:s18-fresh-agent"
        pending = ok(await client.call_tool("catalog_list_pending_proposals", {}))
        assert proposal["id"] in {p["id"] for p in pending["items"]}
    assert counts(live)["proposals"] == before["proposals"] + 1
    assert counts(live)["holdings"] == before["holdings"]
