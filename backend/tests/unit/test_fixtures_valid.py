"""Runs scripts/validate_fixtures.py against the committed catalog fixture and checks that the
validator itself rejects deliberately broken copies."""

from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[3]
CATALOG = REPO / "tests" / "fixtures" / "catalog" / "catalog.json"
PROVIDERS = REPO / "tests" / "fixtures" / "providers"


def _load_validator() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "validate_fixtures", REPO / "scripts" / "validate_fixtures.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


validator = _load_validator()


@pytest.fixture
def catalog() -> dict[str, Any]:
    return json.loads(CATALOG.read_text(encoding="utf-8"))  # type: ignore[no-any-return]


def test_catalog_is_valid(catalog: dict[str, Any]) -> None:
    assert validator.validate(catalog) == []


def test_validator_main_exit_code() -> None:
    assert validator.main([str(CATALOG)]) == 0


def test_provider_fixtures_are_marked_synthetic() -> None:
    files = sorted(PROVIDERS.rglob("*.json"))
    assert files
    for f in files:
        assert json.loads(f.read_text(encoding="utf-8"))["_fixture_note"] == "synthetic", f


def _mutate_and_expect(catalog: dict[str, Any], fn: Any, needle: str) -> None:
    broken = copy.deepcopy(catalog)
    fn(broken)
    errors = validator.validate(broken)
    assert any(needle in e for e in errors), errors


def test_detects_dangling_fk(catalog: dict[str, Any]) -> None:
    def fn(c: dict[str, Any]) -> None:
        c["holdings"][0]["release_id"] = "00000000-0000-4000-8000-000000000000"

    _mutate_and_expect(catalog, fn, "not found in releases")


def test_detects_release_without_content(catalog: dict[str, Any]) -> None:
    def fn(c: dict[str, Any]) -> None:
        rid = c["releases"][0]["id"]
        c["release_contents"] = [rc for rc in c["release_contents"] if rc["release_id"] != rid]

    _mutate_and_expect(catalog, fn, "has no release_contents")


def test_detects_identifier_owner_violations(catalog: dict[str, Any]) -> None:
    def both(c: dict[str, Any]) -> None:
        c["identifiers"][0]["work_id"] = c["works"][0]["id"]

    def neither(c: dict[str, Any]) -> None:
        c["identifiers"][0]["release_id"] = None

    _mutate_and_expect(catalog, both, "exactly one")
    _mutate_and_expect(catalog, neither, "exactly one")


def _ident(c: dict[str, Any], scheme: str) -> dict[str, Any]:
    return next(i for i in c["identifiers"] if i["scheme"] == scheme)


def test_detects_valid_row_with_bad_checksum(catalog: dict[str, Any]) -> None:
    def fn(c: dict[str, Any]) -> None:
        ident = next(
            i for i in c["identifiers"] if i["scheme"] == "UPC_A" and i["input_scheme"] == "UPC_A"
        )
        last = ident["normalized_value"][-1]
        bad = ident["normalized_value"][:-1] + str((int(last) + 1) % 10)
        ident["raw_value"] = ident["normalized_value"] = bad

    _mutate_and_expect(catalog, fn, "fails classify")


def test_detects_invalid_marked_identifier_that_passes(catalog: dict[str, Any]) -> None:
    def fn(c: dict[str, Any]) -> None:
        ident = next(i for i in c["identifiers"] if i["validation_state"] == "INVALID_CHECKSUM")
        ident["raw_value"] = ident["normalized_value"] = "036000291452"

    _mutate_and_expect(catalog, fn, "marked INVALID_CHECKSUM")


def test_detects_stored_isbn10(catalog: dict[str, Any]) -> None:
    def fn(c: dict[str, Any]) -> None:
        ident = _ident(c, "ISBN_13")
        ident["scheme"] = "ISBN_10"
        ident["raw_value"] = ident["normalized_value"] = "1000000109"

    _mutate_and_expect(catalog, fn, "ISBN_10 is never stored")


def test_detects_stored_upc_e(catalog: dict[str, Any]) -> None:
    def fn(c: dict[str, Any]) -> None:
        ident = next(i for i in c["identifiers"] if i["input_scheme"] == "UPC_E")
        ident["scheme"] = "UPC_E"
        ident["normalized_value"] = "08501103"

    _mutate_and_expect(catalog, fn, "UPC_E is never stored")


def test_detects_addon_in_raw_value(catalog: dict[str, Any]) -> None:
    def fn(c: dict[str, Any]) -> None:
        ident = next(
            i for i in c["identifiers"] if i.get("evidence", {}) and "addon" in i["evidence"]
        )
        ident["raw_value"] = ident["raw_value"] + " " + ident["evidence"]["addon"]["value"]

    _mutate_and_expect(catalog, fn, "add-on digits must not be in raw_value")


def test_detects_addon_in_normalized_value(catalog: dict[str, Any]) -> None:
    def fn(c: dict[str, Any]) -> None:
        ident = next(
            i for i in c["identifiers"] if i.get("evidence", {}) and "addon" in i["evidence"]
        )
        ident["normalized_value"] += ident["evidence"]["addon"]["value"]

    _mutate_and_expect(catalog, fn, "is not a ISBN_13 value")


