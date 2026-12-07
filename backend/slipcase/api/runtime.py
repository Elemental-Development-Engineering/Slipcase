"""Runtime routes: ``/healthz``, ``/readyz``, ``/api/v1/version``
(api-contract §8.2)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from slipcase import __version__
from slipcase.api.deps import get_db, get_readiness
from slipcase.db.migrations import current_revision
from slipcase.db.readiness import Readiness
from slipcase.db.session import Database
from slipcase.schemas.common import ErrorEnvelope
from slipcase.schemas.runtime import (
    HealthResponse,
    ReadyResponse,
    VersionResponse,
)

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
