"""AI-assisted intake routes, api-contract §14 (M7).

* ``GET /ai/status`` (``catalog:read``): whether AI is usable, where data would go, the notice.
* ``POST /ai/analyses`` (``catalog:write``, persons only; pipeline, ``Idempotency-Key``,
  ``?dry_run``): queue one ``AI_CANDIDATE`` job → ``202`` + ``Location``. The body is JSON
  (``image_id`` or ``description``) or ``multipart/form-data`` with a photo of an item that is
  not catalogued yet (``file``; §14.1 I19): the photo gets exactly the ``POST /images`` checks,
  streamed under the same 15 MB limit, and is held only for the analysis.
* ``GET /ai/analyses/{id}`` (the analysis's actor or an admin): the analysis view.
"""

from __future__ import annotations

import json
from typing import Annotated, Any, Final

import anyio.to_thread
from fastapi import APIRouter, Depends, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError

from accession.ai.config import AiConfig
from accession.api.middleware import JSON_BODY_LIMIT
from accession.api.mutation import (
    MutationRequest,
    mutation_params,
    outcome_response,
    with_fingerprint,
)
from accession.api.v1.catalog import AppSettings, CatalogRoute, PipelineDep, Reader, ReadSession
from accession.api.v1.contract import entry, spec
from accession.api.v1.images import file_sha256, read_form, upload_limiter
from accession.errors import AppError, ErrorCode, FieldError, validation_failed
from accession.jobs import queue
from accession.jobs.model import JobType
from accession.schemas.ai import AiAnalysisCreate, AiUploadFields
from accession.schemas.images import IMAGE_MAX_BYTES
from accession.security.actor import Actor, ActorKind, Scope, current_actor, require_scope
from accession.security.throttle import rate_limited
from accession.services import ai, ai_staging, images

__all__ = ["ANALYSES_PATH", "router"]

router = APIRouter(prefix="/api/v1", tags=["ai"], route_class=CatalogRoute)

#: The raw path ``main.py`` registers for the upload body limit (multipart photos).
ANALYSES_PATH: Final = "/api/v1/ai/analyses"
_UPLOAD_FIELDS: Final = frozenset(AiUploadFields.model_fields)

Authenticated = Annotated[Actor, Depends(current_actor)]
Writer = Annotated[Actor, Depends(require_scope(Scope.CATALOG_WRITE))]

_UPLOAD_SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "required": ["file", "send_to_ai"],
    "properties": {
        "file": {
            "type": "string",
            "format": "binary",
            "description": "A photo of the item (JPEG, PNG, WebP or HEIC/HEIF, ≤15 MB).",
        },
        "send_to_ai": {"type": "string", "enum": ["true"]},
        "work_type": {"type": "string", "enum": ["BOOK", "FILM", "TV_SERIES"]},
        "image_kind": {"type": "string", "enum": ["COVER", "SPINE", "BACK"], "default": "COVER"},
    },
    "description": "A photo of an item that is not catalogued yet (§14.1 I19). It is held only "
    "for the analysis and becomes an image only if a commit attaches it.",
}

#: Both bodies of ``POST /ai/analyses`` (``AiAnalysisCreate`` is added to the components by
#: ``main.py``, since no parameter names it).
_REQUEST_BODY: Final[dict[str, Any]] = {
    "requestBody": {
        "required": True,
        "content": {
            "application/json": {"schema": {"$ref": "#/components/schemas/AiAnalysisCreate"}},
            "multipart/form-data": {"schema": _UPLOAD_SCHEMA},
        },
    }
}


def _validated(model: Any, data: Any) -> Any:
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise RequestValidationError(
            [{**e, "loc": ("body", *e["loc"])} for e in exc.errors(include_url=False)]
        ) from exc


def _is_multipart(request: Request) -> bool:
    content_type = request.headers.get("content-type", "")
    return content_type.split(";", 1)[0].strip().lower() == "multipart/form-data"


async def _json_body(request: Request) -> Any:
    raw = await request.body()
    if len(raw) > JSON_BODY_LIMIT:
        raise AppError(
            413,
            ErrorCode.REQUEST_TOO_LARGE,
            "The request body is too large.",
            details={"limit_bytes": JSON_BODY_LIMIT},
        )
    if not raw:
        raise RequestValidationError(
            [{"type": "missing", "loc": ("body",), "msg": "Field required", "input": None}]
        )
    try:
        return json.loads(raw)
    except ValueError as exc:
        raise RequestValidationError(
            [{"type": "json_invalid", "loc": ("body", 0), "msg": "JSON decode error",
              "input": {}, "ctx": {"error": str(exc)}}]
        ) from exc  # fmt: skip


