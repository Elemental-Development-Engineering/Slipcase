"""M6 review policy additions (api-contract §13.2), the proposable command registry (§13.1 P2,
§13.4) and the change-feed cursor (§13.1 P16)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from accession.domain.catalog_review import (
    COVERAGE_CLAIM,
    DESTRUCTIVE_OPERATION,
    IDENTIFIER_CONFLICT,
    REVIEW_REASONS,
    UNVERIFIED_RELEASE_MAPPING,
    USER_CONFIRMED_FIELD_CHANGE,
    CatalogChange,
    CatalogReviewPolicy,
    catalog_review_reasons,
)
from accession.domain.review import ReviewDecision, ReviewInput
from accession.errors import AppError
from accession.schemas.proposals import PROPOSABLE_COMMANDS
from accession.security.actor import Actor, Role
from accession.services.changes import decode_cursor, encode_cursor
from accession.services.proposals import OPERATION_SPECS, ProposalFiler
from accession.services.proposals.registry import Operation, build_command
from tests.factory import agent_actor, make_settings, user_actor

AGENT = agent_actor("sponsor-id", "ben")


def _decide(
    change: CatalogChange,
    payload: dict[str, Any] | None = None,
    *,
    actor: Actor = AGENT,
    warnings: tuple[str, ...] = (),
) -> ReviewDecision:
    pre_state = type("Pre", (), {"catalog_change": change})()
    operation = {"command": "X", "payload": payload or {}}
    return CatalogReviewPolicy().evaluate(
        ReviewInput("X", actor, pre_state, operation, False, warnings)
    )


# --------------------------------------------------------------------------- the matrix (§13.2)

ADD_TO_VERIFIED = CatalogChange(adds_holding=True, target_release_state="VERIFIED")


@pytest.mark.parametrize(
    ("command", "change", "reasons"),
    [
        ("AddHolding (no evidence)", ADD_TO_VERIFIED, [UNVERIFIED_RELEASE_MAPPING]),
        (
            "AddHolding (evidence, PROVISIONAL)",
            CatalogChange(
                adds_holding=True,
                target_release_state="PROVISIONAL",
                exact_identifier_evidence=True,
            ),
            [UNVERIFIED_RELEASE_MAPPING],
        ),
        (
            "AddHolding (evidence, VERIFIED)",
            CatalogChange(
                adds_holding=True, target_release_state="VERIFIED", exact_identifier_evidence=True
            ),
            [],
        ),
        (
            "CreateCatalogEntry (new Release)",
            CatalogChange(creates_release=True, adds_holding=True),
            [UNVERIFIED_RELEASE_MAPPING],
        ),
        ("AddWork", CatalogChange(creates_work=True), [UNVERIFIED_RELEASE_MAPPING]),
        ("AddRelease", CatalogChange(creates_release=True), [UNVERIFIED_RELEASE_MAPPING]),
        (
            "UpdateWork",
            CatalogChange(updates="work", changed_fields=frozenset({"title"})),
            [USER_CONFIRMED_FIELD_CHANGE],
        ),
        (
            "UpdateHolding (retire)",
            CatalogChange(
                updates="holding", changed_fields=frozenset({"status"}), retires_holding=True
            ),
            [DESTRUCTIVE_OPERATION],
        ),
        (
            "UpdateHolding (move)",
            CatalogChange(
                updates="holding", changed_fields=frozenset({"release_id"}), remaps_holding=True
            ),
            [UNVERIFIED_RELEASE_MAPPING],
        ),
        (
            "AttachIdentifier",
            CatalogChange(updates="release", changed_fields=frozenset({"identifiers"})),
            [USER_CONFIRMED_FIELD_CHANGE],
        ),
        (
            "DeleteIdentifier",
            CatalogChange(
                updates="release",
                changed_fields=frozenset({"identifiers"}),
                removes_identifier=True,
            ),
            [DESTRUCTIVE_OPERATION],
        ),
    ],
)
def test_policy_matrix_for_agents(command: str, change: CatalogChange, reasons: list[str]) -> None:
    decision = _decide(change)
    assert list(decision.reasons) == reasons, command
    assert decision.requires_review is bool(reasons)


@pytest.mark.parametrize("role", [Role.EDITOR, Role.ADMIN])
def test_humans_and_system_actors_are_never_reviewed(role: Role) -> None:
    change = CatalogChange(updates="release", removes_identifier=True)
    assert not _decide(change, actor=user_actor("u", "u", role)).requires_review
    assert not _decide(change, actor=Actor.system("admin-cli")).requires_review


def test_coverage_claim_is_reviewed() -> None:
    edit = CatalogChange(updates="release", changed_fields=frozenset({"contents"}))
    claim = {"contents": [{"work_id": "w", "season_coverage": [{"season_number": 1}]}]}
    assert list(_decide(edit, claim).reasons) == [USER_CONFIRMED_FIELD_CHANGE, COVERAGE_CLAIM]
    known = {"contents": [{"work_id": "w", "all_seasons_known": True}]}
    assert COVERAGE_CLAIM in _decide(edit, known).reasons
    unknown = {"contents": [{"work_id": "w", "all_seasons_known": False, "season_coverage": []}]}
    assert COVERAGE_CLAIM not in _decide(edit, unknown).reasons


def test_identifier_conflict_from_acknowledgement_or_collision_warning() -> None:
    attach = CatalogChange(updates="release", changed_fields=frozenset({"identifiers"}))
    acknowledged = _decide(attach, {"acknowledge_duplicates": True})
    assert list(acknowledged.reasons) == [USER_CONFIRMED_FIELD_CHANGE, IDENTIFIER_CONFLICT]
    collided = _decide(attach, {}, warnings=("IDENTIFIER_COLLISION",))
    assert IDENTIFIER_CONFLICT in collided.reasons
    assert IDENTIFIER_CONFLICT not in _decide(attach, {}).reasons


def test_a_direct_holding_add_ignores_extra_reasons() -> None:
    direct = CatalogChange(
        adds_holding=True, target_release_state="VERIFIED", exact_identifier_evidence=True
    )
    assert not _decide(direct, {"acknowledge_duplicates": True}).requires_review


def test_confidence_and_evidence_of_the_would_be_proposal() -> None:
    evidence = {"evidence": {"identifiers": [{"scheme": "UPC_A", "value": "099999000085"}]}}
    unverified = _decide(ADD_TO_VERIFIED, evidence)
    assert unverified.confidence_category == "UNVERIFIED_RELEASE"
    assert unverified.evidence == {"identifiers": evidence["evidence"]["identifiers"]}
    exact_but_provisional = _decide(
        CatalogChange(
            updates="release",
            changed_fields=frozenset({"notes"}),
            exact_identifier_evidence=True,
        )
    )
    assert exact_but_provisional.confidence_category == "EXACT_IDENTIFIER"
    edit = _decide(CatalogChange(updates="work", changed_fields=frozenset({"title"})))
    assert edit.confidence_category is None and edit.evidence == {}


def test_reasons_are_reported_in_contract_order() -> None:
    change = CatalogChange(
        updates="holding",
        changed_fields=frozenset({"status", "release_id", "notes"}),
        retires_holding=True,
        remaps_holding=True,
    )
    reasons = catalog_review_reasons(change)
    assert reasons == sorted(reasons, key=REVIEW_REASONS.index)
    assert reasons == [
        UNVERIFIED_RELEASE_MAPPING,
        DESTRUCTIVE_OPERATION,
        USER_CONFIRMED_FIELD_CHANGE,
    ]


# --------------------------------------------------------------------------- registry (§13.4)


def test_the_closed_command_set() -> None:
    assert tuple(OPERATION_SPECS) == PROPOSABLE_COMMANDS
    filer = ProposalFiler(make_settings(_tmp()))
    for name in PROPOSABLE_COMMANDS:
        assert filer.accepts(name)
    for name in ("AcceptCandidate", "UploadImage", "DeleteImage", "CreateActivitySession"):
        assert not filer.accepts(name)


def _tmp() -> Path:
    """Settings are only carried by the commands here; nothing touches the directory."""
    return Path("/nonexistent-accession-test-root")


def _build_error(op: Operation) -> AppError:
    with pytest.raises(AppError) as caught:
        build_command(make_settings(_tmp()), op, ("body", "operations", 0))
    return caught.value


@pytest.mark.parametrize(
    ("op", "code", "loc"),
    [
        (
            Operation("AcceptCandidate", None, None, None, {}),
            "command_not_proposable",
            ["body", "operations", 0, "command"],
        ),
        (
            Operation("AddWork", "work", "w", None, {"type": "BOOK", "title": "T"}),
            "target_not_allowed",
            ["body", "operations", 0, "target_id"],
        ),
        (
            Operation("AddWork", None, None, 3, {"type": "BOOK", "title": "T"}),
            "target_not_allowed",
            ["body", "operations", 0, "expected_revision"],
        ),
        (
            Operation("UpdateWork", None, None, 1, {"title": "T"}),
            "target_required",
            ["body", "operations", 0, "target_id"],
        ),
        (
            Operation("UpdateWork", "release", "w", 1, {"title": "T"}),
            "target_required",
            ["body", "operations", 0, "target_id"],
        ),
        (
            Operation("UpdateWork", "work", "w", None, {"title": "T"}),
            "expected_revision_required",
            ["body", "operations", 0, "expected_revision"],
        ),
        (
            Operation("UpdateWork", "work", "w", 1, {"title": "T", "expected_revision": 1}),
            "use_operation_expected_revision",
            ["body", "operations", 0, "payload", "expected_revision"],
        ),
    ],
)
def test_operation_shape_errors(op: Operation, code: str, loc: list[Any]) -> None:
    error = _build_error(op)
    assert error.status == 422
    (field,) = error.details["errors"]
    assert field["code"] == code and field["loc"] == loc


def test_a_payload_is_validated_by_the_route_schema() -> None:
    error = _build_error(Operation("AddWork", None, None, None, {"title": "T", "bogus": 1}))
    assert error.status == 422
    locs = [e["loc"][:4] for e in error.details["errors"]]
    assert ["body", "operations", 0, "payload"] in locs


# --------------------------------------------------------------------------- cursor (P16)


def test_cursor_round_trip_and_opacity() -> None:
    assert decode_cursor(None) == 0
    assert decode_cursor(encode_cursor(128)) == 128
    assert encode_cursor(128) == "YzE6MTI4"  # the §13.6 example
    for bad in ("", "not-base64!", encode_cursor(1)[:-1] + "@", "eDE6MTI4"):
        with pytest.raises(AppError) as caught:
            decode_cursor(bad)
        assert caught.value.status == 422
