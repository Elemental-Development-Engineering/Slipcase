"""Ambiguous 8-digit EAN-8/UPC-E readings (M3 review R1-03, R2-01, R2-02)."""

from accession.domain.identifier_rules import (
    StoredIdentifier,
    find_collisions,
    lookup_key,
    matches_evidence,
    reading_keys,
)

UPCE_ROW = StoredIdentifier(
    id="i1",
    owner_kind="RELEASE",
    owner_id="r1",
    scheme="UPC_A",
    normalized_value="085000000113",
    match_key="00085000000113",
    symbology="UPC_E",
)


def test_typed_ean8_also_matches_the_upce_reading() -> None:
    assert reading_keys("EAN_8", "00000008501103", None) == (("00085000000113",), ())
    assert reading_keys("EAN_8", "00000008501103", "EAN_8") == ((), ())  # scanned: no doubt


def test_upc_reading_loosely_matches_typed_ean8_rows_only() -> None:
    _, loose = reading_keys("UPC_A", "00085000000113", "UPC_E")
    assert loose == ("00000008501103",)
    key = lookup_key("08501103", None, "upc_e")
    typed = StoredIdentifier("i2", "RELEASE", "r2", "EAN_8", "08501103", "00000008501103", None)
    scanned = StoredIdentifier(
        "i3", "RELEASE", "r3", "EAN_8", "08501103", "00000008501103", "EAN_8"
    )
    assert [r.id for r in find_collisions(key, [typed, scanned])] == ["i2"]


def test_typed_scan_is_exact_evidence_for_the_upce_row() -> None:
    assert matches_evidence([{"value": "08501103"}], [UPCE_ROW])
    assert not matches_evidence([{"value": "08501103", "symbology": "ean_8"}], [UPCE_ROW])


def test_unambiguous_codes_get_no_extra_keys() -> None:
    assert reading_keys("UPC_A", "00012345678905", "UPC_A") == ((), ())  # not UPC-E compressible
    assert reading_keys("ISBN_13", "09780306406157", None) == ((), ())
