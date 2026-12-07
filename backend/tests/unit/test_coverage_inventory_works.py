"""TV coverage, holding placement, locations, providers, creators and series (DB-002 rules)."""

from __future__ import annotations

import pytest

from accession.domain.coverage import (
    CoverageRow,
    all_seasons_known_default,
    all_seasons_known_errors,
    content_coverage_label,
    coverage_errors,
    release_coverage_label,
    season_summary,
)
from accession.domain.inventory import (
    MAX_LOCATION_DEPTH,
    location_ancestors,
    location_depth,
    location_descendants,
    location_name_errors,
    location_parent_errors,
    location_path,
    placement_errors,
    provider_label_errors,
    website_url_errors,
)
from accession.domain.works import (
    CreatorLine,
    SeriesLine,
    all_seasons_known_after_type_change,
    creator_errors,
    series_errors,
    work_type_change_errors,
)
from accession.errors import FieldError

D = chr(0x2013)  # en dash


def codes(errors: list[FieldError]) -> list[str]:
    return [e.code for e in errors]


# --------------------------------------------------------------------------- §8.5 TV coverage

R9 = [CoverageRow(n, "UNKNOWN", False, None, "Listed on packaging") for n in range(1, 6)]
R10 = [
    CoverageRow(0, "PARTIAL", False, None, "Two specials listed on the back cover"),
    CoverageRow(6, "COMPLETE", True),
    CoverageRow(7, "COMPLETE", True),
    CoverageRow(8, "COMPLETE", True),
    CoverageRow(9, "PARTIAL", True, f"E1{D}E12"),
]


def test_8_5_rendering() -> None:
    assert content_coverage_label(R9, True) == f"Seasons 1{D}5 listed; episode coverage unverified"
    assert content_coverage_label(R10, True) == (
        f"Seasons 6{D}8 complete (verified); Season 9 partial (E1{D}E12); "
        "Specials partial (unverified)"
    )
    assert content_coverage_label([], False) == "Coverage unknown"


def test_labels_never_claim_more_than_the_rows() -> None:
    rows = [CoverageRow(1, "COMPLETE", True), CoverageRow(3, "COMPLETE", True)]
    assert content_coverage_label(rows, False) == (
        "Seasons 1, 3 complete (verified); other seasons unknown"
    )
    assert content_coverage_label([CoverageRow(2, "COMPLETE", False)], True) == (
        "Season 2 complete (unverified)"
    )
    assert content_coverage_label([CoverageRow(0, "UNKNOWN")], True) == (
        "Specials listed; episode coverage unverified"
    )


def test_release_label_over_contents() -> None:
    film = {"title": "Film", "work_type": "FILM", "all_seasons_known": None, "rows": []}
    tv = {"title": "Field Office", "work_type": "TV_SERIES", "all_seasons_known": True, "rows": R9}
    other = {"title": "Spin-off", "work_type": "TV_SERIES", "all_seasons_known": False, "rows": []}
    assert release_coverage_label([film]) is None
    assert release_coverage_label([tv]) == content_coverage_label(R9, True)
    assert release_coverage_label([tv, other]) == (
        f"Field Office: {content_coverage_label(R9, True)} | Spin-off: Coverage unknown"
    )


def test_series_summary_over_owned_releases_never_says_complete_series() -> None:
    summary = season_summary(
        [
            {"release_id": "R9", "all_seasons_known": True, "rows": R9},
            {"release_id": "R10", "all_seasons_known": True, "rows": R10},
            {"release_id": "R11", "all_seasons_known": False, "rows": []},
        ]
    )
    assert [s["season_number"] for s in summary["seasons"]] == list(range(10))
    by_number = {s["season_number"]: s for s in summary["seasons"]}
    assert by_number[0]["label"] == "Specials"
    assert (by_number[0]["best_status"], by_number[0]["verified"]) == ("PARTIAL", False)
    assert (by_number[1]["best_status"], by_number[1]["verified"]) == ("UNKNOWN", False)
    assert (by_number[6]["best_status"], by_number[6]["verified"]) == ("COMPLETE", True)
    assert by_number[9]["releases"] == [
        {
            "release_id": "R10",
            "coverage_status": "PARTIAL",
            "verified": True,
            "episode_subset": f"E1{D}E12",
        }
    ]
    assert summary["releases_not_fully_listed"] == ["R11"]
    assert summary["label"] == (
        f"Seasons 1{D}9 and specials represented in owned releases; "
        "1 owned release with seasons not fully listed"
    )
    assert "complete series" not in summary["label"].lower()
    assert season_summary([])["label"] == "No season coverage recorded for owned releases"


