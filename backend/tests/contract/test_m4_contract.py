"""The M4 contract (api-contract §7 rows, §11) agrees with the schemas, the route index and the
services.

Every ``example:`` block is checked against its model by ``test_m2_contract`` (exact keys,
recursively). This module checks the M4 index against the §7 route table and the §11 headings,
that every M4 route (the wave-2 image routes included) is served and in OpenAPI, and that the
documented rules (suggestible and tracked fields, limits, error codes) are the ones the code uses.
"""

from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path
from typing import Any

from accession.domain.clock import new_id
from accession.errors import ErrorCode
from accession.main import create_app
from accession.providers.base import SUGGESTIBLE_FIELDS
from accession.schemas.images import (
    IMAGE_MAX_BYTES,
    IMAGE_MAX_PER_OWNER,
    VARIANT_SIZES,
    ImageUploadFields,
)
from accession.schemas.metadata import CandidateAcceptRequest
from accession.schemas.registry import M4_IMAGE_ROUTES, M4_ROUTES, SERVED_ROUTES, route
from accession.services.catalog.candidates import CANDIDATE_TTL, COMMIT_ONLY_FIELDS
from accession.services.catalog.provenance import (
    RELEASE_TRACKED,
    WORK_TRACKED,
    manual_entries,
    provider_entry,
)
from accession.services.metadata import SEARCH_TIMEOUT
from tests.contract.test_m2_contract import _examples_of, _route_table, _text
from tests.factory import agent_actor, make_settings, user_actor

API = "/api/v1"


def _only(name: str) -> Any:
    (example,) = _examples_of(name)
    return example


def _section(number: str) -> str:
    text = _text()
    start = text.index(f"### {number} ")
    end = text.find("\n### ", start + 1)
    return text[start : end if end != -1 else len(text)]


def test_m4_examples_are_present() -> None:
    for name in (
        "MetadataCandidateView",
        "MetadataCandidatePage",
        "MetadataCandidateDetail",
        "MetadataSearchRequest",
        "MetadataSearchResponse",
        "CandidateAcceptRequest",
        "CandidateAcceptResponse",
        "CandidateDeclineResponse",
        "EnrichRequest",
        "EnrichResponse",
        "JobView",
        "JobPage",
        "ImageUploadFields",
        "ImageResponse",
        "ImageView",
        "ImagePatch",
        "ImageDeleteResponse",
    ):
        assert _examples_of(name), name


def test_m4_route_rows_are_indexed_and_vice_versa() -> None:
    table = _route_table()
    m4_rows = {key for key, ms in table.items() if ms == "M4"}
    indexed = {(r.method, r.path) for r in (*M4_ROUTES, *M4_IMAGE_ROUTES)}
    assert m4_rows == indexed
    assert len(indexed) == len(M4_ROUTES) + len(M4_IMAGE_ROUTES)


def test_m4_index_entries() -> None:
    headings = set(re.findall(r"^### (11\.\d+) ", _text(), re.MULTILINE))
    assert headings >= {"11.1", "11.2", "11.3", "11.4", "11.5", "11.6"}
    for entry in (*M4_ROUTES, *M4_IMAGE_ROUTES):
        assert entry.section in headings, entry.operation
        assert not entry.new_in_m2, entry.operation
        if entry.method == "GET":
            assert not (entry.idempotent or entry.dry_run or entry.request), entry.operation
    search = route("POST", f"{API}/metadata/search")
    assert search.scope == "catalog:read" and not (search.idempotent or search.dry_run)
    for path in (
        f"{API}/metadata/candidates/{{id}}/accept",
        f"{API}/metadata/candidates/{{id}}/decline",
        f"{API}/works/{{id}}/enrich",
    ):
        entry = route("POST", path)
        assert entry.scope == "catalog:write" and entry.idempotent and entry.dry_run, path
    assert route("POST", f"{API}/metadata/candidates/{{id}}/accept").precondition == "required"
    assert route("POST", f"{API}/works/{{id}}/enrich").status == 202
    assert route("GET", f"{API}/jobs/{{id}}").scope == "initiator_or_admin"
    assert route("GET", f"{API}/jobs").scope == "admin"
    upload = route("POST", f"{API}/images")
    assert upload.scope == "images:write" and upload.status == 201
    assert upload.media_type == "multipart/form-data"
    assert route("GET", f"{API}/images/{{id}}/variant/{{size}}").media_type == "image/webp"


