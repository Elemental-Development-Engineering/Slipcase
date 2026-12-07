"""TV season coverage rules and labels (domain-model §4.2, §8.5; INV-11, INV-12, INV-24).

Pure. A coverage row says what a Release's packaging or a person's check established about one
season of a ``TV_SERIES`` Work in that Release. Coverage is never inferred (INV-12): the server
only stores what the actor sent, and labels never claim more than the rows say (a summary never
says "complete series").

Rules (field codes, api-contract §8.13):

* rows exist only under TV content (``season_coverage_requires_tv_series``);
* ``season_number`` ≥0, 0 = specials (schema); at most one row per season (``duplicate_season``);
* ``UNKNOWN`` is never ``verified`` (``unknown_coverage_cannot_be_verified``);
* ``all_seasons_known`` is non-NULL exactly for TV content: it defaults to ``false`` and is
  rejected on other content (``all_seasons_known_requires_tv_series``). ``true`` needs at least
  one row (``all_seasons_known_requires_coverage``): "every season is listed" with nothing
  listed says nothing.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from accession.errors import FieldError

__all__ = [
    "COVERAGE_UNKNOWN",
    "MAX_SEASON_NUMBER",
    "CoverageRow",
    "all_seasons_known_default",
    "all_seasons_known_errors",
    "content_coverage_label",
    "coverage_errors",
    "release_coverage_label",
    "season_summary",
]

#: Upper bound accepted for ``season_number`` (schema; real series stay far below it).
MAX_SEASON_NUMBER: Final = 999
COVERAGE_UNKNOWN: Final = "Coverage unknown"
_DASH: Final = chr(0x2013)  # en dash, as in "Seasons 1-5" (domain-model §8.5)


@dataclass(frozen=True, slots=True)
class CoverageRow:
    season_number: int
    coverage_status: str
    verified: bool = False
    episode_subset: str | None = None
    notes: str | None = None


# --------------------------------------------------------------------------- validation


def all_seasons_known_default(work_type: str, requested: bool | None) -> bool | None:
    """The stored ``all_seasons_known``: TV content → requested or ``False``; else ``None``."""
    if work_type != "TV_SERIES":
        return None
    return bool(requested) if requested is not None else False


def all_seasons_known_errors(
    work_type: str,
    requested: bool | None,
    row_count: int,
    loc: tuple[str | int, ...] = ("body",),
) -> list[FieldError]:
    if requested is None:
        return []
    if work_type != "TV_SERIES":
        return [
            FieldError(
                (*loc, "all_seasons_known"),
                "all_seasons_known_requires_tv_series",
                "all_seasons_known applies only to a TV series in the release.",
            )
        ]
    if requested and row_count == 0:
        return [
            FieldError(
                (*loc, "all_seasons_known"),
                "all_seasons_known_requires_coverage",
                "List the seasons in season_coverage before marking them all known.",
            )
        ]
    return []


def coverage_errors(
    work_type: str,
    rows: Sequence[CoverageRow],
    loc: tuple[str | int, ...] = ("body", "season_coverage"),
) -> list[FieldError]:
    """INV-11 for one content's whole ``season_coverage[]`` set."""
    if rows and work_type != "TV_SERIES":
        return [
            FieldError(
                loc,
                "season_coverage_requires_tv_series",
                "Season coverage applies only to a TV series.",
            )
        ]
    errors: list[FieldError] = []
    seen: set[int] = set()
    for i, row in enumerate(rows):
        if row.season_number in seen:
            errors.append(
                FieldError(
                    (*loc, i, "season_number"),
                    "duplicate_season",
                    f"Season {row.season_number} is listed twice.",
                )
            )
        seen.add(row.season_number)
        if row.coverage_status == "UNKNOWN" and row.verified:
            errors.append(
                FieldError(
                    (*loc, i, "verified"),
                    "unknown_coverage_cannot_be_verified",
                    "Coverage that is UNKNOWN cannot be verified; set the status you checked.",
                )
            )
    return errors


# --------------------------------------------------------------------------- labels


def _ranges(numbers: Sequence[int]) -> str:
    parts: list[str] = []
    start = prev = numbers[0]
    for n in [*numbers[1:], None]:
        if n is not None and n == prev + 1:
            prev = n
            continue
        parts.append(str(start) if start == prev else f"{start}{_DASH}{prev}")
        if n is not None:
            start = prev = n
    return ", ".join(parts)


def _seasons_phrase(numbers: Sequence[int]) -> str:
    regular = sorted(n for n in numbers if n > 0)
    word = "Season" if len(regular) == 1 else "Seasons"
    return f"{word} {_ranges(regular)}"


def _qualifiers(row: CoverageRow) -> str:
    quals: list[str] = []
    if row.episode_subset:
        quals.append(row.episode_subset)
    if row.coverage_status != "UNKNOWN":
        if not row.verified:
            quals.append("unverified")
        elif not row.episode_subset:
            quals.append("verified")
    return f" ({', '.join(quals)})" if quals else ""


