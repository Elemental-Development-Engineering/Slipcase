"""The M1 gate, agent half: an editor-sponsored agent dry-runs, then adds a second copy.

From M6 the review policy judges agent writes (api-contract §13.2): a second copy on a VERIFIED
Release goes through directly when the request carries the scanned code as exact-identifier
evidence, so the agent's ``catalog:write`` is enough (api-contract §8.5 agent dry-run example).
Without the evidence the same dry run reports ``requires_review``.
"""

from __future__ import annotations

import hashlib

from fastapi.testclient import TestClient

from accession.db.session import Database
from tests.catalog_support import ENTRIES, HOLDINGS, audit_rows, fixture_agent, snapshot
from tests.conftest import SetActor

WRITER_TOKEN = "3b6f1d2e-8c4a-4f7e-9a2b-5d0c7e1f4a63"  # scribe_demo, sponsor editor_demo
EDITOR_DEMO = "8c37bddd-3ab0-4816-a725-754c7045fb04"
PAPERBACK = "10ca850d-3581-4a2c-8a3a-2c1526195e01"  # VERIFIED, already holds one copy


def test_agent_dry_runs_then_adds_a_second_copy(
    client: TestClient, catalog_db: Database, set_actor: SetActor
) -> None:
    agent = fixture_agent(WRITER_TOKEN)
    assert agent.sponsor_user_id == EDITOR_DEMO
    set_actor(agent)
    body = {
        "release": {"mode": "existing", "release_id": PAPERBACK},
        "holding": {"ownership_kind": "PHYSICAL", "notes": "Second copy"},
    }
    headers = {"Idempotency-Key": "gate-second-copy", "X-Request-ID": "req-gate"}
    before = snapshot(catalog_db)

    unproven = client.post(ENTRIES, json=body, params={"dry_run": "true"})
    assert unproven.status_code == 200, unproven.text
    assert unproven.json()["requires_review"] is True
    assert unproven.json()["review"]["reasons"] == ["UNVERIFIED_RELEASE_MAPPING"]
    body["evidence"] = {"identifiers": [{"scheme": "ISBN_13", "value": "9781000000207"}]}

    dry = client.post(ENTRIES, json=body, headers=headers, params={"dry_run": "true"})
    assert dry.status_code == 200, dry.text
    preview = dry.json()
    assert preview["dry_run"] is True
    assert preview["requires_review"] is False and preview["review"] is None
    assert preview["created"] == {
        "work": False,
        "release": False,
        "holding": True,
        "additional_works": [],
    }
    assert [w["code"] for w in preview["warnings"]] == ["ALREADY_OWNED"]
    assert snapshot(catalog_db) == before  # nothing written, no idempotency record

    first = client.post(ENTRIES, json=body, headers=headers)
    assert first.status_code == 201, first.text
    created = first.json()
    assert "dry_run" not in created and "requires_review" not in created
    assert created["release"]["id"] == PAPERBACK
    assert [w["code"] for w in created["warnings"]] == ["ALREADY_OWNED"]
    holding_id = created["holding"]["id"]
    after_first = snapshot(catalog_db)

    retry = client.post(ENTRIES, json=body, headers=headers)
    assert retry.status_code == 201
    assert retry.headers["Idempotent-Replayed"] == "true"
    assert retry.json()["holding"]["id"] == holding_id
    assert retry.json() == created
    assert snapshot(catalog_db) == after_first

    holding = client.get(f"{HOLDINGS}/{holding_id}")
    assert holding.status_code == 200
    assert holding.json()["created_by"] == "agent:scribe_demo"

    (row,) = audit_rows(catalog_db, action="holding.created")
    assert row["actor_kind"] == "agent" and row["actor_id"] == WRITER_TOKEN
    assert row["actor_label"] == "agent:scribe_demo"
    assert row["sponsor_user_id"] == EDITOR_DEMO
    assert row["request_id"] == "req-gate"
    assert row["idempotency_key_sha256"] == hashlib.sha256(b"gate-second-copy").hexdigest()
