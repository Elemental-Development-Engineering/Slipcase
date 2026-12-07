"""M1-07: idempotency and actor-attributed audit on catalog writes (D17, D25, INV-27, INV-29).

Includes the M0-08 carry-over fixtures (``_scenarios`` in tests/fixtures/catalog/catalog.json):
``duplicate_idempotency``, ``agent_stale_update`` and ``unauthorized_write``.
"""

from __future__ import annotations

import hashlib
import threading
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from accession.config import Settings
from accession.db.engine import create_db_engine
from accession.db.session import Database
from accession.schemas.catalog import HoldingCreateRequest
from accession.security.actor import Actor
from accession.services.catalog.commands import AddHolding
from accession.services.idempotency import fingerprint
from accession.services.pipeline import MutationOptions, MutationOutcome, Pipeline
from tests.catalog_support import (
    ENTRIES,
    HOLDINGS,
    RELEASES,
    WORKS,
    audit_rows,
    fixture_agent,
    fixture_user,
    new_entry,
    scalar,
    scenario,
    snapshot,
)
from tests.conftest import SeededUser, SetActor

PAPERBACK = "10ca850d-3581-4a2c-8a3a-2c1526195e01"
LANTERN = "5219cb79-63bf-4387-b55b-91ef576a8e14"


def _add_copy(notes: str = "Second copy") -> dict[str, Any]:
    return {"release_id": PAPERBACK, "ownership_kind": "PHYSICAL", "notes": notes}


# --------------------------------------------------------------------------- duplicate_idempotency


@pytest.fixture
def dup(set_actor: SetActor, catalog_db: Database) -> dict[str, Any]:
    data = scenario("duplicate_idempotency")
    set_actor(fixture_user(data["user_ids"][0]))
    return data


def test_same_key_same_payload_replays_the_same_holding(
    client: TestClient, catalog_db: Database, dup: dict[str, Any]
) -> None:
    release = dup["release_ids"][0]
    body = {"release_id": release, "ownership_kind": "PHYSICAL", "notes": "Second copy"}
    headers = {"Idempotency-Key": "2c0f6f0e-holding-add-001"}
    first = client.post(HOLDINGS, json=body, headers=headers)
    assert first.status_code == 201
    after_first = snapshot(catalog_db)
    second = client.post(HOLDINGS, json=body, headers=headers)
    assert second.status_code == 201
    assert second.headers["Idempotent-Replayed"] == "true"
    assert "Idempotent-Replayed" not in first.headers
    assert second.json() == first.json()  # same stored body, same holding id
    assert second.headers["Location"] == first.headers["Location"]
    assert snapshot(catalog_db) == after_first  # no second copy, no second audit row
    assert scalar(catalog_db, "SELECT count(*) FROM holdings WHERE release_id = :r", r=release) == 2
    stored = scalar(catalog_db, "SELECT key_sha256 FROM idempotency_records")
    assert stored == hashlib.sha256(b"2c0f6f0e-holding-add-001").hexdigest()
    assert scalar(catalog_db, "SELECT resource_id FROM idempotency_records") == first.json()["id"]


def test_same_key_different_payload_conflicts(
    client: TestClient, catalog_db: Database, dup: dict[str, Any]
) -> None:
    headers = {"Idempotency-Key": "k-1", "X-Request-ID": "req-original"}
    assert client.post(HOLDINGS, json=_add_copy(), headers=headers).status_code == 201
    before = snapshot(catalog_db)
    r = client.post(HOLDINGS, json=_add_copy("other notes"), headers={"Idempotency-Key": "k-1"})
    assert r.status_code == 409
    error = r.json()["error"]
    assert error["code"] == "IDEMPOTENCY_MISMATCH"
    assert error["details"] == {"original_request_id": "req-original"}
    assert snapshot(catalog_db) == before
    # a query parameter that changes the mutation is part of the fingerprint too
    r = client.post(
        HOLDINGS,
        json=_add_copy(),
        params={"review_fallback": "proposal"},
        headers={"Idempotency-Key": "k-1"},
    )
    assert r.status_code == 409


def test_composite_replay_returns_the_same_three_ids(
    client: TestClient, db: Database, set_actor: SetActor, editor: SeededUser
) -> None:
    set_actor(editor.actor)
    headers = {"Idempotency-Key": "entry-1"}
    first = client.post(ENTRIES, json=new_entry(), headers=headers)
    second = client.post(ENTRIES, json=new_entry(), headers=headers)
    assert first.status_code == second.status_code == 201
    assert second.json() == first.json()
    assert second.headers["Location"] == f"/api/v1/holdings/{first.json()['holding']['id']}"
    assert snapshot(db)["works"] == 1 and snapshot(db)["holdings"] == 1


