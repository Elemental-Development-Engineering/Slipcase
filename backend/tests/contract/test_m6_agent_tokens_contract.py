"""The M6-07 agent-token contract (api-contract §7 rows, §8.10 "M6 additions") agrees with the
route index and the served app. Examples are checked by ``test_m2_contract`` (exact keys)."""

from __future__ import annotations

import json
from typing import Any

from accession.main import create_app
from accession.mcp import tools_for_scopes
from accession.schemas.agent_tokens import AgentTokenAuditQuery
from accession.schemas.registry import M6_AGENT_TOKEN_ROUTES, SERVED_ROUTES, route
from accession.services.agent_snippets import build_snippets
from tests.contract.test_m2_contract import _examples_of, _route_table
from tests.factory import make_settings

API = "/api/v1"


def test_m6_agent_token_rows_are_indexed_and_vice_versa() -> None:
    rows = {
        key
        for key, ms in _route_table().items()
        if ms == "M6" and key[1].startswith(f"{API}/agent-tokens")
    }
    assert rows == {(r.method, r.path) for r in M6_AGENT_TOKEN_ROUTES}


def test_m6_agent_token_index_entries() -> None:
    for entry in M6_AGENT_TOKEN_ROUTES:
        assert entry.scope == "admin" and entry.section == "8.10", entry.operation
    patch = route("PATCH", f"{API}/agent-tokens/{{id}}")
    assert patch.idempotent and patch.dry_run and patch.precondition == "rejected"
    rotate = route("POST", f"{API}/agent-tokens/{{id}}/rotate")
    assert not rotate.idempotent and rotate.dry_run and rotate.request is None


def test_m6_agent_token_examples_are_present() -> None:
    for name in (
        "AgentTokenPatch",
        "AgentTokenUpdateResponse",
        "AgentTokenRotateResponse",
        "AgentTokenSnippets",
        "AgentTokenAuditPage",
    ):
        assert _examples_of(name), name


def test_snippet_example_is_what_the_code_builds() -> None:
    (example,) = _examples_of("AgentTokenSnippets")
    # The example token is the reference agent: catalog:read + proposals:write (§13.1 P4).
    assert example["tools"] == tools_for_scopes(["catalog:read", "proposals:write"])
    built = build_snippets(example["base_url"], example["tools"])
    assert [example["snippets"][0]] == built[:1]
    assert "acc_" not in json.dumps(built)


def test_m6_agent_token_routes_are_served_and_in_openapi(tmp_path: Any) -> None:
    schema = create_app(make_settings(tmp_path), web_dir=tmp_path / "web").openapi()
    paths = schema["paths"]
    for entry in M6_AGENT_TOKEN_ROUTES:
        assert entry in SERVED_ROUTES
        operation = paths[entry.path][entry.method.lower()]
        assert str(entry.status) in operation["responses"], entry.operation
    audit = paths[f"{API}/agent-tokens/{{id}}/audit-events"]["get"]["parameters"]
    assert {p["name"] for p in audit} == {"id", *AgentTokenAuditQuery.model_fields}
    # one path template per token resource (no {token_id} / {id} duplicates)
    assert not [p for p in paths if "{token_id}" in p]
