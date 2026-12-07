"""The change feed ``GET /api/v1/changes`` (api-contract §13.6; M6-10): pointers only, per-event
visibility (an agent never sees ungranted activity), opaque cursor and stable order."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from accession.db.session import Database
from accession.domain.clock import new_id
from accession.security.actor import Actor, Role
from tests.auth_helpers import SETTINGS
from tests.catalog_support import HOLDINGS, fixture_agent, fixture_user
from tests.conftest import SetActor

CHANGES = "/api/v1/changes"
LANTERN = "5219cb79-63bf-4387-b55b-91ef576a8e14"
AVERY = "bfd112fa-1663-41d2-b6b2-59b7ff3cad03"  # admin_demo's person
BLAKE = "d5dc1093-c940-4faf-81b5-8c8dd7fc1aeb"  # editor_demo's person; malcador may view
MALCADOR = "02c21244-15e3-4d77-a1fa-ea3205591fec"  # catalog:read + proposals:write, view Blake
SCRIBE = "3b6f1d2e-8c4a-4f7e-9a2b-5d0c7e1f4a63"
EDITOR_DEMO = "8c37bddd-3ab0-4816-a725-754c7045fb04"
ADMIN_DEMO = "54b5f983-9109-46f6-81d0-7399b176743a"
PAPERBACK = "10ca850d-3581-4a2c-8a3a-2c1526195e01"
SECRET_NOTE = "private-note-value-1234"


def _event(
    db: Database,
    entity_type: str,
    entity_id: str,
    *,
    action: str | None = None,
    person_id: str | None = None,
    work_id: str | None = None,
    after: dict[str, Any] | None = None,
    actor: tuple[str, str, str] = ("user", ADMIN_DEMO, "user:admin_demo"),
) -> str:
    event_id = new_id()
    with db.write() as s:
        s.execute(
            text(
                "INSERT INTO audit_events (id, command_id, actor_kind, actor_id, actor_label, "
                "sponsor_user_id, action, entity_type, entity_id, work_id, person_id, after, "
                "summary) VALUES (:id, :c, :k, :a, :l, :sp, :act, :et, :eid, :w, :p, :after, :s)"
            ),
            {
                "id": event_id,
                "sp": EDITOR_DEMO if actor[0] == "agent" else None,
                "c": new_id(),
                "k": actor[0],
                "a": actor[1],
                "l": actor[2],
                "act": action or f"{entity_type}.updated",
                "et": entity_type,
                "eid": entity_id,
                "w": work_id,
                "p": person_id,
                "after": json.dumps(after) if after is not None else None,
                "s": f"{entity_type} changed",
            },
        )
    return event_id


@pytest.fixture
def events(catalog_db: Database, client: TestClient, set_actor: SetActor) -> dict[str, str]:
    """One event of each visibility class, in log order."""
    proposal_id = new_id()
    with catalog_db.write() as s:
        s.execute(
            text(
                "INSERT INTO proposals (id, origin, submitter_actor_kind, submitter_actor_id, "
                "submitter_label, sponsor_user_id) "
                "VALUES (:id, 'DIRECT', 'agent', :a, 'agent:malcador_demo', :sp)"
            ),
            {"id": proposal_id, "a": MALCADOR, "sp": EDITOR_DEMO},
        )
    out = {
        "work": _event(
            catalog_db, "work", LANTERN, work_id=LANTERN, after={"notes": SECRET_NOTE, "title": "T"}
        ),
        "blake_activity": _event(catalog_db, "activity_session", new_id(), person_id=BLAKE),
        "avery_activity": _event(catalog_db, "activity_session", new_id(), person_id=AVERY),
        "proposal": _event(
            catalog_db,
            "proposal",
            proposal_id,
            action="proposal.submitted",
            actor=("agent", MALCADOR, "agent:malcador_demo"),
        ),
        "user": _event(catalog_db, "user", EDITOR_DEMO, after={"role": "editor"}),
        "token": _event(catalog_db, "agent_token", SCRIBE),
    }
    set_actor(fixture_user(ADMIN_DEMO))
    r = client.patch(SETTINGS, json={"timezone": "Europe/Paris"})  # a real settings event
    assert r.status_code == 200, r.text
    with catalog_db.read() as s:
        out["settings"] = s.execute(
            text("SELECT id FROM audit_events WHERE entity_type = 'app_setting'")
        ).scalar_one()
    return out


def _ids(client: TestClient, **params: Any) -> list[str]:
    r = client.get(CHANGES, params=params)
    assert r.status_code == 200, r.text
    return [item["id"] for item in r.json()["items"]]


def _activity_agent(view: dict[str, str]) -> Actor:
    return Actor.for_agent(
        token_id=MALCADOR,
        name="malcador_demo",
        token_scopes=["catalog:read", "activity:read", "proposals:write"],
        sponsor_user_id=EDITOR_DEMO,
        sponsor_username="editor_demo",
        sponsor_role=Role.EDITOR,
        sponsor_can_review=True,
        token_grants=view,  # type: ignore[arg-type]
        sponsor_access={BLAKE: "edit"},
    )


def test_visibility_per_actor(
    client: TestClient, set_actor: SetActor, events: dict[str, str]
) -> None:
    set_actor(fixture_agent(SCRIBE))  # catalog only
    assert _ids(client) == [events["work"]]
    set_actor(fixture_agent(MALCADOR))  # its own proposal, no activity:read
    assert _ids(client) == [events["work"], events["proposal"]]
    set_actor(_activity_agent({BLAKE: "view"}))  # activity of the granted person only
    assert _ids(client) == [events["work"], events["blake_activity"], events["proposal"]]
    set_actor(fixture_user(EDITOR_DEMO))  # a reviewer sees proposals; never users/tokens
    assert _ids(client) == [events["work"], events["proposal"]]
    set_actor(fixture_user(ADMIN_DEMO))  # an admin may view every profile
    assert _ids(client) == list(events.values())


def test_events_are_pointers_not_values(
    client: TestClient, set_actor: SetActor, events: dict[str, str]
) -> None:
    set_actor(fixture_agent(SCRIBE))
    r = client.get(CHANGES)
    assert SECRET_NOTE not in r.text
    (item,) = r.json()["items"]
    assert item["fields"] == ["notes", "title"]
    assert item["work_id"] == LANTERN and item["ui_url"].endswith(f"/works/{LANTERN}")
    assert item["actor"] == {"kind": "user", "id": ADMIN_DEMO, "label": "user:admin_demo"}
    assert item["sponsor"] is None and item["proposal_id"] is None


def test_cursor_pages_in_log_order_and_polls(
    client: TestClient, set_actor: SetActor, events: dict[str, str]
) -> None:
    set_actor(fixture_user(ADMIN_DEMO))
    everything = _ids(client)
    seen: list[str] = []
    cursor = None
    for _ in range(10):
        params: dict[str, Any] = {"limit": 2}
        if cursor is not None:
            params["cursor"] = cursor
        page = client.get(CHANGES, params=params).json()
        seen += [i["id"] for i in page["items"]]
        cursor = page["next_cursor"]
        if not page["has_more"]:
            break
    assert seen == everything
    idle = client.get(CHANGES, params={"cursor": cursor}).json()
    assert idle == {"items": [], "next_cursor": cursor, "has_more": False}
    later = _event_after(client, set_actor)
    assert [i["id"] for i in client.get(CHANGES, params={"cursor": cursor}).json()["items"]] == [
        later
    ]


def _event_after(client: TestClient, set_actor: SetActor) -> str:
    set_actor(fixture_user(EDITOR_DEMO))
    r = client.post(HOLDINGS, json={"release_id": PAPERBACK, "ownership_kind": "PHYSICAL"})
    assert r.status_code == 201, r.text
    set_actor(fixture_user(ADMIN_DEMO))
    page = client.get(CHANGES, params={"entity_type": "holding"}).json()
    (item,) = page["items"]
    assert item["action"] == "holding.created" and item["entity_id"] == r.json()["id"]
    return str(item["id"])


def test_hidden_events_advance_the_cursor(
    client: TestClient, set_actor: SetActor, events: dict[str, str]
) -> None:
    set_actor(fixture_agent(SCRIBE))
    page = client.get(CHANGES, params={"limit": 1}).json()
    assert [i["id"] for i in page["items"]] == [events["work"]]
    rest = client.get(CHANGES, params={"cursor": page["next_cursor"]}).json()
    assert rest["items"] == [] and rest["has_more"] is False  # hidden ones skipped silently
    assert rest["next_cursor"] != page["next_cursor"]


def _cursor(n: int | str) -> str:
    import base64

    return base64.urlsafe_b64encode(f"c1:{n}".encode()).decode().rstrip("=")


def test_filters_and_errors(
    client: TestClient, set_actor: SetActor, events: dict[str, str]
) -> None:
    set_actor(fixture_user(ADMIN_DEMO))
    assert _ids(client, entity_type="proposal,user") == [events["proposal"], events["user"]]
    assert _ids(client, work_id=LANTERN) == [events["work"]]
    bad = client.get(CHANGES, params={"entity_type": "secrets"})
    assert bad.status_code == 422
    assert bad.json()["error"]["details"]["errors"][0]["code"] == "invalid_entity_type"
    assert _ids(client, entity_type="app_setting") == [events["settings"]]
    assert client.get(CHANGES, params={"cursor": _cursor(2**63 - 1)}).status_code == 200
    # R2-02: superscript two, Arabic-Indic and fullwidth digits pass str.isdigit; they were a 500.
    unicode_digits = [_cursor("".join(map(chr, cs))) for cs in ((0xB2,), (0x661, 0x662), (0xFF11,))]
    # Far beyond int()'s digit limit: the query's length bound already answers it.
    assert client.get(CHANGES, params={"cursor": _cursor("9" * 5000)}).status_code == 422
    for cursor in (
        "garbage",
        "eDE6MTI4",
        _cursor(2**63),
        _cursor(10**30),
        _cursor(-1),
        _cursor(""),
        _cursor(" 12"),
        _cursor("9" * 20),
        *unicode_digits,
    ):
        r = client.get(CHANGES, params={"cursor": cursor})
        assert r.status_code == 422
        assert r.json()["error"]["details"]["errors"][0]["code"] == "invalid_cursor"
    set_actor(None)
    assert client.get(CHANGES).status_code == 401


def test_dry_runs_and_failed_writes_never_appear(
    client: TestClient, catalog_db: Database, set_actor: SetActor
) -> None:
    set_actor(fixture_user(EDITOR_DEMO))
    body = {"release_id": PAPERBACK, "ownership_kind": "PHYSICAL"}
    assert client.post(HOLDINGS, json=body, params={"dry_run": "true"}).status_code == 200
    assert client.post(HOLDINGS, json={**body, "condition": "NOPE"}).status_code == 422
    assert _ids(client) == []
