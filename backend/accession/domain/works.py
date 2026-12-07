"""Work creators, series membership and type changes (domain-model §4.2; INV-24).

Pure. ``creators[]`` and ``series[]`` are whole-set fields on Work create and PATCH (merge-patch:
an array replaces the set).

* Creators keep request order (``position`` 0..n-1). The same name may appear with different
  roles (author and illustrator), but not twice with the same role (``duplicate_creator``).
* A series membership names its group by ``{name, kind}``; the service finds the group
  case-insensitively or creates it (warning ``SERIES_CREATED``). A Work is in a group at most
  once (``duplicate_series``). TV seasons are never series members.
* INV-24: ``type`` changes only while the Work has no activity sessions and no season coverage
  rows; leaving ``TV_SERIES`` sets ``all_seasons_known`` to NULL on the Work's content rows and
  entering it sets them to 0.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from accession.errors import FieldError

__all__ = [
    "MAX_CREATORS",
    "MAX_SERIES",
    "CreatorLine",
    "SeriesLine",
    "all_seasons_known_after_type_change",
    "creator_errors",
    "series_errors",
    "series_key",
    "work_type_change_errors",
]

MAX_CREATORS: Final = 50
MAX_SERIES: Final = 20


@dataclass(frozen=True, slots=True)
class CreatorLine:
    name: str
    role: str
    role_detail: str | None = None


@dataclass(frozen=True, slots=True)
class SeriesLine:
    name: str
    kind: str
    label: str | None = None
    sort_index: float | None = None


def creator_errors(
    lines: Sequence[CreatorLine], loc: tuple[str | int, ...] = ("body", "creators")
) -> list[FieldError]:
    errors: list[FieldError] = []
    if len(lines) > MAX_CREATORS:
        errors.append(FieldError(loc, "too_many_creators", f"At most {MAX_CREATORS} creators."))
    seen: set[tuple[str, str, str]] = set()
    for i, line in enumerate(lines):
        key = (line.name.strip().casefold(), line.role, (line.role_detail or "").casefold())
        if key in seen:
            errors.append(
                FieldError(
                    (*loc, i),
                    "duplicate_creator",
                    "This creator is listed twice with the same role.",
                )
            )
        seen.add(key)
    return errors


def series_key(name: str, kind: str) -> tuple[str, str]:
    """Group identity: name case-insensitively plus kind (``ux_series_groups_name_kind``)."""
    return name.strip().casefold(), kind


def series_errors(
    lines: Sequence[SeriesLine], loc: tuple[str | int, ...] = ("body", "series")
) -> list[FieldError]:
    errors: list[FieldError] = []
    if len(lines) > MAX_SERIES:
        errors.append(FieldError(loc, "too_many_series", f"At most {MAX_SERIES} series."))
    seen: set[tuple[str, str]] = set()
    for i, line in enumerate(lines):
        key = series_key(line.name, line.kind)
        if key in seen:
            errors.append(FieldError((*loc, i), "duplicate_series", "This series is listed twice."))
        seen.add(key)
        if line.sort_index is not None and not math.isfinite(line.sort_index):
            errors.append(
                FieldError(
                    (*loc, i, "sort_index"), "invalid_sort_index", "sort_index must be finite."
                )
            )
    return errors


def work_type_change_errors(
    current: str,
    requested: str,
    *,
    activity_session_count: int,
    season_coverage_count: int,
    loc: tuple[str | int, ...] = ("body", "type"),
) -> list[FieldError]:
    """INV-24: block a type change while sessions or coverage rows depend on the type."""
    if current == requested:
        return []
    if activity_session_count or season_coverage_count:
        blockers = []
        if activity_session_count:
            blockers.append(f"{activity_session_count} activity session(s)")
        if season_coverage_count:
            blockers.append(f"{season_coverage_count} season coverage row(s)")
        return [
            FieldError(
                loc,
                "work_type_change_blocked",
                f"The type cannot change while the Work has {' and '.join(blockers)}.",
            )
        ]
    return []


def all_seasons_known_after_type_change(current: str, requested: str) -> tuple[bool, int | None]:
    """``(rewrite, value)`` for ``release_contents.all_seasons_known`` after a type change."""
    if current == requested:
        return False, None
    if requested == "TV_SERIES":
        return True, 0
    if current == "TV_SERIES":
        return True, None
    return False, None
