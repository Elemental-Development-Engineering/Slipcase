"""The M3 intake contract (api-contract §7 rows, §9) agrees with the schemas, the route index and
the domain rules.

Every ``example:`` block is already checked against its model by ``test_m2_contract`` (exact
keys, recursively). This module checks the M3 index against the §7 route table and recomputes the
§9 examples with the same functions the routes use, so a documented classification, equivalent
form, warning or stored identifier cannot drift from the code.
"""

from __future__ import annotations

import re
from typing import Any

import pytest

from accession.domain.identifier_rules import LookupKey
from accession.errors import AppError
from accession.main import create_app
from accession.schemas.intake import (
    IntakeCommitRequest,
    IntakeCommitResponse,
    ResolveBatchRequest,
    ResolveBatchResponse,
    ResolveRequest,
    ResolveResult,
)
from accession.schemas.registry import (
    M2_ROUTES,
    M3_ROUTES,
    M4_IMAGE_ROUTES,
    M4_ROUTES,
    M5_ROUTES,
    M6_AGENT_TOKEN_ROUTES,
    M6_REVIEW_ROUTES,
    M7_ROUTES,
    M8_ROUTES,
    ROUTES,
    route,
)
from accession.services import intake
from tests.contract.test_m2_contract import _examples_of, _route_table, _text
from tests.factory import make_settings


def _only(name: str) -> Any:
    (example,) = _examples_of(name)
    return example


def test_m3_examples_are_present() -> None:
    for name in (
        "ResolveRequest",
        "ResolveResult",
        "ResolveBatchRequest",
        "ResolveBatchResponse",
        "IntakeCommitRequest",
        "IntakeCommitResponse",
    ):
        assert _examples_of(name), name


def test_m3_route_rows_are_indexed_and_vice_versa() -> None:
    table = _route_table()
    m3_rows = {key for key, ms in table.items() if ms.startswith("M3")}
    assert m3_rows == {(r.method, r.path) for r in M3_ROUTES}
    assert set(ROUTES) == (
        set(M2_ROUTES)
        | set(M3_ROUTES)
        | set(M4_ROUTES)
        | set(M4_IMAGE_ROUTES)
        | set(M5_ROUTES)
        | set(M6_REVIEW_ROUTES)
        | set(M6_AGENT_TOKEN_ROUTES)
        | set(M7_ROUTES)
        | set(M8_ROUTES)
    )


def test_m3_index_entries() -> None:
    headings = set(re.findall(r"^### (9\.\d+) ", _text(), re.MULTILINE))
    for entry in M3_ROUTES:
        assert entry.section in headings, entry.operation
    resolve = route("POST", "/api/v1/intake/resolve")
    batch = route("POST", "/api/v1/intake/resolve-batch")
    commit = route("POST", "/api/v1/intake/commit")
    for read in (resolve, batch):
        assert read.scope == "catalog:read"
        assert not (read.idempotent or read.dry_run)
        assert read.status == 200
    assert (resolve.request, resolve.response) == (ResolveRequest, ResolveResult)
    assert (batch.request, batch.response) == (ResolveBatchRequest, ResolveBatchResponse)
    assert commit.scope == "catalog:write"
    assert commit.idempotent and commit.dry_run and commit.status == 201
    assert (commit.request, commit.response) == (IntakeCommitRequest, IntakeCommitResponse)


def test_openapi_has_the_intake_routes(tmp_path: Any) -> None:
    schema = create_app(make_settings(tmp_path), web_dir=tmp_path / "web").openapi()
    for entry in M3_ROUTES:
        operation = schema["paths"][entry.path]["post"]
        assert str(entry.status) in operation["responses"], entry.operation


# --------------------------------------------------------------------------- example semantics


def _classify(request: dict[str, Any]) -> tuple[Any, LookupKey]:
    classified = intake.classify_scan(
        request["raw_code"], request.get("symbology"), request.get("media_hint"), ("body",)
    )
    canonical = classified.canonical()
    assert canonical is not None
    key = LookupKey(
        match_key=classified.match_keys[0],
        scheme=canonical[0].value,
        normalized_value=canonical[1],
        classification=classified,
    )
    return classified, key


def _check_result(request: dict[str, Any], result: dict[str, Any]) -> None:
    classified, key = _classify(request)
    assert result["classification"]["input_scheme"] == classified.scheme.value
    assert result["classification"]["scheme"] == key.scheme
    assert result["classification"]["normalized_value"] == key.normalized_value
    assert result["normalized_identifiers"] == intake.normalized_forms(classified, key)
    assert [w["code"] for w in result["warnings"]] == list(classified.warnings)
    for match in result["matches"]:
        assert match["normalized_value"] == key.normalized_value
    releases = [m for m in result["matches"] if m["kind"] == "RELEASE"]
    owned = any(m["owned_holding_count"] for m in releases)
    expected = "OWNED" if owned else "KNOWN_RELEASE" if releases else "NONE"
    assert result["match_status"] == expected
    assert result["input"]["raw"] == request["raw_code"]


def test_resolve_example_is_what_the_resolver_computes() -> None:
    _check_result(_only("ResolveRequest"), _only("ResolveResult"))


def test_batch_example_matches_the_single_route() -> None:
    request = _only("ResolveBatchRequest")
    response = _only("ResolveBatchResponse")
    assert len(request["codes"]) == len(response["results"])
    first, second = response["results"]
    assert first == _only("ResolveResult")
    _check_result(request["codes"][0], first)
    code = request["codes"][1]
    with pytest.raises(AppError) as caught:
        intake.classify_scan(code["raw_code"], code.get("symbology"), None, ("body", "codes", 1))
    error = second["error"]
    assert (error["code"], error["message"], error["hint"]) == (
        caught.value.code,
        caught.value.message,
        caught.value.hint,
    )
    assert error["details"] == caught.value.details


def test_commit_example_identifier_is_what_the_scan_stores() -> None:
    request = IntakeCommitRequest.model_validate(_only("IntakeCommitRequest"))
    stored = _only("IntakeCommitResponse")["identifier"]
    _item, prepared = intake.scan_identifier(request.scan)
    for column, value in prepared.row().items():
        if column != "match_key":
            assert stored[column] == value, column
    assert stored["isbn_10"] == prepared.isbn_10
    warnings = [w["code"] for w in _only("IntakeCommitResponse")["warnings"]]
    assert warnings == [code for code, _ in prepared.warnings]