def test_m4_routes_including_images_are_served_and_in_openapi(tmp_path: Any) -> None:
    schema = create_app(make_settings(tmp_path), web_dir=tmp_path / "web").openapi()
    paths = schema["paths"]
    for entry in (*M4_ROUTES, *M4_IMAGE_ROUTES):
        assert entry in SERVED_ROUTES
        operation = paths[entry.path][entry.method.lower()]
        assert str(entry.status) in operation["responses"], entry.operation
    upload = paths[f"{API}/images"]["post"]["requestBody"]["content"]
    assert set(upload) == {"multipart/form-data"}
    form = upload["multipart/form-data"]["schema"]
    assert form["properties"]["file"] == {
        "type": "string",
        "format": "binary",
        "description": "The image (≤15 MB).",
    }
    assert set(form["properties"]) == {"file", *ImageUploadFields.model_fields}
    variant = paths[f"{API}/images/{{id}}/variant/{{size}}"]["get"]["responses"]["200"]
    assert set(variant["content"]) == {"image/webp"}
    for model in ("WorkDetail", "ReleaseDetail", "HoldingView"):
        images = schema["components"]["schemas"][model]["properties"]["images"]
        assert images == {"$ref": "#/components/schemas/ImagesSummary"}, model


# --------------------------------------------------------------------------- documented rules


def test_documented_suggestible_and_tracked_fields() -> None:
    candidates = _section("11.1")
    listed = set(re.findall(r"`((?:work|release)\.[a-z_]+)`", candidates.split("<!--")[0]))
    assert listed == set(SUGGESTIBLE_FIELDS)
    assert set(COMMIT_ONLY_FIELDS) <= set(SUGGESTIBLE_FIELDS)
    tracked = candidates[candidates.index("**Field provenance.**") :]
    work_part = tracked[tracked.index("Tracked: Work") : tracked.index("; Release")]
    release_part = tracked[tracked.index("; Release") : tracked.index("(identifiers")]
    assert set(re.findall(r"`([a-z_]+)`", work_part)) == set(WORK_TRACKED)
    assert set(re.findall(r"`([a-z_]+)`", release_part)) == set(RELEASE_TRACKED)


def test_documented_user_confirmed_rule() -> None:
    """§11.1 states the rule ``provenance`` applies: confirmed iff a person sent or accepted it."""
    rule = " ".join(_section("11.1").split())
    assert "`user_confirmed: true` for a person and `false` for an agent" in rule
    assert "the same rule for `user_confirmed`: `true` when a person accepted it" in rule
    assert "`false` when an agent did" in rule
    person = user_actor(new_id(), "ada")
    agent = agent_actor(new_id(), "ada")
    for actor, confirmed in ((person, True), (agent, False)):
        (manual,) = manual_entries(actor, "2026-11-07T15:00:00.000Z", ["title"]).values()
        assert manual["user_confirmed"] is confirmed
        accepted = provider_entry(
            actor=actor,
            now="2026-11-07T15:00:00.000Z",
            candidate_id=new_id(),
            provider="openlibrary",
            source_kind="PROVIDER",
            evidence=None,
            confidence=None,
        )
        assert accepted["source"] == "PROVIDER" and accepted["user_confirmed"] is confirmed


def test_domain_model_lists_the_tracked_work_fields() -> None:
    root = Path(__file__).resolve().parents[3]
    model = (root / "docs" / "domain-model.md").read_text(encoding="utf-8")
    (row,) = [
        line
        for line in model.splitlines()
        if line.startswith("| field_provenance |") and "Keys are" in line
    ]
    keys = row[row.index("Keys are") : row.index("NULL")]
    keys = keys[: keys.index("identifiers are not tracked")]
    assert set(re.findall(r"`([a-z_]+)`", keys)) == set(WORK_TRACKED)


