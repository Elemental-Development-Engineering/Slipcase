"""Attaching, looking up and searching identifiers (domain-model §4.4, §6; INV-19..INV-21).

Built on :func:`accession.domain.identifiers.classify` and
:meth:`~accession.domain.identifiers.ClassifiedIdentifier.canonical`. Pure: the service loads the
stored rows it needs and passes them in.

Attach (``POST /releases/{id}/identifiers``, ``POST /works/{id}/identifiers`` and the
``identifiers[]`` arrays of Work/Release create; api-contract §8.16):

1. **Owner by scheme** (checked on the *declared* scheme, before classification, so the error is
   a ``422`` field error): GTIN-family/ISBN input schemes and ``OPEN_LIBRARY_EDITION`` /
   ``GOOGLE_BOOKS_VOLUME`` belong to a Release; ``OPEN_LIBRARY_WORK``, ``TMDB_MOVIE`` and
   ``TMDB_TV`` to a Work (and each of those only to a Work of the matching type); ``CUSTOM`` to
   either.
2. **Barcodes**: the digits decide. ``classify(value, symbology, None)``; a ``VALID`` code is
   stored in its canonical form with ``input_scheme`` = the classified input scheme (except
   that a 978/979 code declared as ``EAN_13`` keeps ``EAN_13``, as in §8.1) and
   ``match_key`` = the GTIN-14. A declared scheme that matches neither the classified input
   scheme nor the canonical scheme adds warning ``IDENTIFIER_SCHEME_RECLASSIFIED``. With no
   ``symbology``, a declared ``UPC_E``/``EAN_8`` is passed to the classifier as the symbology
   so an 8-digit code valid both ways is read as declared (the stored ``symbology`` stays NULL).
3. **Wrong check digit**: ``400 INVALID_IDENTIFIER`` with ``expected_check_digit``; with
   ``accept_invalid: true`` it is stored as ``CUSTOM`` / ``INVALID_CHECKSUM`` (input scheme
   kept, ``match_key`` NULL, warning ``IDENTIFIER_STORED_AS_CUSTOM``). Only a Release can hold
   one (it is a printed barcode). ``UNSUPPORTED`` input is never stored.
4. **Provider IDs**: trimmed; Open Library IDs upper-cased; each scheme has a pattern
   (:data:`PROVIDER_ID_PATTERNS`); a mismatch is ``400 INVALID_IDENTIFIER`` with warning
   ``MALFORMED_PROVIDER_ID``. Stored ``UNCHECKED``. ``symbology`` is not allowed.
5. **CUSTOM**: trimmed, stored ``UNCHECKED``; ``custom_label`` is allowed only here.
6. **Add-ons** never enter ``raw_value``/``normalized_value``; a typed add-on token or the
   separate ``addon`` field is kept as ``evidence.addon``.
7. **Collisions** (INV-19, D9: no global uniqueness): the same identifier already on this owner
   is an idempotent no-op that returns the stored row (warning ``IDENTIFIER_ALREADY_ATTACHED``);
   the same identifier on other owners is reported as ``IDENTIFIER_COLLISION`` and never merged.
   Equality is ``match_key`` for barcodes, ``(scheme, normalized_value)`` otherwise (§6 lookup
   rule), mirroring the partial unique indexes.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Literal

from accession.domain.identifiers import (
    WARN_AMBIGUOUS_8_DIGIT,
    ClassifiedIdentifier,
    IdentifierScheme,
    ValidationState,
    classify,
    gtin_check_digit,
    gtin_is_valid,
    isbn10_check_digit,
    isbn13_to_isbn10,
    split_addon,
    strip_separators,
    upca_to_upce,
    upce_to_upca,
)
from accession.errors import FieldError

__all__ = [
    "BARCODE_INPUT_SCHEMES",
    "BARCODE_SCHEMES",
    "INPUT_SCHEMES",
    "PROVIDER_ID_PATTERNS",
    "RELEASE_ONLY_SCHEMES",
    "SETTLING_SYMBOLOGIES",
    "STORED_SCHEMES",
    "WORK_ONLY_SCHEMES",
    "WORK_SCHEME_TYPES",
    "IdentifierInput",
    "IdentifierRejected",
    "LookupKey",
    "OwnerKind",
    "PreparedIdentifier",
    "StoredIdentifier",
    "collision_warning",
    "expected_check_digit",
    "find_collisions",
    "find_same_owner",
    "identifier_query_terms",
    "isbn10_for_display",
    "lookup_key",
    "matches_evidence",
    "names_8_digit_symbology",
    "owner_errors",
    "prepare_identifier",
    "reading_keys",
    "rejection",
]

OwnerKind = Literal["RELEASE", "WORK"]

# Stored scheme families (domain-model §3, §4.4).
BARCODE_SCHEMES: Final = frozenset({"ISBN_13", "UPC_A", "EAN_13", "EAN_8", "GTIN_14"})
BARCODE_INPUT_SCHEMES: Final = BARCODE_SCHEMES | {"ISBN_10", "UPC_E"}
RELEASE_ONLY_SCHEMES: Final = BARCODE_INPUT_SCHEMES | {
    "OPEN_LIBRARY_EDITION",
    "GOOGLE_BOOKS_VOLUME",
}
WORK_ONLY_SCHEMES: Final = frozenset({"OPEN_LIBRARY_WORK", "TMDB_MOVIE", "TMDB_TV"})
STORED_SCHEMES: Final = BARCODE_SCHEMES | {
    "OPEN_LIBRARY_WORK",
    "OPEN_LIBRARY_EDITION",
    "GOOGLE_BOOKS_VOLUME",
    "TMDB_MOVIE",
    "TMDB_TV",
    "CUSTOM",
}
INPUT_SCHEMES: Final = STORED_SCHEMES | {"ISBN_10", "UPC_E"}

#: Work-owned provider schemes and the Work type each one identifies.
WORK_SCHEME_TYPES: Final[Mapping[str, str]] = {
    "OPEN_LIBRARY_WORK": "BOOK",
    "TMDB_MOVIE": "FILM",
    "TMDB_TV": "TV_SERIES",
}

#: Canonical provider ID shapes (after trimming; Open Library IDs are upper-cased first).
PROVIDER_ID_PATTERNS: Final[Mapping[str, str]] = {
    "OPEN_LIBRARY_WORK": r"^OL[1-9][0-9]{0,11}W$",
    "OPEN_LIBRARY_EDITION": r"^OL[1-9][0-9]{0,11}M$",
    "GOOGLE_BOOKS_VOLUME": r"^[A-Za-z0-9_-]{6,40}$",
    "TMDB_MOVIE": r"^[1-9][0-9]{0,9}$",
    "TMDB_TV": r"^[1-9][0-9]{0,9}$",
}
_PROVIDER_RE: Final = {k: re.compile(v) for k, v in PROVIDER_ID_PATTERNS.items()}

# Warning codes (api-contract §3.1).
WARN_RECLASSIFIED: Final = "IDENTIFIER_SCHEME_RECLASSIFIED"
WARN_STORED_AS_CUSTOM: Final = "IDENTIFIER_STORED_AS_CUSTOM"
WARN_ALREADY_ATTACHED: Final = "IDENTIFIER_ALREADY_ATTACHED"
WARN_COLLISION: Final = "IDENTIFIER_COLLISION"
WARN_MALFORMED_PROVIDER_ID: Final = "MALFORMED_PROVIDER_ID"

_ADDON_SYMBOLOGY: Final = {2: "EAN_2", 5: "EAN_5"}


@dataclass(frozen=True, slots=True)
class IdentifierInput:
    """One identifier as submitted (api-contract §8.16 ``IdentifierInput``)."""

    scheme: str
    value: str
    symbology: str | None = None
    source: str = "MANUAL_ENTRY"
    source_detail: str | None = None
    custom_label: str | None = None
    evidence: Mapping[str, Any] | None = None
    addon: str | None = None
    accept_invalid: bool = False


@dataclass(frozen=True, slots=True)
class PreparedIdentifier:
    """The row to store (column names of ``identifiers``) plus attach warnings."""

    scheme: str
    input_scheme: str
    raw_value: str
    normalized_value: str
    match_key: str | None
    symbology: str | None
    source: str
    source_detail: str | None
    custom_label: str | None
    validation_state: str
    evidence: dict[str, Any] | None
    warnings: tuple[tuple[str, dict[str, Any]], ...] = ()
    #: Other readings' keys for matching only; never stored (see :func:`reading_keys`).
    alt_match_keys: tuple[str, ...] = ()
    loose_match_keys: tuple[str, ...] = ()

    @property
    def isbn_10(self) -> str | None:
        return isbn10_for_display(self.scheme, self.normalized_value)

    def row(self) -> dict[str, Any]:
        """Column values for an ``identifiers`` insert (without id/owner/actor)."""
        return {
            "scheme": self.scheme,
            "input_scheme": self.input_scheme,
            "raw_value": self.raw_value,
            "normalized_value": self.normalized_value,
            "match_key": self.match_key,
            "symbology": self.symbology,
            "source": self.source,
            "source_detail": self.source_detail,
            "custom_label": self.custom_label,
            "validation_state": self.validation_state,
            "evidence": self.evidence,
        }


class IdentifierRejected(Exception):
    """``400 INVALID_IDENTIFIER``; ``details`` is the documented error ``details`` object."""

    def __init__(self, message: str, details: dict[str, Any]) -> None:
        super().__init__(message)
        self.message = message
        self.details = details


@dataclass(frozen=True, slots=True)
class StoredIdentifier:
    """The parts of a stored ``identifiers`` row that matching needs."""

    id: str
    owner_kind: OwnerKind
    owner_id: str
    scheme: str
    normalized_value: str
    match_key: str | None
    symbology: str | None = None


@dataclass(frozen=True, slots=True)
class LookupKey:
    """How to find stored rows: ``match_key = ?`` or ``scheme = ? AND normalized_value = ?``."""

    match_key: str | None = None
    scheme: str | None = None
    normalized_value: str | None = None
    classification: ClassifiedIdentifier | None = field(default=None, compare=False)
    #: See :func:`reading_keys`.
    alt_match_keys: tuple[str, ...] = ()
    loose_match_keys: tuple[str, ...] = ()


# --------------------------------------------------------------------------- owner rules


def owner_errors(
    scheme: str,
    owner_kind: OwnerKind,
    work_type: str | None = None,
    loc: tuple[str | int, ...] = ("body", "scheme"),
) -> list[FieldError]:
    """INV-19 owner-by-scheme on the declared scheme, plus the provider scheme's Work type."""
    if scheme in RELEASE_ONLY_SCHEMES and owner_kind != "RELEASE":
        return [
            FieldError(
                loc,
                "identifier_scheme_requires_release",
                f"{scheme} identifies a specific edition; attach it to a Release.",
            )
        ]
    if scheme in WORK_ONLY_SCHEMES:
        if owner_kind != "WORK":
            return [
                FieldError(
                    loc,
                    "identifier_scheme_requires_work",
                    f"{scheme} identifies a Work, not an edition; attach it to the Work.",
                )
            ]
        expected = WORK_SCHEME_TYPES[scheme]
        if work_type is not None and work_type != expected:
            return [
                FieldError(
                    loc,
                    "identifier_scheme_incompatible_with_work_type",
                    f"{scheme} identifies a {expected} Work; this Work is a {work_type}.",
                )
            ]
    return []


