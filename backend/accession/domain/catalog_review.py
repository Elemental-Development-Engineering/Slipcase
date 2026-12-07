"""Catalog review policy (ADR-0006 §4, D19, api-contract §6.2 and §13.2).

Registered by ``create_app`` from M6 (it replaced M1's ``NeverRequireReview``); tests may swap it
with ``set_review_policy(app, policy)``.

It judges the **pre-change state**: each catalog command's ``load_pre_state`` returns an object
with a ``catalog_change`` attribute (:class:`CatalogChange`) describing what the command would
do, computed from the stored rows before any staged write. The operation payload and the
warnings of the validated command add the coverage and identifier-conflict reasons.

Rules:

* **Humans and system actors** never require review (ADR-0006 §4: humans with write capability
  are not subject to review in the MVP; destructive merges arrive with the merge commands).
  Their role or token capability is enforced earlier, by the command's ``required_scopes``.
* **Agents** may write directly in exactly one case: adding a Holding to an existing Release that
  is ``VERIFIED`` *before* the change **and** backed by ``EXACT_IDENTIFIER`` evidence (an
  identifier stored on that Release matches a code in the request's ``evidence``; an agent's own
  claim is never evidence). Everything else an agent does to the catalog requires review, with
  reasons in this order:

  - a new Work or Release, a Holding on a Release that is not VERIFIED or lacks exact identifier
    evidence, or moving a Holding to another Release → ``UNVERIFIED_RELEASE_MAPPING``;
  - moving a Holding's status away from ``OWNED`` (retirement), or removing an identifier →
    ``DESTRUCTIVE_OPERATION``;
  - any other field edit → ``USER_CONFIRMED_FIELD_CHANGE`` (every stored field is treated as
    one a person entered or confirmed);
  - a payload carrying season coverage rows or ``all_seasons_known: true`` → ``COVERAGE_CLAIM``
    (INV-12: coverage is never inferred);
  - ``acknowledge_duplicates: true``, or an identifier being stored that is already on another
    Work or Release (warning ``IDENTIFIER_COLLISION``) → ``IDENTIFIER_CONFLICT``.

Commands that do not expose ``catalog_change`` (activity, people, users, settings, tokens,
images, reference data) are not judged here (no review; api-contract §12.1 A21).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from accession.domain.review import ReviewDecision, ReviewInput
from accession.security.actor import ActorKind

__all__ = [
    "BULK_OPERATION",
    "COVERAGE_CLAIM",
    "DESTRUCTIVE_OPERATION",
    "IDENTIFIER_CONFLICT",
    "REVIEW_REASONS",
    "UNVERIFIED_RELEASE_MAPPING",
    "USER_CONFIRMED_FIELD_CHANGE",
    "CatalogChange",
    "CatalogReviewPolicy",
    "catalog_review_reasons",
    "payload_claims_coverage",
    "payload_conflicts",
]

UNVERIFIED_RELEASE_MAPPING: Final = "UNVERIFIED_RELEASE_MAPPING"
USER_CONFIRMED_FIELD_CHANGE: Final = "USER_CONFIRMED_FIELD_CHANGE"
DESTRUCTIVE_OPERATION: Final = "DESTRUCTIVE_OPERATION"
COVERAGE_CLAIM: Final = "COVERAGE_CLAIM"
IDENTIFIER_CONFLICT: Final = "IDENTIFIER_CONFLICT"
#: Reserved (api-contract §13.1 P17): no MVP command writes in bulk.
BULK_OPERATION: Final = "BULK_OPERATION"
#: Every reason code, in report order (api-contract §6.2, §13.2).
REVIEW_REASONS: Final = (
    UNVERIFIED_RELEASE_MAPPING,
    DESTRUCTIVE_OPERATION,
    USER_CONFIRMED_FIELD_CHANGE,
    COVERAGE_CLAIM,
    IDENTIFIER_CONFLICT,
    BULK_OPERATION,
)


@dataclass(frozen=True, slots=True)
class CatalogChange:
    """What a catalog command would change, judged against the pre-change state."""

    creates_work: bool = False
    creates_release: bool = False
    adds_holding: bool = False
    #: Pre-change ``metadata_state`` of the existing Release receiving a new Holding.
    target_release_state: str | None = None
    #: An identifier stored on the target Release exactly matches the submitted code (M2+).
    exact_identifier_evidence: bool = False
    #: Entity type being edited (``work`` / ``release`` / ``holding``), else ``None``.
    updates: str | None = None
    #: Fields whose value the edit would change.
    changed_fields: frozenset[str] = field(default_factory=frozenset)
    retires_holding: bool = False
    remaps_holding: bool = False
    #: The command removes an identifier (``DeleteIdentifier``).
    removes_identifier: bool = False
    #: The command deletes an image or replaces one, retiring the old image (M6: images are not
    #: proposable, so an agent gets ``403 REVIEW_REQUIRED`` with ``details.proposal: null``).
    removes_image: bool = False

    @property
    def direct_holding_add(self) -> bool:
        """The single agent write that needs no review."""
        return (
            self.adds_holding
            and not self.creates_work
            and not self.creates_release
            and self.updates is None
            and self.target_release_state == "VERIFIED"
            and self.exact_identifier_evidence
        )


def catalog_review_reasons(change: CatalogChange) -> list[str]:
    """Review reasons for an **agent** making ``change`` (empty list = direct write allowed)."""
    if change.direct_holding_add:
        return []
    reasons: list[str] = []

    def add(reason: str) -> None:
        if reason not in reasons:
            reasons.append(reason)

    if change.creates_work or change.creates_release or change.adds_holding:
        add(UNVERIFIED_RELEASE_MAPPING)
    if change.remaps_holding:
        add(UNVERIFIED_RELEASE_MAPPING)
    if change.retires_holding or change.removes_identifier or change.removes_image:
        add(DESTRUCTIVE_OPERATION)
    other = (
        set(change.changed_fields)
        - {"release_id"}
        - ({"status"} if change.retires_holding else set())
        - ({"identifiers"} if change.removes_identifier else set())
    )
    if other:
        add(USER_CONFIRMED_FIELD_CHANGE)
    if change.updates is not None and not reasons:
        add(USER_CONFIRMED_FIELD_CHANGE)  # an edit that changes nothing is still an edit
    if not reasons:
        add(UNVERIFIED_RELEASE_MAPPING)  # fail closed: only the case above is direct
    return reasons


def payload_claims_coverage(value: Any) -> bool:
    """Any ``season_coverage`` row or ``all_seasons_known: true`` anywhere in a payload."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            if key == "season_coverage" and isinstance(item, list) and item:
                return True
            if key == "all_seasons_known" and item is True:
                return True
            if payload_claims_coverage(item):
                return True
        return False
    if isinstance(value, list):
        return any(payload_claims_coverage(item) for item in value)
    return False


