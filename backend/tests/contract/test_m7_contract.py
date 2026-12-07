"""The M7 AI-assisted intake contract (api-contract §7 rows, §14) agrees with the schemas, the
route index and the code's vocabularies.

Every ``example:`` block is checked against its model by ``test_m2_contract`` (exact keys,
recursively). This module checks the M7 index against the §7 route table and the §14 headings,
the numbered decisions, the documented error codes and the extraction vocabularies.
"""

from __future__ import annotations

import re
from typing import Any, get_args

from accession.domain.formats import BUILT_IN_CODES
from accession.errors import ErrorCode
from accession.main import create_app
from accession.schemas.ai import (
    AI_FORMAT_CODES,
    EXTRACTION_SCHEMA_VERSION,
    AiErrorCode,
    AiExtraction,
    EvidenceLocation,
)
from accession.schemas.registry import M7_ROUTES, ROUTES, SERVED_ROUTES, route
from tests.contract.test_m2_contract import _examples_of, _route_table, _text
from tests.contract.test_m6_contract import _section
from tests.factory import make_settings

API = "/api/v1"


def test_m7_examples_are_present() -> None:
    for name in (
        "AiStatusView",
        "AiAnalysisCreate",
        "AiAnalysisResponse",
        "AiAnalysisView",
        "AiExtraction",
        "AiSettingView",
        "AiFieldProvenance",
    ):
        assert _examples_of(name), name
    assert len(_examples_of("AiAnalysisCreate")) == 2  # image and text
    states = {e["state"] for e in _examples_of("AiAnalysisView")}
    assert states == {"SUCCEEDED", "FAILED"}


def test_m7_rows_are_indexed_and_vice_versa() -> None:
    table = _route_table()
    rows = {key for key, ms in table.items() if ms == "M7" and key[1].startswith(f"{API}/ai/")}
    assert rows == {(r.method, r.path) for r in M7_ROUTES}
    assert set(M7_ROUTES) <= set(ROUTES)


def test_m7_index_entries() -> None:
    headings = set(re.findall(r"^### (14\.\d+) ", _text(), re.MULTILINE))
    assert headings >= {"14.1", "14.2", "14.3", "14.4", "14.5", "14.6"}
    for entry in M7_ROUTES:
        assert entry.section in headings, entry.operation
    start = route("POST", f"{API}/ai/analyses")
    assert start.status == 202 and start.idempotent and start.dry_run
    assert start.scope == "catalog:write+person"
    assert route("GET", f"{API}/ai/analyses/{{id}}").scope == "initiator_or_admin"
    assert route("GET", f"{API}/ai/status").scope == "catalog:read"


def test_m7_routes_are_served_and_in_openapi(tmp_path: Any) -> None:
    schema = create_app(make_settings(tmp_path), web_dir=tmp_path / "web").openapi()
    paths = schema["paths"]
    for entry in M7_ROUTES:
        assert entry in SERVED_ROUTES, entry.operation
        operation = paths[entry.path][entry.method.lower()]
        assert str(entry.status) in operation["responses"], entry.operation
        assert operation["tags"] == ["ai"], entry.operation
    start = paths[f"{API}/ai/analyses"]["post"]
    ref = start["requestBody"]["content"]["application/json"]["schema"]["$ref"]
    assert ref.endswith("/AiAnalysisCreate")
    settings = schema["components"]["schemas"]["SettingsResponse"]
    assert "ai" in settings["required"]


def test_decisions_are_numbered_and_cover_the_brief() -> None:
    decisions = _section("14.1")
    numbers = re.findall(r"^\| (I\d+) \|", decisions, re.MULTILINE)
    assert numbers == [f"I{i}" for i in range(1, len(numbers) + 1)]
    assert len(numbers) >= 18
    for needle in (
        "AI_ALLOW_PRIVATE_ENDPOINT",
        "AI_PLAIN_HTTP_ENDPOINT",
        "HUMAN_REQUIRED",
        "send_to_ai",
        "max_attempts: 1",
        "AI_INFERRED",
        "ai_candidate_not_verifiable",
        "no DB-007",
        "169.254/16",
    ):
        assert needle in decisions, needle


def test_error_codes_are_documented() -> None:
    errors = _text()[_text().index("## 3. Errors") : _text().index("### 3.1 Warnings")]
    for code in (ErrorCode.HUMAN_REQUIRED, ErrorCode.AI_UNAVAILABLE):
        assert f"`{code.value}`" in errors, code
    failures = _section("14.4")
    for code in get_args(AiErrorCode):
        assert f"| `{code}` |" in failures, code


def test_extraction_vocabularies() -> None:
    assert AI_FORMAT_CODES == BUILT_IN_CODES
    contract = _section("14.5")
    assert EXTRACTION_SCHEMA_VERSION in contract
    for location in get_args(EvidenceLocation):
        assert f"`{location}`" in contract, location
    assert AiExtraction.model_config.get("extra") == "forbid"
    assert AiExtraction.model_config.get("strict") is True
