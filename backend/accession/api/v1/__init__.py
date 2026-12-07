"""REST v1 routers. Add new routers to :data:`ROUTERS` (included by ``create_app``)."""

from __future__ import annotations

from fastapi import APIRouter

from accession.api.v1 import (
    activity,
    agent_tokens,
    ai,
    auth,
    catalog,
    changes,
    discovery,
    identifiers,
    images,
    intake,
    jobs,
    metadata,
    people,
    portability,
    proposals,
    reference_resources,
    search,
    settings,
    setup,
)

__all__ = ["ROUTERS"]

ROUTERS: list[APIRouter] = [
    settings.router,
    setup.router,
    auth.router,
    agent_tokens.router,
    catalog.router,
    search.router,
    discovery.router,
    identifiers.router,
    images.router,
    intake.router,
    jobs.router,
    metadata.router,
    reference_resources.router,
    activity.router,
    people.router,
    proposals.router,
    changes.router,
    ai.router,
    portability.router,
]