def test_keys_are_scoped_per_actor_and_operation(
    client: TestClient,
    catalog_db: Database,
    set_actor: SetActor,
    editor: SeededUser,
    admin: SeededUser,
) -> None:
    headers = {"Idempotency-Key": "shared-key"}
    set_actor(editor.actor)
    a = client.post(HOLDINGS, json=_add_copy(), headers=headers).json()["id"]
    set_actor(admin.actor)
    b = client.post(HOLDINGS, json=_add_copy(), headers=headers).json()["id"]
    assert a != b  # same key, other actor: a separate request
    r = client.patch(
        f"{WORKS}/{LANTERN}", json={"description": "x"}, headers={**headers, "If-Match": '"1"'}
    )
    assert r.status_code == 200  # same key, other operation: independent
    assert scalar(catalog_db, "SELECT count(*) FROM idempotency_records") == 3


def test_errors_are_not_stored_so_a_corrected_retry_succeeds(
    client: TestClient, catalog_db: Database, dup: dict[str, Any]
) -> None:
    headers = {"Idempotency-Key": "fix-me"}
    bad = {"release_id": PAPERBACK, "ownership_kind": "OWNED_FILE", "condition": "GOOD"}
    assert client.post(HOLDINGS, json=bad, headers=headers).status_code == 422
    assert scalar(catalog_db, "SELECT count(*) FROM idempotency_records") == 0
    good = {**bad, "condition": None}
    assert client.post(HOLDINGS, json=good, headers=headers).status_code == 201


def test_patch_retry_replays_even_after_the_revision_moved(
    client: TestClient, catalog_db: Database, dup: dict[str, Any]
) -> None:
    headers = {"Idempotency-Key": "patch-1", "If-Match": '"1"'}
    first = client.patch(f"{WORKS}/{LANTERN}", json={"description": "d"}, headers=headers)
    assert first.status_code == 200 and first.json()["revision"] == 2
    again = client.patch(f"{WORKS}/{LANTERN}", json={"description": "d"}, headers=headers)
    assert again.status_code == 200 and again.headers["Idempotent-Replayed"] == "true"
    assert again.json() == first.json()
    assert scalar(catalog_db, "SELECT revision FROM works WHERE id = :i", i=LANTERN) == 2


def test_invalid_idempotency_key(client: TestClient, dup: dict[str, Any]) -> None:
    r = client.post(HOLDINGS, json=_add_copy(), headers={"Idempotency-Key": "has space"})
    assert r.status_code == 422
    assert r.json()["error"]["details"]["errors"][0]["code"] == "invalid_idempotency_key"


def test_concurrent_identical_requests_produce_one_holding(
    catalog_db: Database, settings: Settings, dup: dict[str, Any]
) -> None:
    actor = fixture_user(dup["user_ids"][0])
    body = _add_copy()
    options = MutationOptions(
        operation="POST /api/v1/holdings",
        idempotency_key="race",
        fingerprint=fingerprint(
            method="POST", route="/api/v1/holdings", path_params={}, body=body, query={}
        ),
    )
    results: list[MutationOutcome] = []
    errors: list[BaseException] = []
    barrier = threading.Barrier(4)

    def worker() -> None:
        local = Database(create_db_engine(settings.database_path))
        try:
            barrier.wait()
            command = AddHolding(settings, HoldingCreateRequest.model_validate(body))
            results.append(Pipeline(local).run(command, actor, options))
        except BaseException as exc:
            errors.append(exc)
        finally:
            local.dispose()

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert (
        scalar(catalog_db, "SELECT count(*) FROM holdings WHERE release_id = :r", r=PAPERBACK) == 2
    )
    assert sum(1 for r in results if not r.replayed) == 1
    assert len({r.body["id"] for r in results}) == 1


# --------------------------------------------------------------------------- audit attribution


def test_every_catalog_write_is_audited_with_user_attribution(
    client: TestClient, db: Database, set_actor: SetActor, editor: SeededUser
) -> None:
    set_actor(editor.actor)
    entry = client.post(
        ENTRIES, json=new_entry(), headers={"X-Request-ID": "req-entry", "Idempotency-Key": "e1"}
    ).json()
    work, release, holding = entry["work"]["id"], entry["release"]["id"], entry["holding"]["id"]
    if1 = {"If-Match": '"1"'}
    calls = [
        ("POST", HOLDINGS, {"release_id": release, "ownership_kind": "OWNED_FILE"}, {}),
        ("PATCH", f"{WORKS}/{work}", {"description": "d"}, if1),
        ("PATCH", f"{RELEASES}/{release}", {"packaging": "Slipcase"}, if1),
        ("PATCH", f"{HOLDINGS}/{holding}", {"status": "LOST"}, if1),
    ]
    for method, url, body, headers in calls:
        r = client.request(
            method, url, json=body, headers={**headers, "X-Request-ID": f"req-{method}"}
        )
        assert r.status_code in (200, 201), r.text
    rows = audit_rows(db)
    assert [r["action"] for r in rows] == [
        "work.created",
        "release.created",
        "holding.created",
        "holding.created",
        "work.updated",
        "release.updated",
        "holding.updated",
    ]
    for row in rows:
        assert row["actor_kind"] == "user" and row["actor_id"] == editor.id
        assert row["actor_label"] == "user:ben" and row["sponsor_user_id"] is None
        assert row["work_id"] == work
    assert {r["request_id"] for r in rows[:3]} == {"req-entry"}
    assert rows[0]["idempotency_key_sha256"] == hashlib.sha256(b"e1").hexdigest()
    assert rows[3]["idempotency_key_sha256"] is None
    assert len({r["command_id"] for r in rows}) == 5  # one per command


