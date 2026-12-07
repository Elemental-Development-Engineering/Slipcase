"""Identifier attach, lookup and search rules (domain-model §4.4, §6, §8.1, §8.7-§8.10)."""

from __future__ import annotations

from typing import Any

import pytest

from accession.domain.identifier_rules import (
    BARCODE_SCHEMES,
    INPUT_SCHEMES,
    STORED_SCHEMES,
    IdentifierInput,
    IdentifierRejected,
    PreparedIdentifier,
    StoredIdentifier,
    collision_warning,
    find_collisions,
    find_same_owner,
    identifier_query_terms,
    isbn10_for_display,
    lookup_key,
    matches_evidence,
    owner_errors,
    prepare_identifier,
)


def prep(scheme: str, value: str, owner: Any = "RELEASE", **kw: Any) -> PreparedIdentifier:
    return prepare_identifier(IdentifierInput(scheme=scheme, value=value, **kw), owner)


def rejected(scheme: str, value: str, owner: Any = "RELEASE", **kw: Any) -> dict[str, Any]:
    with pytest.raises(IdentifierRejected) as info:
        prep(scheme, value, owner, **kw)
    return info.value.details


def warning_codes(p: PreparedIdentifier) -> list[str]:
    return [code for code, _ in p.warnings]


def test_scheme_sets_match_domain_model_enums() -> None:
    assert {
        "ISBN_13", "UPC_A", "EAN_13", "EAN_8", "GTIN_14", "OPEN_LIBRARY_WORK",
        "OPEN_LIBRARY_EDITION", "GOOGLE_BOOKS_VOLUME", "TMDB_MOVIE", "TMDB_TV", "CUSTOM",
    } == STORED_SCHEMES  # fmt: skip
    assert STORED_SCHEMES | {"ISBN_10", "UPC_E"} == INPUT_SCHEMES


# --------------------------------------------------------------------------- owner rules


@pytest.mark.parametrize(
    ("scheme", "owner", "work_type", "code"),
    [
        ("ISBN_10", "WORK", None, "identifier_scheme_requires_release"),
        ("UPC_A", "WORK", None, "identifier_scheme_requires_release"),
        ("OPEN_LIBRARY_EDITION", "WORK", None, "identifier_scheme_requires_release"),
        ("GOOGLE_BOOKS_VOLUME", "RELEASE", None, None),
        ("TMDB_MOVIE", "RELEASE", None, "identifier_scheme_requires_work"),
        ("OPEN_LIBRARY_WORK", "WORK", "BOOK", None),
        ("TMDB_TV", "WORK", "FILM", "identifier_scheme_incompatible_with_work_type"),
        ("TMDB_MOVIE", "WORK", "FILM", None),
        ("CUSTOM", "WORK", "BOOK", None),
        ("CUSTOM", "RELEASE", None, None),
    ],
)
def test_owner_by_scheme(scheme: str, owner: Any, work_type: str | None, code: str | None) -> None:
    assert [e.code for e in owner_errors(scheme, owner, work_type)] == ([code] if code else [])


# --------------------------------------------------------------------------- worked examples


def test_8_1_isbn10_typed_is_stored_as_isbn13() -> None:
    p = prep("ISBN_10", "0-00-000001-9")
    assert (p.scheme, p.input_scheme, p.raw_value) == ("ISBN_13", "ISBN_10", "0-00-000001-9")
    assert (p.normalized_value, p.match_key) == ("9780000000019", "09780000000019")
    assert p.validation_state == "VALID" and p.isbn_10 == "0000000019"
    assert warning_codes(p) == []


def test_8_1_scanned_isbn13() -> None:
    p = prep("EAN_13", "9780000000026", symbology="EAN_13", source="OPTICAL_SCAN")
    assert (p.scheme, p.input_scheme, p.symbology, p.source) == (
        "ISBN_13",
        "EAN_13",
        "EAN_13",
        "OPTICAL_SCAN",
    )
    assert p.match_key == "09780000000026" and p.isbn_10 == "0000000027"


