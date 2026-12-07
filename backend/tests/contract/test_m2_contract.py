"""The M2 contract document, the schemas and the route index agree (api-contract §8.11-§8.25).

Every JSON block in ``docs/api-contract.md`` preceded by ``<!-- example: Model -->`` is checked
against that model: request models must validate (they forbid unknown keys); response models
must carry exactly their documented keys, recursively, and validate. Selected examples are also
recomputed with the domain layer (identifier canonical forms, coverage labels), and
``M2_ROUTES`` is checked against the §7 route table.
"""

from __future__ import annotations

import json
import re
import types
from pathlib import Path
from typing import Any, Union, get_args, get_origin

import pytest
from pydantic import BaseModel

from accession.domain.coverage import (
    CoverageRow,
    content_coverage_label,
    release_coverage_label,
)
from accession.domain.identifier_rules import (
    IdentifierInput as DomainIdentifierInput,
)
from accession.domain.identifier_rules import (
    IdentifierRejected,
    lookup_key,
    prepare_identifier,
)
from accession.schemas import (
    activity,
    agent_tokens,
    ai,
    catalog,
    common,
    identifiers,
    images,
    intake,
    jobs,
    metadata,
    people,
    portability,
    proposals,
    reference,
    runtime,
    search,
)
from accession.schemas.common import WriteModel
from accession.schemas.registry import M2_ROUTES, route

CONTRACT = Path(__file__).resolve().parents[3] / "docs" / "api-contract.md"
DRY_RUN_ONLY = frozenset({"dry_run", "requires_review", "review"})
_EXAMPLE = re.compile(r"<!-- example: (\w+) -->\s*```json\n(.*?)```", re.DOTALL)
_MODULES = (
    ai,
    activity,
    people,
    proposals,
    catalog,
    identifiers,
    intake,
    metadata,
    jobs,
    images,
    reference,
    runtime,
    search,
    common,
    agent_tokens,
    portability,
)


def _text() -> str:
    return CONTRACT.read_text(encoding="utf-8")


def _model(name: str) -> type[BaseModel]:
    for module in _MODULES:
        found = getattr(module, name, None)
        if isinstance(found, type) and issubclass(found, BaseModel):
            return found
    raise AssertionError(f"example names unknown model {name!r}")


def _examples() -> list[tuple[str, Any]]:
    return [(name, json.loads(body)) for name, body in _EXAMPLE.findall(_text())]


def _examples_of(name: str) -> list[Any]:
    return [data for model, data in _examples() if model == name]


def _models(annotation: Any) -> list[type[BaseModel]]:
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return [annotation]
    if get_origin(annotation) in (list, Union, types.UnionType):
        return [m for arg in get_args(annotation) for m in _models(arg)]
    return []


def _keys_problem(model: type[BaseModel], data: dict[str, Any]) -> str | None:
    fields = set(model.model_fields)
    extra = set(data) - fields
    missing = fields - set(data) - DRY_RUN_ONLY
    if extra:
        return f"undocumented keys {sorted(extra)}"
    if missing:
        return f"missing keys {sorted(missing)}"
    return None


def assert_exact(model: type[BaseModel], data: Any, path: str) -> None:
    """Every key of ``data`` is a field of ``model`` and every field is present, recursively."""
    assert isinstance(data, dict), f"{path}: expected an object"
    problem = _keys_problem(model, data)
    assert problem is None, f"{path} ({model.__name__}): {problem}"
    for name, info in model.model_fields.items():
        value = data.get(name)
        candidates = _models(info.annotation)
        if value is None or not candidates:
            continue
        items = value if isinstance(value, list) else [value]
        for index, item in enumerate(items):
            where = f"{path}.{name}[{index}]" if isinstance(value, list) else f"{path}.{name}"
            fitting = [m for m in candidates if _keys_problem(m, item) is None]
            assert fitting, f"{where}: fits none of {[m.__name__ for m in candidates]}"
            assert_exact(fitting[0], item, where)


