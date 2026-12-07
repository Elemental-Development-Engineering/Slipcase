"""The M5 contract (api-contract §7 rows, §12; domain-model §4.5) agrees with the schemas, the
route index, the domain rules and the served app.

Every ``example:`` block is checked against its model by ``test_m2_contract`` (exact keys,
recursively). This module checks the M5 index against the §7 route table and the §12 headings,
that every M5 route is served and in OpenAPI, and that the documented state machine, decisions
and error codes are the ones the code uses.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from accession.domain.activity import TRANSITIONS, states_for
from accession.errors import ErrorCode
from accession.main import create_app
from accession.mcp import TOOL_NAMES
from accession.schemas.activity import ACTIVITY_SORTS, ActivityQuery, PersonActivityQuery
from accession.schemas.registry import M5_ROUTES, SERVED_ROUTES, route
from tests.contract.test_m2_contract import _examples_of, _route_table, _text
from tests.factory import make_settings

API = "/api/v1"
ROOT = Path(__file__).resolve().parents[3]


def _section(number: str) -> str:
    text = _text()
    start = text.index(f"### {number} ")
    end = text.find("\n### ", start + 1)
    return text[start : end if end != -1 else len(text)]


def test_m5_examples_are_present() -> None:
    for name in (
        "PersonPage",
        "PersonCreate",
        "PersonResponse",
        "PersonPatch",
        "UserView",
        "UserCreate",
        "UserPatch",
        "PersonAccessPut",
        "PasswordChange",
        "ActivitySession",
        "ActivitySessionCreate",
        "ActivitySessionCreateResponse",
        "ActivitySessionPatch",
        "ActivitySessionPage",
        "PersonActivityPage",
    ):
        assert _examples_of(name), name


def test_m5_route_rows_are_indexed_and_vice_versa() -> None:
    table = _route_table()
    m5_rows = {key for key, ms in table.items() if ms == "M5"}
    indexed = {(r.method, r.path) for r in M5_ROUTES}
    assert m5_rows == indexed
    assert len(indexed) == len(M5_ROUTES)


def test_m5_index_entries() -> None:
    headings = set(re.findall(r"^### (12\.\d+) ", _text(), re.MULTILINE))
    assert headings >= {"12.1", "12.2", "12.3", "12.4", "12.5"}
    for entry in M5_ROUTES:
        assert entry.section in headings, entry.operation
        assert not entry.new_in_m2, entry.operation
        if entry.method == "GET":
            assert not (entry.idempotent or entry.dry_run or entry.request), entry.operation
    # A20: password-bearing requests take no Idempotency-Key
    assert not route("POST", f"{API}/users").idempotent
    assert route("POST", f"{API}/users").dry_run
    password = route("POST", f"{API}/auth/password")
    assert not (password.idempotent or password.dry_run) and password.status == 204
    # A19: people and users have no revision
    for path in (f"{API}/people/{{id}}", f"{API}/users/{{id}}"):
        assert route("PATCH", path).precondition == "rejected"
    assert route("PATCH", f"{API}/activity-sessions/{{id}}").precondition == "required"
    assert route("GET", f"{API}/activity-sessions/{{id}}").etag
    for method, path in (("GET", "/activity-sessions"), ("GET", "/people/{id}/activity")):
        assert route(method, f"{API}{path}").scope == "activity:read"
    for method, path in (("POST", "/activity-sessions"), ("PATCH", "/activity-sessions/{id}")):
        assert route(method, f"{API}{path}").scope == "activity:write"
    assert route("GET", f"{API}/people").scope == "catalog:read"
    admin = {(r.method, r.path) for r in M5_ROUTES if r.scope == "admin"}
    assert admin == {
        ("POST", f"{API}/people"),
        ("PATCH", f"{API}/people/{{id}}"),
        ("GET", f"{API}/users"),
        ("POST", f"{API}/users"),
        ("GET", f"{API}/users/{{id}}"),
        ("PATCH", f"{API}/users/{{id}}"),
        ("PUT", f"{API}/users/{{id}}/person-access"),
    }


def test_m5_routes_are_served_and_in_openapi(tmp_path: Any) -> None:
    schema = create_app(make_settings(tmp_path), web_dir=tmp_path / "web").openapi()
    paths = schema["paths"]
    for entry in M5_ROUTES:
        assert entry in SERVED_ROUTES
        operation = paths[entry.path][entry.method.lower()]
        assert str(entry.status) in operation["responses"], entry.operation
    listing = {p["name"] for p in paths[f"{API}/activity-sessions"]["get"]["parameters"]}
    assert listing == set(ActivityQuery.model_fields)
    person = {p["name"] for p in paths[f"{API}/people/{{id}}/activity"]["get"]["parameters"]}
    assert person == {"id", *PersonActivityQuery.model_fields}
    detail = schema["components"]["schemas"]["WorkDetail"]["properties"]["activity"]
    assert {"type": "null"} in detail["anyOf"]


def test_documented_state_machine_is_the_code() -> None:
    model = (ROOT / "docs" / "domain-model.md").read_text(encoding="utf-8")
    start = model.index("**Activity state machine (INV-32).**")
    table = model[start : model.index("Open states are", start)]
    documented: dict[str, dict[str, set[str]]] = {"READ": {}, "WATCH": {}}
    for line in table.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) != 4 or not cells[0].startswith("`"):
            continue
        for kind, (sources, targets) in (("READ", cells[0:2]), ("WATCH", cells[2:4])):
            for source in re.findall(r"`([A-Z_]+)`", sources):
                documented[kind][source] = set(re.findall(r"`([A-Z_]+)`", targets))
    for kind in ("READ", "WATCH"):
        assert set(documented[kind]) == set(states_for(kind)), kind
        for state, targets in documented[kind].items():
            assert targets == set(TRANSITIONS[kind][state]), (kind, state)


def test_decisions_and_query_vocabulary() -> None:
    decisions = _section("12.1")
    numbers = re.findall(r"^\| (A\d+) \|", decisions, re.MULTILINE)
    assert numbers == [f"A{i}" for i in range(1, len(numbers) + 1)]
    assert len(numbers) >= 23
    lists = _section("12.5")
    for sort in ACTIVITY_SORTS:
        assert f"`{sort}`" in lists, sort
    for name in ActivityQuery.model_fields:
        assert f"`{name}`" in lists, name
    assert "`catalog_query_activity`" in lists and "catalog_query_activity" in TOOL_NAMES


def test_m5_error_code_is_in_the_error_table() -> None:
    errors = _text()[_text().index("## 3. Errors") : _text().index("### 3.1 Warnings")]
    assert f"`{ErrorCode.ACTIVE_SESSION_EXISTS.value}`" in errors