def test_inv11_coverage_validation() -> None:
    assert coverage_errors("TV_SERIES", R10) == []
    assert codes(coverage_errors("FILM", R9)) == ["season_coverage_requires_tv_series"]
    bad = [CoverageRow(1, "UNKNOWN", True), CoverageRow(1, "COMPLETE", True)]
    assert [(e.loc, e.code) for e in coverage_errors("TV_SERIES", bad)] == [
        (("body", "season_coverage", 0, "verified"), "unknown_coverage_cannot_be_verified"),
        (("body", "season_coverage", 1, "season_number"), "duplicate_season"),
    ]


def test_all_seasons_known_is_non_null_exactly_for_tv() -> None:
    assert all_seasons_known_default("TV_SERIES", None) is False
    assert all_seasons_known_default("TV_SERIES", True) is True
    assert all_seasons_known_default("FILM", None) is None
    assert codes(all_seasons_known_errors("FILM", False, 0)) == [
        "all_seasons_known_requires_tv_series"
    ]
    assert codes(all_seasons_known_errors("TV_SERIES", True, 0)) == [
        "all_seasons_known_requires_coverage"
    ]
    assert all_seasons_known_errors("TV_SERIES", True, 5) == []
    assert all_seasons_known_errors("TV_SERIES", None, 0) == []


# --------------------------------------------------------------------------- holdings (INV-04/06)


@pytest.mark.parametrize(
    ("kind", "location", "provider", "condition", "expected"),
    [
        ("PHYSICAL", "L4", None, "GOOD", []),
        ("PHYSICAL", None, None, None, []),
        ("PHYSICAL", "L4", "D1", None, ["digital_provider_requires_digital_kind"]),
        ("OWNED_FILE", None, "D2", None, []),
        ("STOREFRONT_ENTITLEMENT", None, "D1", None, []),
        ("STOREFRONT_ENTITLEMENT", "L4", "D1", None, ["location_requires_physical"]),
        ("OWNED_FILE", None, None, "GOOD", ["condition_requires_physical"]),
    ],
)
def test_inv04_placement(
    kind: str, location: str | None, provider: str | None, condition: str | None, expected: list
) -> None:  # type: ignore[type-arg]
    assert codes(placement_errors(kind, location, provider, condition)) == expected


# --------------------------------------------------------------------------- locations (INV-13)

TREE: dict[str, str | None] = {"L1": None, "L2": "L1", "L3": None, "L4": "L3", "L5": None}
NAMES = {
    "L1": "Office",
    "L2": "Bookcase 1",
    "L3": "Living Room",
    "L4": "Movie shelf",
    "L5": "Garage",
}


def test_location_paths_and_descendants() -> None:
    assert location_path(TREE, NAMES, "L2") == ["Office", "Bookcase 1"]
    assert location_ancestors(TREE, "L2") == ["L1"]
    assert (location_depth(TREE, "L1"), location_depth(TREE, "L2")) == (1, 2)
    assert location_descendants(TREE, "L3") == {"L3", "L4"}
    assert location_descendants(TREE, "L5") == {"L5"}


def test_location_parent_rules() -> None:
    assert location_parent_errors(TREE, None, "L2") == []  # new child of Bookcase 1
    assert location_parent_errors(TREE, "L4", "L1") == []  # move the shelf to the office
    assert codes(location_parent_errors(TREE, "L1", "L1")) == ["location_self_parent"]
    assert codes(location_parent_errors(TREE, "L1", "L2")) == ["location_cycle"]
    assert location_parent_errors(TREE, "L1", None) == []