def _upload_fields(raw: dict[str, str]) -> AiUploadFields:
    data: dict[str, Any] = dict(raw)
    if data.get("send_to_ai") in ("true", "false"):
        data["send_to_ai"] = data["send_to_ai"] == "true"
    if data.get("work_type") == "":
        data.pop("work_type")
    return _validated(AiUploadFields, data)  # type: ignore[no-any-return]


def _before_reading_a_photo(actor: Actor, settings: Any) -> None:
    """The cheap refusals, before a photo is parsed or decoded."""
    if actor.kind is not ActorKind.USER:
        raise ai.human_required(actor)
    config = AiConfig.from_settings(settings)
    if not config.usable:
        raise ai.ai_unavailable(config)
    if settings.ai_image_transfer == "none":
        raise validation_failed(
            [
                FieldError(
                    ("body", "file"),
                    "image_transfer_disabled",
                    "This server sends text descriptions only (AI_IMAGE_TRANSFER=none).",
                )
            ],
            reason="image_transfer_disabled",
        )


@router.api_route(**spec("GET", "/ai/status"))
def ai_status_route(_actor: Reader, settings: AppSettings) -> JSONResponse:
    """Whether AI-assisted entry is usable and where a photo or text would be sent."""
    return JSONResponse(AiConfig.from_settings(settings).status_view())


@router.api_route(**spec("POST", "/ai/analyses"), openapi_extra=_REQUEST_BODY)
async def start_analysis_route(
    request: Request,
    actor: Writer,
    mutation: Annotated[
        MutationRequest,
        Depends(mutation_params(entry("POST", "/ai/analyses").operation, read_body=False)),
    ],
    settings: AppSettings,
    pipeline: PipelineDep,
) -> Response:
    """Queue an analysis of a catalog image, a description, or a photo sent with the request
    (``send_to_ai: true``). Persons only (``403 HUMAN_REQUIRED`` for agents);
    ``503 AI_UNAVAILABLE`` when AI is off."""
    notify = request.app.state.job_worker.notify
    if actor.kind is not ActorKind.USER:
        # M8-05: an agent is refused before its body is read or validated, whatever it sends.
        raise ai.human_required(actor)
    if not _is_multipart(request):
        data = await _json_body(request)
        body = _validated(AiAnalysisCreate, data)
        options = with_fingerprint(mutation, {}, data)
        command = ai.StartAnalysis(settings, body, notify=notify)
        outcome = await anyio.to_thread.run_sync(pipeline.run, command, actor, options)
        return outcome_response(outcome)
    _before_reading_a_photo(actor, settings)
    limiter = upload_limiter(request)
    key = f"{actor.kind.value}:{actor.id}"
    retry = limiter.retry_after(key)
    if retry is not None:
        raise rate_limited(retry, "Too many photo uploads; try again later.")
    limiter.hit(key)
    raw, upload = await read_form(request, _UPLOAD_FIELDS)
    try:
        fields = _upload_fields(raw)
        size = upload.size if upload.size is not None else 0
        if size > IMAGE_MAX_BYTES:
            raise images.too_large()
        sha = await anyio.to_thread.run_sync(file_sha256, upload)
        options = with_fingerprint(
            mutation,
            {},
            {"fields": fields.model_dump(mode="json", exclude_unset=True), "file_sha256": sha},
        )
        prepared = await anyio.to_thread.run_sync(
            ai_staging.prepare_upload,
            upload.file,
            size,
            limiter=request.app.state.image_decode_limiter,
        )
    finally:
        await upload.close()
    command = ai.StartAnalysis(settings, fields, notify=notify, upload=prepared)
    outcome = await anyio.to_thread.run_sync(pipeline.run, command, actor, options)
    return outcome_response(outcome)


@router.api_route(**spec("GET", "/ai/analyses/{id}"))
def get_analysis_route(id: str, actor: Authenticated, session: ReadSession) -> JSONResponse:
    """One analysis: its state, validated extraction, cross-check and staged candidates."""
    job = queue.get_job(session, id)
    if (
        job is None
        or job.type != JobType.AI_CANDIDATE.value
        or not ai.can_read_analysis(actor, job)
    ):
        raise ai.analysis_not_found(id)
    return JSONResponse(ai.analysis_view(session, job))
