"""Media format registry and release-format rules (domain-model §3, §4.2; INV-05, INV-08, INV-09).

Pure: no DB, no HTTP. The SQL schema (migration ``0002``) enforces the shape of codes and the
immutability of built-ins; this module gives the service and the schemas the same rules with
stable field error codes, so a violation is a ``422`` with a precise code instead of an
``IntegrityError``.

* Built-in codes are fixed (:data:`BUILT_IN_FORMATS`, seeded by the migration).
* Custom codes match ``^CUSTOM_[A-Z0-9_]{1,32}$`` and, like built-ins, never change (D3). Only a
  custom format's ``display_name`` and ``sort_order`` are editable; its ``kind`` is fixed because
  INV-05 decisions depend on it.
* A Release lists each format at most once; ``quantity`` is ``NULL`` (count unknown) or ≥1.
* INV-05: with ≥1 format, a ``PHYSICAL`` Holding needs a ``PHYSICAL`` format and a
  ``STOREFRONT_ENTITLEMENT`` needs a ``DIGITAL`` one; ``OWNED_FILE`` fits any Release. A Release
  without formats accepts every kind (its format is simply not known yet).
* INV-08: a ``VERIFIED`` Release has ≥1 format.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal, get_args

from accession.errors import FieldError

__all__ = [
    "BUILT_IN_CODES",
    "BUILT_IN_FORMATS",
    "CUSTOM_CODE_PATTERN",
    "CUSTOM_SORT_ORDER",
    "FORMAT_KINDS",
    "MAX_RELEASE_FORMATS",
    "BuiltInFormat",
    "FormatKind",
    "FormatLine",
    "custom_code_errors",
    "format_patch_errors",
    "holdings_incompatible_with",
    "is_custom_code",
    "ownership_kind_format_error",
    "ownership_kind_format_errors",
    "release_format_errors",
    "verified_requires_format_error",
]

FormatKind = Literal["PHYSICAL", "DIGITAL"]
FORMAT_KINDS: Final = frozenset(get_args(FormatKind))

#: ``^CUSTOM_[A-Z0-9_]{1,32}$`` (domain-model §3).
CUSTOM_CODE_PATTERN: Final = r"^CUSTOM_[A-Z0-9_]{1,32}$"
_CUSTOM_CODE = re.compile(CUSTOM_CODE_PATTERN)

#: Default ``sort_order`` of a custom format (after every built-in, 10-140).
CUSTOM_SORT_ORDER: Final = 1000

#: Upper bound on ``formats[]`` of one Release (a box set rarely lists more than a few).
MAX_RELEASE_FORMATS: Final = 20

# Field error codes (stable; api-contract §8.11).
CODE_INVALID_CUSTOM = "invalid_custom_format_code"
CODE_BUILT_IN_IMMUTABLE = "built_in_format_immutable"
CODE_DUPLICATE_FORMAT = "duplicate_format"
CODE_TOO_MANY_FORMATS = "too_many_formats"
CODE_KIND_INCOMPATIBLE = "ownership_kind_incompatible_with_formats"
CODE_VERIFIED_NEEDS_FORMAT = "verified_release_requires_format"


@dataclass(frozen=True, slots=True)
class BuiltInFormat:
    code: str
    display_name: str
    kind: FormatKind
    sort_order: int


#: The seeded rows (must equal migration ``0002``'s seed; a test checks it).
BUILT_IN_FORMATS: Final[tuple[BuiltInFormat, ...]] = (
    BuiltInFormat("HARDCOVER", "Hardcover", "PHYSICAL", 10),
    BuiltInFormat("PAPERBACK", "Paperback", "PHYSICAL", 20),
    BuiltInFormat("MASS_MARKET_PAPERBACK", "Mass-market paperback", "PHYSICAL", 30),
    BuiltInFormat("OTHER_PRINT", "Other print", "PHYSICAL", 40),
    BuiltInFormat("DVD", "DVD", "PHYSICAL", 50),
    BuiltInFormat("BLU_RAY", "Blu-ray", "PHYSICAL", 60),
    BuiltInFormat("UHD_4K_BLURAY", "4K UHD Blu-ray", "PHYSICAL", 70),
    BuiltInFormat("CD", "CD", "PHYSICAL", 80),
    BuiltInFormat("OTHER_PHYSICAL", "Other physical", "PHYSICAL", 90),
    BuiltInFormat("EBOOK", "E-book", "DIGITAL", 100),
    BuiltInFormat("AUDIOBOOK", "Audiobook", "DIGITAL", 110),
    BuiltInFormat("DIGITAL_VIDEO_FILE", "Digital video file", "DIGITAL", 120),
    BuiltInFormat("DIGITAL_VIDEO_LICENSE", "Digital video license", "DIGITAL", 130),
    BuiltInFormat("OTHER_DIGITAL", "Other digital", "DIGITAL", 140),
)
BUILT_IN_CODES: Final = frozenset(f.code for f in BUILT_IN_FORMATS)


def is_custom_code(code: str) -> bool:
    return _CUSTOM_CODE.fullmatch(code) is not None


def custom_code_errors(
    code: str, loc: tuple[str | int, ...] = ("body", "code")
) -> list[FieldError]:
    """A new custom format's code must match :data:`CUSTOM_CODE_PATTERN` (built-ins never do)."""
    if is_custom_code(code):
        return []
    return [
        FieldError(
            loc,
            CODE_INVALID_CUSTOM,
            "Custom format codes look like CUSTOM_LASERDISC: 'CUSTOM_' then 1-32 of A-Z, 0-9, _.",
        )
    ]


