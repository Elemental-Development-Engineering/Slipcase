"""Durable background jobs (M4-05, plan §3.4/§10.3, domain-model §4.6 ``jobs``).

* :mod:`accession.jobs.queue` — enqueue (with ``dedupe_key``), lease-based claim, complete/fail
  with backoff, restart recovery;
* :mod:`accession.jobs.handlers` — the handler contract and registry;
* :mod:`accession.jobs.worker` — :class:`JobRunner` and the single in-process :class:`JobWorker`;
* :mod:`accession.jobs.actors` — re-authorising the initiating actor when a job runs.

``create_app`` puts a :class:`JobRegistry`, a :class:`JobRunner` and a :class:`JobWorker` on
``app.state`` (``job_registry``, ``jobs``, ``job_worker``); the lifespan starts the worker only
when ``JOBS_ENABLED=true`` (the default; tests turn it off and call ``app.state.jobs.drain()``).
"""

from accession.jobs.handlers import (
    JobContext,
    JobError,
    JobHandler,
    JobRegistry,
    JobServices,
    PermanentJobError,
    RetryableJobError,
)
from accession.jobs.model import JobRecord, JobState, JobType
from accession.jobs.worker import JobRunner, JobWorker

__all__ = [
    "JobContext",
    "JobError",
    "JobHandler",
    "JobRecord",
    "JobRegistry",
    "JobRunner",
    "JobServices",
    "JobState",
    "JobType",
    "JobWorker",
    "PermanentJobError",
    "RetryableJobError",
]
