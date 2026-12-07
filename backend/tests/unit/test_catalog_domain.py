"""Pure catalog rules (domain-model §3-§5) and the M6 review policy (ADR-0006 §4)."""

from __future__ import annotations

import pytest

from accession.domain.catalog import (
    UNIDENTIFIED_RELEASE,
    is_currency_code,
    is_language_tag,
    is_real_date,
    normalize_title,
    release_label,
    release_year_matches_date,
)
from accession.domain.catalog_review import (
    DESTRUCTIVE_OPERATION,
    UNVERIFIED_RELEASE_MAPPING,
    USER_CONFIRMED_FIELD_CHANGE,
    CatalogChange,
    CatalogReviewPolicy,
    catalog_review_reasons,
)
from accession.domain.review import ReviewInput
from accession.security.actor import Actor
from tests.factory import agent_actor, user_actor


def test_release_label_never_invents_a_name() -> None:
    assert release_label("Paperback", "2nd") == "Paperback"
    assert release_label(None, "2nd") == "2nd"
    assert release_label("  ", None) == UNIDENTIFIED_RELEASE == "Unidentified release"


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("The Lantern-Keeper!", "the lantern keeper"),
        ("Café  Noir", "CAFÉ NOIR"),
        ("\uff21", "a"),  # fullwidth A folds under NFKC
    ],
)
def test_normalize_title_equivalences(a: str, b: str) -> None:
    assert normalize_title(a) == normalize_title(b)


def test_normalize_title_keeps_words_apart() -> None:
    assert normalize_title("Ember Gate") != normalize_title("Embergate")


@pytest.mark.parametrize(
    ("value", "ok"),
    [
        ("2026-10-01", True),
        ("2024-02-29", True),
        ("2026-02-29", False),
        ("2026-13-01", False),
        ("0000-01-01", False),
        ("2026-1-01", False),
        ("2026-10-01T00:00", False),
    ],
)
def test_real_dates(value: str, ok: bool) -> None:
    assert is_real_date(value) is ok


def test_release_year_and_date() -> None:
    assert release_year_matches_date(None, None)
    assert release_year_matches_date(1994, None)
    assert release_year_matches_date(1994, "1994-03-01")
    assert not release_year_matches_date(None, "1994-03-01")
    assert not release_year_matches_date(1995, "1994-03-01")


@pytest.mark.parametrize(
    ("tag", "ok"),
    [
        ("en", True),
        ("pt-BR", True),
        ("zh-Hant-TW", True),
        ("e", False),
        ("en_US", False),
        ("x" * 36, False),
    ],
)
def test_language_tags(tag: str, ok: bool) -> None:
    assert is_language_tag(tag) is ok


def test_currency_codes() -> None:
    assert is_currency_code("USD") and is_currency_code("EUR") and is_currency_code("JPY")
    assert not is_currency_code("XAU")  # gold is not a purchase currency
    assert not is_currency_code("XXX") and not is_currency_code("usd")


# --------------------------------------------------------------------------- review policy

DIRECT = CatalogChange(
    adds_holding=True, target_release_state="VERIFIED", exact_identifier_evidence=True
)


def _evaluate(
    actor: Actor, change: CatalogChange | None
) -> tuple[bool, tuple[str, ...], str | None]:
    pre_state = None if change is None else type("Pre", (), {"catalog_change": change})()
    decision = CatalogReviewPolicy().evaluate(
        ReviewInput("AddHolding", actor, pre_state, {"command": "AddHolding"}, False)
    )
    return decision.requires_review, decision.reasons, decision.confidence_category


@pytest.fixture
def agent() -> Actor:
    return agent_actor("sponsor-id", "ben")


def test_the_one_direct_agent_write(agent: Actor) -> None:
    assert DIRECT.direct_holding_add
    assert _evaluate(agent, DIRECT) == (False, (), None)


@pytest.mark.parametrize(
    "change",
    [
        CatalogChange(adds_holding=True, target_release_state="VERIFIED"),  # no evidence (M1)
        CatalogChange(
            adds_holding=True, target_release_state="PROVISIONAL", exact_identifier_evidence=True
        ),
        CatalogChange(
            adds_holding=True,
            target_release_state="NEEDS_VERIFICATION",
            exact_identifier_evidence=True,
        ),
        CatalogChange(creates_release=True, adds_holding=True, exact_identifier_evidence=True),
        CatalogChange(creates_work=True, creates_release=True),
    ],
)
def test_holding_adds_without_verified_release_and_evidence_need_review(
    agent: Actor, change: CatalogChange
) -> None:
    requires, reasons, _ = _evaluate(agent, change)
    assert requires and reasons == (UNVERIFIED_RELEASE_MAPPING,)


def test_confidence_category(agent: Actor) -> None:
    assert _evaluate(agent, CatalogChange(adds_holding=True))[2] == "UNVERIFIED_RELEASE"
    with_evidence = CatalogChange(
        adds_holding=True, target_release_state="PROVISIONAL", exact_identifier_evidence=True
    )
    assert _evaluate(agent, with_evidence)[2] == "EXACT_IDENTIFIER"
    edit = CatalogChange(updates="work", changed_fields=frozenset({"title"}))
    assert _evaluate(agent, edit)[2] is None


@pytest.mark.parametrize(
    ("change", "reasons"),
    [
        (
            CatalogChange(updates="work", changed_fields=frozenset({"title"})),
            [USER_CONFIRMED_FIELD_CHANGE],
        ),
        (CatalogChange(updates="work"), [USER_CONFIRMED_FIELD_CHANGE]),  # no-op edit
        (
            CatalogChange(
                updates="holding", changed_fields=frozenset({"status"}), retires_holding=True
            ),
            [DESTRUCTIVE_OPERATION],
        ),
        (
            CatalogChange(updates="holding", changed_fields=frozenset({"status"})),
            [USER_CONFIRMED_FIELD_CHANGE],
        ),
        (
            CatalogChange(
                updates="holding", changed_fields=frozenset({"release_id"}), remaps_holding=True
            ),
            [UNVERIFIED_RELEASE_MAPPING],
        ),
        (
            CatalogChange(
                updates="holding",
                changed_fields=frozenset({"release_id", "status", "notes"}),
                remaps_holding=True,
                retires_holding=True,
            ),
            [UNVERIFIED_RELEASE_MAPPING, DESTRUCTIVE_OPERATION, USER_CONFIRMED_FIELD_CHANGE],
        ),
        (CatalogChange(), [UNVERIFIED_RELEASE_MAPPING]),  # fail closed
        (
            CatalogChange(
                adds_holding=True,
                target_release_state="VERIFIED",
                exact_identifier_evidence=True,
                updates="holding",
            ),
            [UNVERIFIED_RELEASE_MAPPING],
        ),
    ],
)
def test_agent_edit_reasons(change: CatalogChange, reasons: list[str]) -> None:
    assert catalog_review_reasons(change) == reasons


@pytest.mark.parametrize("role", ["admin", "editor"])
def test_humans_are_never_reviewed(role: str) -> None:
    human = user_actor("u", "ada", role)
    assert _evaluate(human, CatalogChange(creates_work=True, creates_release=True))[0] is False
    assert _evaluate(human, CatalogChange(updates="holding", retires_holding=True))[0] is False


def test_system_actors_are_never_reviewed() -> None:
    assert _evaluate(Actor.system("admin-cli"), CatalogChange(creates_release=True))[0] is False


def test_commands_without_catalog_change_are_not_judged(agent: Actor) -> None:
    assert _evaluate(agent, None)[0] is False