def format_patch_errors(
    code: str, built_in: bool, loc: tuple[str | int, ...] = ("path", "code")
) -> list[FieldError]:
    """``PATCH /media-formats/{code}``: built-in rows are immutable (INV-09)."""
    if built_in or code in BUILT_IN_CODES:
        return [FieldError(loc, CODE_BUILT_IN_IMMUTABLE, "Built-in formats cannot be changed.")]
    return []


@dataclass(frozen=True, slots=True)
class FormatLine:
    """One requested ``formats[]`` entry (``quantity`` None = count unknown)."""

    code: str
    quantity: int | None = None


def release_format_errors(
    lines: Sequence[FormatLine],
    known_codes: Collection[str],
    loc: tuple[str | int, ...] = ("body", "formats"),
) -> list[FieldError]:
    """INV-09 for a whole ``formats[]`` set: known codes, each once, quantity NULL or ≥1."""
    errors: list[FieldError] = []
    if len(lines) > MAX_RELEASE_FORMATS:
        errors.append(
            FieldError(loc, CODE_TOO_MANY_FORMATS, f"At most {MAX_RELEASE_FORMATS} formats.")
        )
    seen: set[str] = set()
    for i, line in enumerate(lines):
        if line.code not in known_codes:
            errors.append(
                FieldError(
                    (*loc, i, "code"),
                    "unknown_format_code",
                    f"Unknown format {line.code!r}; GET /api/v1/media-formats lists them.",
                )
            )
        if line.code in seen:
            errors.append(
                FieldError((*loc, i, "code"), CODE_DUPLICATE_FORMAT, "This format is listed twice.")
            )
        seen.add(line.code)
        if line.quantity is not None and line.quantity < 1:
            errors.append(
                FieldError(
                    (*loc, i, "quantity"),
                    "invalid_quantity",
                    "Quantity is at least 1, or null when the count is unknown.",
                )
            )
    return errors


def ownership_kind_format_error(ownership_kind: str, format_kinds: Iterable[str]) -> str | None:
    """INV-05: the error code when ``ownership_kind`` does not fit the Release's format kinds."""
    kinds = set(format_kinds)
    if not kinds or ownership_kind == "OWNED_FILE":
        return None
    if ownership_kind == "PHYSICAL" and "PHYSICAL" not in kinds:
        return CODE_KIND_INCOMPATIBLE
    if ownership_kind == "STOREFRONT_ENTITLEMENT" and "DIGITAL" not in kinds:
        return CODE_KIND_INCOMPATIBLE
    return None


def ownership_kind_format_errors(
    ownership_kind: str,
    format_kinds: Iterable[str],
    loc: tuple[str | int, ...] = ("body", "ownership_kind"),
) -> list[FieldError]:
    if ownership_kind_format_error(ownership_kind, format_kinds) is None:
        return []
    need = "a physical" if ownership_kind == "PHYSICAL" else "a digital"
    return [
        FieldError(
            loc,
            CODE_KIND_INCOMPATIBLE,
            f"This release has no {need[2:]} format, so it cannot hold a {ownership_kind} copy; "
            f"add {need} format to the release or choose the matching release.",
        )
    ]


def holdings_incompatible_with(
    holding_kinds: Mapping[str, str], format_kinds: Iterable[str]
) -> list[str]:
    """Holding ids (``{holding_id: ownership_kind}``) that a new format set would break (INV-05)."""
    kinds = list(format_kinds)
    return sorted(h for h, k in holding_kinds.items() if ownership_kind_format_error(k, kinds))


def verified_requires_format_error(
    metadata_state: str, format_count: int, loc: tuple[str | int, ...] = ("body", "formats")
) -> list[FieldError]:
    """INV-08: a ``VERIFIED`` Release needs ≥1 format."""
    if metadata_state != "VERIFIED" or format_count > 0:
        return []
    return [
        FieldError(
            loc,
            CODE_VERIFIED_NEEDS_FORMAT,
            "A verified release needs at least one format; add one or keep it PROVISIONAL.",
        )
    ]