def test_8_2_upc_match_keys() -> None:
    for code in ("099999000016", "099999000023", "099999000030"):
        p = prep("UPC_A", code)
        assert (p.scheme, p.normalized_value, p.match_key) == ("UPC_A", code, "00" + code)


def test_8_7_unknown_upc_and_invalid_code() -> None:
    p = prep("UPC_A", "099999000085", symbology="UPC_A", source="OPTICAL_SCAN")
    assert (p.scheme, p.input_scheme, p.normalized_value, p.match_key) == (
        "UPC_A",
        "UPC_A",
        "099999000085",
        "00099999000085",
    )
    details = rejected("UPC_A", "099999000105")
    assert details["expected_check_digit"] == "8"
    assert details["declared_scheme"] == "UPC_A" and details["loc"] == ["body", "value"]
    assert details["raw"] == "099999000105"
    flagged = prep("UPC_A", "099999000105", accept_invalid=True)
    assert (flagged.scheme, flagged.input_scheme, flagged.validation_state) == (
        "CUSTOM",
        "UPC_A",
        "INVALID_CHECKSUM",
    )
    assert (flagged.raw_value, flagged.normalized_value, flagged.match_key) == (
        "099999000105",
        "099999000105",
        None,
    )
    assert warning_codes(flagged) == ["IDENTIFIER_STORED_AS_CUSTOM"]


def test_accept_invalid_only_for_release_owners_and_checksums() -> None:
    rejected("UPC_A", "099999000105", "WORK", accept_invalid=True)
    details = rejected("GTIN_14", "90000000000003", accept_invalid=True)  # indicator 9
    assert "GTIN14_VARIABLE_MEASURE" in details["warnings"]
    assert "expected_check_digit" not in details
    rejected("UPC_A", "12345", accept_invalid=True)  # unsupported length


def test_8_8_upca_and_ean13_and_gtin14_share_one_match_key() -> None:
    a = prep("UPC_A", "099999000016", symbology="UPC_A")
    b = prep("EAN_13", "0099999000016", symbology="EAN_13")
    c = prep("GTIN_14", "00099999000016")
    assert {(p.scheme, p.normalized_value, p.match_key) for p in (a, b, c)} == {
        ("UPC_A", "099999000016", "00099999000016")
    }
    assert [b.input_scheme, c.input_scheme] == ["EAN_13", "GTIN_14"]
    stored = StoredIdentifier("i1", "RELEASE", "R3", a.scheme, a.normalized_value, a.match_key)
    assert find_same_owner(b, [stored]) is stored  # attaching again is a no-op (INV-19)
    assert find_same_owner(c, [stored]) is stored


def test_8_9_isbn_979_has_no_isbn10() -> None:
    p = prep("ISBN_13", "9791000000015", symbology="EAN_13")
    assert (p.scheme, p.match_key, p.isbn_10) == ("ISBN_13", "09791000000015", None)
    assert isbn10_for_display("ISBN_13", "9791000000015") is None


def test_8_10_addon_kept_only_as_evidence() -> None:
    separate = prep("ISBN_13", "9780000000033", symbology="EAN_13", addon="52495")
    typed = prep("ISBN_13", "9780000000033 52495")
    for p in (separate, typed):
        assert (p.raw_value, p.normalized_value, p.match_key) == (
            "9780000000033",
            "9780000000033",
            "09780000000033",
        )
        assert p.evidence == {"addon": {"symbology": "EAN_5", "value": "52495"}}
    evidence = prep("ISBN_13", "9780000000033", evidence={"device": "phone"}, addon="12")
    assert evidence.evidence == {
        "device": "phone",
        "addon": {"symbology": "EAN_2", "value": "12"},
    }


