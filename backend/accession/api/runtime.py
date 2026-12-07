"""Runtime routes: ``/healthz``, ``/readyz``, ``/api/v1/version``, ``/api/v1/connection``
(api-contract §8.2)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from accession import __version__
from accession.api.deps import get_db, get_readiness
from accession.db.migrations import current_revision
from accession.db.readiness import Readiness
from accession.db.session import Database
from accession.schemas.common import ErrorEnvelope
from accession.schemas.runtime import (
    ConnectionResponse,
    HealthResponse,
    ReadyResponse,
    VersionResponse,
)
from accession.security.auto_tls import AutoHttpsStatus

__all__ = ["router"]

router = APIRouter()


# HEAD is answered by the same handler (not in the schema): `curl -I /readyz` must see the real
# status, not fall through to the SPA shell (M8 R1B-09).
@router.head("/healthz", include_in_schema=False)
@router.get("/healthz", response_model=HealthResponse, tags=["runtime"])
async def healthz() -> JSONResponse:
    """Process liveness. Never touches the database."""
    return JSONResponse({"status": "ok"})


@router.head("/readyz", include_in_schema=False)
@router.get(
    "/readyz",
    response_model=ReadyResponse,
    responses={
        503: {"model": ErrorEnvelope, "description": "SCHEMA_NOT_READY or STORAGE_UNAVAILABLE"}
    },
    tags=["runtime"],
)
def readyz(readiness: Annotated[Readiness, Depends(get_readiness)]) -> JSONResponse:
    """Ready when the DB answers, ``$DATA_DIR`` is writable and the schema is at head."""
    report = readiness.check()
    if not report.ready:
        raise report.to_error()
    return JSONResponse({"status": "ready", "checks": report.checks})


@router.get("/api/v1/version", response_model=VersionResponse, tags=["runtime"])
def version(db: Annotated[Database, Depends(get_db)]) -> JSONResponse:
    try:
        revision = current_revision(db.engine)
    except Exception:
        revision = None
    return JSONResponse(
        {"app_version": __version__, "api_version": "1", "schema_revision": revision}
    )


@router.get("/api/v1/connection", response_model=ConnectionResponse, tags=["runtime"])
async def connection(request: Request) -> JSONResponse:
    """Whether automatic HTTPS is serving, and on which (published) port. No authentication:
    the scan screen asks before anyone signs in, and nothing here is secret (ADR-0014)."""
    status: AutoHttpsStatus | None = getattr(request.app.state, "auto_https", None)
    if status is None:
        return JSONResponse({"auto_https": False, "https_port": None})
    return JSONResponse({"auto_https": True, "https_port": status.published_port})