# --------------------------------------------------------------------------- examples


def test_examples_are_present() -> None:
    names = {name for name, _ in _examples()}
    assert len(_examples()) >= 25
    for required in (
        "WorkCreateRequest",
        "WorkDetail",
        "ReleaseCreateRequest",
        "ReleaseDetail",
        "HoldingView",
        "CatalogEntryRequest",
        "CatalogEntryResponse",
        "IdentifierAttachResponse",
        "IdentifierLookupResponse",
        "ReferenceData",
        "WorkPage",
    ):
        assert required in names


@pytest.mark.parametrize(
    ("name", "data"), _examples(), ids=[f"{i}-{n}" for i, (n, _) in enumerate(_examples())]
)
def test_example_matches_its_model(name: str, data: Any) -> None:
    model = _model(name)
    if issubclass(model, WriteModel):
        model.model_validate_json(json.dumps(data))
    else:
        assert_exact(model, data, "$")
        model.model_validate(data)


# --------------------------------------------------------------------------- semantics


def _prepare(body: dict[str, Any], owner: str = "RELEASE") -> Any:
    return prepare_identifier(
        DomainIdentifierInput(
            scheme=body["scheme"],
            value=body["value"],
            symbology=body.get("symbology"),
            source=body.get("source", "MANUAL_ENTRY"),
            source_detail=body.get("source_detail"),
            custom_label=body.get("custom_label"),
            evidence=body.get("evidence"),
            addon=body.get("addon"),
            accept_invalid=body.get("accept_invalid", False),
        ),
        owner,  # type: ignore[arg-type]
    )


def test_attach_example_is_what_the_rules_store() -> None:
    (request,) = _examples_of("IdentifierAttachRequest")
    (response,) = _examples_of("IdentifierAttachResponse")
    prepared = _prepare(request)
    stored = response["identifier"]
    for key, value in prepared.row().items():
        if key != "match_key":
            assert stored[key] == value, key
    assert stored["isbn_10"] == prepared.isbn_10


def test_stored_identifier_examples_are_canonical() -> None:
    views = [i for d in _examples_of("ReleaseDetail") for i in d["identifiers"]]
    views += [i for d in _examples_of("WorkDetail") for i in d["identifiers"]]
    assert views
    for view in views:
        owner = "WORK" if view["scheme"] == "OPEN_LIBRARY_WORK" else "RELEASE"
        prepared = _prepare(
            {"scheme": view["input_scheme"], "value": view["raw_value"], **view}, owner
        )
        assert (prepared.scheme, prepared.normalized_value, prepared.isbn_10) == (
            view["scheme"],
            view["normalized_value"],
            view["isbn_10"],
        )
        assert prepared.validation_state == view["validation_state"]


def test_summary_identifiers_show_isbn10() -> None:
    (detail,) = _examples_of("WorkDetail")
    pairs = {
        ("9780000000019", "0000000019"),
        ("9780000000026", "0000000027"),
    }
    seen = {
        (i["normalized_value"], i["isbn_10"]) for r in detail["releases"] for i in r["identifiers"]
    }
    assert pairs <= seen


def test_lookup_example_classification() -> None:
    (response,) = _examples_of("IdentifierLookupResponse")
    query = response["input"]
    key = lookup_key(query["value"], query["scheme"], query["symbology"])
    classification = response["classification"]
    classified = key.classification
    assert classified is not None
    assert classified.scheme.value == classification["input_scheme"]
    assert key.scheme == classification["scheme"]
    assert key.normalized_value == classification["normalized_value"]
    assert [w["code"] for w in response["warnings"]] == [str(w) for w in classified.warnings]
    for match in response["matches"]:
        assert match["normalized_value"] == classification["normalized_value"]


