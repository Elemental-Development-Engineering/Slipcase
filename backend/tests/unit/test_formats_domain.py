"""Format registry and release-format rules (INV-05, INV-08, INV-09)."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from accession.db.session import Database
from accession.domain.catalog import release_label
from accession.domain.formats import (
    BUILT_IN_CODES,
    BUILT_IN_FORMATS,
    MAX_RELEASE_FORMATS,
    FormatLine,
    custom_code_errors,
    format_patch_errors,
    holdings_incompatible_with,
    is_custom_code,
    ownership_kind_format_error,
    ownership_kind_format_errors,
    release_format_errors,
    verified_requires_format_error,
)


def codes(errors: list) -> list[str]:  # type: ignore[type-arg]
    return [e.code for e in errors]


def test_built_ins_equal_the_migration_seed(db: Database) -> None:
    with db.engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT code, display_name, kind, sort_order FROM media_formats "
                "WHERE built_in = 1 ORDER BY sort_order"
            )
        ).all()
    assert [tuple(r) for r in rows] == [
        (f.code, f.display_name, f.kind, f.sort_order) for f in BUILT_IN_FORMATS
    ]


@pytest.mark.parametrize(
    ("code", "ok"),
    [
        ("CUSTOM_LASERDISC", True),
        ("CUSTOM_A", True),
        ("CUSTOM_" + "X" * 32, True),
        ("CUSTOM_" + "X" * 33, False),
        ("CUSTOM_", False),
        ("CUSTOM_laserdisc", False),
        ("LASERDISC", False),
        ("DVD", False),
        ("CUSTOM_VHS-C", False),
    ],
)
def test_custom_code_pattern(code: str, ok: bool) -> None:
    assert is_custom_code(code) is ok
    assert codes(custom_code_errors(code)) == ([] if ok else ["invalid_custom_format_code"])


def test_no_built_in_looks_custom() -> None:
    assert not any(is_custom_code(c) for c in BUILT_IN_CODES)


def test_built_ins_are_immutable() -> None:
    assert codes(format_patch_errors("DVD", built_in=True)) == ["built_in_format_immutable"]
    assert codes(format_patch_errors("CUSTOM_VHS", built_in=False)) == []


def test_release_format_set_rules() -> None:
    known = BUILT_IN_CODES
    assert release_format_errors([FormatLine("BLU_RAY", 1), FormatLine("DVD", 1)], known) == []
    assert release_format_errors([FormatLine("DVD", None)], known) == []  # count unknown
    errors = release_format_errors(
        [FormatLine("DVD", 1), FormatLine("DVD", 2), FormatLine("VHS", 0)], known
    )
    assert [(e.loc, e.code) for e in errors] == [
        (("body", "formats", 1, "code"), "duplicate_format"),
        (("body", "formats", 2, "code"), "unknown_format_code"),
        (("body", "formats", 2, "quantity"), "invalid_quantity"),
    ]
    many = [FormatLine(f"CUSTOM_{i}") for i in range(MAX_RELEASE_FORMATS + 1)]
    assert "too_many_formats" in codes(release_format_errors(many, {f.code for f in many}))


@pytest.mark.parametrize(
    ("kind", "formats", "error"),
    [
        ("PHYSICAL", [], None),  # no formats yet: anything goes
        ("STOREFRONT_ENTITLEMENT", [], None),
        ("PHYSICAL", ["PHYSICAL"], None),
        ("PHYSICAL", ["DIGITAL"], "ownership_kind_incompatible_with_formats"),
        ("STOREFRONT_ENTITLEMENT", ["PHYSICAL"], "ownership_kind_incompatible_with_formats"),
        ("STOREFRONT_ENTITLEMENT", ["PHYSICAL", "DIGITAL"], None),  # disc + digital code
        ("OWNED_FILE", ["PHYSICAL"], None),  # a rip of the household disc
        ("OWNED_FILE", ["DIGITAL"], None),
    ],
)
def test_inv05_kind_vs_formats(kind: str, formats: list[str], error: str | None) -> None:
    assert ownership_kind_format_error(kind, formats) == error
    assert codes(ownership_kind_format_errors(kind, formats)) == ([error] if error else [])


def test_new_format_set_reports_the_holdings_it_would_break() -> None:
    holdings = {"h1": "PHYSICAL", "h2": "OWNED_FILE", "h3": "STOREFRONT_ENTITLEMENT"}
    assert holdings_incompatible_with(holdings, ["DIGITAL"]) == ["h1"]
    assert holdings_incompatible_with(holdings, ["PHYSICAL"]) == ["h3"]
    assert holdings_incompatible_with(holdings, []) == []


def test_inv08_verified_needs_a_format() -> None:
    assert codes(verified_requires_format_error("VERIFIED", 0)) == [
        "verified_release_requires_format"
    ]
    assert verified_requires_format_error("VERIFIED", 1) == []
    assert verified_requires_format_error("NEEDS_VERIFICATION", 0) == []


def test_release_label_falls_back_to_formats() -> None:
    assert release_label("Collector's box", None, ["DVD"]) == "Collector's box"
    assert release_label(None, "First edition", ["Hardcover"]) == "First edition"
    assert release_label(None, None, ["Blu-ray", "DVD"]) == "Blu-ray + DVD"
    assert release_label(None, None) == "Unidentified release"
    assert release_label(" ", None, []) == "Unidentified release"
