"""Unit tests for accession.domain.identifiers.

Expected values come from an independent check-digit helper (below) or from a few constants
verified by hand against published examples; fictional numbers are used elsewhere.
"""

from __future__ import annotations

import pytest

from accession.domain.identifiers import (
    ClassifiedIdentifier,
    IdentifierScheme,
    ValidationState,
    classify,
    gtin14,
    gtin_check_digit,
    gtin_is_valid,
    isbn10_check_digit,
    isbn10_is_valid,
    isbn10_to_isbn13,
    isbn13_to_isbn10,
    split_addon,
    strip_separators,
    upca_to_upce,
    upce_to_upca,
)

S = IdentifierScheme
V = ValidationState


# ---- independent helpers (deliberately a different formulation than the module) ----


def mod10(body: str) -> str:
    """GTIN check digit: weights 3,1,3,1... counted from the left of a body whose length parity
    decides the first weight (the rightmost body digit always has weight 3)."""
    first = 3 if len(body) % 2 == 1 else 1
    total = sum(int(c) * (first if i % 2 == 0 else 4 - first) for i, c in enumerate(body))
    return str(-total % 10)


def mod11(body9: str) -> str:
    """ISBN-10 check digit using weights 1..9 from the left (check = sum mod 11)."""
    total = sum((i + 1) * int(c) for i, c in enumerate(body9))
    r = total % 11
    return "X" if r == 10 else str(r)


def with_check(body: str) -> str:
    return body + mod10(body)


def ean13(body12: str) -> str:
    return with_check(body12)


def cls(raw: str, sym: str | None = None, hint: str | None = None) -> ClassifiedIdentifier:
    return classify(raw, sym, hint)  # type: ignore[arg-type]


# ---- hand-verified constants -----------------------------------------------------------------


def test_published_examples() -> None:
    assert isbn10_is_valid("0306406152")  # classic ISBN-10 example
    assert isbn10_is_valid("080442957X")  # classic ISBN-10 with X check digit
    assert gtin_is_valid("9780306406157")  # ISBN-13 of 0-306-40615-2
    assert gtin_is_valid("036000291452")  # UPC-A example
    assert gtin_is_valid("4006381333931")  # EAN-13 example
    assert gtin_is_valid("73513537")  # EAN-8 example
    assert gtin_is_valid("10012345678902")  # GTIN-14 example
    assert upce_to_upca("04252614") == "042100005264"  # published UPC-E <-> UPC-A pair


# ---- separators ----


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("978-0-306-40615-7", "9780306406157"),
        ("978 0 306 40615 7", "9780306406157"),
        ("  0-306-40615-2\n", "0306406152"),
        ("0\u2013306\u201340615\u20132", "0306406152"),
        ("", ""),
    ],
)
def test_strip_separators(raw: str, expected: str) -> None:
    assert strip_separators(raw) == expected


def test_separators_stripped_and_raw_preserved() -> None:
    r = cls("978-0-306-40615-7", "EAN-13")
    assert r.raw == "978-0-306-40615-7"
    assert r.normalized_value == "9780306406157"
    assert r.validation_state is V.VALID


# ---- check digits ----


def test_gtin_check_digit_matches_independent_helper() -> None:
    for body in ("0360002914", "03600029145", "978000000000", "1001234567890", "7351353"):
        assert gtin_check_digit(body) == mod10(body)


def test_isbn10_check_digit_matches_independent_helper_incl_x() -> None:
    seen_x = False
    for n in range(0, 2000):
        body = f"{n:09d}"
        assert isbn10_check_digit(body) == mod11(body)
        seen_x |= mod11(body) == "X"
    assert seen_x


def test_isbn10_x_must_be_uppercase_valid_and_last() -> None:
    assert isbn10_is_valid("080442957X")
    assert not isbn10_is_valid("080442957x")  # normalization uppercases before validating
    assert not isbn10_is_valid("08044295X7")
    r = cls("0-8044-2957-x")
    assert r.scheme is S.ISBN_10
    assert r.normalized_value == "080442957X"
    assert r.validation_state is V.VALID