def test_upce_expands_and_declared_scheme_breaks_8_digit_ties() -> None:
    p = prep("UPC_E", "08501103")  # fixture: Glass Harbor DVD
    assert (p.scheme, p.input_scheme, p.normalized_value) == ("UPC_A", "UPC_E", "085000000113")
    assert p.symbology is None  # the declared scheme is a hint, not a recorded symbology


def test_reclassification_warns_but_digits_decide() -> None:
    p = prep("EAN_13", "9780000000019")  # an ISBN declared as plain EAN-13
    assert (p.scheme, p.input_scheme, warning_codes(p)) == ("ISBN_13", "EAN_13", [])
    p = prep("ISBN_13", "9780000000019", symbology="EAN_13")
    assert (p.scheme, p.input_scheme) == ("ISBN_13", "ISBN_13")
    p = prep("ISBN_13", "099999000016")
    assert p.scheme == "UPC_A"
    assert warning_codes(p) == ["IDENTIFIER_SCHEME_RECLASSIFIED"]
    assert p.warnings[0][1] == {"declared": "ISBN_13", "input_scheme": "UPC_A", "scheme": "UPC_A"}


def test_canonical_storage_satisfies_the_sql_consistency_checks() -> None:
    lengths = {"ISBN_13": 13, "UPC_A": 12, "EAN_13": 13, "EAN_8": 8, "GTIN_14": 14}
    for scheme, value in [
        ("ISBN_10", "0-00-000001-9"),
        ("UPC_E", "08501103"),
        ("EAN_13", "5010000000554"),
        ("GTIN_14", "15010000000551"),
        ("EAN_8", "96385074"),
    ]:
        p = prep(scheme, value)
        assert p.scheme in BARCODE_SCHEMES
        assert len(p.normalized_value) == lengths[p.scheme]
        assert p.match_key == p.normalized_value.zfill(14)


# --------------------------------------------------------------------------- providers / custom


@pytest.mark.parametrize(
    ("scheme", "value", "normalized"),
    [
        ("OPEN_LIBRARY_WORK", " ol90001w ", "OL90001W"),
        ("OPEN_LIBRARY_EDITION", "OL90001M", "OL90001M"),
        ("GOOGLE_BOOKS_VOLUME", "zYxW9AAAAcAAJ", "zYxW9AAAAcAAJ"),
        ("TMDB_MOVIE", "900001", "900001"),
        ("TMDB_TV", "90101", "90101"),
    ],
)
def test_provider_ids(scheme: str, value: str, normalized: str) -> None:
    p = prep(scheme, value)
    assert (p.scheme, p.input_scheme, p.normalized_value) == (scheme, scheme, normalized)
    assert (p.raw_value, p.match_key, p.validation_state) == (value, None, "UNCHECKED")


@pytest.mark.parametrize(
    ("scheme", "value"),
    [
        ("OPEN_LIBRARY_WORK", "OL90001M"),
        ("OPEN_LIBRARY_EDITION", "90001"),
        ("TMDB_MOVIE", "0"),
        ("TMDB_TV", "abc"),
        ("GOOGLE_BOOKS_VOLUME", "a b"),
    ],
)
def test_malformed_provider_ids_are_400(scheme: str, value: str) -> None:
    details = rejected(scheme, value)
    assert details["warnings"] == ["MALFORMED_PROVIDER_ID"]
    assert details["scheme_guess"] is None and details["declared_scheme"] == scheme


def test_custom_values_are_unchecked_and_labelled() -> None:
    p = prep("CUSTOM", "  CAT-0042 ", custom_label="Publisher catalogue no.")
    assert (p.scheme, p.normalized_value, p.raw_value) == ("CUSTOM", "CAT-0042", "  CAT-0042 ")
    assert (p.custom_label, p.validation_state, p.match_key) == (
        "Publisher catalogue no.",
        "UNCHECKED",
        None,
    )


# --------------------------------------------------------------------------- collisions / lookup


