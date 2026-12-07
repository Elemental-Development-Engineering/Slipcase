"""M4 gate, scripted (implementation-plan M4):

- a freshly scanned book can show Open Library metadata;
- a disc can show TMDB Work data without a false edition claim;
- a phone photo persists with sensitive EXIF stripped;
- turning providers off leaves functionality intact.

The real Open Library and TMDB adapters run against the hand-written upstream in
``test_provider_adapters`` over ``httpx.MockTransport`` (no network). Real-device photo capture
and live providers are V-items in ``docs/verification-pending.md``.
"""

from __future__ import annotations

import io
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import ExifTags, Image
from pydantic import SecretStr

from accession.db.session import Database
from accession.jobs import JobState
from accession.providers import ProviderRegistry, ProviderService, install_provider_service
from accession.providers.http import OutboundClient
from accession.providers.mock import MOCK_ADDRESS
from accession.providers.openlibrary import OpenLibraryProvider
from accession.providers.throttle import ThrottleRegistry
from accession.providers.tmdb import TMDB_ATTRIBUTION, TmdbProvider
from tests import image_fixtures as fx
from tests.conftest import SeededUser, SetActor
from tests.integration.test_provider_adapters import ISBN, V3_KEY, Upstream

UPC = "012345678905"  # check-digit-valid; no provider resolves it


@pytest.fixture
def as_editor(set_actor: SetActor, editor: SeededUser) -> Iterator[SeededUser]:
    set_actor(editor.actor)
    yield editor


@pytest.fixture
def upstream() -> Upstream:
    return Upstream()


def _install(app: FastAPI, db: Database, upstream: Upstream, enabled: tuple[str, ...]) -> None:
    settings = app.state.settings.model_copy(
        update={"providers_enabled": enabled, "tmdb_api_key": SecretStr(V3_KEY)}
    )
    service = ProviderService(
        db,
        settings,
        ProviderRegistry(OpenLibraryProvider(), TmdbProvider()),
        http=OutboundClient(
            transport=httpx.MockTransport(upstream.handler), resolver=lambda _h: [MOCK_ADDRESS]
        ),
        throttles=ThrottleRegistry(sleep=lambda _s: None),
    )
    install_provider_service(app, service)


def _resolve(client: TestClient, raw: str, symbology: str, hint: str) -> dict[str, Any]:
    response = client.post(
        "/api/v1/intake/resolve",
        json={"raw_code": raw, "symbology": symbology, "media_hint": hint},
    )
    assert response.status_code == 200, response.text
    return dict(response.json())


def test_a_scanned_book_shows_open_library_metadata(
    app: FastAPI, client: TestClient, db: Database, upstream: Upstream, as_editor: SeededUser
) -> None:
    _install(app, db, upstream, ("openlibrary", "tmdb"))
    result = _resolve(client, ISBN, "EAN_13", "BOOK")
    assert result["match_status"] == "CANDIDATES" and result["needs_review"] is True
    (candidate,) = result["candidates"]
    assert candidate["provider"] == "openlibrary"
    assert candidate["candidate_kind"] == "WORK_AND_RELEASE"
    assert candidate["confidence_category"] == "EXACT_IDENTIFIER"
    assert candidate["suggested"]["work.title"]["value"] == "The Glass Orchard"
    assert not any("themoviedb" in url for url in upstream.urls())  # books never reach TMDB

    body = {
        "work": {"mode": "new", "type": "BOOK", "title": "The Glass Orchard"},
        "release": {"mode": "new", "formats": [{"code": "PAPERBACK", "quantity": 1}]},
        "holding": {"ownership_kind": "PHYSICAL"},
        "scan": {"raw_code": ISBN, "symbology": "EAN_13", "media_hint": "BOOK"},
        "candidate_id": candidate["id"],
        "confirmed_fields": ["work.title", "work.creators", "release.publisher_or_studio"],
    }
    response = client.post(
        "/api/v1/intake/commit", json=body, headers={"Idempotency-Key": "gate-book-1"}
    )
    assert response.status_code == 201, response.text
    created = response.json()
    work = client.get(f"/api/v1/works/{created['work']['id']}").json()
    release = client.get(f"/api/v1/releases/{created['release']['id']}").json()
    assert [c["name"] for c in work["creators"]] == ["Mira Example"]
    assert work["field_provenance"]["creators"]["provider"] == "openlibrary"
    assert release["publisher_or_studio"] == "Lantern Press"
    assert release["field_provenance"]["publisher_or_studio"]["source"] == "PROVIDER"


