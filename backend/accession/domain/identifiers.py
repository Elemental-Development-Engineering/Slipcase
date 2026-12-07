"""Identifier normalization and validation (spec section 4.4, plan section 5.3).

This module is pure Python with no third-party dependencies. It never touches the network
or a database; it only turns raw scanned or typed text into a structured classification.

Key rules implemented here:

* Presentation separators (whitespace and hyphens) are stripped for matching. The caller keeps
  the original text; :class:`ClassifiedIdentifier` also echoes it in ``raw``.
* Check digits are validated (ISBN-10 mod 11 with ``X``; ISBN-13/EAN-13/EAN-8/UPC-A/GTIN-14
  mod 10). A code with a bad check digit is **never repaired**: it is reported as
  ``INVALID_CHECKSUM`` and produces no match keys.
* An EAN-13 beginning ``978`` or ``979`` is an ISBN-13. Only ``978`` ISBNs have an ISBN-10
  equivalent; ``979`` never gets a fabricated one.
* UPC-A and EAN-13 are the same code with/without a leading zero. For matching, every
  GTIN-family code is reduced to a zero-padded GTIN-14 "match key" while the original scheme
  is preserved in ``scheme``.
* UPC-E is expanded to UPC-A (number system 0 or 1 only) and matched via the expansion.
* EAN-2/EAN-5 add-ons are separated into ``addon`` (evidence only) and are never part of
  ``normalized_value`` or ``match_keys``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal

__all__ = [
    "ClassifiedIdentifier",
    "IdentifierScheme",
    "ValidationState",
    "classify",
    "gtin14",
    "gtin_check_digit",
    "gtin_is_valid",
    "isbn10_check_digit",
    "isbn10_is_valid",
    "isbn10_to_isbn13",
    "isbn13_to_isbn10",
    "split_addon",
    "strip_separators",
    "upca_to_upce",
    "upce_to_upca",
]


class IdentifierScheme(StrEnum):
    """Supported identifier schemes (spec section 4.4)."""

    ISBN_10 = "ISBN_10"
    ISBN_13 = "ISBN_13"
    UPC_A = "UPC_A"
    UPC_E = "UPC_E"
    EAN_13 = "EAN_13"
    EAN_8 = "EAN_8"
    GTIN_14 = "GTIN_14"
    OPEN_LIBRARY_WORK = "OPEN_LIBRARY_WORK"
    OPEN_LIBRARY_EDITION = "OPEN_LIBRARY_EDITION"
    GOOGLE_BOOKS_VOLUME = "GOOGLE_BOOKS_VOLUME"
    TMDB_MOVIE = "TMDB_MOVIE"
    TMDB_TV = "TMDB_TV"
    CUSTOM = "CUSTOM"


class ValidationState(StrEnum):
    """Outcome of validating an identifier."""

    VALID = "VALID"
    INVALID_CHECKSUM = "INVALID_CHECKSUM"
    UNSUPPORTED = "UNSUPPORTED"


Hint = Literal["book", "video", "any"]

# Warning codes (stable strings; the resolver/UI map them to messages).
WARN_AMBIGUOUS_8_DIGIT = "AMBIGUOUS_8_DIGIT"
WARN_AMBIGUOUS_ADDON = "AMBIGUOUS_ADDON"
WARN_GTIN14_VARIABLE_MEASURE = "GTIN14_VARIABLE_MEASURE"
WARN_BOOK_HINT_NON_ISBN = "BOOK_HINT_NON_ISBN"
WARN_ISBN_WITH_VIDEO_HINT = "ISBN_WITH_VIDEO_HINT"
WARN_POSSIBLE_ADDON = "POSSIBLE_ADDON_UNCONFIRMED"
WARN_ADDON_SYMBOLOGY = "ADDON_SYMBOLOGY_UNSUPPORTED"
WARN_ADDON_ONLY = "ADDON_ONLY_SCAN"
WARN_UPCE_NUMBER_SYSTEM = "UPCE_UNSUPPORTED_NUMBER_SYSTEM"
WARN_UPCA_AS_EAN13 = "UPC_A_AS_EAN13"
WARN_UPCE_EXPANDED = "UPCE_EXPANDED_INPUT"
WARN_SYMBOLOGY_MISMATCH = "SYMBOLOGY_MISMATCH"
WARN_EMPTY = "EMPTY_INPUT"
WARN_BAD_CHARACTERS = "UNRECOGNIZED_CHARACTERS"
WARN_BAD_LENGTH = "UNSUPPORTED_LENGTH"
WARN_X_NOT_LAST = "X_ONLY_VALID_AS_ISBN10_CHECK_DIGIT"

_MAIN_LENGTHS = frozenset({8, 10, 12, 13, 14})
_ADDON_LENGTHS = frozenset({2, 5})
_SYMBOLOGY_ADDON_RE = re.compile(r"(?:\+|add[-_ ]?on[-_ ]?)\s*([25])\b", re.IGNORECASE)
_SYMBOLOGY_ADDON_ONLY_RE = re.compile(r"^ean[-_ ]?([25])$", re.IGNORECASE)
_SEPARATORS_RE = re.compile("[\\s\\-\u2010\u2011\u2012\u2013]+")


@dataclass(frozen=True)
class ClassifiedIdentifier:
    """Result of :func:`classify`.

    Attributes:
        raw: The input exactly as given (preserved evidence).
        symbology: The scanner symbology as given, or ``None``.
        scheme: Detected scheme, or ``None`` when the input is not a recognizable code.
        normalized_value: Separator-free canonical value in the detected scheme (ISBN-10 keeps
            a trailing upper-case ``X``). For ``INVALID_CHECKSUM`` this is the unrepaired
            stripped input. ``None`` when ``scheme`` is ``None``.
        match_keys: Keys to look up local identifiers with. For GTIN-family codes (including
            ISBNs and expanded UPC-E) this is the zero-padded GTIN-14. Empty unless ``VALID``.
        addon: EAN-2/EAN-5 add-on digits kept as evidence only; never part of any key.
        validation_state: ``VALID``, ``INVALID_CHECKSUM`` or ``UNSUPPORTED``.
        equivalents: Same-product values in other schemes (e.g. ``ISBN_10`` for a 978 ISBN-13,
            ``EAN_13`` for a UPC-A). Only populated when ``VALID``.
        warnings: Stable warning codes.
    """

    raw: str
    symbology: str | None
    scheme: IdentifierScheme | None
    normalized_value: str | None
    match_keys: list[str] = field(default_factory=list)
    addon: str | None = None
    validation_state: ValidationState = ValidationState.UNSUPPORTED
    equivalents: dict[IdentifierScheme, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def canonical(self) -> tuple[IdentifierScheme, str] | None:
        """Storage form per docs/domain-model.md §6 (``identifiers.scheme``/``normalized_value``).

        ``scheme`` on this object is the *input* scheme (stored as ``input_scheme``). Only valid
        GTIN-family/ISBN codes are canonicalised: ISBN-10 → ISBN-13 (978); a 0-prefixed EAN-13
        and an (expanded) UPC-E → 12-digit UPC-A; a GTIN-14 with indicator 0 → its 13-digit form
        (then re-canonicalised). Returns ``None`` unless ``VALID``.
        """
        if self.validation_state is not ValidationState.VALID or self.scheme is None:
            return None
        value = self.normalized_value
        if value is None:
            return None
        return _canonical(self.scheme, value)


# --------------------------------------------------------------------------- primitives


def strip_separators(raw: str) -> str:
    """Remove presentation separators (all whitespace and hyphens) from ``raw``.

    The caller is responsible for keeping the original text; this only produces the form used
    for validation and matching.
    """
    return _SEPARATORS_RE.sub("", raw)


def _is_digits(s: str) -> bool:
    return s.isascii() and s.isdigit()


def gtin_check_digit(body: str) -> str:
    """Return the mod-10 check digit for ``body`` (all digits, check digit excluded).

    Works for GTIN-8/12/13/14 bodies (7/11/12/13 digits): weights alternate 3,1 starting from
    the rightmost body digit.
    """
    if not _is_digits(body):
        raise ValueError("body must be ASCII digits")
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body)))
    return str((10 - total % 10) % 10)


def gtin_is_valid(code: str) -> bool:
    """True when ``code`` is 8, 12, 13 or 14 digits with a correct mod-10 check digit."""
    return (
        len(code) in (8, 12, 13, 14)
        and _is_digits(code)
        and gtin_check_digit(code[:-1]) == code[-1]
    )


def isbn10_check_digit(body: str) -> str:
    """Return the ISBN-10 check digit (``0``-``9`` or ``X``) for a 9-digit ``body``."""
    if len(body) != 9 or not _is_digits(body):
        raise ValueError("ISBN-10 body must be exactly 9 ASCII digits")
    total = sum((10 - i) * int(d) for i, d in enumerate(body))
    check = (11 - total % 11) % 11
    return "X" if check == 10 else str(check)


def isbn10_is_valid(code: str) -> bool:
    """True when ``code`` is a separator-free ISBN-10 with a correct check digit (``X`` ok)."""
    if len(code) != 10 or not _is_digits(code[:9]):
        return False
    return isbn10_check_digit(code[:9]) == code[9]


def isbn10_to_isbn13(isbn10: str) -> str | None:
    """Convert a *valid* ISBN-10 to its 978-prefixed ISBN-13, else ``None``.

    An invalid ISBN-10 is not converted (no repair).
    """
    if not isbn10_is_valid(isbn10):
        return None
    body = "978" + isbn10[:9]
    return body + gtin_check_digit(body)


def isbn13_to_isbn10(isbn13: str) -> str | None:
    """Convert a *valid* 978-prefixed ISBN-13 to ISBN-10.

    Returns ``None`` for invalid input and for ``979`` ISBNs, which have no ISBN-10 form.
    """
    if len(isbn13) != 13 or not isbn13.startswith("978") or not gtin_is_valid(isbn13):
        return None
    body = isbn13[3:12]
    return body + isbn10_check_digit(body)


def gtin14(code: str) -> str | None:
    """Zero-pad a valid GTIN-8/12/13/14 to GTIN-14, else ``None``. This is the match key."""
    return code.zfill(14) if gtin_is_valid(code) else None


def upce_to_upca(upce: str) -> str | None:
    """Expand an 8-digit UPC-E (number system, 6 data digits, check digit) to UPC-A.

    Only number systems 0 and 1 are expandable; anything else returns ``None``. The result is
    returned with the *UPC-E's own* check digit, so callers must verify it with
    :func:`gtin_is_valid` (a mismatch means the UPC-E was damaged; it is not repaired).
    """
    if len(upce) != 8 or not _is_digits(upce) or upce[0] not in "01":
        return None
    ns, d, check = upce[0], upce[1:7], upce[7]
    last = d[5]
    if last in "012":
        body = f"{d[0]}{d[1]}{last}00" + f"00{d[2]}{d[3]}{d[4]}"
    elif last == "3":
        body = f"{d[0]}{d[1]}{d[2]}00" + f"000{d[3]}{d[4]}"
    elif last == "4":
        body = f"{d[0]}{d[1]}{d[2]}{d[3]}0" + f"0000{d[4]}"
    else:
        body = f"{d[0]}{d[1]}{d[2]}{d[3]}{d[4]}" + f"0000{last}"
    return ns + body + check


def upca_to_upce(upca: str) -> str | None:
    """Compress a valid UPC-A to its 8-digit UPC-E form, or ``None`` if not compressible.

    Inverse of :func:`upce_to_upca` (number system 0/1 and zero-suppression patterns only).
    When several patterns fit, the one for last digit 0-2 is preferred.
    """
    if len(upca) != 12 or not gtin_is_valid(upca) or upca[0] not in "01":
        return None
    ns, mfr, prod, check = upca[0], upca[1:6], upca[6:11], upca[11]
    if mfr[2:] in ("000", "100", "200") and prod[:2] == "00":
        d = mfr[:2] + prod[2:5] + mfr[2]
    elif mfr[3:] == "00" and prod[:3] == "000":
        d = mfr[:3] + prod[3:5] + "3"
    elif mfr[4] == "0" and prod[:4] == "0000":
        d = mfr[:4] + prod[4] + "4"
    elif prod[:4] == "0000" and prod[4] in "56789":
        d = mfr + prod[4]
    else:
        return None
    return ns + d + check


def _symbology_addon_length(symbology: str | None) -> int | None:
    if symbology is None:
        return None
    m = _SYMBOLOGY_ADDON_RE.search(symbology)
    return int(m.group(1)) if m else None


def _main_code_valid(code: str) -> bool:
    """True if ``code`` (digits, or ISBN-10 with X) validates as some supported main code."""
    if len(code) == 10:
        return isbn10_is_valid(code)
    if not _is_digits(code):
        return False
    if len(code) == 8:
        upca = upce_to_upca(code)
        return gtin_is_valid(code) or (upca is not None and gtin_is_valid(upca))
    if len(code) in (12, 13, 14):
        return gtin_is_valid(code)
    return False


def _split_addon_ex(raw: str, symbology: str | None) -> tuple[str, str | None, bool]:
    """Like :func:`split_addon`, plus a flag: True when the unsplit input was *also* valid."""
    tokens = raw.split()
    stripped_all = strip_separators(raw)
    if len(tokens) > 1:
        last = strip_separators(tokens[-1])
        head = strip_separators("".join(tokens[:-1]))
        head_ok = len(head) in _MAIN_LENGTHS and (_is_digits(head) or len(head) == 10)
        if _is_digits(last) and len(last) in _ADDON_LENGTHS and head_ok:
            whole_main = len(stripped_all) in _MAIN_LENGTHS
            whole_valid = whole_main and _main_code_valid(stripped_all)
            if _main_code_valid(head):
                # A valid main code followed by a separate 2/5-digit token is an add-on, even
                # when the concatenation happens to be valid too (flagged as ambiguous).
                return " ".join(tokens[:-1]), last, whole_valid
            if not whole_main:
                return " ".join(tokens[:-1]), last, False
    return raw, None, False


def split_addon(raw: str, symbology: str | None = None) -> tuple[str, str | None]:
    """Split an EAN-2/EAN-5 add-on from ``raw``; returns ``(main_text, addon_or_None)``.

    ``main_text`` may still contain presentation separators (strip it afterwards).
    Detection (add-on digits are never concatenated into the main code):

    1. Whitespace-separated: the final token is 2 or 5 digits and everything before it is a
       plausible main code (8/10/12/13/14 digits). If that head validates, it is split — even
       when the whole string would also validate (``classify`` then warns
       ``AMBIGUOUS_ADDON``). If the head does not validate, the input is split only when the
       whole string is not itself a main-code length (so ``978 0 00 000000 2``-style grouping
       is not misread).
    Concatenated digit runs are never split (``symbology`` is accepted for signature
    compatibility but ignored here). :func:`classify` rejects add-on-declaring symbologies
    (``ADDON_SYMBOLOGY_UNSUPPORTED``) and reports unflagged 15/18-digit strings as unsupported
    with ``POSSIBLE_ADDON_UNCONFIRMED``. Clients send add-ons in a separate field.
    """
    main, addon, _ambiguous = _split_addon_ex(raw, symbology)
    return main, addon


# --------------------------------------------------------------------------- classify


def _symbology_key(symbology: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (symbology or "").lower())


def _canonical(scheme: IdentifierScheme, value: str) -> tuple[IdentifierScheme, str]:
    if scheme is IdentifierScheme.ISBN_10:
        isbn13 = isbn10_to_isbn13(value)
        assert isbn13 is not None  # valid ISBN-10 always converts
        return IdentifierScheme.ISBN_13, isbn13
    if scheme is IdentifierScheme.UPC_E:
        upca = upce_to_upca(value) if len(value) == 8 else None
        if upca is None:  # expanded input forms
            upca = value[-12:]
        return IdentifierScheme.UPC_A, upca
    if scheme is IdentifierScheme.GTIN_14 and value.startswith("0"):
        thirteen = value[1:]
        if thirteen.startswith("0"):
            return IdentifierScheme.UPC_A, thirteen[1:]
        if thirteen.startswith(("978", "979")):
            return IdentifierScheme.ISBN_13, thirteen
        return IdentifierScheme.EAN_13, thirteen
    if scheme is IdentifierScheme.EAN_13 and value.startswith("0"):
        return IdentifierScheme.UPC_A, value[1:]
    return scheme, value


def _result(
    raw: str,
    symbology: str | None,
    scheme: IdentifierScheme | None,
    value: str | None,
    state: ValidationState,
    *,
    addon: str | None,
    warnings: list[str],
    keys: list[str] | None = None,
    equivalents: dict[IdentifierScheme, str] | None = None,
) -> ClassifiedIdentifier:
    valid = state is ValidationState.VALID
    return ClassifiedIdentifier(
        raw=raw,
        symbology=symbology,
        scheme=scheme,
        normalized_value=value,
        match_keys=(keys or []) if valid else [],
        addon=addon,
        validation_state=state,
        equivalents=(equivalents or {}) if valid else {},
        warnings=warnings,
    )


def classify(raw: str, symbology: str | None, hint: Hint | None) -> ClassifiedIdentifier:
    """Classify a raw scan/typed code.

    Args:
        raw: Scanned or typed text, preserved verbatim in the result.
        symbology: Scanner symbology (``"EAN-13"``, ``"UPC-E"``, ``"EAN-13+5"``...), or ``None``.
        hint: Optional media kind (``"book"``, ``"video"``, ``"any"``). It only adds warnings
            (e.g. ``BOOK_HINT_NON_ISBN`` when a book scan is a non-ISBN UPC so the resolver
            can later raise ``TRY_INSIDE_ISBN`` if nothing resolves); it never changes the
            scheme or repairs anything.

    Returns:
        A :class:`ClassifiedIdentifier`. Invalid check digits are reported as
        ``INVALID_CHECKSUM`` and are not repaired; garbage is ``UNSUPPORTED``.
    """
    warnings: list[str] = []
    main_text, addon, ambiguous_addon = _split_addon_ex(raw, symbology)
    if ambiguous_addon:
        warnings.append(WARN_AMBIGUOUS_ADDON)
    value = strip_separators(main_text).upper()
    skey = _symbology_key(symbology)

    if not value:
        warnings.append(WARN_EMPTY)
        return _result(
            raw, symbology, None, None, ValidationState.UNSUPPORTED, addon=addon, warnings=warnings
        )

    if _symbology_addon_length(symbology) is not None:
        # A symbology that declares an add-on (e.g. "UPC-A+2") is not accepted: whether the
        # digits include the add-on cannot be decided safely (decoders differ in how they report
        # main codes). Clients send the main code in raw_code and the add-on separately.
        warnings.append(WARN_ADDON_SYMBOLOGY)
        return _result(
            raw, symbology, None, None, ValidationState.UNSUPPORTED, addon=addon, warnings=warnings
        )

    only = _SYMBOLOGY_ADDON_ONLY_RE.match((symbology or "").strip())
    if only is not None and _is_digits(value) and len(value) in _ADDON_LENGTHS:
        warnings.append(WARN_ADDON_ONLY)
        return _result(
            raw, symbology, None, None, ValidationState.UNSUPPORTED, addon=value, warnings=warnings
        )

    isbn10_shape = len(value) == 10 and _is_digits(value[:9]) and value[9] in "0123456789X"
    if not _is_digits(value) and not isbn10_shape:
        warnings.append(WARN_X_NOT_LAST if "X" in value[:-1] else WARN_BAD_CHARACTERS)
        return _result(
            raw, symbology, None, None, ValidationState.UNSUPPORTED, addon=addon, warnings=warnings
        )

    n = len(value)
    if n == 10:
        return _classify_isbn10(raw, symbology, value, addon, warnings, hint)
    if n == 8:
        return _classify_8(raw, symbology, skey, value, addon, warnings)
    if n in (12, 13) and "upce" in skey:
        expanded = _classify_expanded_upce(raw, symbology, value, addon, warnings)
        if expanded is not None:
            return expanded
    if n in (12, 13, 14):
        return _classify_gtin(raw, symbology, value, addon, warnings, hint)
    if n in (15, 18) and addon is None:
        warnings.append(WARN_POSSIBLE_ADDON)
    warnings.append(WARN_BAD_LENGTH)
    return _result(
        raw, symbology, None, None, ValidationState.UNSUPPORTED, addon=addon, warnings=warnings
    )


def _classify_isbn10(
    raw: str,
    symbology: str | None,
    value: str,
    addon: str | None,
    warnings: list[str],
    hint: Hint | None,
) -> ClassifiedIdentifier:
    if hint == "video":
        warnings.append(WARN_ISBN_WITH_VIDEO_HINT)
    isbn13 = isbn10_to_isbn13(value)
    if isbn13 is None:
        return _result(
            raw,
            symbology,
            IdentifierScheme.ISBN_10,
            value,
            ValidationState.INVALID_CHECKSUM,
            addon=addon,
            warnings=warnings,
        )
    return _result(
        raw,
        symbology,
        IdentifierScheme.ISBN_10,
        value,
        ValidationState.VALID,
        addon=addon,
        warnings=warnings,
        keys=[isbn13.zfill(14)],
        equivalents={IdentifierScheme.ISBN_13: isbn13},
    )


def _classify_8(
    raw: str,
    symbology: str | None,
    skey: str,
    value: str,
    addon: str | None,
    warnings: list[str],
) -> ClassifiedIdentifier:
    """Decide EAN-8 vs UPC-E. The symbology is evidence, not truth: it only picks the preferred
    reading; a reading with a valid check digit beats one without (``SYMBOLOGY_MISMATCH``)."""
    ean8_ok = gtin_is_valid(value)
    upca = upce_to_upca(value)
    upce_ok = upca is not None and gtin_is_valid(upca)
    if "upce" in skey:
        want_upce = True
    elif "ean8" in skey:
        want_upce = False
    elif ean8_ok and upce_ok:
        warnings.append(WARN_AMBIGUOUS_8_DIGIT)
        want_upce = False
    else:
        want_upce = upce_ok and not ean8_ok
    claimed = "upce" in skey or "ean8" in skey
    if claimed and not (upce_ok if want_upce else ean8_ok) and upce_ok != ean8_ok:
        warnings.append(WARN_SYMBOLOGY_MISMATCH)
        want_upce = upce_ok

    if not want_upce:
        state = ValidationState.VALID if ean8_ok else ValidationState.INVALID_CHECKSUM
        return _result(
            raw,
            symbology,
            IdentifierScheme.EAN_8,
            value,
            state,
            addon=addon,
            warnings=warnings,
            keys=[value.zfill(14)],
        )

    if upca is None:
        warnings.append(WARN_UPCE_NUMBER_SYSTEM)
        return _result(
            raw,
            symbology,
            IdentifierScheme.UPC_E,
            value,
            ValidationState.UNSUPPORTED,
            addon=addon,
            warnings=warnings,
        )
    return _result(
        raw,
        symbology,
        IdentifierScheme.UPC_E,
        value,
        ValidationState.VALID if upce_ok else ValidationState.INVALID_CHECKSUM,
        addon=addon,
        warnings=warnings,
        keys=[upca.zfill(14)],
        equivalents={IdentifierScheme.UPC_A: upca, IdentifierScheme.EAN_13: "0" + upca},
    )


def _classify_expanded_upce(
    raw: str, symbology: str | None, value: str, addon: str | None, warnings: list[str]
) -> ClassifiedIdentifier | None:
    """Handle a UPC-E symbol delivered already expanded (12-digit UPC-A or 13-digit 0-prefixed).

    Returns ``None`` (fall back to plain GTIN handling) unless the value is a valid UPC-A that
    compresses to a UPC-E.
    """
    upca = value[1:] if len(value) == 13 and value[0] == "0" else value
    if len(upca) != 12:
        return None
    upce = upca_to_upce(upca)
    if upce is None:
        return None
    warnings.append(WARN_UPCE_EXPANDED)
    return _result(
        raw,
        symbology,
        IdentifierScheme.UPC_E,
        upce,
        ValidationState.VALID,
        addon=addon,
        warnings=warnings,
        keys=[upca.zfill(14)],
        equivalents={IdentifierScheme.UPC_A: upca, IdentifierScheme.EAN_13: "0" + upca},
    )


_GTIN_SCHEMES = {
    12: IdentifierScheme.UPC_A,
    13: IdentifierScheme.EAN_13,
    14: IdentifierScheme.GTIN_14,
}


def _classify_gtin(
    raw: str,
    symbology: str | None,
    value: str,
    addon: str | None,
    warnings: list[str],
    hint: Hint | None,
) -> ClassifiedIdentifier:
    is_isbn = len(value) == 13 and value[:3] in ("978", "979")
    scheme = IdentifierScheme.ISBN_13 if is_isbn else _GTIN_SCHEMES[len(value)]
    if hint == "book" and not is_isbn:
        warnings.append(WARN_BOOK_HINT_NON_ISBN)
    if hint == "video" and is_isbn:
        warnings.append(WARN_ISBN_WITH_VIDEO_HINT)
    if scheme is IdentifierScheme.GTIN_14 and value.startswith("9"):
        # Indicator 9 = variable-measure trade item; not a catalogable retail package.
        warnings.append(WARN_GTIN14_VARIABLE_MEASURE)
        state = ValidationState.UNSUPPORTED
        return _result(raw, symbology, scheme, value, state, addon=addon, warnings=warnings)
    if not gtin_is_valid(value):
        return _result(
            raw,
            symbology,
            scheme,
            value,
            ValidationState.INVALID_CHECKSUM,
            addon=addon,
            warnings=warnings,
        )

    equivalents: dict[IdentifierScheme, str] = {}
    if scheme is IdentifierScheme.ISBN_13:
        isbn10 = isbn13_to_isbn10(value)
        if isbn10 is not None:
            equivalents[IdentifierScheme.ISBN_10] = isbn10
    elif scheme is IdentifierScheme.UPC_A:
        equivalents[IdentifierScheme.EAN_13] = "0" + value
    elif scheme is IdentifierScheme.EAN_13 and value.startswith("0"):
        equivalents[IdentifierScheme.UPC_A] = value[1:]
        warnings.append(WARN_UPCA_AS_EAN13)
    elif scheme is IdentifierScheme.GTIN_14 and value.startswith("0"):
        equivalents[IdentifierScheme.EAN_13] = value[1:]
    return _result(
        raw,
        symbology,
        scheme,
        value,
        ValidationState.VALID,
        addon=addon,
        warnings=warnings,
        keys=[value.zfill(14)],
        equivalents=equivalents,
    )
