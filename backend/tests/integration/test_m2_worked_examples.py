"""domain-model §8 worked examples, built row by row through the M2 REST API.

Every Work, Release, Holding, identifier, location and provider is created with ``POST``; the
assertions read the result back through the detail views and the identifier lookup.
"""

# ruff: noqa: RUF001  (coverage labels use EN DASH season ranges, per api-contract §8.13)

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest
from fastapi.testclient import TestClient

from accession.db.session import Database
from tests.catalog_support import scalar
from tests.conftest import SeededUser, SetActor
from tests.integration.m2_api import (
    API,
    codes,
    get,
    holding,
    location,
    ok,
    provider,
    release,
    upc,
    work,
)


@pytest.fixture
def as_editor(set_actor: SetActor, editor: SeededUser) -> SeededUser:
    set_actor(editor.actor)
    return editor


@dataclass(frozen=True)
class Places:
    office: str
    bookcase: str
    living_room: str
    movie_shelf: str
    garage: str
    store: str
    nas: str


@pytest.fixture
def places(client: TestClient, as_editor: SeededUser) -> Places:
    """The shared reference rows of domain-model §8."""
    office = location(client, "Office")
    living = location(client, "Living Room")
    return Places(
        office=office,
        bookcase=location(client, "Bookcase 1", office),
        living_room=living,
        movie_shelf=location(client, "Movie shelf", living),
        garage=location(client, "Garage"),
        store=provider(client, "Example Video Store", "STOREFRONT"),
        nas=provider(client, "Home NAS", "LOCAL_STORAGE"),
    )


def _lookup(client: TestClient, value: str, **params: str) -> dict[str, Any]:
    return ok(client.get(f"{API}/identifiers/lookup", params={"value": value, **params}), 200)


# --------------------------------------------------------------------------- §8.1


def test_8_1_book_two_isbn_releases_two_copies(
    client: TestClient, db: Database, places: Places
) -> None:
    w1 = work(client, "BOOK", "The Lantern Keeper")
    r1 = release(
        client,
        [w1],
        display_name="Hardcover first edition",
        release_year=1993,
        formats=["HARDCOVER"],
        identifiers=[{"scheme": "ISBN_10", "value": "0-00-000001-9"}],
    )
    r2 = release(
        client,
        [w1],
        display_name="Paperback",
        release_year=1994,
        formats=["PAPERBACK"],
        identifiers=[
            {
                "scheme": "EAN_13",
                "value": "9780000000026",
                "symbology": "EAN_13",
                "source": "OPTICAL_SCAN",
            }
        ],
    )
    holding(client, r1["id"], location_id=places.bookcase, condition="GOOD")
    h2 = holding(client, r2["id"], location_id=places.bookcase, condition="FAIR")
    h3 = holding(client, r2["id"], location_id=places.garage, condition="POOR")

    (i1,) = r1["identifiers"]
    assert (i1["scheme"], i1["input_scheme"], i1["raw_value"]) == (
        "ISBN_13",
        "ISBN_10",
        "0-00-000001-9",
    )
    assert (i1["normalized_value"], i1["isbn_10"]) == ("9780000000019", "0000000019")
    (i2,) = r2["identifiers"]
    assert (i2["scheme"], i2["input_scheme"], i2["isbn_10"]) == ("ISBN_13", "EAN_13", "0000000027")

    detail = get(client, f"/works/{w1}")
    assert [r["id"] for r in detail["releases"]] == [r1["id"], r2["id"]]
    assert [r["owned_holding_count"] for r in detail["releases"]] == [1, 2]
    assert detail["owned_holding_count"] == 3
    assert detail["owned_formats"] == ["HARDCOVER", "PAPERBACK"]
    # two copies of one edition: two Holdings on one Release, no duplicate Release
    copies = get(client, f"/releases/{r2['id']}/holdings")
    assert [h["id"] for h in copies["items"]] == [h2, h3]
    assert [h["location"]["path"] for h in copies["items"]] == [
        ["Office", "Bookcase 1"],
        ["Garage"],
    ]
    assert scalar(db, "SELECT count(*) FROM releases") == 2


# --------------------------------------------------------------------------- §8.2


