"""Optional AI-assisted intake (M7; api-contract §14, ADR-0013).

* :mod:`accession.ai.config` — the effective configuration (environment only) and its views;
* :mod:`accession.ai.prompt` — the authored prompt and the only request builder;
* :mod:`accession.ai.client` — the OpenAI-compatible adapter over the M4 outbound client, and
  the strict output contract.

The job, the route command and the cross-check are in :mod:`accession.services.ai`.
"""

from __future__ import annotations

from typing import Any

from accession.ai.client import AiCallError, AiClient, AiService
from accession.ai.config import ADAPTER, AiConfig

__all__ = [
    "ADAPTER",
    "AiCallError",
    "AiClient",
    "AiConfig",
    "AiService",
    "get_ai_service",
    "install_ai_service",
]


def install_ai_service(app: Any, service: AiService) -> None:
    """Use ``service`` for analyses (closing the previous one's outbound client)."""
    previous: AiService | None = getattr(app.state, "ai", None)
    if previous is not None and previous is not service:
        previous.close()
    app.state.ai = service
    jobs = getattr(app.state, "job_services", None)
    if jobs is not None:
        jobs.extras["ai"] = service


def get_ai_service(app: Any) -> AiService:
    service: AiService = app.state.ai
    return service
