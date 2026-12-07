"""M3-04 / M3-09: ``POST /intake/resolve`` and ``/intake/resolve-batch`` (api-contract §9.1-§9.2).

Every code comes from ``tests/fixtures/catalog/catalog.json`` (fictional, check-digit-valid) or
is a fresh valid code that the fixture does not hold. No provider is configured: resolution is
local only (the M3 gate).
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from accession.db.session import Database
from tests.catalog_support import fixture_agent, fixture_user
from tests.conftest import SetActor
from tests.integration.test_m4_gate import _install
from tests.integration.test_provider_adapters import Upstream

RESOLVE = "/api/v1/intake/resolve"
BATCH = "/api/v1/intake/resolve-batch"

EDITOR = "8c37bddd-3ab0-4816-a725-754c7045fb04"
READ_AGENT = "02c21244-15e3-4d77-a1fa-ea3205591fec"  # catalog:read + proposals:write

HARDCOVER = "c42f58f4-2497-4b2c-9a44-9f547018da2b"  # ISBN 9781000000108, 2 OWNED copies
PAPERBACK = "10ca850d-3581-4a2c-8a3a-2c1526195e01"  # ISBN 9781000000207 (+ EAN-5 evidence)
NIGHT_FREIGHT = "da64b10f-a2a8-4bb1-b5af-dbad01094a18"  # cover UPC + inside ISBN, LOST copy
POCHE = "ea83bfd6-01dd-446e-840b-e38fdbac77b2"  # 979 ISBN
GH_DVD = "3f1e8858-3972-49ff-b446-3a534762a9f6"  # UPC-E 08501103, NO_LONGER_OWNED copy
GH_BLURAY = "e793af02-7be3-4ba0-8b1b-e902149f3e0e"  # stored from a 0-prefixed EAN-13
PAPER_LANTERNS = "dd849054-a14c-4553-9af9-bb898f61f010"  # shares 087000000193
SALT_MERIDIAN = "957a9ff3-7d2c-4c7a-8da1-27fb2ff2c81a"  # shares 087000000193
GLASS_HARBOR = "b60a236f-0ff6-4553-9625-5da8de2ae969"  # Work with TMDB_MOVIE 900001
LANTERN = "5219cb79-63bf-4387-b55b-91ef576a8e14"  # Work with OPEN_LIBRARY_WORK OL90001W
UNKNOWN_UPC = "088000000145"  # valid, not in the fixture


@pytest.fixture
def as_editor(set_actor: SetActor, catalog_db: Database) -> None:
    set_actor(fixture_user(EDITOR))


def _resolve(client: TestClient, status: int = 200, **body: Any) -> dict[str, Any]:
    r = client.post(RESOLVE, json=body)
    assert r.status_code == status, r.text
    data: dict[str, Any] = r.json()
    return data


def _codes(result: dict[str, Any]) -> list[str]:
    return [w["code"] for w in result["warnings"]]


def _release_ids(result: dict[str, Any]) -> list[str]:
    return [m["release_id"] for m in result["matches"] if m["kind"] == "RELEASE"]


# --------------------------------------------------------------------------- match statuses


def test_owned_isbn13_lists_the_release_and_both_forms(client: TestClient, as_editor: None) -> None:
    result = _resolve(client, raw_code="9781000000108", symbology="EAN_13", media_hint="BOOK")
    assert result["match_status"] == "OWNED"
    assert result["needs_review"] is False
    assert result["candidates"] == []
    assert result["classification"] == {
        "input_scheme": "ISBN_13",
        "scheme": "ISBN_13",
        "normalized_value": "9781000000108",
        "validation_state": "VALID",
        "isbn_10": "1000000109",
    }
    assert result["normalized_identifiers"] == [
        {"scheme": "ISBN_13", "value": "9781000000108"},
        {"scheme": "ISBN_10", "value": "1000000109"},
    ]
    (match,) = result["matches"]
    assert match["kind"] == "RELEASE"
    assert match["release_id"] == HARDCOVER
    assert match["work_ids"] == [LANTERN]
    assert match["owned_holding_count"] == 2
    assert match["confidence"] == "EXACT_IDENTIFIER"
    assert match["source"] == "local"
    assert match["metadata_state"] == "VERIFIED"
    assert match["ui_url"].endswith(f"/releases/{HARDCOVER}")
    assert match["label"] == "The Lantern Cartographer (hardcover)"
    assert result["warnings"] == []
    assert result["input"] == {
        "raw": "9781000000108",
        "symbology": "EAN_13",
        "addon": None,
        "media_hint": "BOOK",
        "scheme": None,
    }


@pytest.mark.parametrize("raw", ["1000000109", "1-00-000010-9", "978-1-00-000010-8", " 978 1 "])
def test_isbn10_and_typed_separators_find_the_same_release(
    client: TestClient, as_editor: None, raw: str
) -> None:
    if raw.strip() == "978 1":
        _resolve(client, 400, raw_code=raw)  # too short: still a 400, never a guess
        return
    result = _resolve(client, raw_code=raw, media_hint="BOOK")
    assert result["classification"]["scheme"] == "ISBN_13"
    assert result["classification"]["normalized_value"] == "9781000000108"
    assert _release_ids(result) == [HARDCOVER]
    assert result["input"]["raw"] == raw  # the original text is echoed as sent


def test_979_isbn_has_no_isbn10(client: TestClient, as_editor: None) -> None:
    result = _resolve(client, raw_code="979-1-00-000040-4", symbology="EAN_13")
    assert result["classification"]["isbn_10"] is None
    assert result["normalized_identifiers"] == [{"scheme": "ISBN_13", "value": "9791000000404"}]
    assert _release_ids(result) == [POCHE]
    assert result["match_status"] == "OWNED"


def test_known_release_without_owned_copies(client: TestClient, as_editor: None) -> None:
    result = _resolve(client, raw_code="9780000000309", media_hint="BOOK")
    assert result["match_status"] == "KNOWN_RELEASE"
    assert _release_ids(result) == [NIGHT_FREIGHT]
    assert result["matches"][0]["owned_holding_count"] == 0
    assert result["needs_review"] is True  # PROVISIONAL Release


def test_upc_as_0_prefixed_ean13(client: TestClient, as_editor: None) -> None:
    result = _resolve(client, raw_code="0085000000229", symbology="ean_13", media_hint="FILM")
    assert result["classification"]["input_scheme"] == "EAN_13"
    assert result["classification"]["scheme"] == "UPC_A"
    assert result["normalized_identifiers"] == [
        {"scheme": "UPC_A", "value": "085000000229"},
        {"scheme": "EAN_13", "value": "0085000000229"},
    ]
    assert _codes(result) == ["UPC_A_AS_EAN13"]
    assert _release_ids(result) == [GH_BLURAY]
    assert result["match_status"] == "OWNED"


@pytest.mark.parametrize(
    ("raw", "symbology", "warnings"),
    [
        ("08501103", "UPC_E", []),
        ("08501103", "upc_e", []),
        ("0085000000113", "upc_e", ["UPCE_EXPANDED_INPUT"]),
        ("085000000113", "UPC_E", ["UPCE_EXPANDED_INPUT"]),
        ("085000000113", None, []),
    ],
)
def test_upce_8_and_expanded_forms_match_the_same_release(
    client: TestClient, as_editor: None, raw: str, symbology: str | None, warnings: list[str]
) -> None:
    result = _resolve(client, raw_code=raw, symbology=symbology, media_hint="FILM")
    assert result["classification"]["scheme"] == "UPC_A"
    assert result["classification"]["normalized_value"] == "085000000113"
    assert _release_ids(result) == [GH_DVD]
    assert result["match_status"] == "KNOWN_RELEASE"  # the only copy is NO_LONGER_OWNED
    assert result["needs_review"] is False
    assert _codes(result) == warnings
    values = {f["value"] for f in result["normalized_identifiers"]}
    if result["classification"]["input_scheme"] == "UPC_E":
        assert values == {"085000000113", "08501103", "0085000000113"}


def test_releases_sharing_a_code_are_all_returned(client: TestClient, as_editor: None) -> None:
    result = _resolve(client, raw_code="087000000193", symbology="UPC_A", media_hint="FILM")
    assert sorted(_release_ids(result)) == sorted([PAPER_LANTERNS, SALT_MERIDIAN])
    assert [m["label"] for m in result["matches"]] == [
        "Paper Lanterns (DVD)",
        "Salt Meridian (DVD)",
    ]
    assert result["match_status"] == "KNOWN_RELEASE"
    assert result["needs_review"] is True


@pytest.mark.parametrize(
    ("scheme", "raw", "work_id", "normalized"),
    [
        ("TMDB_MOVIE", "900001", GLASS_HARBOR, "900001"),
        ("OPEN_LIBRARY_WORK", "ol90001w", LANTERN, "OL90001W"),
    ],
)
def test_work_level_identifier_gives_candidates(
    client: TestClient, as_editor: None, scheme: str, raw: str, work_id: str, normalized: str
) -> None:
    result = _resolve(client, raw_code=raw, scheme=scheme)
    assert result["match_status"] == "CANDIDATES"
    assert result["needs_review"] is True
    (match,) = result["matches"]
    assert match["kind"] == "WORK"
    assert match["release_id"] is None
    assert match["work_ids"] == [work_id]
    assert result["classification"] == {
        "input_scheme": scheme,
        "scheme": scheme,
        "normalized_value": normalized,
        "validation_state": "UNCHECKED",
        "isbn_10": None,
    }
    assert result["normalized_identifiers"] == [{"scheme": scheme, "value": normalized}]


def test_release_owned_provider_id_is_a_release_match(client: TestClient, as_editor: None) -> None:
    result = _resolve(client, raw_code="OL90001M", scheme="OPEN_LIBRARY_EDITION")
    assert _release_ids(result) == [HARDCOVER]
    assert result["match_status"] == "OWNED"


def test_unknown_code_is_none(client: TestClient, as_editor: None) -> None:
    result = _resolve(client, raw_code=UNKNOWN_UPC, symbology="UPC_A", media_hint="FILM")
    assert result["match_status"] == "NONE"
    assert result["matches"] == []
    assert result["candidates"] == []
    assert result["needs_review"] is False
    assert _codes(result) == ["PROVIDERS_OFF"]  # no provider is enabled in this fixture


# --------------------------------------------------------------------------- hints and add-ons


def test_book_hint_upc_without_match_suggests_the_inside_isbn(
    client: TestClient, as_editor: None
) -> None:
    result = _resolve(client, raw_code=UNKNOWN_UPC, symbology="UPC_A", media_hint="BOOK")
    assert result["match_status"] == "NONE"
    assert _codes(result) == ["BOOK_HINT_NON_ISBN", "TRY_INSIDE_ISBN", "PROVIDERS_OFF"]


def test_mass_market_cover_upc_that_resolves_needs_no_isbn_prompt(
    client: TestClient, as_editor: None
) -> None:
    result = _resolve(client, raw_code="0 77000 00010 1", symbology="UPC_A", media_hint="BOOK")
    assert _release_ids(result) == [NIGHT_FREIGHT]
    assert "TRY_INSIDE_ISBN" not in _codes(result)
    assert _codes(result) == ["BOOK_HINT_NON_ISBN"]


@pytest.mark.parametrize("hint", [None, "FILM"])
def test_try_inside_isbn_needs_the_book_hint(
    client: TestClient, as_editor: None, hint: str | None
) -> None:
    result = _resolve(client, raw_code=UNKNOWN_UPC, media_hint=hint)
    assert "TRY_INSIDE_ISBN" not in _codes(result)


def test_isbn_with_video_hint_warns(client: TestClient, as_editor: None) -> None:
    result = _resolve(client, raw_code="9781000000108", media_hint="TV_SERIES")
    assert _codes(result) == ["ISBN_WITH_VIDEO_HINT"]
    assert result["match_status"] == "OWNED"


def test_separate_ean5_addon_is_echoed_never_matched(client: TestClient, as_editor: None) -> None:
    result = _resolve(client, raw_code="9781000000207", symbology="EAN_13", addon="51299")
    assert result["input"]["addon"] == "51299"
    assert result["classification"]["normalized_value"] == "9781000000207"
    assert _release_ids(result) == [PAPERBACK]


def test_typed_addon_token_is_split_off(client: TestClient, as_editor: None) -> None:
    result = _resolve(client, raw_code="9781000000207 51299", media_hint="BOOK")
    assert result["input"]["addon"] == "51299"
    assert result["classification"]["normalized_value"] == "9781000000207"
    assert _release_ids(result) == [PAPERBACK]


def test_conflicting_addons_are_rejected(client: TestClient, as_editor: None) -> None:
    r = client.post(RESOLVE, json={"raw_code": "9781000000207 51299", "addon": "90000"})
    assert r.status_code == 422
    assert r.json()["error"]["details"]["errors"][0]["code"] == "addon_conflict"


def test_addon_symbology_is_unsupported(client: TestClient, as_editor: None) -> None:
    result = _resolve(client, 400, raw_code="9781000000207", symbology="EAN-13+5")
    error = result["error"]
    assert error["code"] == "INVALID_IDENTIFIER"
    assert error["details"]["warnings"] == ["ADDON_SYMBOLOGY_UNSUPPORTED"]
    assert "addon" in error["message"]


# --------------------------------------------------------------------------- errors


def test_wrong_check_digit_gives_expected_digit(client: TestClient, as_editor: None) -> None:
    error = _resolve(client, 400, raw_code="036000291453", symbology="UPC_A")["error"]
    assert error["code"] == "INVALID_IDENTIFIER"
    details = error["details"]
    assert details["expected_check_digit"] == "2"
    assert details["scheme_guess"] == "UPC_A"
    assert details["loc"] == ["body", "raw_code"]
    assert details["raw"] == "036000291453"
    assert "accept_invalid" in error["hint"]


@pytest.mark.parametrize(
    ("raw", "symbology", "code"),
    [
        ("not-a-barcode", None, "UNRECOGNIZED_CHARACTERS"),
        ("12345", None, "UNSUPPORTED_LENGTH"),
        ("978100000010851299", None, "POSSIBLE_ADDON_UNCONFIRMED"),
        ("51299", "EAN_5", "ADDON_ONLY_SCAN"),
        ("98765432109876", None, "GTIN14_VARIABLE_MEASURE"),
    ],
)
def test_unsupported_input_is_a_400_with_a_reason(
    client: TestClient, as_editor: None, raw: str, symbology: str | None, code: str
) -> None:
    error = _resolve(client, 400, raw_code=raw, symbology=symbology)["error"]
    assert error["code"] == "INVALID_IDENTIFIER"
    assert code in error["details"]["warnings"]
    assert "expected_check_digit" not in error["details"]
    assert error["message"] != "This value is not a supported identifier."


def test_malformed_provider_id_is_a_400(client: TestClient, as_editor: None) -> None:
    error = _resolve(client, 400, raw_code="abc", scheme="TMDB_MOVIE")["error"]
    assert error["details"]["warnings"] == ["MALFORMED_PROVIDER_ID"]
    assert error["details"]["loc"] == ["body", "raw_code"]


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"raw_code": "   "}, "blank_identifier"),
        ({"raw_code": "9781000000108", "media_hint": "MUSIC"}, "literal_error"),
        ({"raw_code": "9781000000108", "dry_run": True}, "extra_forbidden"),
        ({"raw_code": "900001", "scheme": "TMDB_MOVIE", "addon": "12"}, "addon_requires_barcode"),
    ],
)
def test_bad_request_shapes_are_422(
    client: TestClient, as_editor: None, body: dict[str, Any], code: str
) -> None:
    r = client.post(RESOLVE, json=body)
    assert r.status_code == 422, r.text
    assert r.json()["error"]["details"]["errors"][0]["code"] == code


def test_read_scope_suffices_and_unauthenticated_is_401(
    client: TestClient, set_actor: SetActor, catalog_db: Database
) -> None:
    set_actor(fixture_agent(READ_AGENT))
    assert client.post(RESOLVE, json={"raw_code": "9781000000108"}).status_code == 200
    set_actor(None)
    assert client.post(RESOLVE, json={"raw_code": "9781000000108"}).status_code == 401


# --------------------------------------------------------------------------- batch


def _table_counts(db: Database) -> dict[str, Any]:
    with db.read() as session:
        tables = session.execute(
            text("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")
        ).scalars()
        out: dict[str, Any] = {}
        for table in tables:
            out[table] = session.execute(text(f'SELECT count(*) FROM "{table}"')).scalar_one()
        out["max_audit_seq"] = session.execute(
            text("SELECT max(seq) FROM audit_events")
        ).scalar_one()
        return out


def test_batch_mixed_codes_keep_order_and_write_nothing(
    client: TestClient, as_editor: None, catalog_db: Database
) -> None:
    before = _table_counts(catalog_db)
    codes = [
        {"raw_code": "9781000000108", "media_hint": "BOOK"},
        {"raw_code": UNKNOWN_UPC, "media_hint": "BOOK"},
        {"raw_code": "036000291453", "symbology": "UPC_A"},
        {"raw_code": "087000000193"},
        {"raw_code": "not-a-barcode"},
        {"raw_code": "900001", "scheme": "TMDB_MOVIE"},
        {"raw_code": "08501103", "symbology": "UPC_E"},
    ]
    r = client.post(
        BATCH,
        json={"codes": codes},
        headers={"Idempotency-Key": "ignored-on-reads", "X-Request-ID": "req_batch1"},
    )
    assert r.status_code == 200, r.text
    results = r.json()["results"]
    assert len(results) == len(codes)
    assert results[0]["match_status"] == "OWNED"
    assert results[1]["match_status"] == "NONE"
    assert "TRY_INSIDE_ISBN" in _codes(results[1])
    error = results[2]["error"]
    assert error["code"] == "INVALID_IDENTIFIER"
    assert error["details"]["expected_check_digit"] == "2"
    assert error["details"]["loc"] == ["body", "codes", 2, "raw_code"]
    assert error["request_id"] == "req_batch1"
    assert results[3]["needs_review"] is True and len(results[3]["matches"]) == 2
    assert results[4]["error"]["details"]["warnings"] == ["UNRECOGNIZED_CHARACTERS"]
    assert results[5]["match_status"] == "CANDIDATES"
    assert results[6]["match_status"] == "KNOWN_RELEASE"
    assert _table_counts(catalog_db) == before


def test_batch_item_equals_the_single_route(client: TestClient, as_editor: None) -> None:
    code = {"raw_code": "0085000000229", "symbology": "EAN_13", "media_hint": "FILM"}
    (batched,) = client.post(BATCH, json={"codes": [code]}).json()["results"]
    assert batched == _resolve(client, **code)
    bad = {"raw_code": "036000291453"}
    (batched_error,) = client.post(BATCH, json={"codes": [bad]}).json()["results"]
    single = client.post(RESOLVE, json=bad).json()["error"]
    batched_error["error"]["details"]["loc"] = ["body", "raw_code"]
    assert {k: v for k, v in batched_error["error"].items() if k != "request_id"} == {
        k: v for k, v in single.items() if k != "request_id"
    }


@pytest.mark.parametrize("count", [0, 51])
def test_batch_size_is_1_to_50(client: TestClient, as_editor: None, count: int) -> None:
    r = client.post(BATCH, json={"codes": [{"raw_code": UNKNOWN_UPC}] * count})
    assert r.status_code == 422
    assert r.json()["error"]["details"]["errors"][0]["loc"] == ["body", "codes"]


def test_batch_of_50_is_accepted(client: TestClient, as_editor: None) -> None:
    r = client.post(BATCH, json={"codes": [{"raw_code": UNKNOWN_UPC}] * 50})
    assert r.status_code == 200
    assert len(r.json()["results"]) == 50


def test_ambiguous_8_digit_code_finds_the_upc_e_reading_too(
    client: TestClient, as_editor: None
) -> None:
    """M3 review R1-03: a typed 8-digit code valid as EAN-8 *and* UPC-E (no symbology) looks up
    both readings, like search does, so the stored UPC-E Release is found."""
    result = _resolve(client, raw_code="08501103")
    assert "AMBIGUOUS_8_DIGIT" in _codes(result)
    assert result["classification"]["scheme"] == "EAN_8"  # the stored reading is unchanged
    assert result["match_status"] == "KNOWN_RELEASE"
    assert _release_ids(result) == [GH_DVD]
    searched = client.get("/api/v1/search", params={"q": "08501103"}).json()
    assert searched["total"] >= 1  # search already matched both readings (§8.23)


# --------------------------------------------------------------------------- PROVIDERS_OFF


def _providers_off(result: dict[str, Any]) -> list[dict[str, Any]]:
    return [w for w in result["warnings"] if w["code"] == "PROVIDERS_OFF"]


def test_no_provider_enabled_warns_providers_off(client: TestClient, as_editor: None) -> None:
    result = _resolve(client, raw_code=UNKNOWN_UPC, symbology="UPC_A", media_hint="FILM")
    assert result["match_status"] == "NONE"
    (warning,) = _providers_off(result)
    assert warning["details"] == {"reason": "none_enabled"}
    assert warning["message"]


def test_offline_with_nothing_cached_warns_providers_off(
    app: FastAPI, client: TestClient, catalog_db: Database, as_editor: None
) -> None:
    _install(app, catalog_db, Upstream(), ("openlibrary",))
    app.state.providers.settings = app.state.providers.settings.model_copy(
        update={"providers_offline": True}
    )
    result = _resolve(client, raw_code="9781000000306", symbology="EAN_13", media_hint="BOOK")
    assert result["match_status"] == "NONE"
    (warning,) = _providers_off(result)
    assert warning["details"] == {"reason": "offline"}
    assert "PROVIDER_UNAVAILABLE" in _codes(result)  # existing behaviour is unchanged


def test_enabled_provider_with_no_answer_does_not_warn(
    app: FastAPI, client: TestClient, catalog_db: Database, as_editor: None
) -> None:
    _install(app, catalog_db, Upstream(), ("openlibrary", "tmdb"))
    result = _resolve(client, raw_code=UNKNOWN_UPC, symbology="UPC_A", media_hint="FILM")
    assert result["match_status"] == "NONE"
    assert _providers_off(result) == []


def test_local_match_never_warns_providers_off(client: TestClient, as_editor: None) -> None:
    result = _resolve(client, raw_code="9781000000108", symbology="EAN_13", media_hint="BOOK")
    assert result["match_status"] == "OWNED"
    assert _providers_off(result) == []