def test_isbn10_wrong_check_digit() -> None:
    assert not isbn10_is_valid("0306406153")
    r = cls("0306406153")
    assert r.scheme is S.ISBN_10
    assert r.validation_state is V.INVALID_CHECKSUM
    assert r.normalized_value == "0306406153"  # not repaired
    assert r.match_keys == []
    assert r.equivalents == {}


@pytest.mark.parametrize("bad", ["", "abc", "12"])
def test_check_digit_functions_reject_bad_bodies(bad: str) -> None:
    with pytest.raises(ValueError, match="body"):
        isbn10_check_digit(bad)


def test_gtin_check_digit_rejects_non_digits() -> None:
    with pytest.raises(ValueError, match="digits"):
        gtin_check_digit("12a")


@pytest.mark.parametrize(
    "body",
    ["900000000001", "978000000001", "978100000002", "400000000001", "0000000000001"],
)
def test_wrong_check_digit_never_valid(body: str) -> None:
    good = with_check(body[:12]) if len(body) >= 12 else with_check(body)
    assert gtin_is_valid(good)
    bad = good[:-1] + str((int(good[-1]) + 1) % 10)
    assert not gtin_is_valid(bad)


# ---- ISBN-10 <-> ISBN-13 ------------------------------------------------------------------------


def test_isbn10_to_13_known_pairs() -> None:
    assert isbn10_to_isbn13("0306406152") == "9780306406157"
    x13 = isbn10_to_isbn13("080442957X")
    assert x13 == with_check("978080442957")
    assert x13 is not None
    assert isbn13_to_isbn10(x13) == "080442957X"


def test_isbn_roundtrip_many() -> None:
    for n in range(0, 500):
        i10 = f"{n:09d}" + mod11(f"{n:09d}")
        i13 = isbn10_to_isbn13(i10)
        assert i13 == with_check("978" + i10[:9])
        assert i13 is not None
        assert isbn13_to_isbn10(i13) == i10


def test_979_has_no_isbn10_and_is_never_fabricated() -> None:
    i13 = with_check("979100000001")
    assert isbn13_to_isbn10(i13) is None
    r = cls(i13, "EAN-13")
    assert r.scheme is S.ISBN_13
    assert r.validation_state is V.VALID
    assert S.ISBN_10 not in r.equivalents
    assert r.match_keys == ["0" + i13]


def test_978_isbn13_exposes_isbn10_equivalent() -> None:
    r = cls("9780306406157", "EAN-13", "book")
    assert r.scheme is S.ISBN_13
    assert r.equivalents[S.ISBN_10] == "0306406152"
    assert r.match_keys == ["09780306406157"]
    assert r.warnings == []


def test_isbn10_classified_with_isbn13_match_key() -> None:
    r = cls("0306406152")
    assert r.scheme is S.ISBN_10
    assert r.equivalents == {S.ISBN_13: "9780306406157"}
    assert r.match_keys == cls("9780306406157").match_keys


def test_invalid_isbn_conversions_refused() -> None:
    assert isbn10_to_isbn13("0306406153") is None
    assert isbn10_to_isbn13("12345") is None
    assert isbn13_to_isbn10("9780306406158") is None
    assert isbn13_to_isbn10("0306406152") is None


def test_isbn13_invalid_not_repaired() -> None:
    r = cls("9780306406158")
    assert r.scheme is S.ISBN_13
    assert r.validation_state is V.INVALID_CHECKSUM
    assert r.normalized_value == "9780306406158"
    assert r.match_keys == []
    assert r.equivalents == {}


def test_978_979_prefix_classifies_ean13_as_isbn13_but_other_prefix_stays_ean13() -> None:
    assert cls(ean13("978000000001")).scheme is S.ISBN_13
    assert cls(ean13("979000000001")).scheme is S.ISBN_13
    assert cls(ean13("977000000001")).scheme is S.EAN_13  # ISSN range, not ISBN
    assert cls(ean13("400000000001")).scheme is S.EAN_13


# ---- UPC-A / EAN-13 equivalence -----------------------------------------------------------------