def content_coverage_label(rows: Iterable[CoverageRow], all_seasons_known: bool | None) -> str:
    """The rendered coverage of one TV content (domain-model §8.5 "UI rendering").

    Seasons with the same status, verification and episode subset are grouped (ranges with an
    en dash); groups appear in season order and specials (season 0) come last. ``UNKNOWN`` rows
    render as "listed" with one trailing "episode coverage unverified". When
    ``all_seasons_known`` is false the rows may be incomplete, so "other seasons unknown" is
    appended. No rows: "Coverage unknown".
    """
    ordered = sorted(rows, key=lambda r: r.season_number)
    if not ordered:
        return COVERAGE_UNKNOWN
    groups: dict[tuple[str, bool, str | None], list[int]] = {}
    for row in ordered:
        key = (row.coverage_status, row.verified, row.episode_subset)
        groups.setdefault(key, []).append(row.season_number)
    segments: list[tuple[int, str]] = []
    any_unknown = False
    for (status, verified, subset), numbers in groups.items():
        sample = CoverageRow(numbers[0], status, verified, subset)
        verb = {"COMPLETE": "complete", "PARTIAL": "partial", "UNKNOWN": "listed"}[status]
        any_unknown = any_unknown or status == "UNKNOWN"
        regular = [n for n in numbers if n > 0]
        if regular:
            segments.append((regular[0], f"{_seasons_phrase(regular)} {verb}{_qualifiers(sample)}"))
        if 0 in numbers:
            segments.append((10**9, f"Specials {verb}{_qualifiers(sample)}"))
    parts = [text for _, text in sorted(segments, key=lambda s: s[0])]
    if any_unknown:
        parts.append("episode coverage unverified")
    if not all_seasons_known:
        parts.append("other seasons unknown")
    return "; ".join(parts)


def release_coverage_label(contents: Sequence[Mapping[str, Any]]) -> str | None:
    """The Release-level ``coverage_label``: ``None`` without TV content; the content's label
    for one TV content; ``"<title>: <label>"`` joined with " | " for several.

    Each item: ``{title, work_type, all_seasons_known, rows: [CoverageRow]}``.
    """
    tv = [c for c in contents if c["work_type"] == "TV_SERIES"]
    if not tv:
        return None
    labels = [(c["title"], content_coverage_label(c["rows"], c["all_seasons_known"])) for c in tv]
    if len(labels) == 1:
        return labels[0][1]
    return " | ".join(f"{title}: {label}" for title, label in labels)


_RANK: Final = {"COMPLETE": 3, "PARTIAL": 2, "UNKNOWN": 1}


def season_summary(owned: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The Work-level ``season_summary`` of a TV Work over its **owned** Releases (§8.5).

    ``owned`` holds one item per Release with ≥1 ``OWNED`` holding:
    ``{release_id, all_seasons_known, rows: [CoverageRow]}``. Each season lists every owned
    Release that covers it with that row's own status and verification; ``best_status`` is the
    strongest status among them and ``verified`` is true only when a row with that status is
    verified. Releases whose coverage is not fully listed are counted, never assumed. The label
    never claims "complete series".
    """
    seasons: dict[int, list[dict[str, Any]]] = {}
    incomplete: list[str] = []
    for item in sorted(owned, key=lambda i: str(i["release_id"])):
        rows: Sequence[CoverageRow] = item["rows"]
        if not item["all_seasons_known"]:
            incomplete.append(item["release_id"])
        for row in rows:
            seasons.setdefault(row.season_number, []).append(
                {
                    "release_id": item["release_id"],
                    "coverage_status": row.coverage_status,
                    "verified": row.verified,
                    "episode_subset": row.episode_subset,
                }
            )
    out: list[dict[str, Any]] = []
    for number in sorted(seasons):
        entries = seasons[number]
        best = max(entries, key=lambda e: _RANK[e["coverage_status"]])["coverage_status"]
        out.append(
            {
                "season_number": number,
                "label": "Specials" if number == 0 else f"Season {number}",
                "best_status": best,
                "verified": any(e["verified"] for e in entries if e["coverage_status"] == best),
                "releases": entries,
            }
        )
    numbers = [s["season_number"] for s in out]
    if numbers:
        regular = [n for n in numbers if n > 0]
        phrase = _seasons_phrase(regular) if regular else ""
        if 0 in numbers:
            phrase = f"{phrase} and specials" if phrase else "Specials"
        label = f"{phrase} represented in owned releases"
    else:
        label = "No season coverage recorded for owned releases"
    if incomplete:
        noun = "release" if len(incomplete) == 1 else "releases"
        label += f"; {len(incomplete)} owned {noun} with seasons not fully listed"
    return {
        "seasons": out,
        "owned_release_count": len(owned),
        "releases_not_fully_listed": incomplete,
        "label": label,
    }
