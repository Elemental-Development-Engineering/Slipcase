"""Job shapes (api-contract §11.5, M4-05)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel

from accession.schemas.common import ActorRef, Page

__all__ = ["JobEnqueued", "JobPage", "JobState", "JobType", "JobView"]

JobType = Literal[
    "METADATA_FETCH", "IMAGE_VARIANTS", "AI_CANDIDATE", "EXPORT_CREATE", "BACKUP_CREATE"
]
JobState = Literal["PENDING", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED"]


class JobView(BaseModel):
    """One job. ``attempts`` counts started attempts (a running job's current one included);
    ``last_error`` is redacted (no credentials, ≤2000 characters); ``result`` is set on
    ``SUCCEEDED``; ``actor`` is the initiating actor the job runs as."""

    id: str
    type: JobType
    state: JobState
    payload: dict[str, Any]
    actor: ActorRef
    attempts: int
    max_attempts: int
    run_after: str
    claimed_at: str | None
    lease_expires_at: str | None
    last_error: str | None
    result: dict[str, Any] | None
    dedupe_key: str | None
    completed_at: str | None
    created_at: str
    updated_at: str


class JobPage(Page):
    """``GET /jobs`` (admin): newest first."""

    items: list[JobView]


class JobEnqueued(BaseModel):
    """``202`` of a route that queues a job (``POST /works/{id}/enrich``). ``created`` is false
    when an active job for the same target was returned instead (dedupe)."""

    job: JobView
    created: bool
