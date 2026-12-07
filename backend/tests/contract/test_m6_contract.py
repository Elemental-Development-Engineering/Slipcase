"""The M6 review contract (api-contract §7 rows, §13) agrees with the schemas, the route index,
the review policy and the served app.

Every ``example:`` block is checked against its model by ``test_m2_contract`` (exact keys,
recursively). This module checks the M6 review index against the §7 route table and the §13
headings, that every route is served and in OpenAPI, that reviewable writes document the ``202``
fallback, and that the documented decisions, reasons, commands and error codes are the code's.
"""

from __future__ import annotations

import re
from typing import Any

from accession.domain.catalog_review import REVIEW_REASONS
from accession.errors import ErrorCode
from accession.main import create_app
from accession.schemas.proposals import (
    CHANGE_ENTITY_TYPES,
    PROPOSABLE_COMMANDS,
    ChangesQuery,
    ProposalQuery,
)
from accession.schemas.registry import (
    M6_REVIEW_ROUTES,
    REVIEWABLE_OPERATIONS,
    ROUTES,
    SERVED_ROUTES,
    route,
)
from accession.services.changes import CATALOG_ENTITIES
from tests.contract.test_m2_contract import _examples_of, _route_table, _text
from tests.factory import make_settings

API = "/api/v1"


def _section(number: str) -> str:
    text = _text()
    start = text.index(f"### {number} ")
    ends = [i for i in (text.find("\n### ", start + 1), text.find("\n## ", start + 1)) if i != -1]
    return text[start : min(ends, default=len(text))]


def test_m6_examples_are_present() -> None:
    for name in (
        "ProposalView",
        "ProposalPage",
        "ProposalFiled",
        "ProposalCreate",
        "ProposalApprove",
        "ProposalReject",
        "ChangePage",
    ):
        assert _examples_of(name), name


def test_m6_review_rows_are_indexed_and_vice_versa() -> None:
    table = _route_table()
    review_rows = {
        key
        for key, ms in table.items()
        if ms == "M6" and (key[1].startswith(f"{API}/proposals") or key[1] == f"{API}/changes")
    }
    assert review_rows == {(r.method, r.path) for r in M6_REVIEW_ROUTES}
    assert set(M6_REVIEW_ROUTES) <= set(ROUTES)


def test_m6_index_entries() -> None:
    headings = set(re.findall(r"^### (13\.\d+) ", _text(), re.MULTILINE))
    assert headings >= {"13.1", "13.2", "13.3", "13.4", "13.5", "13.6", "13.7"}
    for entry in M6_REVIEW_ROUTES:
        assert entry.section in headings, entry.operation
        if entry.method == "GET":
            assert not (entry.idempotent or entry.dry_run or entry.request), entry.operation
        else:
            assert entry.idempotent and entry.dry_run, entry.operation
    for action in ("approve", "reject", "withdraw"):
        assert route("POST", f"{API}/proposals/{{id}}/{action}").precondition == "optional"
    assert route("GET", f"{API}/proposals/{{id}}").etag
    assert route("POST", f"{API}/proposals").status == 201
    assert route("GET", f"{API}/changes").scope == "catalog:read"
    for operation in REVIEWABLE_OPERATIONS:
        method, path = operation.split(" ", 1)
        assert route(method, path).scope == "catalog:write", operation


def test_m6_routes_are_served_and_in_openapi(tmp_path: Any) -> None:
    schema = create_app(make_settings(tmp_path), web_dir=tmp_path / "web").openapi()
    paths = schema["paths"]
    for entry in M6_REVIEW_ROUTES:
        assert entry in SERVED_ROUTES
        operation = paths[entry.path][entry.method.lower()]
        assert str(entry.status) in operation["responses"], entry.operation
    listing = {p["name"] for p in paths[f"{API}/proposals"]["get"]["parameters"]}
    assert listing == set(ProposalQuery.model_fields)
    feed = {p["name"] for p in paths[f"{API}/changes"]["get"]["parameters"]}
    assert feed == set(ChangesQuery.model_fields)
    for operation in REVIEWABLE_OPERATIONS:
        method, path = operation.split(" ", 1)
        responses = paths[path][method.lower()]["responses"]
        ref = responses["202"]["content"]["application/json"]["schema"]["$ref"]
        assert ref.endswith("/ProposalFiled"), operation
    assert "202" not in paths[f"{API}/locations"]["post"]["responses"]


def test_decisions_reasons_and_commands() -> None:
    decisions = _section("13.1")
    numbers = re.findall(r"^\| (P\d+) \|", decisions, re.MULTILINE)
    assert numbers == [f"P{i}" for i in range(1, len(numbers) + 1)]
    assert len(numbers) >= 19
    for command in PROPOSABLE_COMMANDS:
        assert f"`{command}`" in decisions, command
        assert f"| `{command}` |" in _section("13.4"), command
    policy = _section("13.2")
    order = re.search(r"in this order: (.*?)\.\n", policy, re.DOTALL)
    assert order is not None
    documented = re.findall(r"`([A-Z_]+)`", order.group(1))
    assert documented == [r for r in REVIEW_REASONS if r != "BULK_OPERATION"]
    feed = _section("13.1")
    for entity in ("activity", "proposal", "user", "token", "settings", "app_setting"):
        assert entity in feed
    assert set(CATALOG_ENTITIES) < set(CHANGE_ENTITY_TYPES)


def test_m6_error_codes_are_in_the_error_table() -> None:
    errors = _text()[_text().index("## 3. Errors") : _text().index("### 3.1 Warnings")]
    for code in (
        ErrorCode.REVIEW_REQUIRED,
        ErrorCode.SELF_APPROVAL_FORBIDDEN,
        ErrorCode.PROPOSAL_NOT_PENDING,
        ErrorCode.PROPOSAL_SUBMITTER_INACTIVE,
        ErrorCode.REVISION_CONFLICT,
    ):
        assert f"`{code.value}`" in errors, code