# --------------------------------------------------------------------------- 8-digit readings


def names_8_digit_symbology(symbology: str | None) -> bool:
    """The symbology settles EAN-8 vs UPC-E (the classifier's own test, ``identifiers.py``)."""
    key = re.sub(r"[^a-z0-9]", "", (symbology or "").lower())
    return "upce" in key or "ean8" in key


#: Stored ``identifiers.symbology`` values that settle the 8-digit tie (SQL twin of the above).
SETTLING_SYMBOLOGIES: Final = ("EAN_8", "UPC_E")


def reading_keys(
    scheme: str, match_key: str | None, symbology: str | None
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Extra lookup keys for 8-digit codes that are both a valid EAN-8 and a valid UPC-E.

    Without scanner evidence such a code is stored as EAN-8 (``AMBIGUOUS_8_DIGIT``), but it may be
    the UPC-E printed on a box (M3 review R1-03/R2-01/R2-02). Returns ``(alt, loose)``:

    * ``alt``: an EAN-8 value whose symbology does not settle the tie (none, or e.g. CODE_128)
      also matches the UPC-E reading's key.
    * ``loose``: a UPC-A/UPC-E value whose UPC-E form is also a valid EAN-8 matches stored
      ``EAN_8`` rows whose symbology does not settle the tie (typed, ambiguous) under that
      EAN-8 key — never scanned EAN-8 rows, which are a different product.

    Neither key is ever stored; the stored reading is unchanged.
    """
    if match_key is None:
        return (), ()
    if scheme == "EAN_8" and not names_8_digit_symbology(symbology):
        upca = upce_to_upca(match_key[-8:])
        if upca is not None and gtin_is_valid(upca):
            return (upca.zfill(14),), ()
        return (), ()
    if scheme in ("UPC_A", "UPC_E"):
        upce = upca_to_upce(match_key[-12:])
        if upce is not None and gtin_is_valid(upce):
            return (), (upce.zfill(14),)
    return (), ()


# --------------------------------------------------------------------------- prepare


def isbn10_for_display(scheme: str, normalized_value: str) -> str | None:
    """INV-21: the ISBN-10 shown next to a 978 ISBN-13 (never stored); else ``None``."""
    return isbn13_to_isbn10(normalized_value) if scheme == "ISBN_13" else None


def expected_check_digit(classified: ClassifiedIdentifier) -> str | None:
    """The check digit an ``INVALID_CHECKSUM`` code should have had (for the error details)."""
    if classified.validation_state is not ValidationState.INVALID_CHECKSUM:
        return None
    value = classified.normalized_value or ""
    try:
        if classified.scheme is IdentifierScheme.ISBN_10 and len(value) == 10:
            return isbn10_check_digit(value[:9])
        if classified.scheme is IdentifierScheme.UPC_E and len(value) == 8:
            upca = upce_to_upca(value)
            return gtin_check_digit(upca[:-1]) if upca else None
        if len(value) in (8, 12, 13, 14):
            return gtin_check_digit(value[:-1])
    except ValueError:
        return None
    return None


def rejection(
    classified: ClassifiedIdentifier | None,
    raw: str,
    declared: str | None,
    loc: tuple[str | int, ...],
    warnings: Sequence[str] = (),
) -> IdentifierRejected:
    """The ``400 INVALID_IDENTIFIER`` for an unusable value (``details`` per api-contract §8.16)."""
    if classified is not None and classified.validation_state is ValidationState.INVALID_CHECKSUM:
        message = "The check digit is wrong. Rescan, or resend with accept_invalid: true."
    else:
        message = "This value is not a supported identifier for that scheme."
    details: dict[str, Any] = {
        "scheme_guess": classified.scheme.value if classified and classified.scheme else None,
        "raw": raw,
        "warnings": [*(classified.warnings if classified else []), *warnings],
        "loc": list(loc),
        "declared_scheme": declared,
    }
    expected = expected_check_digit(classified) if classified else None
    if expected is not None:
        details["expected_check_digit"] = expected
    return IdentifierRejected(message, details)


def _evidence(base: Mapping[str, Any] | None, addon: str | None) -> dict[str, Any] | None:
    evidence = dict(base or {})
    if addon is not None:
        evidence["addon"] = {"symbology": _ADDON_SYMBOLOGY.get(len(addon), "OTHER"), "value": addon}
    return evidence or None


def prepare_identifier(
    data: IdentifierInput,
    owner_kind: OwnerKind,
    loc: tuple[str | int, ...] = ("body",),
) -> PreparedIdentifier:
    """Classify and canonicalise one input (rules 2-6 of the module docstring).

    The caller checks :func:`owner_errors` first. Raises :class:`IdentifierRejected` (``400``)
    for an unusable value.
    """
    declared = data.scheme
    vloc = (*loc, "value")
    if declared in BARCODE_INPUT_SCHEMES:
        return _prepare_barcode(data, owner_kind, vloc)
    value = data.value.strip()
    if declared == "CUSTOM":
        return PreparedIdentifier(
            scheme="CUSTOM",
            input_scheme="CUSTOM",
            raw_value=data.value,
            normalized_value=value,
            match_key=None,
            symbology=data.symbology,
            source=data.source,
            source_detail=data.source_detail,
            custom_label=data.custom_label,
            validation_state="UNCHECKED",
            evidence=_evidence(data.evidence, data.addon),
        )
    if declared.startswith("OPEN_LIBRARY_"):
        value = value.upper()
    pattern = _PROVIDER_RE.get(declared)
    if pattern is None or pattern.fullmatch(value) is None:
        raise rejection(None, data.value, declared, vloc, [WARN_MALFORMED_PROVIDER_ID])
    return PreparedIdentifier(
        scheme=declared,
        input_scheme=declared,
        raw_value=data.value,
        normalized_value=value,
        match_key=None,
        symbology=None,
        source=data.source,
        source_detail=data.source_detail,
        custom_label=None,
        validation_state="UNCHECKED",
        evidence=_evidence(data.evidence, data.addon),
    )


def _prepare_barcode(
    data: IdentifierInput, owner_kind: OwnerKind, loc: tuple[str | int, ...]
) -> PreparedIdentifier:
    declared = data.scheme
    hint_symbology = data.symbology
    if hint_symbology is None and declared in ("UPC_E", "EAN_8"):
        hint_symbology = declared
    classified = classify(data.value, hint_symbology, None)
    main_text, typed_addon = split_addon(data.value, hint_symbology)
    raw_value = main_text.strip()
    addon = data.addon if data.addon is not None else (classified.addon or typed_addon)
    evidence = _evidence(data.evidence, addon)
    warnings: list[tuple[str, dict[str, Any]]] = [(w, {}) for w in classified.warnings]

    if classified.validation_state is ValidationState.VALID:
        canonical = classified.canonical()
        assert canonical is not None and classified.scheme is not None
        scheme, value = canonical
        input_scheme = classified.scheme.value
        if input_scheme == "ISBN_13" and declared == "EAN_13":
            input_scheme = "EAN_13"  # an ISBN-13 presented as a plain EAN-13 (§8.1, R2)
        if declared not in (input_scheme, scheme.value):
            warnings.append(
                (
                    WARN_RECLASSIFIED,
                    {"declared": declared, "input_scheme": input_scheme, "scheme": scheme.value},
                )
            )
        alt, loose = reading_keys(scheme.value, classified.match_keys[0], data.symbology)
        if alt and all(code != WARN_AMBIGUOUS_8_DIGIT for code, _ in warnings):
            warnings.append((WARN_AMBIGUOUS_8_DIGIT, {}))
        return PreparedIdentifier(
            scheme=scheme.value,
            input_scheme=input_scheme,
            raw_value=raw_value,
            normalized_value=value,
            match_key=classified.match_keys[0],
            alt_match_keys=alt,
            loose_match_keys=loose,
            symbology=data.symbology,
            source=data.source,
            source_detail=data.source_detail,
            custom_label=None,
            validation_state="VALID",
            evidence=evidence,
            warnings=tuple(warnings),
        )

    if (
        classified.validation_state is ValidationState.INVALID_CHECKSUM
        and data.accept_invalid
        and owner_kind == "RELEASE"
    ):
        assert classified.normalized_value is not None
        input_scheme = classified.scheme.value if classified.scheme else declared
        expected = expected_check_digit(classified)
        warnings.append(
            (
                WARN_STORED_AS_CUSTOM,
                {"input_scheme": input_scheme, "expected_check_digit": expected},
            )
        )
        return PreparedIdentifier(
            scheme="CUSTOM",
            input_scheme=input_scheme,
            raw_value=raw_value,
            normalized_value=classified.normalized_value,
            match_key=None,
            symbology=data.symbology,
            source=data.source,
            source_detail=data.source_detail,
            custom_label=None,
            validation_state="INVALID_CHECKSUM",
            evidence=evidence,
            warnings=tuple(warnings),
        )
    raise rejection(classified, data.value, declared, loc)


# --------------------------------------------------------------------------- matching


def _same(prepared: PreparedIdentifier | LookupKey, row: StoredIdentifier) -> bool:
    """The same identifier, including the other reading of an ambiguous 8-digit code."""
    if prepared.match_key is not None:
        if row.match_key == prepared.match_key or row.match_key in prepared.alt_match_keys:
            return True
        return (
            row.match_key in prepared.loose_match_keys
            and row.scheme == "EAN_8"
            and not names_8_digit_symbology(row.symbology)
        )
    return row.scheme == prepared.scheme and row.normalized_value == prepared.normalized_value


def find_same_owner(
    prepared: PreparedIdentifier, owner_rows: Iterable[StoredIdentifier]
) -> StoredIdentifier | None:
    """The stored row on this owner that makes the attach a no-op (INV-19), if any."""
    return next((row for row in owner_rows if _same(prepared, row)), None)


def find_collisions(
    prepared: PreparedIdentifier | LookupKey,
    rows: Iterable[StoredIdentifier],
    owner: tuple[OwnerKind, str] | None = None,
) -> list[StoredIdentifier]:
    """Rows of *other* owners carrying the same identifier, ordered by owner then id."""
    hits = [
        row
        for row in rows
        if _same(prepared, row) and (owner is None or (row.owner_kind, row.owner_id) != owner)
    ]
    return sorted(hits, key=lambda r: (r.owner_kind, r.owner_id, r.id))


def collision_warning(
    prepared: PreparedIdentifier, collisions: Sequence[StoredIdentifier]
) -> tuple[str, dict[str, Any]] | None:
    """``IDENTIFIER_COLLISION`` with the other owners (never merged; D9)."""
    if not collisions:
        return None
    return (
        WARN_COLLISION,
        {
            "scheme": prepared.scheme,
            "normalized_value": prepared.normalized_value,
            "matches": [
                {
                    "kind": row.owner_kind,
                    "id": row.owner_id,
                    "identifier_id": row.id,
                    "scheme": row.scheme,
                    "normalized_value": row.normalized_value,
                }
                for row in collisions
            ],
        },
    )


def lookup_key(value: str, scheme: str | None = None, symbology: str | None = None) -> LookupKey:
    """``GET /identifiers/lookup``: the §6 lookup rule for one input.

    No scheme, or a GTIN-family/ISBN input scheme: classify, match on ``match_key``. A provider
    or ``CUSTOM`` scheme: normalise as on attach, match on ``(scheme, normalized_value)``.
    Raises :class:`IdentifierRejected` for an invalid barcode or malformed provider ID.
    """
    if scheme is None or scheme in BARCODE_INPUT_SCHEMES:
        hint = symbology
        if hint is None and scheme in ("UPC_E", "EAN_8"):
            hint = scheme
        classified = classify(value, hint, None)
        if classified.validation_state is not ValidationState.VALID:
            raise rejection(classified, value, scheme, ("query", "value"))
        canonical = classified.canonical()
        assert canonical is not None
        alt, loose = reading_keys(canonical[0].value, classified.match_keys[0], symbology)
        return LookupKey(
            match_key=classified.match_keys[0],
            alt_match_keys=alt,
            loose_match_keys=loose,
            scheme=canonical[0].value,
            normalized_value=canonical[1],
            classification=classified,
        )
    prepared = prepare_identifier(
        IdentifierInput(scheme=scheme, value=value), "RELEASE", ("query",)
    )
    return LookupKey(scheme=prepared.scheme, normalized_value=prepared.normalized_value)


def identifier_query_terms(token: str) -> list[str]:
    """Extra search terms for a barcode-shaped ``q`` token (api-contract §8.9, §8.23).

    The FTS document indexes each identifier's ``normalized_value`` (and the derived ISBN-10 of
    a 978 ISBN-13), so a token that classifies as a valid code also searches its canonical form:
    ``0099999000016`` → ``099999000016``; ``0-00-000001-9`` → ``9780000000019`` and
    ``0000000019``. Anything else returns ``[]`` (the token is searched as text only).
    """
    stripped = strip_separators(token)
    if not stripped or len(stripped) > 14:
        return []
    classified = classify(stripped, None, None)
    canonical = classified.canonical()
    if canonical is None:
        return []
    scheme, value = canonical
    terms = [value]
    isbn10 = isbn10_for_display(scheme.value, value)
    if isbn10 is not None:
        terms.append(isbn10)
    return [t for t in terms if t != stripped]


def matches_evidence(
    evidence: Iterable[Mapping[str, Any]], stored: Iterable[StoredIdentifier]
) -> bool:
    """``EXACT_IDENTIFIER`` evidence (catalog_review): a submitted code matches a stored row.

    Each evidence item is ``{scheme?, value, symbology?}``. Invalid or malformed items never
    count. A claim without a matching stored identifier is never evidence.
    """
    rows = list(stored)
    for item in evidence:
        value = item.get("value")
        if not isinstance(value, str):
            continue
        try:
            key = lookup_key(value, item.get("scheme"), item.get("symbology"))
        except IdentifierRejected:
            continue
        if any(_same(key, row) for row in rows):
            return True
    return False
