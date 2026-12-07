"""Catalog core vocabulary and pure rules (domain-model §3, §4.2-4.3, §5; ADR-0002).

Work → Release (via ``release_contents``) → Holding. Everything here is pure (no DB, no HTTP):
the enum values, text bounds, the computed release label and the field-level checks that the
schemas and the catalog commands share. Rules that need stored state live in
``slipcase.services.catalog``.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from datetime import date
from enum import StrEnum
from typing import Final, Literal, get_args

from slipcase.domain.currencies import is_currency_code
from slipcase.domain.state_machine import StateMachine

__all__ = [
    "CONDITIONS",
    "CONTENT_ROLES",
    "COVERAGE_STATUSES",
    "CREATOR_ROLES",
    "CUTS",
    "HOLDING_STATUSES",
    "HOLDING_STATUS_MACHINE",
    "IDENTIFIER_SOURCES",
    "METADATA_STATES",
    "METADATA_STATE_MACHINE",
    "OWNERSHIP_KINDS",
    "PROVIDER_KINDS",
    "SERIES_KINDS",
    "SYMBOLOGIES",
    "TEXT_LIMITS",
    "UNIDENTIFIED_RELEASE",
    "WORK_TYPES",
    "Condition",
    "ContentRole",
    "CoverageStatus",
    "CreatorRole",
    "Cut",
    "HoldingStatus",
    "IdentifierSource",
    "MetadataState",
    "OwnershipKind",
    "ProviderKind",
    "SeriesKind",
    "Symbology",
    "WorkType",
    "is_currency_code",
    "is_language_tag",
    "is_real_date",
    "normalize_title",
    "release_label",
    "release_year_matches_date",
]

WorkType = Literal["BOOK", "FILM", "TV_SERIES"]


class MetadataState(StrEnum):
    VERIFIED = "VERIFIED"
    PROVISIONAL = "PROVISIONAL"
    NEEDS_VERIFICATION = "NEEDS_VERIFICATION"


METADATA_STATE_MACHINE = StateMachine(
    "MetadataState",
    {
        MetadataState.VERIFIED: frozenset(
            {MetadataState.PROVISIONAL, MetadataState.NEEDS_VERIFICATION}
        ),
        MetadataState.PROVISIONAL: frozenset(
            {MetadataState.VERIFIED, MetadataState.NEEDS_VERIFICATION}
        ),
        MetadataState.NEEDS_VERIFICATION: frozenset(
            {MetadataState.VERIFIED, MetadataState.PROVISIONAL}
        ),
    },
)

ContentRole = Literal["MAIN", "BONUS", "OTHER"]
Cut = Literal["THEATRICAL", "EXTENDED", "DIRECTORS_CUT", "UNRATED", "OTHER", "UNKNOWN"]
OwnershipKind = Literal["PHYSICAL", "OWNED_FILE", "STOREFRONT_ENTITLEMENT"]


class HoldingStatus(StrEnum):
    OWNED = "OWNED"
    NO_LONGER_OWNED = "NO_LONGER_OWNED"
    LOST = "LOST"


HOLDING_STATUS_MACHINE = StateMachine(
    "HoldingStatus",
    {
        HoldingStatus.OWNED: frozenset({HoldingStatus.NO_LONGER_OWNED, HoldingStatus.LOST}),
        HoldingStatus.NO_LONGER_OWNED: frozenset({HoldingStatus.OWNED, HoldingStatus.LOST}),
        HoldingStatus.LOST: frozenset({HoldingStatus.OWNED, HoldingStatus.NO_LONGER_OWNED}),
    },
)

Condition = Literal["NEW", "LIKE_NEW", "GOOD", "FAIR", "POOR", "DAMAGED"]
# DB-002 (M2) vocabularies.
CreatorRole = Literal[
    "AUTHOR",
    "EDITOR",
    "TRANSLATOR",
    "ILLUSTRATOR",
    "NARRATOR",
    "DIRECTOR",
    "WRITER",
    "CREATOR",
    "PRODUCER",
    "OTHER",
]
SeriesKind = Literal["BOOK_SERIES", "FILM_FRANCHISE", "OTHER"]
CoverageStatus = Literal["COMPLETE", "PARTIAL", "UNKNOWN"]
ProviderKind = Literal["STOREFRONT", "LOCAL_STORAGE", "OTHER"]
Symbology = Literal["EAN_13", "EAN_8", "UPC_A", "UPC_E", "ITF_14", "CODE_128", "OTHER"]
IdentifierSource = Literal["OPTICAL_SCAN", "MANUAL_ENTRY", "PROVIDER", "AI_INFERRED", "IMPORT"]

WORK_TYPES: Final = frozenset(get_args(WorkType))
METADATA_STATES: Final = frozenset(MetadataState)
CONTENT_ROLES: Final = frozenset(get_args(ContentRole))
CUTS: Final = frozenset(get_args(Cut))
OWNERSHIP_KINDS: Final = frozenset(get_args(OwnershipKind))
HOLDING_STATUSES: Final = frozenset(HoldingStatus)
CONDITIONS: Final = frozenset(get_args(Condition))
CREATOR_ROLES: Final = frozenset(get_args(CreatorRole))
SERIES_KINDS: Final = frozenset(get_args(SeriesKind))
COVERAGE_STATUSES: Final = frozenset(get_args(CoverageStatus))
PROVIDER_KINDS: Final = frozenset(get_args(ProviderKind))
SYMBOLOGIES: Final = frozenset(get_args(Symbology))
IDENTIFIER_SOURCES: Final = frozenset(get_args(IdentifierSource))

#: Maximum lengths (domain-model §4.2-4.3; SQL CHECKs mirror them).
TEXT_LIMITS: Final[dict[str, int]] = {
    "work.title": 500,
    "work.sort_title": 500,
    "work.description": 10_000,
    "work.primary_language": 35,
    "release.display_name": 300,
    "release.edition_name": 200,
    "release.publisher_or_studio": 200,
    "release.region_code": 16,
    "release.language": 35,
    "release.packaging": 100,
    "release.notes": 4000,
    "release_content.notes": 1000,
    "holding.notes": 2000,
    # DB-002
    "work_creator.name": 300,
    "work_creator.role_detail": 100,
    "series_group.name": 300,
    "series_group.description": 2000,
    "series_member.label": 50,
    "media_format.display_name": 60,
    "release_format.description": 200,
    "release_format.technical_notes": 500,
    "season_coverage.episode_subset": 500,
    "season_coverage.notes": 1000,
    "location.name": 100,
    "location.notes": 1000,
    "digital_provider.label": 100,
    "digital_provider.website_url": 500,
    "digital_provider.notes": 1000,
    "identifier.raw_value": 64,
    "identifier.source_detail": 100,
    "identifier.custom_label": 100,
}

#: Label shown for a Release with no display name, edition or formats (domain-model §4.2).
UNIDENTIFIED_RELEASE: Final = "Unidentified release"


def release_label(
    display_name: str | None,
    edition_name: str | None,
    format_names: Sequence[str] = (),
) -> str:
    """The computed label: display name → edition → formats → "Unidentified release".

    ``format_names`` are the display names of the Release's formats in ``position`` order
    (DB-002); they are joined with " + " (a DVD/Blu-ray combo is "Blu-ray + DVD"). The server
    never invents a name; this label is display-only and is never stored.
    """
    for candidate in (display_name, edition_name):
        if candidate is not None and candidate.strip():
            return candidate
    names = [n for n in format_names if n.strip()]
    if names:
        return " + ".join(names)
    return UNIDENTIFIED_RELEASE


_SPACE = re.compile(r"\s+")
_PUNCT = re.compile(r"[^\w\s]", re.UNICODE)


def normalize_title(title: str) -> str:
    """Comparison key for ``POSSIBLE_DUPLICATE_WORK``: NFKC, case-folded, punctuation dropped,
    whitespace collapsed. Never stored."""
    folded = unicodedata.normalize("NFKC", title).casefold()
    return _SPACE.sub(" ", _PUNCT.sub(" ", folded)).strip()


_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def is_real_date(value: str) -> bool:
    """``YYYY-MM-DD`` and a real calendar date (D4: the SQL GLOB checks only the shape)."""
    if not _DATE.fullmatch(value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return value >= "0001-01-01"


def release_year_matches_date(release_year: int | None, release_date: str | None) -> bool:
    """``releases`` CHECK: a release date needs a release year equal to the date's year."""
    if release_date is None:
        return True
    return release_year is not None and release_year == int(release_date[:4])


# BCP 47 shape: a 2-8 letter primary subtag, then 1-8 alphanumeric subtags (e.g. ``en``,
# ``pt-BR``, ``zh-Hant-TW``). Registry membership is not checked.
_LANGUAGE_TAG = re.compile(r"[A-Za-z]{2,8}(-[A-Za-z0-9]{1,8})*")


def is_language_tag(value: str) -> bool:
    return len(value) <= 35 and _LANGUAGE_TAG.fullmatch(value) is not None
