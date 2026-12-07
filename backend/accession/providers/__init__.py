"""Metadata providers (M4-01): the adapter contract, the outbound client, throttle, cache,
registry and the :class:`ProviderService` facade.

``create_app`` installs a :class:`ProviderService` with an **empty** registry on
``app.state.providers`` (wave 2 registers Open Library and TMDB). Replace it, e.g. with the mock
provider in tests, through :func:`install_provider_service`, which also hands it to the job
services so ``METADATA_FETCH`` uses the same instance.
"""

from __future__ import annotations

from typing import Any

from accession.providers.base import (
    CONFIDENCE_CATEGORIES,
    SUGGESTIBLE_FIELDS,
    ImagePolicy,
    ImageRef,
    Provenance,
    ProviderAdapter,
    ProviderCandidate,
    ProviderDisabled,
    ProviderError,
    ProviderKeyRejected,
    ProviderPolicy,
    ProviderRateLimited,
    ProviderUnavailable,
    SuggestedField,
    WorkQuery,
)
from accession.providers.registry import ProviderRegistry
from accession.providers.service import ProviderFailure, ProviderOutcome, ProviderService

__all__ = [
    "CONFIDENCE_CATEGORIES",
    "SUGGESTIBLE_FIELDS",
    "ImagePolicy",
    "ImageRef",
    "Provenance",
    "ProviderAdapter",
    "ProviderCandidate",
    "ProviderDisabled",
    "ProviderError",
    "ProviderFailure",
    "ProviderKeyRejected",
    "ProviderOutcome",
    "ProviderPolicy",
    "ProviderRateLimited",
    "ProviderRegistry",
    "ProviderService",
    "ProviderUnavailable",
    "SuggestedField",
    "WorkQuery",
    "get_provider_service",
    "install_provider_service",
]


def install_provider_service(app: Any, service: ProviderService) -> None:
    """Use ``service`` for requests and jobs (closing the previous outbound client)."""
    previous: ProviderService | None = getattr(app.state, "providers", None)
    if previous is not None and previous is not service and previous.http is not service.http:
        previous.http.close()
    app.state.providers = service
    jobs = getattr(app.state, "job_services", None)
    if jobs is not None:
        jobs.providers = service


def get_provider_service(app: Any) -> ProviderService:
    service: ProviderService = app.state.providers
    return service