def test_upca_ean13_share_match_key_and_keep_scheme() -> None:
    upca = "036000291452"
    ean = "0" + upca
    a, e = cls(upca, "UPC-A"), cls(ean, "EAN-13")
    assert a.scheme is S.UPC_A
    assert e.scheme is S.EAN_13
    assert a.match_keys == e.match_keys == ["00036000291452"]
    assert a.normalized_value == upca
    assert e.normalized_value == ean
    assert a.equivalents == {S.EAN_13: ean}
    assert e.equivalents == {S.UPC_A: upca}


def test_gtin14_equivalence_with_ean13_and_upca() -> None:
    g = cls("00036000291452")
    assert g.scheme is S.GTIN_14
    assert g.match_keys == cls("036000291452").match_keys
    assert g.equivalents == {S.EAN_13: "0036000291452"}


def test_gtin14_with_nonzero_indicator() -> None:
    r = cls("10012345678902")
    assert r.scheme is S.GTIN_14
    assert r.validation_state is V.VALID
    assert r.match_keys == ["10012345678902"]
    assert r.equivalents == {}
    assert cls("10012345678903").validation_state is V.INVALID_CHECKSUM


def test_gtin14_helper() -> None:
    assert gtin14("036000291452") == "00036000291452"
    assert gtin14("73513537") == "00000073513537"
    assert gtin14("10012345678902") == "10012345678902"
    assert gtin14("036000291453") is None


def test_ean8() -> None:
    r = cls("73513537", "EAN-8")
    assert r.scheme is S.EAN_8
    assert r.validation_state is V.VALID
    assert r.match_keys == ["00000073513537"]
    bad = cls("73513538", "EAN-8")
    assert bad.validation_state is V.INVALID_CHECKSUM
    assert bad.normalized_value == "73513538"


def test_invalid_upca_not_repaired() -> None:
    r = cls("036000291453", "UPC-A")
    assert r.scheme is S.UPC_A
    assert r.validation_state is V.INVALID_CHECKSUM
    assert r.normalized_value == "036000291453"
    assert r.match_keys == []


# ---- UPC-E ----


@pytest.mark.parametrize(
    ("d6", "expected_body"),
    [
        ("123450", "0" + "12000" + "00345"),
        ("123451", "0" + "12100" + "00345"),
        ("123452", "0" + "12200" + "00345"),
        ("123453", "0" + "12300" + "00045"),
        ("123454", "0" + "12340" + "00005"),
        ("123455", "0" + "12345" + "00005"),
        ("123456", "0" + "12345" + "00006"),
        ("123457", "0" + "12345" + "00007"),
        ("123458", "0" + "12345" + "00008"),
        ("123459", "0" + "12345" + "00009"),
    ],
)
@pytest.mark.parametrize("ns", ["0", "1"])
def test_upce_expansion_each_last_digit_class(ns: str, d6: str, expected_body: str) -> None:
    body = ns + expected_body[1:]
    upca = with_check(body)
    upce = ns + d6 + upca[-1]
    assert upce_to_upca(upce) == upca
    r = cls(upce, "UPC-E")
    assert r.scheme is S.UPC_E
    assert r.validation_state is V.VALID
    assert r.normalized_value == upce
    assert r.match_keys == ["00" + upca]
    assert r.equivalents == {S.UPC_A: upca, S.EAN_13: "0" + upca}


def test_upce_matches_same_product_as_upca() -> None:
    assert cls("04252614", "UPC-E").match_keys == cls("042100005264", "UPC-A").match_keys


def test_upce_invalid_check_digit() -> None:
    r = cls("04252615", "UPC-E")
    assert r.scheme is S.UPC_E
    assert r.validation_state is V.INVALID_CHECKSUM
    assert r.match_keys == []
    assert r.normalized_value == "04252615"


def test_upce_number_system_not_0_or_1_unsupported() -> None:
    assert upce_to_upca("24252615") is None
    r = cls("24252615", "UPC-E")
    assert r.scheme is S.UPC_E
    assert r.validation_state is V.UNSUPPORTED
    assert r.match_keys == []


def test_upce_six_digit_unsupported() -> None:
    assert upce_to_upca("425261") is None
    assert cls("425261", "UPC-E").validation_state is V.UNSUPPORTED


