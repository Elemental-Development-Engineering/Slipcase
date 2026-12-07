"""Export and backup routes, api-contract §15 (M8-01, M8-02). All admin-only.

* ``GET /export?format=json|csv`` — the complete export as a download (``catalog.json``, or a
  zip of one CSV per table with a manifest), streamed from one consistent read snapshot. Not
  audited (it changes nothing); logged as ``export.downloaded`` with the actor and format.
* ``GET /admin/backups`` — destination, schedule, retention, the last success and failure, the
  active backup and the archives (``BackupStatus``).
* ``POST /admin/backups`` (pipeline; ``Idempotency-Key``, ``?dry_run``) — queue a
  ``BACKUP_CREATE`` job: ``202`` with the job (``Location: /api/v1/jobs/{id}``), or the existing
  one with ``created: false``. A dry run answers ``200`` with the ``plan`` and writes nothing.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from sqlalchemy.orm import Session

from accession.api.deps import get_pipeline, get_readiness, get_settings, read_session
from accession.api.mutation import MutationRequest, outcome_response
from accession.api.v1.contract import READ_ERRORS, WRITE_ERRORS, mutation_for, spec
from accession.config import Settings
from accession.domain.clock import utc_now
from accession.schemas.common import ErrorEnvelope
from accession.schemas.portability import ExportFormat
from accession.security.actor import Actor, Scope, require_scope
from accession.services.pipeline import Pipeline
from accession.services.portability import export
from accession.services.portability.backups import QueueBackup, backup_status
from accession.services.portability.gate import MaintenanceGate

__all__ = ["router"]

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["portability"])

Admin = Annotated[Actor, Depends(require_scope(Scope.ADMIN))]

_EXPORT_RESPONSES: dict[int | str, dict[str, Any]] = {
    200: {
        "description": "The export file: `catalog.json` (`format=json`) or a zip of CSV files "
        "(`format=csv`), sent as an attachment.",
        "content": {"application/json": {}, "application/zip": {}},
    },
    **READ_ERRORS,
    503: {"model": ErrorEnvelope},
}


@router.get("/export", responses=_EXPORT_RESPONSES, response_class=Response)
def export_route(
    request: Request,
    actor: Admin,
    settings: Annotated[Settings, Depends(get_settings)],
    format: Annotated[
        ExportFormat, Query(description="`json` (one document) or `csv` (a zip).")
    ] = "json",
) -> Response:
    """Download the complete catalog export (api-contract §15.2)."""
    get_readiness(request).require_schema()
    conn = export.open_export_connection(settings.database_path)
    meta = export.ExportMeta(exported_by=actor.label)
    stamp = utc_now().strftime("%Y%m%dT%H%M%SZ")
    log.info(
        "export downloaded",
        extra={"event": "export.downloaded", "detail": {"actor": actor.label, "format": format}},
    )

    def body() -> Iterator[bytes]:
        try:
            if format == "json":
                for chunk in export.iter_json(conn, meta):
                    yield chunk.encode("utf-8")
            else:
                yield from export.iter_csv_zip(conn, meta)
        finally:
            conn.close()

    media = "application/json" if format == "json" else "application/zip"
    suffix = "json" if format == "json" else "csv.zip"
    return StreamingResponse(
        body(),
        media_type=media,
        headers={
            "Content-Disposition": f'attachment; filename="accession-export-{stamp}.{suffix}"'
        },
    )


@router.api_route(
    **spec("GET", "/admin/backups", errors={**READ_ERRORS, 503: {"model": ErrorEnvelope}})
)
def backup_status_route(
    request: Request,
    _actor: Admin,
    settings: Annotated[Settings, Depends(get_settings)],
    session: Annotated[Session, Depends(read_session)],
) -> JSONResponse:
    """Backup destination, schedule, last outcomes and archives (api-contract §15.1)."""
    gate: MaintenanceGate | None = getattr(request.app.state, "maintenance_gate", None)
    return JSONResponse(backup_status(settings, session, gate=gate))


@router.api_route(
    **spec("POST", "/admin/backups", errors={**WRITE_ERRORS, 503: {"model": ErrorEnvelope}})
)
def queue_backup_route(
    request: Request,
    actor: Admin,
    mutation: Annotated[MutationRequest, mutation_for("POST", "/admin/backups")],
    settings: Annotated[Settings, Depends(get_settings)],
    pipeline: Annotated[Pipeline, Depends(get_pipeline)],
) -> Response:
    """Queue a full backup now (one at a time); ``?dry_run=true`` reports the plan instead."""
    command = QueueBackup(settings, notify=request.app.state.job_worker.notify)
    return outcome_response(pipeline.run(command, actor, mutation.options))