def test_location_depth_limit() -> None:
    chain: dict[str, str | None] = {"n1": None}
    for i in range(2, MAX_LOCATION_DEPTH + 1):
        chain[f"n{i}"] = f"n{i - 1}"
    deepest = f"n{MAX_LOCATION_DEPTH}"
    assert codes(location_parent_errors(chain, None, deepest)) == ["location_depth_exceeded"]
    assert location_parent_errors(chain, None, f"n{MAX_LOCATION_DEPTH - 1}") == []
    # Moving a 2-level subtree under depth 7 would make depth 9.
    tree = {**chain, "a": None, "b": "a"}
    assert codes(location_parent_errors(tree, "a", f"n{MAX_LOCATION_DEPTH - 1}")) == [
        "location_depth_exceeded"
    ]


def test_sibling_names_and_provider_labels_are_case_insensitive() -> None:
    assert codes(location_name_errors("bookcase 1", ["Bookcase 1"])) == ["location_name_taken"]
    assert location_name_errors("Bookcase 2", ["Bookcase 1"]) == []
    assert codes(provider_label_errors("home nas", ["Home NAS"])) == ["provider_label_taken"]
    assert provider_label_errors("Home NAS 2", ["Home NAS"]) == []


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        (None, True),
        ("https://store.example.invalid", True),
        ("http://nas.local:5000/share", True),
        ("ftp://example.com", False),
        ("https://", False),
        ("https://user:pw@example.com", False),
        ("https://exa mple.com", False),
        ("javascript:alert(1)", False),
        ("https://example.com/" + "a" * 500, False),
        ("https://example.com:99999", False),
    ],
)
def test_website_url(url: str | None, ok: bool) -> None:
    assert codes(website_url_errors(url)) == ([] if ok else ["invalid_website_url"])


# --------------------------------------------------------------------------- works


def test_creator_rules() -> None:
    ok = [CreatorLine("Ada", "AUTHOR"), CreatorLine("Ada", "ILLUSTRATOR")]
    assert creator_errors(ok) == []
    dup = [CreatorLine("Ada", "AUTHOR"), CreatorLine(" ada ", "AUTHOR")]
    assert [(e.loc, e.code) for e in creator_errors(dup)] == [
        (("body", "creators", 1), "duplicate_creator")
    ]
    many = [CreatorLine(f"P{i}", "OTHER") for i in range(51)]
    assert codes(creator_errors(many)) == ["too_many_creators"]


def test_series_rules() -> None:
    ok = [SeriesLine("Ember Gate", "FILM_FRANCHISE", "1", 1.0), SeriesLine("Ember Gate", "OTHER")]
    assert series_errors(ok) == []
    dup = [SeriesLine("Ember Gate", "FILM_FRANCHISE"), SeriesLine("ember gate", "FILM_FRANCHISE")]
    assert codes(series_errors(dup)) == ["duplicate_series"]
    assert codes(series_errors([SeriesLine("X", "OTHER", None, float("nan"))])) == [
        "invalid_sort_index"
    ]


def test_inv24_type_change() -> None:
    kw = {"activity_session_count": 0, "season_coverage_count": 0}
    assert work_type_change_errors("FILM", "TV_SERIES", **kw) == []
    assert codes(
        work_type_change_errors(
            "TV_SERIES", "FILM", activity_session_count=0, season_coverage_count=3
        )
    ) == ["work_type_change_blocked"]
    assert (
        work_type_change_errors("FILM", "FILM", activity_session_count=2, season_coverage_count=0)
        == []
    )
    assert all_seasons_known_after_type_change("FILM", "TV_SERIES") == (True, 0)
    assert all_seasons_known_after_type_change("TV_SERIES", "BOOK") == (True, None)
    assert all_seasons_known_after_type_change("FILM", "BOOK") == (False, None)