def test_invalid_identifier_example_is_what_the_rules_raise() -> None:
    envelopes = [
        e["error"]
        for e in _examples_of("ErrorEnvelope")
        if e["error"]["code"] == "INVALID_IDENTIFIER"
    ]
    (error,) = envelopes
    details = error["details"]
    with pytest.raises(IdentifierRejected) as caught:
        _prepare({"scheme": details["declared_scheme"], "value": details["raw"]})
    assert caught.value.details == details


def test_coverage_labels_in_examples() -> None:
    (detail,) = _examples_of("ReleaseDetail")
    contents = []
    for content in detail["contents"]:
        rows = [
            CoverageRow(
                r["season_number"], r["coverage_status"], r["verified"], r["episode_subset"]
            )
            for r in content["season_coverage"]
        ]
        if content["work"]["type"] == "TV_SERIES":
            label = content_coverage_label(rows, content["all_seasons_known"])
            assert content["coverage_label"] == label
        else:
            assert content["coverage_label"] is None
        contents.append(
            {
                "title": content["work"]["title"],
                "work_type": content["work"]["type"],
                "all_seasons_known": content["all_seasons_known"],
                "rows": rows,
            }
        )
    assert detail["coverage_label"] == release_coverage_label(contents)


def test_release_create_example_matches_detail_example() -> None:
    """The R10 create body and the R10 detail describe the same coverage."""
    (request,) = _examples_of("ReleaseCreateRequest")
    (detail,) = _examples_of("ReleaseDetail")
    sent = request["contents"][0]["season_coverage"]
    shown = detail["contents"][0]["season_coverage"]
    assert [r["season_number"] for r in sent] == [r["season_number"] for r in shown]
    for a, b in zip(sent, shown, strict=True):
        assert (a["coverage_status"], a["verified"]) == (b["coverage_status"], b["verified"])


# --------------------------------------------------------------------------- route index

_ROW = re.compile(r"^\| (M\d(?:\u2013M\d)?) \| ([A-Z /]+) \| (.*?) \|", re.MULTILINE)


def _route_table() -> dict[tuple[str, str], str]:
    text = _text()
    start = text.index("## 7. Route inventory")
    table = text[start : text.index("## 8.", start)]
    rows: dict[tuple[str, str], str] = {}
    for milestone, methods, cell in _ROW.findall(table):
        paths = [p.split("?")[0] for p in re.findall(r"`(/[^`]*)`", cell)]
        for method in (m.strip() for m in methods.split("/")):
            for path in paths:
                rows.setdefault((method, path), milestone)
    return rows


def test_every_m2_route_row_is_indexed() -> None:
    table = _route_table()
    indexed = {(r.method, r.path) for r in M2_ROUTES}
    m2_rows = {key for key, ms in table.items() if ms == "M2" and key[1] != "/mcp"}
    assert m2_rows - indexed == set()


def test_index_entries_are_in_the_route_table() -> None:
    table = _route_table()
    for entry in M2_ROUTES:
        milestone = table.get((entry.method, entry.path))
        assert milestone is not None, entry.operation
        assert (milestone == "M2") == entry.new_in_m2, entry.operation


def test_index_sections_exist_and_flags_are_consistent() -> None:
    headings = set(re.findall(r"^### (8\.\d+) ", _text(), re.MULTILINE))
    for entry in M2_ROUTES:
        assert entry.section in headings, entry.operation
        if entry.method == "GET":
            assert not (entry.idempotent or entry.dry_run or entry.request), entry.operation
            assert entry.precondition == "none", entry.operation
        else:
            assert entry.idempotent and entry.dry_run, entry.operation
            assert not entry.etag, entry.operation
        if entry.method == "PATCH" and entry.request is not None:
            has_revision = "expected_revision" in entry.request.model_fields
            assert has_revision == (entry.precondition in ("required", "optional")), entry.operation
    assert len({(r.method, r.path) for r in M2_ROUTES}) == len(M2_ROUTES)
    assert route("GET", "/api/v1/search").query is search.SearchQuery