def test_eight_digits_without_symbology() -> None:
    assert cls("73513537").scheme is S.EAN_8  # not UPC-E expandable
    r = cls("04252614")  # only valid as UPC-E (EAN-8 check fails)
    assert r.scheme is S.UPC_E
    assert r.validation_state is V.VALID


def test_eight_digits_ambiguous_prefers_ean8_with_warning() -> None:
    found = None
    for n in range(0, 10_000_000):
        s = f"0{n:07d}"
        if gtin_is_valid(s) and (u := upce_to_upca(s)) is not None and gtin_is_valid(u):
            found = s
            break
    assert found is not None
    r = cls(found)
    assert r.scheme is S.EAN_8
    assert "AMBIGUOUS_8_DIGIT" in r.warnings
    assert cls(found, "UPC-E").scheme is S.UPC_E
    assert cls(found, "EAN-8").scheme is S.EAN_8


# ---- add-ons ----


def test_addon_whitespace_separated() -> None:
    isbn = ean13("978000000000")
    r = cls(f"{isbn} 51299", "EAN-13")
    assert r.scheme is S.ISBN_13
    assert r.normalized_value == isbn
    assert r.addon == "51299"
    assert r.match_keys == ["0" + isbn]
    assert r.raw == f"{isbn} 51299"
    assert r.validation_state is V.VALID


def test_addon_two_digit_and_hyphenated_isbn() -> None:
    r = cls("978-0-306-40615-7 12")
    assert r.normalized_value == "9780306406157"
    assert r.addon == "12"


@pytest.mark.parametrize(("sym", "n"), [("EAN-13+5", 5), ("EAN-13+2", 2), ("EAN-13 add-on 5", 5)])
def test_addon_declaring_symbology_rejected(sym: str, n: int) -> None:
    isbn = ean13("978000000005")
    for value in (isbn + "52495"[:n], isbn):  # with or without the add-on digits
        r = cls(value, sym)
        assert r.validation_state is V.UNSUPPORTED
        assert r.match_keys == []
        assert "ADDON_SYMBOLOGY_UNSUPPORTED" in r.warnings


def test_addon_declaring_upca_symbology_rejected() -> None:
    r = cls("036000291452" + "51299", "UPC-A+5")
    assert r.validation_state is V.UNSUPPORTED
    assert "ADDON_SYMBOLOGY_UNSUPPORTED" in r.warnings


def test_unflagged_15_or_18_digits_not_split() -> None:
    isbn = ean13("978000000005")
    for tail in ("12", "51299"):
        r = cls(isbn + tail)
        assert r.validation_state is V.UNSUPPORTED
        assert r.addon is None
        assert r.match_keys == []
        assert "POSSIBLE_ADDON_UNCONFIRMED" in r.warnings


def test_spaced_isbn_not_mistaken_for_addon() -> None:
    r = cls("978 0 306 40615 7")
    assert r.normalized_value == "9780306406157"
    assert r.addon is None


def test_addon_only_scan_unsupported() -> None:
    r = cls("51299", "EAN-5")
    assert r.validation_state is V.UNSUPPORTED
    assert r.scheme is None
    assert r.addon == "51299"
    assert r.match_keys == []


def test_addon_never_in_normalized_or_keys() -> None:
    r = cls("9780306406157 51299")
    assert "51299" not in (r.normalized_value or "")
    assert all("51299" not in k for k in r.match_keys)


def test_split_addon_direct() -> None:
    assert split_addon("9780306406157 51299") == ("9780306406157", "51299")
    assert split_addon("9780306406157") == ("9780306406157", None)
    # Concatenated runs are never split, even if a symbology claims an add-on.
    assert split_addon("978030640615751299", "EAN-13+5") == ("978030640615751299", None)


def test_addon_with_invalid_main_still_reports_invalid() -> None:
    r = cls("9780306406158 51299")
    assert r.validation_state is V.INVALID_CHECKSUM
    assert r.addon == "51299"


# ---- garbage ----


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "---",
        "hello",
        "12345",
        "0306406152123456",
        "97803064061",
        "ABCDEFGHIJKLM",
        "1" * 40,
    ],
)
def test_garbage_is_unsupported(raw: str) -> None:
    r = cls(raw, "EAN-13")
    assert r.validation_state is V.UNSUPPORTED
    assert r.scheme is None
    assert r.normalized_value is None
    assert r.match_keys == []
    assert r.equivalents == {}
    assert r.raw == raw


