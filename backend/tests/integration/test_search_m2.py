"""``GET /api/v1/search`` M2 filters and ``WorkSummary`` (api-contract §8.12, §8.23; M2-07, M2-11).

Runs over the whole catalog fixture (``tests/fixtures/catalog/catalog.json``). Titles are used as
the observable result; ids where a filter needs one.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from accession.db.session import Database
from accession.domain.clock import new_id
from accession.domain.identifiers import classify
from accession.schemas.catalog import WorkPage
from tests.catalog_support import HOLDINGS, SEARCH, WORKS
from tests.conftest import SeededUser, SetActor
from tests.factory import load_catalog_json

HOUSE = "c581bfe3-4472-45ee-b5ff-c2e07238bbef"
LIVING_ROOM = "ae324156-7b7d-4bf0-aa29-0901fc76b493"
SHELF_2 = "b70ddfc3-150e-4243-a034-6a27027b0b7b"
OFFICE = "6eff0b9f-4d9c-4c0d-964c-7afbe72978c6"
MEDIA_CABINET = "4293e712-28b8-4450-8599-b99178efe767"
STOREFRONT = "b5d2dee5-6da6-4a30-af8b-625d4076de0b"
NAS = "7cbd20b3-7f84-474b-90d2-d298462f8116"
PAPER_LANTERNS_DVD = "dd849054-a14c-4553-9af9-bb898f61f010"
STATION_NINE_GIFT_SET = "6fb26810-afb8-445c-88fd-5d32a8ff6563"
LANTERN = "5219cb79-63bf-4387-b55b-91ef576a8e14"
EMBER = {"Ember Gate: Ignition", "Ember Gate: Ashfall", "Ember Gate: Dawnline"}
ALL_TITLES = 12


@pytest.fixture
def as_editor(set_actor: SetActor, editor: SeededUser, catalog_db: Database) -> SeededUser:
    set_actor(editor.actor)
    return editor


def _page(client: TestClient, **params: Any) -> dict[str, Any]:
    r = client.get(SEARCH, params=params)
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    WorkPage.model_validate(body)
    return body


def _titles(client: TestClient, **params: Any) -> set[str]:
    return {i["title"] for i in _page(client, **params)["items"]}


def _ordered(client: TestClient, **params: Any) -> list[str]:
    return [i["title"] for i in _page(client, **params)["items"]]


def _error(client: TestClient, status: int, **params: Any) -> dict[str, Any]:
    r = client.get(SEARCH, params=params)
    assert r.status_code == status, r.text
    error: dict[str, Any] = r.json()["error"]
    return error


def _field_codes(error: dict[str, Any]) -> list[tuple[list[Any], str]]:
    return [(e["loc"], e["code"]) for e in error["details"]["errors"]]


def _add_copy(client: TestClient, release_id: str) -> None:
    r = client.post(HOLDINGS, json={"release_id": release_id, "ownership_kind": "PHYSICAL"})
    assert r.status_code == 201, r.text


# --------------------------------------------------------------------------- owned only in (M2-11)


def test_films_owned_only_on_dvd_is_one_query(client: TestClient, as_editor: SeededUser) -> None:
    """M2-11 verify. In the fixture no film is owned only on DVD: Glass Harbor's DVD copy is
    no longer owned and it is owned on Blu-ray/UHD/digital; Copper Orchard's combo also lists
    Blu-ray; Paper Lanterns and Salt Meridian are known DVD Releases with no copy."""
    assert _titles(client, type="FILM", owned_formats_only="DVD") == set()
    assert _titles(client, owned_formats_only="DVD") == {"Station Nine"}  # TV on DVD only
    _add_copy(client, PAPER_LANTERNS_DVD)  # the household now owns Paper Lanterns on DVD
    assert _titles(client, type="FILM", owned_formats_only="DVD") == {"Paper Lanterns"}


def test_owned_only_in_a_set_of_formats(client: TestClient, as_editor: SeededUser) -> None:
    assert _titles(client, type="FILM", owned_formats_only="DVD,BLU_RAY") == {"The Copper Orchard"}
    assert _titles(client, type="FILM", owned_formats_only="BLU_RAY,UHD_4K_BLURAY") == EMBER
    assert _titles(
        client,
        owned_formats_only="BLU_RAY,UHD_4K_BLURAY,DIGITAL_VIDEO_FILE,DIGITAL_VIDEO_LICENSE",
        type="FILM",
    ) == {*EMBER, "Glass Harbor"}


def test_an_owned_release_without_formats_disqualifies(
    client: TestClient, as_editor: SeededUser
) -> None:
    """Its format is unknown, so the Work is not "owned only on DVD" (§8.23)."""
    _add_copy(client, STATION_NINE_GIFT_SET)
    assert _titles(client, owned_formats_only="DVD") == set()


# --------------------------------------------------------------------------- format presence


def test_format_presence_and_owned_correlation(client: TestClient, as_editor: SeededUser) -> None:
    dvd = {"Glass Harbor", "The Copper Orchard", "Station Nine", "Paper Lanterns", "Salt Meridian"}
    assert _titles(client, format="DVD") == dvd
    # with owned=true the DVD Release itself must carry the OWNED copy: Glass Harbor's DVD
    # copy is NO_LONGER_OWNED (it is still owned on Blu-ray), so it drops out
    assert _titles(client, format="DVD", owned="true") == {"The Copper Orchard", "Station Nine"}
    assert _titles(client, format="DVD", owned="false") == {"Paper Lanterns", "Salt Meridian"}
    assert _titles(client, format="DVD,HARDCOVER", owned="true") == {
        "The Copper Orchard",
        "Station Nine",
        "The Lantern Cartographer",
    }


def test_holding_filters_hold_for_the_same_copy(client: TestClient, as_editor: SeededUser) -> None:
    """``format=DVD&location_id=X`` means "a DVD copy at X" (§8.23)."""
    assert _titles(client, format="DVD", location_id=MEDIA_CABINET) == {"The Copper Orchard"}
    # Station Nine's DVDs are on Shelf 2; Glass Harbor's owned copy there is a Blu-ray
    assert _titles(client, format="DVD", location_id=SHELF_2) == {"Station Nine"}
    assert _titles(client, format="BLU_RAY", location_id=SHELF_2) == set()
    # the NAS holds an OWNED_FILE, not a storefront licence
    assert _titles(client, digital_provider_id=NAS, ownership_kind="OWNED_FILE") == {"Glass Harbor"}
    assert (
        _titles(client, digital_provider_id=NAS, ownership_kind="STOREFRONT_ENTITLEMENT") == set()
    )
    assert _titles(client, digital_provider_id=STOREFRONT, format="DIGITAL_VIDEO_FILE") == set()
    assert _titles(client, digital_provider_id=STOREFRONT, format="DIGITAL_VIDEO_LICENSE") == {
        "Glass Harbor"
    }


def test_location_includes_descendants(client: TestClient, as_editor: SeededUser) -> None:
    on_shelves = {"The Lantern Cartographer", "Les Marées Lentes", "Station Nine"}
    in_cabinet = {"Glass Harbor", "The Copper Orchard", *EMBER}
    assert _titles(client, location_id=LIVING_ROOM) == on_shelves
    assert _titles(client, location_id=OFFICE) == in_cabinet
    assert _titles(client, location_id=HOUSE) == on_shelves | in_cabinet
    # Night Freight's only copy is LOST: never matched by a holding filter
    assert "Night Freight" not in _titles(client, location_id=HOUSE)


def test_ownership_kind_and_owned(client: TestClient, as_editor: SeededUser) -> None:
    assert _titles(client, ownership_kind="STOREFRONT_ENTITLEMENT") == {"Glass Harbor"}
    assert _titles(client, ownership_kind="OWNED_FILE,STOREFRONT_ENTITLEMENT") == {"Glass Harbor"}
    unowned = {"The Borrowed Atlas", "Paper Lanterns", "Salt Meridian", "Night Freight"}
    assert _titles(client, owned="false") == unowned
    owned = _page(client, owned="true")
    assert owned["total"] == ALL_TITLES - len(unowned)
    assert not {i["title"] for i in owned["items"]} & unowned


# --------------------------------------------------------------------------- work-level filters


def test_state_year_missing_and_type(client: TestClient, as_editor: SeededUser) -> None:
    assert _titles(client, metadata_state="PROVISIONAL") == {
        "The Borrowed Atlas",
        "Paper Lanterns",
        "Salt Meridian",
    }
    assert _titles(client, year_from=2010, year_to=2012) == {
        "The Lantern Cartographer",
        "Ember Gate: Ignition",
        "Ember Gate: Ashfall",
    }
    assert _titles(client, year_from=2014) == {"Les Marées Lentes", "Ember Gate: Dawnline"}
    assert _titles(client, missing="identifiers") == {"The Borrowed Atlas"}
    assert _titles(client, missing="formats") == {"Station Nine"}  # the unlisted gift set
    assert _titles(client, missing="formats,identifiers") == set()
    assert _titles(client, type="BOOK", owned="true", metadata_state="VERIFIED") == {
        "The Lantern Cartographer",
        "Les Marées Lentes",
    }
    # comma lists may also be repeated parameters
    assert _titles(client, type=["TV_SERIES", "BOOK"], owned="false") == {
        "The Borrowed Atlas",
        "Night Freight",
    }


def test_creator_matches_only_the_creators_column(
    client: TestClient, as_editor: SeededUser
) -> None:
    assert _titles(client, creator="noor") == EMBER
    assert _titles(client, creator="Greta Lind") == {"Station Nine"}
    assert _titles(client, creator="glass") == set()  # a title word, not a creator
    assert _titles(client, creator="noor", q="ashfall") == {"Ember Gate: Ashfall"}
    assert _titles(client, creator="!!!") == set()


def _expected_titles(release_ids: list[str]) -> set[str]:
    catalog = load_catalog_json()
    titles = {w["id"]: w["title"] for w in catalog["works"]}
    return {
        titles[c["work_id"]] for c in catalog["release_contents"] if c["release_id"] in release_ids
    }


def test_identifier_filter_and_q_find_every_scan_input(
    client: TestClient, as_editor: SeededUser
) -> None:
    """Every valid fixture scan input finds exactly the Works of its expected Releases, both as
    ``identifier=`` (match_key lookup) and as free text ``q`` (UPC↔EAN, ISBN-10↔13, GTIN-14)."""
    checked = 0
    for case in load_catalog_json()["scan_inputs"]:
        expect = case["expect"]
        if expect["validation_state"] != "VALID" or case.get("raw") is None:
            continue
        raw = case["raw"]
        if case["expect"]["addon"] is not None:
            raw = raw.split()[0]  # search takes the main code; add-ons are evidence only
        wanted = _expected_titles(expect["release_ids"])
        if classify(raw, None, None).match_keys[:1] == [expect["match_key"]]:
            assert _titles(client, identifier=raw) == wanted, raw
        assert _titles(client, q=raw) == wanted, raw
        checked += 1
    assert checked >= 10


def test_identifier_forms(client: TestClient, as_editor: SeededUser) -> None:
    assert _titles(client, identifier="0085000000229") == {"Glass Harbor"}  # EAN-13 → UPC-A
    assert _titles(client, identifier="00085000000113") == {"Glass Harbor"}  # GTIN-14 → UPC-A
    assert _titles(client, identifier="087000000193") == {"Paper Lanterns", "Salt Meridian"}
    assert _titles(client, identifier="9780000000309", owned="true") == set()  # copy is LOST
    assert _titles(client, identifier="088000000145") == set()  # valid, unknown


@pytest.mark.parametrize("value", ["085000000114", "OL90001W", "not-a-barcode"])
def test_invalid_identifier_is_400(client: TestClient, as_editor: SeededUser, value: str) -> None:
    error = _error(client, 400, identifier=value)
    assert error["code"] == "INVALID_IDENTIFIER"
    assert error["details"]["loc"] == ["query", "identifier"]
    assert error["details"]["raw"] == value
    if value == "085000000114":
        assert error["details"]["expected_check_digit"] == "3"


def test_series_filter_sorts_by_sort_index(
    client: TestClient, as_editor: SeededUser, catalog_db: Database
) -> None:
    group = new_id()
    members = [("Ember Gate: Dawnline", 3.0), ("Ember Gate: Ignition", 1.0), ("Glass Harbor", None)]
    with catalog_db.write() as s:
        s.execute(
            text("INSERT INTO series_groups (id, name, kind) VALUES (:id, 'Ember', 'OTHER')"),
            {"id": group},
        )
        for title, index in members:
            s.execute(
                text(
                    "INSERT INTO series_members (id, series_group_id, work_id, sort_index) "
                    "SELECT :id, :g, id, :i FROM works WHERE title = :t"
                ),
                {"id": new_id(), "g": group, "i": index, "t": title},
            )
    assert _ordered(client, series_id=group) == [
        "Ember Gate: Ignition",
        "Ember Gate: Dawnline",
        "Glass Harbor",  # nulls last
    ]
    assert _ordered(client, series_id=group, sort="-title")[0] == "Glass Harbor"
    assert _titles(client, series_id=group, q="ember") == {
        "Ember Gate: Ignition",
        "Ember Gate: Dawnline",
    }


# --------------------------------------------------------------------------- sorting, paging


def test_sorts_are_deterministic(client: TestClient, as_editor: SeededUser) -> None:
    by_year = _page(client, sort="year")["items"]
    years = [i["original_year"] for i in by_year]
    assert years == sorted(years)
    assert by_year[0]["title"] == "Night Freight"  # 1988
    assert _ordered(client, sort="-year")[0] == "Les Marées Lentes"  # 2019
    titles = _ordered(client)
    assert titles[0] == "The Borrowed Atlas"  # sort title "Borrowed Atlas, The"
    assert _ordered(client, sort="-title") == list(reversed(titles))
    assert len(_ordered(client, sort="-created_at")) == ALL_TITLES
    assert _ordered(client, q="ember gate", sort="title") == [
        "Ember Gate: Ignition",
        "Ember Gate: Ashfall",
        "Ember Gate: Dawnline",
    ]


def test_pagination_with_filters_has_an_exact_total(
    client: TestClient, as_editor: SeededUser
) -> None:
    everything = _page(client, owned="true", sort="title")
    page = _page(client, owned="true", sort="title", limit=3, offset=3)
    assert page["total"] == everything["total"] == 8
    assert [i["id"] for i in page["items"]] == [i["id"] for i in everything["items"][3:6]]
    assert _page(client, owned="true", limit=3, offset=99)["items"] == []
    assert _error(client, 422, limit=201)["code"] == "VALIDATION_FAILED"


# --------------------------------------------------------------------------- WorkSummary


def test_work_summary_fields(client: TestClient, as_editor: SeededUser) -> None:
    items = {i["title"]: i for i in _page(client)["items"]}
    glass = items["Glass Harbor"]
    # registry order; the DVD copy is no longer owned so DVD is not an owned format
    assert glass["owned_formats"] == [
        "BLU_RAY",
        "UHD_4K_BLURAY",
        "DIGITAL_VIDEO_FILE",
        "DIGITAL_VIDEO_LICENSE",
    ]
    assert glass["owned_holding_count"] == 4 and glass["release_count"] == 5
    assert glass["creators"] == [{"name": "Ines Calloway", "role": "DIRECTOR"}]
    station = items["Station Nine"]
    assert station["creators"] == [
        {"name": "Greta Lindqvist", "role": "CREATOR"},
        {"name": "Omar Bellweather", "role": "CREATOR"},
    ]
    assert station["owned_formats"] == ["DVD"]
    for title in EMBER:  # one box, one copy, listed UHD first but registry order wins
        assert items[title]["owned_holding_count"] == 1
        assert items[title]["owned_formats"] == ["BLU_RAY", "UHD_4K_BLURAY"]
    atlas = items["The Borrowed Atlas"]
    assert atlas["owned_formats"] == [] and atlas["release_count"] == 0
    assert all(i["matched_on"] == [] for i in items.values())  # no q
    assert glass["ui_url"] == f"/works/{glass['id']}"


def test_matched_on_lists_matching_columns_in_fixed_order(
    client: TestClient, as_editor: SeededUser
) -> None:
    def matched(q: str) -> dict[str, list[str]]:
        return {i["title"]: i["matched_on"] for i in _page(client, q=q)["items"]}

    assert matched("noor") == {t: ["creators"] for t in EMBER}
    assert matched("ember")["Ember Gate: Ashfall"] == ["title", "releases"]
    assert matched("glass dvd") == {"Glass Harbor": ["title", "releases"]}
    assert matched("0085000000229") == {"Glass Harbor": ["identifiers"]}
    assert matched("OL90001W") == {"The Lantern Cartographer": ["identifiers"]}


def test_works_list_returns_full_summaries(client: TestClient, as_editor: SeededUser) -> None:
    r = client.get(WORKS, params={"type": "TV_SERIES"})
    assert r.status_code == 200
    (item,) = r.json()["items"]
    assert item["owned_formats"] == ["DVD"] and item["matched_on"] == []
    assert [c["name"] for c in item["creators"]] == ["Greta Lindqvist", "Omar Bellweather"]
    WorkPage.model_validate(r.json())


# --------------------------------------------------------------------------- errors


def test_unknown_parameters_are_rejected(client: TestClient, as_editor: SeededUser) -> None:
    error = _error(client, 422, q="lantern", fromat="DVD")
    assert _field_codes(error) == [(["query", "fromat"], "extra_forbidden")]
    assert _field_codes(_error(client, 422, owned="yes")) == [
        (["query", "owned"], "invalid_boolean")
    ]
    assert _field_codes(_error(client, 422, format="dvd")) == [
        (["query", "format"], "invalid_format")
    ]
    assert _field_codes(_error(client, 422, ownership_kind="BORROWED")) == [
        (["query", "ownership_kind"], "invalid_ownership_kind")
    ]


def test_unknown_format_codes(client: TestClient, as_editor: SeededUser) -> None:
    error = _error(client, 422, format="DVD,LASERDISC")
    assert _field_codes(error) == [(["query", "format"], "unknown_format_code")]
    error = _error(client, 422, owned_formats_only="CUSTOM_LASERDISC")
    assert _field_codes(error) == [(["query", "owned_formats_only"], "unknown_format_code")]


@pytest.mark.parametrize(
    ("params", "loc"),
    [
        ({"owned": "false", "location_id": SHELF_2}, "location_id"),
        ({"owned": "false", "ownership_kind": "PHYSICAL"}, "ownership_kind"),
        ({"owned": "false", "owned_formats_only": "DVD"}, "owned_formats_only"),
        ({"format": "DVD", "owned_formats_only": "DVD"}, "format"),
        ({"location_id": SHELF_2, "digital_provider_id": NAS}, "digital_provider_id"),
        ({"location_id": SHELF_2, "ownership_kind": "OWNED_FILE"}, "location_id"),
        ({"digital_provider_id": NAS, "ownership_kind": "PHYSICAL"}, "digital_provider_id"),
    ],
)
def test_conflicting_filters(
    client: TestClient, as_editor: SeededUser, params: dict[str, str], loc: str
) -> None:
    error = _error(client, 422, **params)
    assert (["query", loc], "conflicting_filters") in _field_codes(error)


def test_other_filter_errors(client: TestClient, as_editor: SeededUser) -> None:
    assert _field_codes(_error(client, 422, missing="images")) == [
        (["query", "missing"], "filter_not_available")
    ]
    assert _field_codes(_error(client, 422, year_from=2000, year_to=1999)) == [
        (["query", "year_to"], "invalid_year_range")
    ]
    assert _field_codes(_error(client, 422, sort="relevance")) == [
        (["query", "sort"], "sort_requires_q")
    ]
    assert _field_codes(_error(client, 422, year_from="2010.5")) == [
        (["query", "year_from"], "int_parsing")
    ]
    assert _field_codes(_error(client, 422, year_to=0)) == [
        (["query", "year_to"], "greater_than_equal")
    ]
    assert _field_codes(_error(client, 422, q="x" * 201)) == [(["query", "q"], "string_too_long")]


@pytest.mark.parametrize(
    ("name", "resource_type"),
    [
        ("location_id", "location"),
        ("digital_provider_id", "digital_provider"),
        ("series_id", "series_group"),
    ],
)
def test_unknown_references_are_404(
    client: TestClient, as_editor: SeededUser, name: str, resource_type: str
) -> None:
    missing = new_id()
    error = _error(client, 404, **{name: missing})
    assert error["code"] == "NOT_FOUND"
    assert error["details"] == {"resource_type": resource_type, "id": missing}


def test_search_needs_catalog_read(client: TestClient, set_actor: SetActor) -> None:
    set_actor(None)
    assert client.get(SEARCH).status_code == 401