def test_8_2_film_dvd_bd_uhd_storefront_and_file(client: TestClient, places: Places) -> None:
    w2 = work(client, "FILM", "Orchard Field", original_year=1994)
    r3 = release(
        client, [w2], display_name="DVD", region_code="1", formats=["DVD"],
        identifiers=[upc("099999000016")],
    )  # fmt: skip
    r4 = release(
        client, [w2], display_name="Blu-ray", region_code="A", formats=["BLU_RAY"],
        identifiers=[upc("099999000023")],
    )  # fmt: skip
    r5 = release(
        client, [w2], display_name="4K UHD", formats=["UHD_4K_BLURAY"],
        identifiers=[upc("099999000030")],
    )  # fmt: skip
    r6 = release(
        client, [w2], display_name="Digital (storefront)", formats=["DIGITAL_VIDEO_LICENSE"]
    )
    h4 = holding(client, r3["id"], location_id=places.movie_shelf)
    h5 = holding(
        client, r3["id"], "OWNED_FILE", digital_provider_id=places.nas, notes="Personal rip of H4"
    )
    h6 = holding(client, r5["id"], location_id=places.movie_shelf)
    h7 = holding(
        client,
        r6["id"],
        "STOREFRONT_ENTITLEMENT",
        digital_provider_id=places.store,
        notes="Licence; not necessarily perpetual",
    )
    assert r3["identifiers"][0]["normalized_value"] == "099999000016"

    detail = get(client, f"/works/{w2}")
    assert [r["owned_holding_count"] for r in detail["releases"]] == [2, 0, 1, 1]
    assert r4["id"] in {r["id"] for r in detail["releases"]}  # known, unowned (INV-02)
    assert detail["owned_holding_count"] == 4
    assert set(detail["owned_formats"]) == {"DVD", "UHD_4K_BLURAY", "DIGITAL_VIDEO_LICENSE"}
    by_id = {h["id"]: h for h in detail["holdings"]}
    assert by_id[h4]["location"]["path"] == ["Living Room", "Movie shelf"]
    # the 4K copy is its own Holding on its own Release, at its own location (spec scenario 3)
    assert by_id[h6]["release"]["id"] == r5["id"]
    assert by_id[h6]["location"]["path"] == ["Living Room", "Movie shelf"]
    assert by_id[h6]["location"]["id"] == places.movie_shelf
    assert by_id[h5]["digital_provider"]["label"] == "Home NAS"
    assert by_id[h7]["digital_provider"]["kind"] == "STOREFRONT"
    # the same film in all three ownership kinds
    assert {h["ownership_kind"] for h in detail["holdings"]} == {
        "PHYSICAL",
        "OWNED_FILE",
        "STOREFRONT_ENTITLEMENT",
    }
    # INV-04: a storefront licence has no shelf location
    r = client.post(
        f"{API}/holdings",
        json={
            "release_id": r6["id"],
            "ownership_kind": "STOREFRONT_ENTITLEMENT",
            "digital_provider_id": places.store,
            "location_id": places.movie_shelf,
        },
    )
    assert r.status_code == 422 and codes(r) == {
        ("body", "location_id"): "location_requires_physical"
    }
    # INV-05: a physical copy of a digital-only release
    r = client.post(
        f"{API}/holdings",
        json={"release_id": r6["id"], "ownership_kind": "PHYSICAL"},
    )
    assert r.status_code == 422
    assert codes(r) == {("body", "ownership_kind"): "ownership_kind_incompatible_with_formats"}