def test_x_in_wrong_place_is_unsupported_with_warning() -> None:
    r = cls("08X4429570")
    assert r.validation_state is V.UNSUPPORTED
    assert "X_ONLY_VALID_AS_ISBN10_CHECK_DIGIT" in r.warnings


def test_x_in_13_digit_code_unsupported() -> None:
    assert cls("978030640615X").validation_state is V.UNSUPPORTED


def test_non_ascii_digits_rejected() -> None:
    assert cls("٩٧٨٠٣٠٦٤٠٦١٥٧").scheme is None


# ---- hints ----


def test_book_hint_with_cover_upc_warns_but_does_not_change_scheme() -> None:
    r = cls("036000291452", "UPC-A", "book")
    assert r.scheme is S.UPC_A
    assert r.validation_state is V.VALID
    assert "BOOK_HINT_NON_ISBN" in r.warnings


def test_book_hint_with_isbn_has_no_warning() -> None:
    assert cls("9780306406157", "EAN-13", "book").warnings == []
    assert cls("9780306406157", "EAN-13", "any").warnings == []
    assert cls("9780306406157", "EAN-13", None).warnings == []


def test_video_hint_with_isbn_warns() -> None:
    assert "ISBN_WITH_VIDEO_HINT" in cls("9780306406157", "EAN-13", "video").warnings
    assert "ISBN_WITH_VIDEO_HINT" in cls("0306406152", None, "video").warnings


def test_video_hint_with_upc_no_warning() -> None:
    assert cls("036000291452", "UPC-A", "video").warnings == []


# ---- misc ----


def test_classify_results_do_not_share_mutable_state() -> None:
    a = cls("9780306406157")
    b = cls("9780306406157")
    a.match_keys.append("zzz")
    assert b.match_keys == ["09780306406157"]


# ---- decoder disagreement (ADR-0012 scanner spike) ----------------------------------------------


def test_upca_arrives_as_ean13_or_upca_same_key_and_noted() -> None:
    upca = with_check("07812345098")
    a = cls(upca, "upc_a")
    e = cls("0" + upca, "ean_13")
    assert a.validation_state is e.validation_state is V.VALID
    assert a.match_keys == e.match_keys == ["00" + upca]
    assert e.scheme is S.EAN_13  # original scheme preserved...
    assert e.equivalents[S.UPC_A] == upca  # ...but it is a UPC-A
    assert "UPC_A_AS_EAN13" in e.warnings
    assert "UPC_A_AS_EAN13" not in a.warnings


def test_upca_as_ean13_with_check_digit_computed() -> None:
    upca = with_check("78123450987"[:11])
    e = cls("0" + upca, "EAN_13")
    assert e.match_keys == cls(upca, "UPC_A").match_keys


def test_upce_eight_digits_and_expanded_13_digit_form() -> None:
    eight = cls("01234558", "upc_e")
    expanded13 = cls("0012345000058", "upc_e")
    expanded12 = cls("012345000058", "upc_e")
    for r in (eight, expanded13, expanded12):
        assert r.scheme is S.UPC_E
        assert r.validation_state is V.VALID
        assert r.normalized_value == "01234558"
        assert r.match_keys == ["00012345000058"]
        assert r.equivalents[S.UPC_A] == "012345000058"
    assert "UPCE_EXPANDED_INPUT" in expanded13.warnings
    assert upce_to_upca("01234558") == "012345000058"


def test_upca_to_upce_roundtrip_all_patterns() -> None:
    for ns in "01":
        for d6 in ("123450", "123451", "123452", "123453", "123454", "123455", "123459"):
            upca = with_check(ns + upce_to_upca(ns + d6 + "0")[1:11])  # type: ignore[index]
            upce = upca_to_upce(upca)
            assert upce is not None
            assert upce_to_upca(upce) == upca


def test_upca_to_upce_not_compressible() -> None:
    assert upca_to_upce("036000291452") is None
    assert upca_to_upce("036000291453") is None  # invalid check digit
    assert upca_to_upce("236000291452") is None


