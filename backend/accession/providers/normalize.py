"""Small helpers shared by the provider adapters: clamp provider text to the catalog's limits,
parse years and dates, map language codes. Provider text is untrusted and inert: it is never
interpreted, only trimmed."""

from __future__ import annotations

import re
from typing import Any, Final

__all__ = ["clamp", "iso_date", "language_tag", "normalize_title", "text_of", "year_of"]

_YEAR: Final = re.compile(r"(?<!\d)(1[0-9]{3}|2[0-9]{3})(?!\d)")
_ISO_DATE: Final = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_SPACES: Final = re.compile(r"\s+")

#: ISO 639-2 (Open Library) and ISO 639-1 codes to BCP 47 primary subtags; a small, honest table:
#: an unknown code yields no suggestion rather than a guess.
_LANGUAGES: Final = {
    "eng": "en", "fre": "fr", "fra": "fr", "ger": "de", "deu": "de", "spa": "es", "ita": "it",
    "jpn": "ja", "por": "pt", "rus": "ru", "chi": "zh", "zho": "zh", "dut": "nl", "nld": "nl",
    "swe": "sv", "dan": "da", "nor": "no", "fin": "fi", "pol": "pl", "kor": "ko", "lat": "la",
    "gre": "el", "ell": "el", "heb": "he", "ara": "ar", "hin": "hi", "tur": "tr", "cze": "cs",
    "ces": "cs", "hun": "hu",
}  # fmt: skip


def clamp(value: Any, limit: int) -> str | None:
    """``value`` as trimmed text of at most ``limit`` characters, or ``None`` when blank."""
    if not isinstance(value, str):
        return None
    text = value.replace("\r\n", "\n").strip()
    if not text:
        return None
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def text_of(value: Any) -> str | None:
    """Open Library text values are a string or ``{"type": "/type/text", "value": …}``."""
    if isinstance(value, dict):
        value = value.get("value")
    return value if isinstance(value, str) else None


def year_of(value: Any) -> int | None:
    """The first four-digit year (1000-2999) in a provider date string or number."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value if 1000 <= value <= 2999 else None
    if not isinstance(value, str):
        return None
    match = _YEAR.search(value)
    return int(match.group(1)) if match else None


def iso_date(value: Any) -> str | None:
    """``YYYY-MM-DD`` when ``value`` is exactly that and a plausible date, else ``None``."""
    if not isinstance(value, str):
        return None
    match = _ISO_DATE.match(value.strip())
    if not match:
        return None
    year, month, day = (int(g) for g in match.groups())
    if not (1000 <= year <= 2999 and 1 <= month <= 12 and 1 <= day <= 31):
        return None
    return f"{year:04d}-{month:02d}-{day:02d}"


def language_tag(code: Any) -> str | None:
    """A BCP 47 tag for a provider language code (``eng``, ``/languages/eng``, ``en-US``)."""
    if not isinstance(code, str):
        return None
    code = code.rsplit("/", 1)[-1].strip().lower()
    if not code:
        return None
    if code in _LANGUAGES:
        return _LANGUAGES[code]
    primary = code.split("-", 1)[0]
    return primary if len(primary) == 2 and primary.isalpha() else None


def normalize_title(value: str) -> str:
    """Lower-cased, punctuation-light form for comparing a query with a provider title."""
    cleaned = re.sub(r"[^\w\s]", " ", value.casefold())
    return _SPACES.sub(" ", cleaned).strip()
