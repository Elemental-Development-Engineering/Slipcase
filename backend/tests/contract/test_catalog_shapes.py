"""Catalog responses match their documented shapes exactly (api-contract §8.1, §8.5-§8.9).

The routes return plain dicts (so idempotent replays are byte-identical); this test checks every
key, recursively, against the Pydantic models published in ``openapi.json``.
"""

from __future__ import annotations

import types
from typing import Any, Union, get_args, get_origin

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from accession.db.session import Database
from accession.schemas.catalog import (
    CatalogEntryResponse,
    HoldingResponse,
    HoldingView,
    ReleaseDetail,
    ReleaseResponse,
    WorkDetail,
    WorkPage,
    WorkResponse,
)
from tests.catalog_support import ENTRIES, HOLDINGS, RELEASES, SEARCH, WORKS, new_entry
from tests.conftest import SeededUser, SetActor

DRY_RUN_ONLY = {"dry_run", "requires_review", "review"}

#: M2 response keys the M1 views do not emit yet (api-contract §8.11 "M1 shape changes").
#: Wave 2 wires each one into ``accession.services.catalog.views`` and deletes its entry; the
#: list must be empty before M2 closes (``test_pending_m2_keys_are_tracked`` guards it).
PENDING_M2_KEYS: dict[str, frozenset[str]] = {}


def _models(annotation: Any) -> list[type[BaseModel]]:
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return [annotation]
    if get_origin(annotation) in (list, Union, types.UnionType):
        return [m for arg in get_args(annotation) for m in _models(arg)]
    return []


def assert_shape(
    model: type[BaseModel], data: Any, path: str = "$", *, dry_run: bool = False
) -> bool:
    """Check every key of ``data`` against ``model``, recursively; then validate it.

    Returns True when some (nested) M2 key is still pending, in which case ``model_validate``
    is skipped for this object and its parents (the pending keys are required fields).
    """
    assert isinstance(data, dict), path
    fields = set(model.model_fields)
    optional = DRY_RUN_ONLY & fields
    assert set(data) <= fields, f"{path}: unexpected keys {sorted(set(data) - fields)}"
    missing = fields - set(data)
    pending = PENDING_M2_KEYS.get(model.__name__, frozenset())
    allowed = (set() if dry_run else optional) | pending
    assert missing <= allowed, f"{path}: missing keys {sorted(missing - allowed)}"
    incomplete = bool(missing & pending)
    for name, info in model.model_fields.items():
        if name not in data or data[name] is None or name == "review":
            continue
        nested = _models(info.annotation)
        if not nested:
            continue
        values = data[name] if isinstance(data[name], list) else [data[name]]
        for i, value in enumerate(values):
            incomplete |= assert_shape(nested[0], value, f"{path}.{name}[{i}]")
    if not incomplete:
        model.model_validate(data)
    return incomplete


@pytest.fixture
def entry(
    client: TestClient, set_actor: SetActor, editor: SeededUser, db: Database
) -> dict[str, Any]:
    set_actor(editor.actor)
    r = client.post(ENTRIES, json=new_entry())
    assert r.status_code == 201
    body: dict[str, Any] = r.json()
    assert_shape(CatalogEntryResponse, body)
    return body


def test_read_shapes(client: TestClient, entry: dict[str, Any]) -> None:
    work, release, holding = entry["work"]["id"], entry["release"]["id"], entry["holding"]["id"]
    assert_shape(WorkPage, client.get(WORKS).json())
    assert_shape(WorkPage, client.get(SEARCH, params={"q": "lantern"}).json())
    assert_shape(WorkDetail, client.get(f"{WORKS}/{work}").json())
    assert_shape(ReleaseDetail, client.get(f"{RELEASES}/{release}").json())
    assert_shape(HoldingView, client.get(f"{HOLDINGS}/{holding}").json())


def test_write_shapes(client: TestClient, entry: dict[str, Any]) -> None:
    work, release, holding = entry["work"]["id"], entry["release"]["id"], entry["holding"]["id"]
    if1 = {"If-Match": '"1"'}
    r = client.post(HOLDINGS, json={"release_id": release, "ownership_kind": "OWNED_FILE"})
    assert_shape(HoldingResponse, r.json())
    assert_shape(
        WorkResponse, client.patch(f"{WORKS}/{work}", json={"description": "d"}, headers=if1).json()
    )
    assert_shape(
        ReleaseResponse,
        client.patch(f"{RELEASES}/{release}", json={"notes": "n"}, headers=if1).json(),
    )
    assert_shape(
        HoldingResponse,
        client.patch(f"{HOLDINGS}/{holding}", json={"notes": "n"}, headers=if1).json(),
    )


def test_dry_run_shape_adds_the_three_fields(client: TestClient, entry: dict[str, Any]) -> None:
    r = client.post(ENTRIES, json=new_entry(), params={"dry_run": "true"})
    assert_shape(CatalogEntryResponse, r.json(), dry_run=True)
    body = {"release_id": entry["release"]["id"], "ownership_kind": "PHYSICAL"}
    r = client.post(HOLDINGS, json=body, params={"dry_run": "true"})
    assert_shape(HoldingResponse, r.json(), dry_run=True)


def test_openapi_documents_the_catalog_routes(client: TestClient, entry: dict[str, Any]) -> None:
    spec = client.get("/openapi.json").json()
    expected = {
        "/api/v1/catalog-entries": {"post"},
        "/api/v1/works": {"get", "post"},
        "/api/v1/works/{id}": {"get", "patch"},
        "/api/v1/works/{id}/releases": {"get"},
        "/api/v1/releases": {"post"},
        "/api/v1/releases/{id}": {"get", "patch"},
        "/api/v1/releases/{id}/holdings": {"get"},
        "/api/v1/holdings": {"post"},
        "/api/v1/holdings/{id}": {"get", "patch"},
        "/api/v1/search": {"get"},
        "/api/v1/identifiers/lookup": {"get"},
        "/api/v1/identifiers/{id}": {"delete"},
        "/api/v1/works/{id}/identifiers": {"post"},
        "/api/v1/releases/{id}/identifiers": {"post"},
        "/api/v1/media-formats": {"get", "post"},
        "/api/v1/media-formats/{code}": {"get", "patch"},
        "/api/v1/locations": {"get", "post"},
        "/api/v1/locations/{id}": {"get", "patch"},
        "/api/v1/digital-providers": {"get", "post"},
        "/api/v1/digital-providers/{id}": {"get", "patch"},
        "/api/v1/series-groups": {"get"},
    }
    for path, methods in expected.items():
        assert set(spec["paths"][path]) == methods, path
    work = spec["components"]["schemas"]["CatalogEntryRequest"]["properties"]["work"]
    assert work["anyOf"][0]["discriminator"]["propertyName"] == "mode"
    title = spec["components"]["schemas"]["WorkPatch"]["properties"]["title"]
    assert title["type"] == "string"  # may be omitted, not nulled


def test_pending_m2_keys_are_tracked() -> None:
    """Every pending key is a real field of its model (a stale entry fails here)."""
    import accession.schemas.catalog as catalog

    for name, keys in PENDING_M2_KEYS.items():
        model = getattr(catalog, name)
        assert keys <= set(model.model_fields), name
