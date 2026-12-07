"""M6-07 agent administration: edit, rotate, snippets and the per-token audit read
(ADR-0011 §5-§6, api-contract §8.10 "M6 additions", security.md §4.4)."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from accession.db.session import Database
from accession.mcp import TOOL_NAMES, tools_for_scopes
from accession.services.agent_snippets import build_snippets
from accession.services.app_settings import store_setting
from tests.auth_helpers import (
    LOCAL,
    ME,
    TOKENS,
    all_text,
    audit_rows,
    bearer,
    csrf_headers,
    execute,
    login,
    scalar,
)
from tests.conftest import SeededUser
from tests.integration.test_agent_tokens_api import TOKEN_RE, Household


@pytest.fixture
def house(client: TestClient, db: Database, admin: SeededUser) -> Household:
    return Household(client, db, admin)


@pytest.fixture
def anon(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app, base_url=LOCAL) as c:
        yield c


ROOT = Path(__file__).resolve().parents[3]
INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "pytest", "version": "1"},
    },
}
ACCEPT = {"Accept": "application/json, text/event-stream"}


def _error(r: Any) -> dict[str, Any]:
    err: dict[str, Any] = r.json()["error"]
    return err


def _codes(r: Any) -> set[str]:
    assert r.status_code == 422, r.text
    return {e["code"] for e in _error(r)["details"]["errors"]}


def _patch(house: Household, token_id: str, body: dict[str, Any] | None, **kw: Any) -> Any:
    headers = csrf_headers(house.csrf, **kw.pop("headers", {}))
    return house.client.patch(f"{TOKENS}/{token_id}", json=body, headers=headers, **kw)


def _profiles(anon: TestClient, token: str) -> dict[str, str]:
    me = anon.get(ME, headers=bearer(token))
    assert me.status_code == 200, me.text
    return {p["person_id"]: p["permission"] for p in me.json()["profiles"]}


# --------------------------------------------------------------------------- edit


def test_edit_grants_and_default_person_apply_on_the_next_request(
    house: Household, anon: TestClient, db: Database
) -> None:
    created = house.create(scopes=["catalog:read", "activity:read"]).json()
    token, token_id = created["token"], created["agent_token"]["id"]
    assert _profiles(anon, token) == {house.p_ben: "view"}

    r = _patch(
        house,
        token_id,
        {
            "person_grants": [
                {"person_id": house.p_ben, "permission": "edit"},
                {"person_id": house.p_kid, "permission": "view"},
            ],
            "default_person_id": house.p_kid,
        },
    )
    assert r.status_code == 200, r.text
    view = r.json()
    assert [(g["person_id"], g["permission"]) for g in view["person_grants"]] == [
        (house.p_ben, "edit"),
        (house.p_kid, "view"),
    ]
    assert view["default_person_id"] == house.p_kid and view["warnings"] == []
    assert _profiles(anon, token) == {house.p_ben: "edit", house.p_kid: "view"}
    assert anon.get(ME, headers=bearer(token)).json()["agent"]["default_person_id"] == house.p_kid

    (row,) = audit_rows(db, "agent_token.updated")
    assert row["entity_id"] == token_id and row["actor_label"] == "user:ada"
    assert set(row["after"]) == {"person_grants", "default_person_id"}
    assert row["before"]["default_person_id"] == house.p_ben

    # The same values again: 200, nothing changes, nothing is audited.
    again = _patch(house, token_id, {"default_person_id": house.p_kid})
    assert again.status_code == 200 and len(audit_rows(db, "agent_token.updated")) == 1


def test_edit_beyond_the_sponsors_access_is_refused(house: Household) -> None:
    token_id = house.create().json()["agent_token"]["id"]
    # ben may only view Kid and has no access to Other
    kid_edit = [{"person_id": house.p_kid, "permission": "edit"}]
    r = _patch(house, token_id, {"person_grants": kid_edit})
    assert _codes(r) == {"grant_exceeds_sponsor", "default_person_not_granted"}
    r = _patch(
        house,
        token_id,
        {
            "person_grants": [{"person_id": house.p_other, "permission": "view"}],
            "default_person_id": house.p_other,
        },
    )
    assert _codes(r) == {"grant_exceeds_sponsor"}
    r = _patch(house, token_id, {"default_person_id": house.p_kid})
    assert _codes(r) == {"default_person_not_granted"}


@pytest.mark.parametrize(
    ("scopes", "code"),
    [
        (["catalog:read", "admin"], "scope_not_grantable"),
        (["proposals:approve"], "scope_not_grantable"),
        (["catalog:read", "made:up"], "unknown_scope"),
        ([], "scopes_required"),
        (None, "scopes_required"),
    ],
)
def test_edit_scopes_never_admin_or_approve(
    house: Household, scopes: list[str] | None, code: str
) -> None:
    token_id = house.create().json()["agent_token"]["id"]
    assert code in _codes(_patch(house, token_id, {"scopes": scopes}))


def test_edit_scopes_within_the_sponsors_role(house: Household, anon: TestClient) -> None:
    created = house.create(
        sponsor_user_id=house.val,
        scopes=["catalog:read"],
        person_grants=[],
        default_person_id=None,
    ).json()
    token_id = created["agent_token"]["id"]
    # val is a viewer: no catalog:write
    assert _codes(_patch(house, token_id, {"scopes": ["catalog:read", "catalog:write"]})) == {
        "scope_exceeds_sponsor"
    }
    r = _patch(house, token_id, {"scopes": ["catalog:read", "activity:read", "catalog:read"]})
    assert r.status_code == 200, r.text
    assert r.json()["scopes"] == ["catalog:read", "activity:read"]
    me = anon.get(ME, headers=bearer(created["token"])).json()
    assert me["effective_scopes"] == ["catalog:read", "activity:read"]


def test_edit_name_description_expiry_and_refusals(house: Household, db: Database) -> None:
    first = house.create().json()["agent_token"]["id"]
    second = house.create(name="other").json()["agent_token"]["id"]
    assert _codes(_patch(house, second, {"name": "malcador"})) == {"name_taken"}
    assert _codes(_patch(house, second, {"name": "Bad Name"})) == {"invalid_name"}
    assert _codes(_patch(house, second, {"name": None})) == {"invalid_name"}
    assert _codes(_patch(house, second, {"person_grants": None})) == {"grants_required"}
    assert _codes(_patch(house, second, {})) == {"nothing_to_do"}
    past = {"expires_at": "2020-01-01T00:00:00Z"}
    assert _codes(_patch(house, second, past)) == {"expires_at_in_past"}
    r = _patch(house, second, {"description": "x"}, headers={"If-Match": '"1"'})
    assert _codes(r) == {"precondition_not_supported"}
    assert _patch(house, second, {"bogus": 1}).status_code == 422

    r = _patch(
        house,
        second,
        {"name": "renamed", "description": None, "expires_at": "2099-01-01T00:00:00Z"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["name"] == "renamed" and body["description"] is None
    assert body["expires_at"].startswith("2099-01-01")
    # a revoked token's name is free again; a revoked token cannot be edited
    assert house.post(f"{TOKENS}/{first}/revoke").status_code == 200
    r = _patch(house, first, {"description": "late"})
    assert _codes(r) == {"token_revoked"} and _error(r)["details"]["reason"] == "token_revoked"
    assert _patch(house, second, {"name": "malcador"}).status_code == 200

    dry = _patch(house, second, {"name": "dry"}, params={"dry_run": "true"})
    assert dry.status_code == 200 and dry.json()["dry_run"] is True
    assert scalar(db, "SELECT name FROM agent_tokens WHERE id = :i", i=second) == "malcador"
    missing = _patch(house, "00000000-0000-4000-8000-000000000000", {"name": "x"})
    assert missing.status_code == 404


def test_edit_with_a_disabled_sponsor(house: Household, db: Database) -> None:
    token_id = house.create().json()["agent_token"]["id"]
    execute(db, "UPDATE users SET is_active = 0 WHERE id = :u", u=house.ben)
    assert _codes(_patch(house, token_id, {"scopes": ["catalog:read"]})) == {"sponsor_inactive"}
    assert _patch(house, token_id, {"description": "paused"}).status_code == 200


# --------------------------------------------------------------------------- rotate


def test_rotate_kills_the_old_secret_and_shows_the_new_one_once(
    house: Household, anon: TestClient, db: Database
) -> None:
    created = house.create().json()
    old, token_id = created["token"], created["agent_token"]["id"]
    assert anon.get(ME, headers=bearer(old)).status_code == 200
    assert scalar(db, "SELECT last_used_at FROM agent_tokens") is not None
    assert scalar(db, "SELECT rotated_at FROM agent_tokens") is None

    r = house.post(f"{TOKENS}/{token_id}/rotate")
    assert r.status_code == 200, r.text
    body = r.json()
    new = body["token"]
    assert TOKEN_RE.fullmatch(new) and new != old
    view = body["agent_token"]
    assert view["id"] == token_id and view["public_id"] == new[4:16] != old[4:16]
    assert view["last_used_at"] is None and view["status"] == "ACTIVE"
    assert scalar(db, "SELECT rotated_at FROM agent_tokens") is not None  # DB-006

    gone = anon.get(ME, headers=bearer(old))
    assert gone.status_code == 401 and _error(gone)["details"] == {"reason": "invalid"}
    assert anon.get(ME, headers=bearer(new)).json()["actor"]["label"] == "agent:malcador"

    (row,) = audit_rows(db, "agent_token.rotated")
    assert row["before"] == {"public_id": old[4:16]} and row["after"] == {"public_id": new[4:16]}
    tables = ["agent_tokens", "audit_events", "idempotency_records"]
    stored = all_text(db, tables)
    assert old[17:] not in stored and new[17:] not in stored


def test_rotate_dry_run_idempotency_key_and_revoked(house: Household, anon: TestClient) -> None:
    created = house.create().json()
    token, token_id = created["token"], created["agent_token"]["id"]
    dry = house.post(f"{TOKENS}/{token_id}/rotate", params={"dry_run": "true"})
    assert dry.status_code == 200 and dry.json()["token"] is None and dry.json()["dry_run"]
    assert anon.get(ME, headers=bearer(token)).status_code == 200  # nothing changed
    keyed = house.post(f"{TOKENS}/{token_id}/rotate", headers={"Idempotency-Key": "k-1"})
    assert keyed.status_code == 422
    assert "idempotency_not_supported" in json.dumps(keyed.json())
    assert house.post(f"{TOKENS}/{token_id}/revoke").status_code == 200
    assert _codes(house.post(f"{TOKENS}/{token_id}/rotate")) == {"token_revoked"}
    missing = house.post(f"{TOKENS}/00000000-0000-4000-8000-000000000000/rotate")
    assert missing.status_code == 404


# --------------------------------------------------------------------------- revoke / read-only


def test_revoked_token_fails_immediately_and_read_token_cannot_write(
    house: Household, anon: TestClient
) -> None:
    created = house.create(scopes=["catalog:read"], person_grants=[], default_person_id=None)
    token, token_id = created.json()["token"], created.json()["agent_token"]["id"]
    assert anon.get("/api/v1/search", headers=bearer(token)).status_code == 200
    work = {"type": "BOOK", "title": "Agent wrote this", "metadata_state": "PROVISIONAL"}
    write = anon.post("/api/v1/works", json=work, headers=bearer(token))
    assert write.status_code == 403 and _error(write)["code"] == "INSUFFICIENT_SCOPE"
    for method, path in (
        ("PATCH", f"{TOKENS}/{token_id}"),
        ("POST", f"{TOKENS}/{token_id}/rotate"),
        ("GET", f"{TOKENS}/{token_id}/snippets"),
        ("GET", f"{TOKENS}/{token_id}/audit-events"),
    ):
        r = anon.request(method, path, json={"name": "x"}, headers=bearer(token))
        assert r.status_code == 403, (method, path)
    assert house.post(f"{TOKENS}/{token_id}/revoke").status_code == 200
    r = anon.get("/api/v1/search", headers=bearer(token))
    assert r.status_code == 401 and _error(r)["details"] == {"reason": "revoked"}


# --------------------------------------------------------------------------- audit


@pytest.mark.usefixtures("no_review")  # the agent writes Works directly (M6 review: elsewhere)
def test_audit_events_list_what_the_token_did_and_what_was_done_to_it(
    house: Household, anon: TestClient
) -> None:
    created = house.create(scopes=["catalog:read", "catalog:write"]).json()
    token, token_id = created["token"], created["agent_token"]["id"]
    other = house.create(name="other", scopes=["catalog:write"]).json()
    work = {"type": "BOOK", "title": "Agent wrote this", "metadata_state": "PROVISIONAL"}
    assert anon.post("/api/v1/works", json=work, headers=bearer(token)).status_code == 201
    assert anon.post("/api/v1/works", json=work, headers=bearer(other["token"])).status_code
    assert _patch(house, token_id, {"description": "changed"}).status_code == 200

    r = house.client.get(f"{TOKENS}/{token_id}/audit-events")
    assert r.status_code == 200, r.text
    page = r.json()
    actions = [(e["relation"], e["action"]) for e in page["items"]]
    assert actions == [
        ("about_token", "agent_token.updated"),
        ("by_token", "work.created"),
        ("about_token", "agent_token.created"),
    ]
    assert page["total"] == 3 and page["limit"] == 50 and page["offset"] == 0
    by_token = page["items"][1]
    assert by_token["actor"] == {"kind": "agent", "id": token_id, "label": "agent:malcador"}
    assert by_token["sponsor_user_id"] == house.ben and by_token["entity_type"] == "work"
    assert page["items"][0]["actor"]["label"] == "user:ada"
    paged = house.client.get(f"{TOKENS}/{token_id}/audit-events", params={"limit": 1, "offset": 1})
    assert [e["action"] for e in paged.json()["items"]] == ["work.created"]
    assert house.client.get(f"{TOKENS}/{token_id}/audit-events?limit=0").status_code == 422
    unknown = house.client.get(f"{TOKENS}/00000000-0000-4000-8000-000000000000/audit-events")
    assert unknown.status_code == 404


def test_audit_and_snippets_are_admin_only(house: Household, app: Any) -> None:
    token_id = house.create().json()["agent_token"]["id"]
    with TestClient(app, base_url=LOCAL) as ben:
        assert login(ben, "ben").status_code == 200
        for path in (f"{TOKENS}/{token_id}/audit-events", f"{TOKENS}/{token_id}/snippets"):
            r = ben.get(path)  # the sponsor, but not an admin
            assert r.status_code == 403 and _error(r)["code"] == "INSUFFICIENT_SCOPE", path
    with TestClient(app, base_url=LOCAL) as nobody:
        assert nobody.get(f"{TOKENS}/{token_id}/audit-events").status_code == 401


# --------------------------------------------------------------------------- snippets


def _v04_block() -> str:
    pending = (ROOT / "docs/verification-pending.md").read_text(encoding="utf-8")
    recipe = pending.split("## V-04 recipe")[1].split("\n## ")[0]
    blocks = re.findall(r"```yaml\n(.*?)```", recipe, re.DOTALL)
    # The recipe has an HTTP entry and (since the stdio bridge, M6-02) a stdio variant.
    (block,) = [b for b in blocks if b.startswith("mcp_servers:") and "url:" in b]
    return block


HERMES_HTTP = """\
mcp_servers:
  accession:
    url: "http://127.0.0.1:8765/mcp"
    headers: { Authorization: "Bearer ${ACCESSION_TOKEN}" }
    tools:
      include: [%s]