def test_agent_writes_record_the_sponsor(
    client: TestClient, catalog_db: Database, set_actor: SetActor
) -> None:
    data = scenario("agent_stale_update")
    agent = fixture_agent(data["agent_token_ids"][0])
    set_actor(agent)
    # M6 review policy: an agent adds a copy directly only with exact-identifier evidence on a
    # VERIFIED Release (api-contract §13.2); the paperback's scanned ISBN is that evidence.
    body = {
        **_add_copy(),
        "evidence": {"identifiers": [{"scheme": "ISBN_13", "value": "9781000000207"}]},
    }
    r = client.post(HOLDINGS, json=body, headers={"X-Request-ID": "req-agent"})
    assert r.status_code == 201, r.text
    assert r.json()["created_by"] == "agent:scribe_demo"
    (row,) = audit_rows(catalog_db, action="holding.created")
    assert row["actor_kind"] == "agent" and row["actor_id"] == agent.id
    assert row["actor_label"] == "agent:scribe_demo"
    assert row["sponsor_user_id"] == data["user_ids"][0]
    assert row["request_id"] == "req-agent"


def test_audit_rows_are_append_only(
    client: TestClient, db: Database, set_actor: SetActor, editor: SeededUser
) -> None:
    set_actor(editor.actor)
    client.post(ENTRIES, json=new_entry())
    with pytest.raises(IntegrityError), db.write() as s:
        s.execute(text("UPDATE audit_events SET summary = 'x'"))


# --------------------------------------------------------------------------- agent_stale_update


def test_agent_stale_update_conflicts_and_writes_nothing(
    client: TestClient, catalog_db: Database, set_actor: SetActor
) -> None:
    data = scenario("agent_stale_update")
    holding = data["holding_ids"][0]
    # the human edits first (revision 1 → 2)
    set_actor(fixture_user(data["user_ids"][0]))
    r = client.patch(
        f"{HOLDINGS}/{holding}", json={"condition": "FAIR"}, headers={"If-Match": '"1"'}
    )
    assert r.status_code == 200 and r.json()["revision"] == 2
    before = snapshot(catalog_db)
    # the agent still holds revision 1
    set_actor(fixture_agent(data["agent_token_ids"][0]))
    for headers, body in (
        ({"If-Match": '"1"'}, {"notes": "agent edit"}),
        ({}, {"notes": "agent edit", "expected_revision": 1}),
    ):
        r = client.patch(f"{HOLDINGS}/{holding}", json=body, headers=headers)
        assert r.status_code == 409, r.text
        error = r.json()["error"]
        assert error["code"] == "REVISION_CONFLICT"
        assert error["details"]["current_revision"] == 2
        assert error["details"]["current"]["condition"] == "FAIR"
        assert (
            error["hint"] == 'GET the resource, reapply your change, and retry with If-Match: "2".'
        )
    assert snapshot(catalog_db) == before
    assert audit_rows(catalog_db, actor_kind="agent") == []
    assert scalar(catalog_db, "SELECT notes FROM holdings WHERE id = :i", i=holding) is None


# --------------------------------------------------------------------------- unauthorized_write


def _mutations(data: dict[str, Any]) -> list[tuple[str, str, dict[str, Any], dict[str, str]]]:
    release, holding = data["release_ids"][0], data["holding_ids"][0]
    if1 = {"If-Match": '"1"'}
    return [
        ("POST", ENTRIES, new_entry(), {}),
        ("POST", HOLDINGS, {"release_id": release, "ownership_kind": "PHYSICAL"}, {}),
        ("PATCH", f"{WORKS}/{LANTERN}", {"title": "Hijacked"}, if1),
        ("PATCH", f"{RELEASES}/{release}", {"notes": "x"}, if1),
        ("PATCH", f"{HOLDINGS}/{holding}", {"status": "LOST"}, if1),
    ]


@pytest.mark.parametrize("dry_run", [False, True])
def test_read_only_token_cannot_write(
    client: TestClient, catalog_db: Database, set_actor: SetActor, dry_run: bool
) -> None:
    data = scenario("unauthorized_write")
    agent: Actor = fixture_agent(data["agent_token_ids"][0])
    assert "catalog:write" not in agent.scopes
    set_actor(agent)
    before = snapshot(catalog_db)
    params = {"dry_run": "true"} if dry_run else {}
    for method, url, body, headers in _mutations(data):
        r = client.request(
            method, url, json=body, params=params, headers={**headers, "Idempotency-Key": "u1"}
        )
        assert r.status_code == 403, (method, url, r.text)
        error = r.json()["error"]
        assert error["code"] == "INSUFFICIENT_SCOPE"
        assert error["details"]["required_scope"] == "catalog:write"
        assert sorted(error["details"]["effective_scopes"]) == ["catalog:read", "proposals:write"]
    assert snapshot(catalog_db) == before  # no rows, no audit, no idempotency record
    # reads still work
    assert client.get(f"{WORKS}/{LANTERN}").status_code == 200