def stored(i: str, owner: str, p: PreparedIdentifier, kind: Any = "RELEASE") -> StoredIdentifier:
    return StoredIdentifier(i, kind, owner, p.scheme, p.normalized_value, p.match_key)


def test_collisions_across_owners_are_reported_not_merged() -> None:
    p = prep("UPC_A", "087000000193")  # fixture: two releases of different works
    rows = [stored("i1", "R-paper", p), stored("i2", "R-salt", p)]
    assert find_same_owner(p, rows[:1]) is rows[0]
    others = find_collisions(p, rows, owner=("RELEASE", "R-paper"))
    assert [r.owner_id for r in others] == ["R-salt"]
    warning = collision_warning(p, others)
    assert warning is not None and warning[0] == "IDENTIFIER_COLLISION"
    assert warning[1]["matches"] == [
        {
            "kind": "RELEASE",
            "id": "R-salt",
            "identifier_id": "i2",
            "scheme": "UPC_A",
            "normalized_value": "087000000193",
        }
    ]
    assert collision_warning(p, []) is None


def test_upca_and_ean8_with_the_same_gtin_collide_but_different_digits_do_not() -> None:
    upca = prep("UPC_A", "000096385074")
    ean8 = prep("EAN_8", "96385074")
    assert upca.match_key == ean8.match_key == "00000096385074"
    assert find_same_owner(ean8, [stored("i1", "R", upca)]) is not None
    isbn = prep("ISBN_13", "9780000000019")
    ean = prep("EAN_13", "5010000000554")
    assert find_collisions(isbn, [stored("i2", "R2", ean)]) == []


def test_invalid_custom_row_never_matches_a_valid_barcode() -> None:
    flagged = prep("UPC_A", "012345678903", accept_invalid=True)
    row = stored("i1", "R", flagged)
    valid = prep("UPC_A", "012345678905")
    assert find_collisions(valid, [row]) == []
    assert find_same_owner(prep("UPC_A", "012345678903", accept_invalid=True), [row]) is row


def test_lookup_keys() -> None:
    key = lookup_key("0099999000016", symbology="EAN_13")
    assert (key.match_key, key.scheme, key.normalized_value) == (
        "00099999000016",
        "UPC_A",
        "099999000016",
    )
    assert lookup_key("0-00-000001-9").match_key == "09780000000019"
    ol = lookup_key("ol90001w", scheme="OPEN_LIBRARY_WORK")
    assert (ol.match_key, ol.scheme, ol.normalized_value) == (None, "OPEN_LIBRARY_WORK", "OL90001W")
    custom = lookup_key("012345678903", scheme="CUSTOM")
    assert (custom.scheme, custom.normalized_value) == ("CUSTOM", "012345678903")
    with pytest.raises(IdentifierRejected) as info:
        lookup_key("099999000105")
    assert info.value.details["loc"] == ["query", "value"]
    assert info.value.details["expected_check_digit"] == "8"


def test_identifier_query_terms() -> None:
    assert identifier_query_terms("0099999000016") == ["099999000016"]
    assert identifier_query_terms("099999000016") == []  # already canonical
    assert identifier_query_terms("0-00-000001-9") == ["9780000000019"]  # ISBN-10 is indexed
    assert identifier_query_terms("9780000000019") == ["0000000019"]
    assert identifier_query_terms("lantern") == []
    assert identifier_query_terms("099999000105") == []  # invalid: searched as text only


def test_exact_identifier_evidence() -> None:
    p = prep("UPC_A", "099999000016")
    rows = [stored("i1", "R3", p)]
    assert matches_evidence([{"scheme": "EAN_13", "value": "0099999000016"}], rows)
    assert matches_evidence([{"value": "00099999000016"}], rows)
    assert not matches_evidence([{"value": "099999000023"}], rows)
    assert not matches_evidence([{"value": "099999000017"}], rows)  # bad check digit
    assert not matches_evidence([{"scheme": "UPC_A"}], rows)
    assert not matches_evidence([], rows)