def test_detects_wrong_match_key(catalog: dict[str, Any]) -> None:
    def fn(c: dict[str, Any]) -> None:
        _ident(c, "UPC_A")["match_key"] = "00000000000000"

    _mutate_and_expect(catalog, fn, "match_key")

    def provider(c: dict[str, Any]) -> None:
        _ident(c, "TMDB_MOVIE")["match_key"] = "00000000000000"

    _mutate_and_expect(catalog, provider, "match_key must be null")


def test_detects_non_canonical_stored_form(catalog: dict[str, Any]) -> None:
    def fn(c: dict[str, Any]) -> None:
        ident = next(
            i for i in c["identifiers"] if i["input_scheme"] == "EAN_13" and i["scheme"] == "UPC_A"
        )
        ident["scheme"] = "EAN_13"
        ident["normalized_value"] = ident["raw_value"]

    _mutate_and_expect(catalog, fn, "canonical")


def test_detects_partial_release_date(catalog: dict[str, Any]) -> None:
    _mutate_and_expect(
        catalog, lambda c: c["releases"][0].update(release_date="2011-05"), "release_date"
    )
    _mutate_and_expect(
        catalog, lambda c: c["releases"][0].update(release_date="1989"), "release_date"
    )


def test_detects_release_date_year_mismatch(catalog: dict[str, Any]) -> None:
    def fn(c: dict[str, Any]) -> None:
        r = next(r for r in c["releases"] if r["release_date"])
        r["release_year"] = None

    _mutate_and_expect(catalog, fn, "requires a matching release_year")


def test_detects_lowercase_or_legacy_symbology(catalog: dict[str, Any]) -> None:
    _mutate_and_expect(catalog, lambda c: _ident(c, "UPC_A").update(symbology="upc_a"), "symbology")
    _mutate_and_expect(catalog, lambda c: _ident(c, "UPC_A").update(symbology="UPC-A"), "symbology")


def test_detects_legacy_identifier_source(catalog: dict[str, Any]) -> None:
    _mutate_and_expect(catalog, lambda c: _ident(c, "UPC_A").update(source="scan"), "source")


def test_detects_provider_id_not_unchecked(catalog: dict[str, Any]) -> None:
    _mutate_and_expect(
        catalog,
        lambda c: _ident(c, "TMDB_MOVIE").update(validation_state="VALID"),
        "provider ids are UNCHECKED",
    )


def test_detects_wrong_owner_for_scheme(catalog: dict[str, Any]) -> None:
    def fn(c: dict[str, Any]) -> None:
        ident = _ident(c, "TMDB_MOVIE")
        ident["release_id"], ident["work_id"] = c["releases"][0]["id"], None

    _mutate_and_expect(catalog, fn, "cannot belong to a release_id owner")


def test_detects_duplicate_identifier_on_owner(catalog: dict[str, Any]) -> None:
    def fn(c: dict[str, Any]) -> None:
        dup = copy.deepcopy(_ident(c, "UPC_A"))
        dup["id"] = "00000000-0000-4000-8000-000000000001"
        c["identifiers"].append(dup)

    _mutate_and_expect(catalog, fn, "duplicate (owner, scheme, normalized_value)")


def test_detects_unknown_and_legacy_columns(catalog: dict[str, Any]) -> None:
    _mutate_and_expect(
        catalog, lambda c: c["users"][0].update(linked_person_id="x"), "unknown column"
    )
    _mutate_and_expect(catalog, lambda c: c["work_creators"][0].update(ordinal=0), "unknown column")
    _mutate_and_expect(catalog, lambda c: c["agent_tokens"][0].update(revision=1), "unknown column")


def test_detects_bad_enums_and_activity_state(catalog: dict[str, Any]) -> None:
    _mutate_and_expect(catalog, lambda c: c["holdings"][0].update(status="GONE"), "status")
    _mutate_and_expect(
        catalog, lambda c: c["holdings"][0].update(ownership_kind="BORROWED"), "ownership_kind"
    )
    _mutate_and_expect(
        catalog, lambda c: c["works"][0].update(metadata_state="MAYBE"), "metadata_state"
    )
    _mutate_and_expect(
        catalog,
        lambda c: c["activity_sessions"][0].update(state="WATCHING"),
        "invalid for READ",
    )
    _mutate_and_expect(
        catalog,
        lambda c: c["release_season_coverage"][0].update(coverage_status="SOME"),
        "coverage_status",
    )


def test_detects_negative_season(catalog: dict[str, Any]) -> None:
    _mutate_and_expect(
        catalog,
        lambda c: c["release_season_coverage"][0].update(season_number=-1),
        "season_number",
    )


def test_season_zero_is_allowed(catalog: dict[str, Any]) -> None:
    assert any(cv["season_number"] == 0 for cv in catalog["release_season_coverage"])