def test_documented_limits() -> None:
    assert timedelta(days=30) == CANDIDATE_TTL
    assert "30 days after\n  staging" in _section("11.1")
    assert f"within an {SEARCH_TIMEOUT:g} s budget" in _section("11.2")
    images = _section("11.6")
    assert f"≤{IMAGE_MAX_BYTES // (1024 * 1024)} MB per file" in images
    assert f"more than {IMAGE_MAX_PER_OWNER}\nimages on one owner" in images
    assert VARIANT_SIZES == (320, 1200)
    assert "`size` is `320` or `1200`" in images


def test_m4_error_codes_are_in_the_error_table() -> None:
    errors = _text()[_text().index("## 3. Errors") : _text().index("### 3.1 Warnings")]
    for code in (ErrorCode.CANDIDATE_NOT_OPEN, ErrorCode.PROVIDER_UNAVAILABLE):
        assert f"`{code.value}` (M4)" in errors, code


# --------------------------------------------------------------------------- example semantics


def test_accept_request_examples_are_valid() -> None:
    examples = _examples_of("CandidateAcceptRequest")
    assert len(examples) == 2  # the plain accept, then one with edited_values (§11.3)
    for example in examples:
        request = CandidateAcceptRequest.model_validate(example)
        assert set(request.edited_values or {}) <= set(request.fields)
    assert CandidateAcceptRequest.model_validate(examples[1]).edited_values


def test_accept_example_is_consistent() -> None:
    # The first request example is the one the response example answers.
    request = CandidateAcceptRequest.model_validate(_examples_of("CandidateAcceptRequest")[0])
    response = _only("CandidateAcceptResponse")
    candidate = response["candidate"]
    assert candidate["status"] == "ACCEPTED"
    assert sorted(response["applied"] + response["unchanged"]) == sorted(request.fields)
    assert set(request.fields) <= set(candidate["suggested"])
    work = response["work"]
    assert work["id"] == candidate["matched_work_id"]
    assert work["revision"] == (request.expected_work_revision or 0) + 1
    for dotted in request.fields:
        name = dotted.split(".", 1)[1]
        assert work[name] == candidate["suggested"][dotted]["value"], dotted
        entry = work["field_provenance"][name]
        if dotted in response["applied"]:
            assert entry["source"] == "PROVIDER" and entry["candidate_id"] == candidate["id"]
            # A person's accept confirms the value; an agent's does not (provider_entry).
            assert entry["user_confirmed"] is entry["accepted_by"].startswith("user:")
        else:
            assert entry["source"] == "MANUAL_ENTRY"
    detail = _only("MetadataCandidateDetail")
    assert detail["id"] == candidate["id"]
    changes = {p["field"]: p["changes"] for p in detail["preview"]}
    assert {f for f, changed in changes.items() if changed} == set(response["applied"])
    assert [p["field"] for p in detail["preview"]] == sorted(detail["suggested"])


def test_enrich_and_job_examples_are_consistent() -> None:
    queued = _only("EnrichResponse")["job"]
    done = _only("JobView")
    assert queued["id"] == done["id"]
    for job in (queued, done, *_only("JobPage")["items"]):
        assert job["dedupe_key"] == f"work:{job['payload']['work_id']}"
        assert job["type"] == "METADATA_FETCH"
    assert queued["state"] == "PENDING" and queued["attempts"] == 0
    assert done["state"] == "SUCCEEDED" and done["result"]["work_id"] == done["payload"]["work_id"]
    staged = _only("MetadataCandidatePage")["items"][0]
    assert staged["job_id"] == done["id"] and staged["id"] in done["result"]["candidate_ids"]
    assert staged["matched_work_id"] == done["payload"]["work_id"]


def test_search_example_warning_shape() -> None:
    response = _only("MetadataSearchResponse")
    failed = {w["details"]["provider"] for w in response["warnings"]}
    assert failed < set(response["providers"])  # partial failure is still 200
    for warning in response["warnings"]:
        assert warning["code"] == "PROVIDER_UNAVAILABLE"
        assert warning["details"]["reason"] in (
            "provider_unavailable",
            "provider_rate_limited",
            "timeout",
            "provider_error",
        )
