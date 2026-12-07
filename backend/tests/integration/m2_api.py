"""Small REST helpers for the M2 catalog API tests (every row is created through the API)."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

API = "/api/v1"


def ok(response: Any, status: int = 201) -> dict[str, Any]:
    assert response.status_code == status, response.text
    body: dict[str, Any] = response.json()
    return body


def codes(response: Any) -> dict[tuple[str | int, ...], str]:
    return {tuple(e["loc"]): e["code"] for e in response.json()["error"]["details"]["errors"]}


def location(client: TestClient, name: str, parent_id: str | None = None) -> str:
    body = {"name": name, "parent_id": parent_id}
    return str(ok(client.post(f"{API}/locations", json=body))["id"])


def provider(client: TestClient, label: str, kind: str) -> str:
    return str(
        ok(client.post(f"{API}/digital-providers", json={"label": label, "kind": kind}))["id"]
    )


def work(client: TestClient, work_type: str, title: str, **fields: Any) -> str:
    body = {"type": work_type, "title": title, "metadata_state": "VERIFIED"} | fields
    return str(ok(client.post(f"{API}/works", json=body))["id"])


def release(
    client: TestClient,
    work_ids: list[Any],
    *,
    formats: list[Any] | None = None,
    identifiers: list[dict[str, Any]] | None = None,
    status: int = 201,
    **fields: Any,
) -> dict[str, Any]:
    """``POST /releases``; ``formats`` items are codes (quantity 1) or full objects."""
    contents = [w if isinstance(w, dict) else {"work_id": w} for w in work_ids]
    body = {
        "contents": contents,
        "formats": [
            f if isinstance(f, dict) else {"code": f, "quantity": 1} for f in formats or []
        ],
        "identifiers": identifiers or [],
        "metadata_state": "VERIFIED",
    } | fields
    return ok(client.post(f"{API}/releases", json=body), status)


def holding(client: TestClient, release_id: str, kind: str = "PHYSICAL", **fields: Any) -> str:
    body = {"release_id": release_id, "ownership_kind": kind} | fields
    return str(ok(client.post(f"{API}/holdings", json=body))["id"])


def get(client: TestClient, path: str) -> dict[str, Any]:
    return ok(client.get(f"{API}{path}"), 200)


def upc(value: str) -> dict[str, Any]:
    return {"scheme": "UPC_A", "value": value, "symbology": "UPC_A", "source": "OPTICAL_SCAN"}