def payload_conflicts(value: Any) -> bool:
    """``acknowledge_duplicates: true`` anywhere in a payload (an override of a duplicate)."""
    if isinstance(value, Mapping):
        return value.get("acknowledge_duplicates") is True or any(
            payload_conflicts(v) for v in value.values()
        )
    if isinstance(value, list):
        return any(payload_conflicts(v) for v in value)
    return False


def _evidence_identifiers(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, Mapping):
        return []
    evidence = payload.get("evidence")
    if not isinstance(evidence, Mapping):
        return []
    items = evidence.get("identifiers")
    return [dict(i) for i in items if isinstance(i, Mapping)] if isinstance(items, list) else []


def _change_of(pre_state: Any) -> CatalogChange | None:
    change = getattr(pre_state, "catalog_change", None)
    return change if isinstance(change, CatalogChange) else None


class CatalogReviewPolicy:
    """The M6 ``ReviewPolicy`` (see the module docstring)."""

    def evaluate(self, review: ReviewInput) -> ReviewDecision:
        if review.actor.kind is not ActorKind.AGENT:
            return ReviewDecision.no_review()
        change = _change_of(review.pre_state)
        if change is None:
            return ReviewDecision.no_review()
        reasons = catalog_review_reasons(change)
        if not reasons:
            return ReviewDecision.no_review()
        payload = review.operation.get("payload")
        if payload_claims_coverage(payload):
            reasons.append(COVERAGE_CLAIM)
        if payload_conflicts(payload) or "IDENTIFIER_COLLISION" in review.warnings:
            reasons.append(IDENTIFIER_CONFLICT)
        identifiers = _evidence_identifiers(payload)
        if change.exact_identifier_evidence:
            confidence: str | None = "EXACT_IDENTIFIER"
        elif UNVERIFIED_RELEASE_MAPPING in reasons:
            confidence = "UNVERIFIED_RELEASE"
        else:
            confidence = None
        return ReviewDecision(
            requires_review=True,
            reasons=tuple(reasons),
            confidence_category=confidence,
            evidence={"identifiers": identifiers} if identifiers else {},
        )
