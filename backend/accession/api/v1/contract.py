"""Build M2 routes from their :data:`accession.schemas.registry.M2_ROUTES` entries.

``@router.api_route(**spec("POST", "/works"))`` takes the success status, response model and
error responses from the index, and ``mutation_for("POST", "/works")`` is the matching
:func:`~accession.api.mutation.mutation_params` dependency (its operation string is the entry's),
so a route cannot disagree with api-contract §8.25 without ``test_m2_contract`` noticing.
"""

from __future__ import annotations

from typing import Any

from fastapi import Depends

from accession.api.mutation import mutation_params
from accession.schemas.common import ErrorEnvelope
from accession.schemas.proposals import ProposalFiled
from accession.schemas.registry import API, REVIEWABLE_OPERATIONS, RouteContract, route

__all__ = ["READ_ERRORS", "REVIEW_FALLBACK", "WRITE_ERRORS", "entry", "mutation_for", "spec"]

READ_ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorEnvelope},
    403: {"model": ErrorEnvelope},
    404: {"model": ErrorEnvelope},
    422: {"model": ErrorEnvelope},
}
WRITE_ERRORS: dict[int | str, dict[str, Any]] = {
    **READ_ERRORS,
    400: {"model": ErrorEnvelope},
    409: {"model": ErrorEnvelope},
    428: {"model": ErrorEnvelope},
}

#: ``?review_fallback=proposal`` on a review-required write (api-contract §6.2, §13.4).
REVIEW_FALLBACK: dict[int | str, dict[str, Any]] = {
    202: {
        "model": ProposalFiled,
        "description": "Review required: filed as a proposal (`?review_fallback=proposal`); "
        "`Location: /api/v1/proposals/{id}`.",
    }
}


def entry(method: str, path: str) -> RouteContract:
    """The index entry for ``method`` and a router-relative ``path`` (``/works/{id}``)."""
    return route(method, f"{API}{path}")


def spec(method: str, path: str, *, errors: dict[int | str, dict[str, Any]] | None = None) -> Any:
    """Keyword arguments for ``APIRouter.api_route`` (the router has the ``/api/v1`` prefix)."""
    contract = entry(method, path)
    mutating = method != "GET"
    responses = errors or (WRITE_ERRORS if mutating else READ_ERRORS)
    if contract.operation in REVIEWABLE_OPERATIONS:
        responses = {**REVIEW_FALLBACK, **responses}
    return {
        "path": path,
        "methods": [method],
        "status_code": contract.status,
        "response_model": contract.response,
        "responses": responses,
    }


def mutation_for(method: str, path: str) -> Any:
    """The ``Depends(mutation_params(...))`` for the entry's idempotency operation."""
    return Depends(mutation_params(entry(method, path).operation))