def test_detects_missing_scenario_id(catalog: dict[str, Any]) -> None:
    def fn(c: dict[str, Any]) -> None:
        first = next(iter(c["_scenarios"].values()))
        first["work_ids"] = ["00000000-0000-4000-8000-000000000000"]

    _mutate_and_expect(catalog, fn, "not found in works")


def test_detects_secrets_in_fixtures(catalog: dict[str, Any]) -> None:
    _mutate_and_expect(
        catalog, lambda c: c["users"][0].update(password_hash="$argon2id$x"), "password_hash"
    )
    _mutate_and_expect(
        catalog, lambda c: c["agent_tokens"][0].update(secret_sha256="abc"), "secret_sha256"
    )


def test_detects_holding_and_release_rule_violations(catalog: dict[str, Any]) -> None:
    def digital_with_location(c: dict[str, Any]) -> None:
        h = next(h for h in c["holdings"] if h["ownership_kind"] == "OWNED_FILE")
        h["location_id"] = c["locations"][0]["id"]

    def condition_on_digital(c: dict[str, Any]) -> None:
        h = next(h for h in c["holdings"] if h["ownership_kind"] == "STOREFRONT_ENTITLEMENT")
        h["condition"] = "GOOD"

    def verified_without_formats(c: dict[str, Any]) -> None:
        rid = next(r["id"] for r in c["releases"] if r["metadata_state"] == "VERIFIED")
        c["release_formats"] = [f for f in c["release_formats"] if f["release_id"] != rid]

    _mutate_and_expect(catalog, digital_with_location, "must not have a physical location")
    _mutate_and_expect(catalog, condition_on_digital, "condition applies only to PHYSICAL")
    _mutate_and_expect(catalog, verified_without_formats, "VERIFIED release has no release_formats")


def test_unverified_release_may_have_no_formats(catalog: dict[str, Any]) -> None:
    rid = next(r["id"] for r in catalog["releases"] if r["metadata_state"] == "NEEDS_VERIFICATION")
    assert not any(f["release_id"] == rid for f in catalog["release_formats"])


def test_detects_unknown_coverage_marked_verified(catalog: dict[str, Any]) -> None:
    def fn(c: dict[str, Any]) -> None:
        cv = next(cv for cv in c["release_season_coverage"] if cv["coverage_status"] == "UNKNOWN")
        cv["verified"] = 1

    _mutate_and_expect(catalog, fn, "UNKNOWN coverage cannot be verified")


def test_detects_completed_on_for_non_terminal_state(catalog: dict[str, Any]) -> None:
    def fn(c: dict[str, Any]) -> None:
        s = next(s for s in c["activity_sessions"] if s["state"] == "READING")
        s["completed_on"] = "2026-11-01"

    _mutate_and_expect(catalog, fn, "completed_on only for terminal states")


def test_detects_agent_token_grant_beyond_sponsor(catalog: dict[str, Any]) -> None:
    def fn(c: dict[str, Any]) -> None:
        c["agent_token_person_access"][0]["permission"] = "edit"
        c["user_person_access"][1]["permission"] = "view"

    _mutate_and_expect(catalog, fn, "exceeds the sponsor's access")


def test_every_plan_scenario_is_indexed(catalog: dict[str, Any]) -> None:
    expected = {
        "two_isbn_releases_one_book_and_two_copies",
        "book_read_twice_by_a_once_by_b_plus_unowned_read",
        "film_dvd_bluray_uhd_and_digital_license_and_file",
        "dvd_bluray_combo_one_release_one_holding",
        "trilogy_one_release_three_film_works",
        "tv_seasons_packages_specials_and_unknown_coverage",
        "unknown_valid_upc_and_invalid_code",
        "two_candidates_collide_on_one_identifier",
        "mass_market_paperback_cover_upc_plus_inside_isbn",
        "book_barcode_with_ean5_addon",
        "isbn_979",
        "agent_token_with_disabled_sponsor",
        "locations_hierarchy_and_digital_providers",
        # M0-08 scenarios exercised from M6 (test_proposals_api)
        "dry_run_requires_review",
        "pending_proposal_approval",
    }
    assert expected <= set(catalog["_scenarios"])


def test_detects_duplicate_gtin_on_one_release(catalog: dict[str, Any]) -> None:
    def fn(c: dict[str, Any]) -> None:
        src = next(i for i in c["identifiers"] if i.get("match_key") and i.get("release_id"))
        dup = copy.deepcopy(src)
        dup["id"] = "00000000-0000-4000-8000-0000000000aa"
        dup["scheme"] = "EAN_13" if src["scheme"] != "EAN_13" else "UPC_A"
        c["identifiers"].append(dup)

    _mutate_and_expect(catalog, fn, "(release_id, match_key)")


def test_detects_token_scope_exceeding_sponsor_role(catalog: dict[str, Any]) -> None:
    def fn(c: dict[str, Any]) -> None:
        viewer = next(u for u in c["users"] if u["role"] == "viewer")
        tok = c["agent_tokens"][0]
        tok["sponsor_user_id"] = viewer["id"]
        tok["scopes"] = ["catalog:read", "catalog:write"]

    _mutate_and_expect(catalog, fn, "exceed sponsor role")
