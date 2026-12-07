"""Export and backup shapes (M8-01/M8-02; api-contract §15)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from accession.schemas.common import DryRunFields, WarningModel
from accession.schemas.jobs import JobState, JobView

__all__ = [
    "BackupArchiveView",
    "BackupPlanView",
    "BackupProblem",
    "BackupQueued",
    "BackupResultView",
    "BackupRun",
    "BackupStatus",
    "ExportFormat",
    "ExportQuery",
]

ExportFormat = Literal["json", "csv"]
BackupTrigger = Literal["manual", "scheduled", "cli"]
BackupSchedule = Literal["off", "hourly", "daily", "weekly"]
SettingSource = Literal["env", "default"]


class ExportQuery(BaseModel):
    """``GET /export`` query: ``format`` is ``json`` (one ``catalog.json``) or ``csv`` (a zip)."""

    format: ExportFormat = "json"


class BackupProblem(BaseModel):
    """An image file the snapshot references that is missing or does not match its checksum."""

    storage_key: str
    problem: Literal["missing", "checksum_mismatch", "unsafe_key"]


class BackupResultView(BaseModel):
    """The ``result`` of a succeeded ``BACKUP_CREATE`` job: the archive written."""

    archive_id: str
    name: str
    destination: str
    created_at: str
    size_bytes: int
    sha256: str
    schema_revision: str | None
    counts: dict[str, int]
    image_files: int
    gate_seconds: float
    problems: list[BackupProblem]
    pruned: list[str]
    shares_data_disk: bool
    #: Problems after the archive was safely in place, e.g. retention pruning failed (B8).
    warnings: list[str] = []


class BackupRun(BaseModel):
    """One backup attempt (a ``BACKUP_CREATE`` job)."""

    job_id: str
    state: JobState
    trigger: BackupTrigger
    requested_by: str
    requested_at: str
    started_at: str | None
    finished_at: str | None
    result: BackupResultView | None
    error: str | None


class BackupArchiveView(BaseModel):
    """An archive file this app wrote in the destination."""

    name: str
    created_at: str
    size_bytes: int


class BackupStatus(BaseModel):
    """``GET /admin/backups``: where backups go, the schedule, the last outcomes, the archives."""

    destination: str
    shares_data_disk: bool
    schedule: BackupSchedule
    schedule_source: SettingSource
    retention: int
    retention_source: SettingSource
    next_due_at: str | None
    maintenance_in_progress: bool
    active: BackupRun | None
    last_success: BackupRun | None
    last_failure: BackupRun | None
    archives: list[BackupArchiveView]
    archive_count: int
    warnings: list[WarningModel]


class BackupPlanView(BaseModel):
    """What a backup would do now (the dry run)."""

    destination: str
    shares_data_disk: bool
    retention: int
    estimated_bytes: int
    database_bytes: int
    image_files: int
    image_bytes: int
    counts: dict[str, int]
    would_prune: list[str]


class BackupQueued(DryRunFields):
    """``202`` of ``POST /admin/backups`` (``job``; ``created: false`` when a backup was already
    queued or running), or ``200`` with ``plan`` on a dry run."""

    job: JobView | None
    created: bool
    plan: BackupPlanView | None
    warnings: list[WarningModel]