def test_expanded_upce_not_compressible_falls_back_to_gtin() -> None:
    r = cls("0036000291452", "upc_e")
    assert r.scheme is S.EAN_13
    assert r.validation_state is V.VALID


@pytest.mark.parametrize("sym", ["ean_13", "EAN_13", "EAN-13", "ean13", "Ean 13"])
def test_symbology_spelling_variants(sym: str) -> None:
    assert cls("9780306406157", sym).scheme is S.ISBN_13
    assert cls("9780306406157" + "51299", sym + "+5").validation_state is V.UNSUPPORTED


@pytest.mark.parametrize("sym", ["upc_e", "UPC_E", "UPC-E", "upce"])
def test_upce_symbology_variants(sym: str) -> None:
    assert cls("04252614", sym).scheme is S.UPC_E


@pytest.mark.parametrize("sym", ["ean_8", "EAN_8", "EAN-8"])
def test_ean8_symbology_variants(sym: str) -> None:
    assert cls("73513537", sym).scheme is S.EAN_8


def test_symbology_is_evidence_not_truth() -> None:
    # Claims UPC-E but only valid as EAN-8 (number system 7 is not expandable).
    r = cls("73513537", "upc_e")
    assert r.scheme is S.EAN_8
    assert r.validation_state is V.VALID
    assert "SYMBOLOGY_MISMATCH" in r.warnings
    # Claims EAN-8 but only valid as UPC-E.
    r2 = cls("04252614", "ean_8")
    assert r2.scheme is S.UPC_E
    assert "SYMBOLOGY_MISMATCH" in r2.warnings
    # Length wins over symbology claims.
    assert cls("9780306406157", "upc_a").scheme is S.ISBN_13
    assert cls("036000291452", "ean_13").scheme is S.UPC_A
    # Neither valid: stays invalid, nothing repaired.
    bad = cls("73513538", "upc_e")
    assert bad.validation_state is not V.VALID
    assert bad.match_keys == []


def test_eight_digit_typed_code_decided_by_check_digit_and_hint() -> None:
    assert cls("73513537", None, "video").scheme is S.EAN_8
    assert cls("04252614", None, "video").scheme is S.UPC_E
    assert cls("04252614", None, "book").scheme is S.UPC_E


# --------------------------------------------------------------------------- canonical storage form
# docs/domain-model.md §6: ISBN-10 → ISBN-13; 0-prefixed EAN-13 and UPC-E → UPC-A; GTIN-14
# indicator 0 → 13 digits; invalid codes have no canonical form.


def _gtin(body: str) -> str:
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body)))
    return body + str((10 - total % 10) % 10)


def test_canonical_isbn10_to_isbn13() -> None:
    from accession.domain.identifiers import IdentifierScheme, classify

    isbn13 = _gtin("978000000001")
    isbn10_body = isbn13[3:12]
    check = sum((10 - i) * int(d) for i, d in enumerate(isbn10_body)) % 11
    isbn10 = isbn10_body + ("X" if (11 - check) % 11 == 10 else str((11 - check) % 11))
    ci = classify(isbn10, None, "book")
    assert ci.scheme is IdentifierScheme.ISBN_10
    assert ci.canonical() == (IdentifierScheme.ISBN_13, isbn13)


def test_canonical_zero_prefixed_ean13_is_upca() -> None:
    from accession.domain.identifiers import IdentifierScheme, classify

    upca = _gtin("07812345098")
    via_ean = classify("0" + upca, "ean_13", None)
    via_upca = classify(upca, "upc_a", None)
    assert via_ean.canonical() == via_upca.canonical() == (IdentifierScheme.UPC_A, upca)


def test_canonical_upce_8_and_expanded_forms_agree() -> None:
    from accession.domain.identifiers import IdentifierScheme, classify, upce_to_upca

    upce = "01234558"
    upca = upce_to_upca(upce)
    assert upca is not None
    eight = classify(upce, "upc_e", None)
    expanded = classify("0" + upca, "upc_e", None)
    assert eight.canonical() == expanded.canonical() == (IdentifierScheme.UPC_A, upca)


