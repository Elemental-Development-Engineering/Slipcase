"""Review policy hook (brief D19, ADR-0006, api-contract §6.2).

``ReviewPolicy.evaluate`` runs in the mutation pipeline **after** the command's invariants have
passed and its writes are staged in a SAVEPOINT. It must judge the change against the
**pre-change state** (``ReviewInput.pre_state``, read before the staged writes), never the staged
rows (ADR-0003 "Pipeline notes").

M1 shipped the hook with :class:`NeverRequireReview`. From M6 ``create_app`` registers the
agent policy, :class:`accession.domain.catalog_review.CatalogReviewPolicy` (api-contract §13.2);
tests may swap it with ``accession.services.pipeline.set_review_policy(app, policy)``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from accession.security.actor import Actor

__all__ = ["NeverRequireReview", "ReviewDecision", "ReviewInput", "ReviewPolicy"]


@dataclass(frozen=True, slots=True)
class ReviewInput:
    command_name: str
    actor: Actor
    #: State read before the staged writes (whatever the command's ``load_pre_state`` returned).
    pre_state: Any
    #: The proposal operation the command would submit (``{command, target_*, payload, ...}``).
    operation: Mapping[str, Any]
    dry_run: bool
    #: Warning codes the validated command raised (e.g. ``IDENTIFIER_COLLISION``).
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ReviewDecision:
    requires_review: bool
    reasons: tuple[str, ...] = ()
    #: Optional ready-to-submit proposal body; the pipeline builds a default one when omitted.
    proposal: Mapping[str, Any] | None = None
    confidence_category: str | None = None
    evidence: Mapping[str, Any] = field(default_factory=dict)

    @classmethod
    def no_review(cls) -> ReviewDecision:
        return cls(requires_review=False)


class ReviewPolicy(Protocol):
    def evaluate(self, review: ReviewInput) -> ReviewDecision: ...


class NeverRequireReview:
    """M1 policy: no command requires review (api-contract §6.2)."""

    def evaluate(self, review: ReviewInput) -> ReviewDecision:
        return ReviewDecision.no_review()