def test_a_disc_shows_tmdb_work_data_without_an_edition_claim(
    app: FastAPI, client: TestClient, db: Database, upstream: Upstream, as_editor: SeededUser
) -> None:
    _install(app, db, upstream, ("openlibrary", "tmdb"))
    # A disc UPC identifies a retail SKU; no provider may turn it into a pressing.
    scanned = _resolve(client, UPC, "UPC_A", "FILM")
    assert scanned["match_status"] == "NONE" and scanned["candidates"] == []
    assert not any("themoviedb" in url for url in upstream.urls())

    response = client.post(
        "/api/v1/metadata/search", json={"query": "The Lantern Keeper", "type": "FILM"}
    )
    assert response.status_code == 200, response.text
    results = response.json()["candidates"]
    assert results and all(c["provider"] == "tmdb" for c in results)
    for c in results:
        assert c["candidate_kind"] == "WORK"
        assert c["confidence_category"] != "EXACT_IDENTIFIER"
        assert not any(key.startswith("release.") for key in c["suggested"])
        assert c["provenance"]["attribution"] == TMDB_ATTRIBUTION
    chosen = next(
        c for c in results if c["suggested"]["work.title"]["value"] == "The Lantern Keeper"
    )

    body = {
        "work": {"mode": "new", "type": "FILM", "title": "The Lantern Keeper"},
        "release": {"mode": "new", "formats": [{"code": "DVD", "quantity": 1}]},
        "holding": {"ownership_kind": "PHYSICAL"},
        "scan": {"raw_code": UPC, "symbology": "UPC_A", "media_hint": "FILM"},
        "candidate_id": chosen["id"],
        "confirmed_fields": ["work.title", "work.original_year"],
    }
    response = client.post(
        "/api/v1/intake/commit", json=body, headers={"Idempotency-Key": "gate-disc-1"}
    )
    assert response.status_code == 201, response.text
    created = response.json()
    work = client.get(f"/api/v1/works/{created['work']['id']}").json()
    release = client.get(f"/api/v1/releases/{created['release']['id']}").json()
    assert work["original_year"] == 1993
    assert work["field_provenance"]["title"]["provider"] == "tmdb"
    # The Release stays provisional: nothing on it came from TMDB.
    assert release["metadata_state"] != "VERIFIED"
    assert all(
        (entry or {}).get("source") != "PROVIDER"
        for entry in (release["field_provenance"] or {}).values()
    )
    assert [i["source"] for i in release["identifiers"]] != ["PROVIDER"]


def test_a_phone_photo_persists_with_sensitive_exif_stripped(
    app: FastAPI, client: TestClient, as_editor: SeededUser
) -> None:
    entry = client.post(
        "/api/v1/catalog-entries",
        json={
            "work": {"mode": "new", "type": "BOOK", "title": "Photo Book"},
            "release": {"mode": "new", "formats": [{"code": "PAPERBACK", "quantity": 1}]},
            "holding": {"ownership_kind": "PHYSICAL"},
        },
    ).json()
    holding_id = entry["holding"]["id"]
    source = fx.jpeg_with_gps(64, 48, orientation=6)
    assert Image.open(io.BytesIO(source)).getexif().get_ifd(ExifTags.IFD.GPSInfo)
    response = client.post(
        "/api/v1/images",
        files={"file": ("IMG_0001.HEIC.jpg", source, "image/jpeg")},
        data={"holding_id": holding_id, "role": "CONDITION"},
    )
    assert response.status_code == 201, response.text
    image_id = response.json()["id"]
    (job,) = app.state.jobs.drain()
    assert job.state is JobState.SUCCEEDED, job.last_error

    holding = client.get(f"/api/v1/holdings/{holding_id}").json()
    assert holding["images"]["total"] == 1 and holding["images"]["items"][0]["id"] == image_id
    for size in (320, 1200):
        variant = client.get(f"/api/v1/images/{image_id}/variant/{size}")
        assert variant.status_code == 200
        assert variant.headers["content-type"] == "image/webp"
        picture = Image.open(io.BytesIO(variant.content))
        assert len(picture.getexif()) == 0 and "exif" not in picture.info
        assert b"Exif\0\0" not in variant.content


def test_turning_providers_off_leaves_functionality_intact(
    app: FastAPI, client: TestClient, db: Database, upstream: Upstream, as_editor: SeededUser
) -> None:
    _install(app, db, upstream, ())
    result = _resolve(client, ISBN, "EAN_13", "BOOK")
    assert result["match_status"] == "NONE" and result["candidates"] == []

    search = client.post("/api/v1/metadata/search", json={"query": "Anything", "type": "BOOK"})
    assert search.status_code == 503
    assert search.json()["error"]["code"] == "PROVIDER_UNAVAILABLE"

    body = {
        "work": {"mode": "new", "type": "BOOK", "title": "Typed By Hand"},
        "release": {"mode": "new", "formats": [{"code": "PAPERBACK", "quantity": 1}]},
        "holding": {"ownership_kind": "PHYSICAL"},
        "scan": {"raw_code": ISBN, "symbology": "EAN_13", "media_hint": "BOOK"},
    }
    response = client.post(
        "/api/v1/intake/commit", json=body, headers={"Idempotency-Key": "gate-off-1"}
    )
    assert response.status_code == 201, response.text
    work_id = response.json()["work"]["id"]
    enrich = client.post(f"/api/v1/works/{work_id}/enrich")
    assert enrich.status_code == 503
    edit = client.patch(
        f"/api/v1/works/{work_id}",
        json={"original_year": 2001},
        headers={"If-Match": f'"{client.get(f"/api/v1/works/{work_id}").json()["revision"]}"'},
    )
    assert edit.status_code == 200, edit.text
    found = client.get("/api/v1/search", params={"q": "Typed By Hand"}).json()
    assert [w["id"] for w in found["items"]] == [work_id]
    assert upstream.requests == []  # nothing left the building