def test_canonical_gtin14_indicator_zero() -> None:
    from accession.domain.identifiers import IdentifierScheme, classify

    ean = _gtin("400638133393")
    ci = classify("0" + ean, "itf_14", None)
    assert ci.canonical() == (IdentifierScheme.EAN_13, ean)


def test_canonical_979_and_plain_ean13_unchanged() -> None:
    from accession.domain.identifiers import IdentifierScheme, classify

    isbn979 = _gtin("979888776655")
    assert classify(isbn979, "ean_13", None).canonical() == (IdentifierScheme.ISBN_13, isbn979)
    ean = _gtin("400638133393")
    assert classify(ean, "ean_13", None).canonical() == (IdentifierScheme.EAN_13, ean)


def test_canonical_none_for_invalid_checksum() -> None:
    from accession.domain.identifiers import classify

    upca = _gtin("07812345098")
    bad = upca[:-1] + str((int(upca[-1]) + 1) % 10)
    assert classify(bad, "upc_a", None).canonical() is None


# ------------------------------------------------------------------------ R1-05 add-on edge cases


def test_upce_plus_ean2_never_merged() -> None:
    from accession.domain.identifiers import IdentifierScheme, classify

    ci = classify("01234558 12", "upc_e", None)
    assert ci.addon == "12"
    assert ci.scheme is IdentifierScheme.UPC_E
    assert ci.normalized_value == "01234558"


def test_upce_plus_ean5_never_merged() -> None:
    from accession.domain.identifiers import IdentifierScheme, classify

    ci = classify("01234558 52495", "upc_e", None)
    assert ci.addon == "52495"
    assert ci.scheme is IdentifierScheme.UPC_E


def test_upca_plus_ean2_never_merged() -> None:
    from accession.domain.identifiers import IdentifierScheme, classify

    upca = _gtin("03600029145")
    ci = classify(f"{upca} 12", None, None)
    assert ci.addon == "12"
    assert ci.scheme is IdentifierScheme.UPC_A
    assert ci.normalized_value == upca


def test_addon_split_flagged_when_concatenation_also_valid() -> None:
    from accession.domain.identifiers import classify, isbn10_is_valid

    # "01234558 12": the 10-char concatenation happens to be a valid ISBN-10.
    assert isbn10_is_valid("0123455812")
    ci = classify("01234558 12", None, None)
    assert "AMBIGUOUS_ADDON" in ci.warnings
    assert ci.addon == "12"


def test_no_valid_whole_string_reading_from_split_inputs_exhaustive() -> None:
    """Every valid UPC-E followed by any 2-digit token keeps the UPC-E as the main code."""
    from accession.domain.identifiers import classify, upce_to_upca

    for body in ("012345", "065100", "123450", "987654"):
        for ns in "01":
            for chk in "0123456789":
                code = ns + body + chk
                upca = upce_to_upca(code)
                if upca is None or _gtin(upca[:-1]) != upca:
                    continue
                for add in range(100):
                    ci = classify(f"{code} {add:02d}", None, None)
                    assert ci.addon == f"{add:02d}"
                    assert ci.normalized_value == code


def test_gtin14_indicator_9_unsupported() -> None:
    from accession.domain.identifiers import ValidationState, classify

    ci = classify(_gtin("9000000000000"), None, None)
    assert ci.validation_state is ValidationState.UNSUPPORTED
    assert "GTIN14_VARIABLE_MEASURE" in ci.warnings


def test_addon_symbology_never_yields_valid_identity_exhaustive() -> None:
    """R2-09/R3-01/R4-01: no add-on-declaring symbology ever produces a VALID identifier."""
    from accession.domain.identifiers import ValidationState, classify

    isbn = _gtin("978030640615")
    upca = _gtin("09999900001")
    cases = [
        (isbn, "EAN-13+5"),
        (upca, "UPC-A+2"),
        ("96385074", "EAN-8+5"),
        ("01234558", "UPC-E0+2"),
        (isbn, "EAN_13_ADDON_5"),
    ]
    for main, sym in cases:
        for add in ("", "00", "12", "51299"):
            ci = classify(main + add, sym, None)
            assert ci.validation_state is ValidationState.UNSUPPORTED, (main, add, sym)
            assert ci.match_keys == []