"""
HERMES_STDIO = """\
mcp_servers:
  accession:
    command: "/path/to/accessionctl"
    args: ["mcp"]   # or ["mcp", "--token-file", "/path/to/accession-token"]
    env: { ACCESSION_URL: "http://127.0.0.1:8765", ACCESSION_TOKEN: "${ACCESSION_TOKEN}" }
    tools:
      include: [%s]
"""


def _values(block: str) -> dict[str, str]:
    """The url, Authorization header and allowlist of a Hermes HTTP entry, in either YAML style."""
    found = {
        "url": re.search(r'url: "([^"]+)"', block),
        "authorization": re.search(r'Authorization: "([^"]+)"', block),
        "include": re.search(r"include: \[([^\]]*)\]", block),
    }
    assert all(found.values()), block
    return {k: m.group(1) for k, m in found.items() if m is not None}


def test_hermes_snippets_have_the_reference_shapes_and_the_v04_values() -> None:
    v04_tools = tools_for_scopes(["catalog:read"])  # the V-04 recipe's read-only token
    by_kind = {s["kind"]: s for s in build_snippets("http://127.0.0.1:8765", v04_tools)}
    include = ", ".join(v04_tools)
    assert by_kind["hermes_http"]["text"] == HERMES_HTTP % include
    assert by_kind["hermes_stdio"]["text"] == HERMES_STDIO % include
    # Same values as the V-04 recipe (block-style headers there; equivalent YAML).
    assert _values(by_kind["hermes_http"]["text"]) == _values(_v04_block())


def test_snippet_allowlist_is_the_tools_the_token_scopes_can_use(house: Household) -> None:
    """``tools.include`` names only the tools the token may call (no write tool for a reader)."""
    cases = {
        ("catalog:read",): {"catalog_search", "catalog_resolve_barcode"},
        ("catalog:read", "proposals:write"): {"catalog_propose_change", "catalog_get_proposal"},
        ("catalog:read", "catalog:write", "activity:read", "activity:write"): {
            "catalog_add_holding",
            "catalog_record_reading",
            "catalog_query_activity",
        },
    }
    for scopes, present in cases.items():
        created = house.create(name=f"agent-{len(scopes)}", scopes=list(scopes))
        token_id = created.json()["agent_token"]["id"]
        body = house.client.get(f"{TOKENS}/{token_id}/snippets").json()
        assert body["tools"] == tools_for_scopes(scopes), scopes
        assert present <= set(body["tools"]) and set(body["tools"]) <= set(TOOL_NAMES)
        include = _values(body["snippets"][0]["text"])["include"]
        assert include == ", ".join(body["tools"])
    reader = tools_for_scopes(["catalog:read"])
    writes = ("add", "update", "create", "record", "propose", "proposal")
    assert not [t for t in reader if any(w in t for w in writes)], reader
    assert "catalog_query_activity" not in reader


def test_empty_allowlist_omits_the_tools_block() -> None:
    for kind in ("hermes_http", "hermes_stdio"):
        (snippet,) = [s for s in build_snippets("http://x", []) if s["kind"] == kind]
        assert "include" not in snippet["text"]
        assert not [ln for ln in snippet["text"].splitlines() if ln.strip().startswith("tools:")]
        comment = [ln.strip() for ln in snippet["text"].splitlines() if ln.strip().startswith("#")]
        assert " ".join(c.removeprefix("# ") for c in comment) == (
            "This token can use no MCP tool (its effective scopes cover none), so there is "
            "no tools: block; grant this token a catalog or activity scope to use it."
        )


def test_snippet_allowlist_uses_effective_scopes(house: Household) -> None:
    """A scope the sponsor's role lacks is not offered; a revoked token falls back to stated.

    R2-05: the sponsor (ben, an editor) is demoted to viewer through the admin API after the
    token is issued with write scopes, so stated and effective scopes really differ."""
    stated = ["catalog:read", "catalog:write", "proposals:write", "activity:read"]
    created = house.create(name="eff", scopes=stated)
    token_id = created.json()["agent_token"]["id"]
    before = house.client.get(f"{TOKENS}/{token_id}/snippets").json()["tools"]
    catalog_writes = {"catalog_add_holding", "catalog_propose_change"}
    reads = {"catalog_search", "catalog_resolve_barcode", "catalog_query_activity"}
    assert catalog_writes | reads <= set(before)

    demote = house.client.patch(
        f"/api/v1/users/{house.ben}", json={"role": "viewer"}, headers=csrf_headers(house.csrf)
    )
    assert demote.status_code == 200, demote.text
    view = house.client.get(f"{TOKENS}/{token_id}").json()
    assert set(view["scopes"]) == set(stated)
    assert set(view["effective_scopes"]) == {"catalog:read", "activity:read"}
    body = house.client.get(f"{TOKENS}/{token_id}/snippets").json()
    assert body["tools"] == tools_for_scopes(view["effective_scopes"])
    assert not catalog_writes & set(body["tools"]) and reads <= set(body["tools"])
    include = _values(body["snippets"][0]["text"])["include"]
    assert include == ", ".join(body["tools"])
    assert house.post(f"{TOKENS}/{token_id}/revoke").status_code == 200
    gone = house.client.get(f"{TOKENS}/{token_id}").json()
    assert gone["effective_scopes"] == []
    after = house.client.get(f"{TOKENS}/{token_id}/snippets").json()
    assert after["tools"] == tools_for_scopes(gone["scopes"]) and after["tools"]


def test_snippets_reference_the_env_var_never_the_token(
    house: Household, anon: TestClient, db: Database
) -> None:
    created = house.create().json()
    token, token_id = created["token"], created["agent_token"]["id"]
    r = house.client.get(f"{TOKENS}/{token_id}/snippets")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["base_url"] == LOCAL and body["base_url_configured"] is False
    assert body["mcp_url"] == f"{LOCAL}/mcp" and body["mcp_enabled"] is False
    assert body["tools"] == tools_for_scopes(created["agent_token"]["scopes"])
    assert (body["token_env_var"], body["url_env_var"]) == ("ACCESSION_TOKEN", "ACCESSION_URL")
    kinds = [s["kind"] for s in body["snippets"]]
    assert kinds == [
        "hermes_http",
        "hermes_stdio",
        "mcp_json_http",
        "mcp_json_stdio",
        "accessionctl_env",
    ]
    text = json.dumps(body)
    assert token not in text and token[17:] not in text and not TOKEN_RE.search(text)
    for s in body["snippets"]:
        if s["kind"] != "accessionctl_env":
            assert "${ACCESSION_TOKEN}" in s["text"], s["kind"]
    by_kind = {s["kind"]: s for s in body["snippets"]}
    http = json.loads(by_kind["mcp_json_http"]["text"])["mcpServers"]["accession"]
    assert http == {
        "type": "http",
        "url": f"{LOCAL}/mcp",
        "headers": {"Authorization": "Bearer ${ACCESSION_TOKEN}"},
    }
    stdio = json.loads(by_kind["mcp_json_stdio"]["text"])["mcpServers"]["accession"]
    assert stdio == {
        "command": "/path/to/accessionctl",
        "args": ["mcp"],
        "env": {"ACCESSION_URL": LOCAL, "ACCESSION_TOKEN": "${ACCESSION_TOKEN}"},
    }
    assert f'ACCESSION_URL: "{LOCAL}"' in by_kind["hermes_stdio"]["text"]
    env = dict(
        line.split("=", 1)
        for line in by_kind["accessionctl_env"]["text"].splitlines()
        if line and not line.startswith("#")
    )
    assert env == {"ACCESSION_URL": LOCAL, "ACCESSION_TOKEN": "paste-the-token-shown-once"}

    # A configured base URL wins over the request's origin.
    with db.write() as s:
        store_setting(
            s, "base_url", "https://catalog.example.lan", actor_label="test", now="2026-11-08"
        )
    configured = house.client.get(f"{TOKENS}/{token_id}/snippets").json()
    assert configured["base_url"] == "https://catalog.example.lan"
    assert configured["base_url_configured"] is True
    assert "https://catalog.example.lan/mcp" in configured["snippets"][0]["text"]
    unknown = house.client.get(f"{TOKENS}/00000000-0000-4000-8000-000000000000/snippets")
    assert unknown.status_code == 404


def test_pasted_http_snippet_connects_with_only_the_env_var_filled_in(
    house: Household, anon: TestClient, db: Database
) -> None:
    """The generic JSON entry, with ``${ACCESSION_TOKEN}`` resolved as a client would, reaches
    ``/mcp`` and initializes; after a revoke the same config gets ``401``."""
    with db.write() as s:
        store_setting(s, "mcp_enabled", True, actor_label="test", now="2026-11-08")
    created = house.create(scopes=["catalog:read"]).json()
    token, token_id = created["token"], created["agent_token"]["id"]
    snippets = house.client.get(f"{TOKENS}/{token_id}/snippets").json()["snippets"]
    entry = json.loads(snippets[2]["text"])["mcpServers"]["accession"]
    headers = {k: v.replace("${ACCESSION_TOKEN}", token) for k, v in entry["headers"].items()}
    r = anon.post(entry["url"], json=INIT, headers={**ACCEPT, **headers})
    assert r.status_code == 200, r.text
    assert r.json()["result"]["serverInfo"]["name"]
    assert house.post(f"{TOKENS}/{token_id}/revoke").status_code == 200
    r = anon.post(entry["url"], json=INIT, headers={**ACCEPT, **headers})
    assert r.status_code == 401 and _error(r)["details"] == {"reason": "revoked"}
