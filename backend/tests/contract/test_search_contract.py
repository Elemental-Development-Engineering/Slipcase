"""The search, Works list, reference-data and agent-guide routes match their §8.25 index entries.

``accession.schemas.registry.M2_ROUTES`` names each route's scope, query and response models; the
app's OpenAPI document (and so ``openapi.json``) must publish exactly those.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI

from accession.schemas.registry import route
from accession.schemas.search import SearchQuery

ROUTES = [
    ("GET", "/api/v1/search"),
    ("GET", "/api/v1/works"),
    ("GET", "/api/v1/reference-data"),
    ("GET", "/api/v1/agent-guide"),
]


@pytest.fixture
def spec(app: FastAPI) -> dict[str, Any]:
    return app.openapi()


@pytest.mark.parametrize(("method", "path"), ROUTES)
def test_route_publishes_its_indexed_response(spec: dict[str, Any], method: str, path: str) -> None:
    entry = route(method, path)
    operation = spec["paths"][path][method.lower()]
    ok = operation["responses"][str(entry.status)]
    if entry.response is None:
        assert entry.media_type in ok["content"]
        assert ok["content"][entry.media_type]["schema"] == {"type": "string"}
    else:
        ref = ok["content"]["application/json"]["schema"]["$ref"]
        assert ref == f"#/components/schemas/{entry.response.__name__}"


def test_search_publishes_every_query_parameter(spec: dict[str, Any]) -> None:
    operation = spec["paths"]["/api/v1/search"]["get"]
    names = {p["name"] for p in operation["parameters"] if p["in"] == "query"}
    assert names == set(SearchQuery.model_fields)
    assert route("GET", "/api/v1/search").query is SearchQuery
    assert {"400", "404", "422"} <= set(operation["responses"])


def test_agent_guide_documents_the_conditional_get(spec: dict[str, Any]) -> None:
    operation = spec["paths"]["/api/v1/agent-guide"]["get"]
    assert "304" in operation["responses"]
    headers = {p["name"] for p in operation["parameters"] if p["in"] == "header"}
    assert headers == {"If-None-Match"}