def test_8_2_film_format_and_location_edit(client: TestClient, places: Places) -> None:
    """Spec scenario 3: a Release recorded as DVD is corrected to 4K UHD, and its copy is moved
    to another place; the Work then shows the corrected format and the new location."""
    film = work(client, "FILM", "Orchard Field Two", original_year=1994)
    rel = release(client, [film], display_name="Disc", formats=["DVD"])
    copy = holding(client, rel["id"], location_id=places.movie_shelf)
    assert get(client, f"/works/{film}")["owned_formats"] == ["DVD"]

    fixed = client.patch(
        f"{API}/releases/{rel['id']}",
        json={"formats": [{"code": "UHD_4K_BLURAY"}]},
        headers={"If-Match": f'"{rel["revision"]}"'},
    )
    assert fixed.status_code == 200, fixed.text
    assert [f["code"] for f in fixed.json()["formats"]] == ["UHD_4K_BLURAY"]
    assert fixed.json()["revision"] == rel["revision"] + 1

    held = get(client, f"/holdings/{copy}")
    assert held["location"]["path"] == ["Living Room", "Movie shelf"]
    moved = client.patch(
        f"{API}/holdings/{copy}",
        json={"location_id": places.garage},
        headers={"If-Match": f'"{held["revision"]}"'},
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["location"]["path"] == ["Garage"]
    assert moved.json()["revision"] == held["revision"] + 1

    detail = get(client, f"/works/{film}")
    assert detail["owned_formats"] == ["UHD_4K_BLURAY"]  # the old DVD label is gone
    assert [h["location"]["path"] for h in detail["holdings"]] == [["Garage"]]
    # a stale revision is refused, not applied
    stale = client.patch(
        f"{API}/holdings/{copy}",
        json={"location_id": places.movie_shelf},
        headers={"If-Match": f'"{held["revision"]}"'},
    )
    assert stale.status_code == 409
    assert get(client, f"/holdings/{copy}")["location"]["path"] == ["Garage"]


def test_8_2_physical_blu_ray_and_storefront_license_found_by_search(
    client: TestClient, places: Places
) -> None:
    """Spec scenario 6: a physical Blu-ray and a digital-storefront licence of the same Film Work.
    A search query (not only Work detail) returns the Work for each ownership kind with the
    right shelf or provider, and an ownership kind that is not owned finds nothing."""
    film = work(client, "FILM", "Cedarwood Lantern", original_year=2001)
    disc = release(client, [film], display_name="Blu-ray", formats=["BLU_RAY"])
    licence = release(client, [film], display_name="Store", formats=["DIGITAL_VIDEO_LICENSE"])
    shelf_copy = holding(client, disc["id"], location_id=places.movie_shelf)
    store_copy = holding(
        client, licence["id"], "STOREFRONT_ENTITLEMENT", digital_provider_id=places.store
    )

    def found(**filters: str) -> list[str]:
        page = ok(client.get(f"{API}/search", params={"q": "Cedarwood", **filters}), 200)
        return [item["id"] for item in page["items"]]

    assert found(ownership_kind="PHYSICAL", location_id=places.movie_shelf) == [film]
    assert found(ownership_kind="STOREFRONT_ENTITLEMENT", digital_provider_id=places.store) == [
        film
    ]
    assert found(ownership_kind="PHYSICAL,STOREFRONT_ENTITLEMENT") == [film]
    # the right place and provider, never the wrong one
    assert found(ownership_kind="PHYSICAL", location_id=places.garage) == []
    assert found(ownership_kind="STOREFRONT_ENTITLEMENT", digital_provider_id=places.nas) == []
    assert found(ownership_kind="OWNED_FILE") == []  # no file copy of this film
    page = ok(
        client.get(f"{API}/search", params={"q": "Cedarwood", "ownership_kind": "PHYSICAL"}), 200
    )
    assert set(page["items"][0]["owned_formats"]) == {"BLU_RAY", "DIGITAL_VIDEO_LICENSE"}

    detail = get(client, f"/works/{film}")
    by_id = {h["id"]: h for h in detail["holdings"]}
    assert by_id[shelf_copy]["ownership_kind"] == "PHYSICAL"
    assert by_id[shelf_copy]["location"]["path"] == ["Living Room", "Movie shelf"]
    assert by_id[store_copy]["ownership_kind"] == "STOREFRONT_ENTITLEMENT"
    assert by_id[store_copy]["digital_provider"]["label"] == "Example Video Store"


# --------------------------------------------------------------------------- §8.3


def test_8_3_combo_one_release_two_formats_one_holding(client: TestClient, places: Places) -> None:
    w3 = work(client, "FILM", "Night Ferry")
    r7 = release(
        client,
        [w3],
        display_name="Blu-ray + DVD Combo Pack",
        formats=["BLU_RAY", "DVD"],
        identifiers=[upc("099999000047")],
    )
    holding(client, r7["id"], location_id=places.movie_shelf)
    detail = get(client, f"/releases/{r7['id']}")
    assert [(f["code"], f["quantity"]) for f in detail["formats"]] == [("BLU_RAY", 1), ("DVD", 1)]
    assert len(detail["holdings"]) == 1
    work_detail = get(client, f"/works/{w3}")
    assert work_detail["owned_holding_count"] == 1
    assert set(work_detail["owned_formats"]) == {"BLU_RAY", "DVD"}


# --------------------------------------------------------------------------- §8.4


def test_8_4_trilogy_one_release_three_contents_one_holding(
    client: TestClient, places: Places
) -> None:
    body = {
        "work": {"mode": "new", "type": "FILM", "title": "Starfall", "metadata_state": "VERIFIED"},
        "release": {
            "mode": "new",
            "display_name": "Starfall Trilogy 4K Collection",
            "metadata_state": "VERIFIED",
            "formats": [
                {"code": "UHD_4K_BLURAY", "quantity": 3},
                {"code": "BLU_RAY", "quantity": 3},
            ],
            "identifiers": [upc("099999000054")],
            "additional_works": [
                {"mode": "new", "type": "FILM", "title": "Starfall: Ascent"},
                {"mode": "new", "type": "FILM", "title": "Starfall: Horizon"},
            ],
        },
        "holding": {"ownership_kind": "PHYSICAL", "location_id": places.movie_shelf},
    }
    out = ok(client.post(f"{API}/catalog-entries", json=body))
    assert out["created"]["additional_works"] == [True, True]
    works = [out["work"]["id"], *(w["id"] for w in out["additional_works"])]
    r8 = get(client, f"/releases/{out['release']['id']}")
    assert [(c["work"]["id"], c["sequence"]) for c in r8["contents"]] == list(
        zip(works, (1, 2, 3), strict=True)
    )
    for work_id in works:
        detail = get(client, f"/works/{work_id}")
        assert [r["id"] for r in detail["releases"]] == [r8["id"]]
        assert [h["id"] for h in detail["holdings"]] == [out["holding"]["id"]]
        assert detail["owned_holding_count"] == 1  # one box, not three


# --------------------------------------------------------------------------- §8.5


def _seasons(numbers: range, status: str, **extra: Any) -> list[dict[str, Any]]:
    return [{"season_number": n, "coverage_status": status} | extra for n in numbers]


def test_8_5_tv_seasons_specials_and_unknown_coverage(client: TestClient, places: Places) -> None:
    w7 = work(client, "TV_SERIES", "Field Office")
    r9 = release(
        client,
        [
            {
                "work_id": w7,
                "all_seasons_known": True,
                "season_coverage": _seasons(range(1, 6), "UNKNOWN", notes="Listed on packaging"),
            }
        ],
        display_name="Seasons 1–5 Box",
        formats=[{"code": "DVD", "quantity": None}],
        identifiers=[upc("099999000061")],
    )
    coverage_10 = [
        {"season_number": 0, "coverage_status": "PARTIAL", "notes": "Two specials listed"},
        *_seasons(range(6, 9), "COMPLETE", verified=True),
        {
            "season_number": 9,
            "coverage_status": "PARTIAL",
            "verified": True,
            "episode_subset": "E1–E12",
        },
    ]
    r10 = release(
        client,
        [{"work_id": w7, "all_seasons_known": True, "season_coverage": coverage_10}],
        display_name="Seasons 6–9 Box",
        formats=[{"code": "DVD", "quantity": None}],
        identifiers=[upc("099999000078")],
    )
    r11 = release(
        client,
        [{"work_id": w7, "all_seasons_known": False}],
        display_name="Unlabelled disc set",
        metadata_state="NEEDS_VERIFICATION",  # no formats: INV-08 allows it
    )
    assert "COVERAGE_UNVERIFIED" in {w["code"] for w in r9["warnings"]}
    assert "FORMAT_NOT_VERIFIED" in {w["code"] for w in r11["warnings"]}
    for rel, where in ((r9, places.movie_shelf), (r10, places.movie_shelf), (r11, places.garage)):
        holding(client, rel["id"], location_id=where)

    labels = {
        rel["id"]: get(client, f"/releases/{rel['id']}")["contents"][0]["coverage_label"]
        for rel in (r9, r10, r11)
    }
    assert labels == {
        r9["id"]: "Seasons 1–5 listed; episode coverage unverified",
        r10["id"]: (
            "Seasons 6–8 complete (verified); Season 9 partial (E1–E12); "
            "Specials partial (unverified)"
        ),
        r11["id"]: "Coverage unknown",
    }
    assert get(client, f"/releases/{r10['id']}")["formats"][0]["quantity"] is None
    summary = get(client, f"/works/{w7}")["season_summary"]
    assert [s["season_number"] for s in summary["seasons"]] == list(range(10))
    assert summary["owned_release_count"] == 3
    assert r11["id"] in summary["releases_not_fully_listed"]
    assert "complete series" not in summary["label"].casefold()


# --------------------------------------------------------------------------- §8.7


def test_8_7_unknown_upc_saved_as_provisional_release(client: TestClient, places: Places) -> None:
    assert _lookup(client, "099999000085")["matches"] == []
    body = {
        "work": {"mode": "new", "type": "FILM", "title": "Harbor Lights"},
        "release": {"mode": "new", "formats": [{"code": "DVD", "quantity": 1}],
                    "identifiers": [upc("099999000085")]},
        "holding": {"ownership_kind": "PHYSICAL", "location_id": places.movie_shelf},
    }  # fmt: skip
    out = ok(client.post(f"{API}/catalog-entries", json=body))
    # display_name stays NULL; api-contract §8.13 labels it by its formats before
    # "Unidentified release" (domain-model §8.7 predates that fallback)
    assert out["release"]["label"] == "DVD"
    assert get(client, f"/releases/{out['release']['id']}")["display_name"] is None
    assert out["release"]["metadata_state"] == "PROVISIONAL"
    stored = get(client, f"/releases/{out['release']['id']}")["identifiers"][0]
    assert {k: stored[k] for k in ("scheme", "input_scheme", "raw_value", "normalized_value")} == {
        "scheme": "UPC_A",
        "input_scheme": "UPC_A",
        "raw_value": "099999000085",
        "normalized_value": "099999000085",
    }
    assert (stored["symbology"], stored["source"], stored["validation_state"]) == (
        "UPC_A",
        "OPTICAL_SCAN",
        "VALID",
    )
    (match,) = _lookup(client, "099999000085")["matches"]
    assert match["release_id"] == out["release"]["id"]
    assert (match["confidence"], match["metadata_state"]) == ("EXACT_IDENTIFIER", "PROVISIONAL")

    # an invalid check digit is refused, then stored as CUSTOM only with accept_invalid
    attach = f"{API}/releases/{out['release']['id']}/identifiers"
    bad = client.post(attach, json=upc("099999000105"))
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "INVALID_IDENTIFIER"
    kept = ok(client.post(attach, json=upc("099999000105") | {"accept_invalid": True}))
    ident = kept["identifier"]
    assert (ident["scheme"], ident["input_scheme"], ident["validation_state"]) == (
        "CUSTOM",
        "UPC_A",
        "INVALID_CHECKSUM",
    )
    assert ident["normalized_value"] == "099999000105"


# --------------------------------------------------------------------------- §8.8


def test_8_8_upc_a_and_ean_13_are_one_barcode(client: TestClient, places: Places) -> None:
    w2 = work(client, "FILM", "Orchard Field")
    r3 = release(
        client, [w2], display_name="DVD", formats=["DVD"], identifiers=[upc("099999000016")]
    )
    holding(client, r3["id"], location_id=places.movie_shelf)
    holding(client, r3["id"], "OWNED_FILE", digital_provider_id=places.nas)
    before = get(client, f"/releases/{r3['id']}")["revision"]

    phone_b = {"scheme": "EAN_13", "value": "0099999000016", "symbology": "EAN_13"}
    again = ok(client.post(f"{API}/releases/{r3['id']}/identifiers", json=phone_b), 200)
    assert again["created"] is False
    assert [w["code"] for w in again["warnings"]] == ["IDENTIFIER_ALREADY_ATTACHED"]
    assert get(client, f"/releases/{r3['id']}")["revision"] == before  # INV-19 no-op

    for params in (
        {"value": "0099999000016", "scheme": "EAN_13"},
        {"value": "00099999000016", "scheme": "GTIN_14"},
        {"value": "099999000016"},
    ):
        out = _lookup(client, **params)
        assert out["classification"]["scheme"] == "UPC_A"
        assert out["classification"]["normalized_value"] == "099999000016"
        (match,) = out["matches"]
        assert match["release_id"] == r3["id"] and match["owned_holding_count"] == 2


# --------------------------------------------------------------------------- §8.9, §8.10


def test_8_9_979_isbn_has_no_isbn_10(client: TestClient, as_editor: SeededUser) -> None:
    w10 = work(client, "BOOK", "Quiet Orbit")
    r13 = release(
        client,
        [w10],
        display_name="Paperback",
        formats=["PAPERBACK"],
        identifiers=[{"scheme": "EAN_13", "value": "9791000000015", "symbology": "EAN_13"}],
    )
    (ident,) = r13["identifiers"]
    assert (ident["scheme"], ident["normalized_value"], ident["isbn_10"]) == (
        "ISBN_13",
        "9791000000015",
        None,
    )
    summary = get(client, f"/works/{w10}")["releases"][0]["identifiers"]
    assert summary[0]["isbn_10"] is None


def test_8_10_ean_5_addon_is_evidence_only(client: TestClient, as_editor: SeededUser) -> None:
    w11 = work(client, "BOOK", "Salt Roads")
    r14 = release(client, [w11], display_name="Mass-market", formats=["MASS_MARKET_PAPERBACK"])
    scan = {"scheme": "EAN_13", "value": "9780000000033", "symbology": "EAN_13", "addon": "52495"}
    ident = ok(client.post(f"{API}/releases/{r14['id']}/identifiers", json=scan))["identifier"]
    assert (ident["scheme"], ident["normalized_value"]) == ("ISBN_13", "9780000000033")
    assert ident["evidence"] == {"addon": {"symbology": "EAN_5", "value": "52495"}}
    (match,) = _lookup(client, "9780000000033")["matches"]
    assert match["release_id"] == r14["id"]
