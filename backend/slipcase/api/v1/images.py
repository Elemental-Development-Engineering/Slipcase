"""Image routes, api-contract §11.6 (M4-06/M4-07; ADR-0007).

* ``POST /images`` (``images:write`` + ``catalog:read``; pipeline, ``Idempotency-Key``,
  ``?dry_run``): a ``multipart/form-data`` upload. The body is **streamed**: the body-limit
  middleware stops it past 15 MB (+ a small multipart allowance), the parser spools the one file
  part to a temp file, and nothing is decoded before the cheap checks pass. The fingerprint
  covers the form fields and the file's SHA-256. Rate-limited per actor.
* ``GET /images/{id}`` (``catalog:read``): ``ImageView``.
* ``GET /images/{id}/variant/{size}`` (``catalog:read``): the WebP bytes, ``private``,
  ``immutable``, ``ETag`` = SHA-256, ``nosniff``; ``404`` while pending.
* ``PATCH`` / ``DELETE /images/{id}`` (``images:write``; pipeline).
"""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any, Final

import anyio.to_thread
from fastapi import APIRouter, Depends, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect

from slipcase.api.mutation import (
    MutationRequest,
    mutation_params,
    outcome_response,
    with_fingerprint,
)
from slipcase.api.v1.catalog import AppSettings, CatalogRoute, PipelineDep, Reader, ReadSession
from slipcase.api.v1.contract import READ_ERRORS, WRITE_ERRORS, entry, mutation_for, spec
from slipcase.db.models import Image
from slipcase.errors import AppError, ErrorCode, FieldError, validation_failed
from slipcase.images.store import ImageStore
from slipcase.images.views import get_image_view
from slipcase.schemas.common import ErrorEnvelope
from slipcase.schemas.images import IMAGE_MAX_BYTES, ImagePatch, ImageUploadFields
from slipcase.security.actor import Actor, Scope, require_scope
from slipcase.security.throttle import SlidingWindowLimiter, rate_limited
from slipcase.services import images
from slipcase.services.catalog.commands import not_found

__all__ = [
    "MULTIPART_ALLOWANCE",
    "UPLOAD_BODY_LIMIT",
    "UPLOAD_LIMIT",
    "UPLOAD_PATH",
    "UPLOAD_WINDOW",
    "router",
]

router = APIRouter(prefix="/api/v1", tags=["images"], route_class=CatalogRoute)

UPLOAD_PATH: Final = "/api/v1/images"
#: Multipart framing and the small form fields on top of the 15 MB file.
MULTIPART_ALLOWANCE: Final = 64 * 1024
#: The body-limit middleware's cap for ``POST /images`` (``main.py`` registers it).
UPLOAD_BODY_LIMIT: Final = IMAGE_MAX_BYTES + MULTIPART_ALLOWANCE
#: ``POST /images``: at most this many uploads per actor per window (seconds).
UPLOAD_LIMIT: Final = 60
UPLOAD_WINDOW: Final = 60.0
UPLOAD_ERRORS = {
    **WRITE_ERRORS,
    429: {"model": ErrorEnvelope, "description": "Too many requests from this actor."},
    503: {"model": ErrorEnvelope, "description": "Upload capacity or service unavailable."},
}
VARIANT_CACHE_CONTROL: Final = "private, max-age=31536000, immutable"
_FORM_FIELDS: Final = frozenset(ImageUploadFields.model_fields)
_FORM_FIELD_MAX: Final = 1024
_HASH_CHUNK: Final = 1024 * 1024

ImageWriter = Annotated[Actor, Depends(require_scope(Scope.IMAGES_WRITE))]

_UPLOAD_SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "required": ["file"],
    "properties": {
        "file": {"type": "string", "format": "binary", "description": "The image (≤15 MB)."},
        "work_id": {"type": "string", "format": "uuid"},
        "release_id": {"type": "string", "format": "uuid"},
        "holding_id": {"type": "string", "format": "uuid"},
        "role": {
            "type": "string",
            "enum": ["COVER", "BACK", "SPINE", "PACKAGING", "CONDITION", "OTHER"],
            "default": "COVER",
        },
        "is_primary": {"type": "string", "enum": ["true", "false"], "default": "false"},
        "position": {"type": "integer", "minimum": 0, "maximum": 999, "default": 0},
        "replaces_image_id": {"type": "string", "format": "uuid"},
    },
    "description": "Exactly one of work_id, release_id or holding_id.",
}


def upload_limiter(request: Request) -> SlidingWindowLimiter:
    """The per-actor upload limiter (shared by ``POST /images`` and photo analyses)."""
    state = request.app.state
    limiter: SlidingWindowLimiter | None = getattr(state, "image_upload_limiter", None)
    if limiter is None:
        limiter = SlidingWindowLimiter(UPLOAD_LIMIT, UPLOAD_WINDOW)
        state.image_upload_limiter = limiter
    return limiter


def _store(settings: Any) -> ImageStore:
    return ImageStore.for_settings(settings)


def _form_error(code: str, message: str, loc: tuple[str | int, ...] = ("body",)) -> AppError:
    return validation_failed([FieldError(loc, code, message)], reason=code)


async def read_form(
    request: Request, allowed: frozenset[str] = _FORM_FIELDS
) -> tuple[dict[str, str], UploadFile]:
    """Parse a one-file ``multipart/form-data`` body (``415`` otherwise): only ``allowed`` text
    fields, each at most 1 KiB, and the file in the part named ``file``."""
    content_type = request.headers.get("content-type", "")
    if content_type.split(";", 1)[0].strip().lower() != "multipart/form-data":
        raise AppError(
            415,
            ErrorCode.UNSUPPORTED_MEDIA_TYPE,
            "Send the image as multipart/form-data.",
            details={"accepted": ["multipart/form-data"]},
            hint="POST a multipart/form-data body with the image in the part named 'file'.",
        )
    parser = MultiPartParser(
        request.headers,
        request.stream(),
        max_files=1,
        max_fields=len(allowed),
        max_part_size=_FORM_FIELD_MAX,
    )
    try:
        form = await parser.parse()
    except MultiPartException as exc:
        raise _form_error("invalid_multipart", exc.message) from exc
    except ClientDisconnect as exc:
        # The client went away mid-upload (M8-08): nothing was stored. Answer as FastAPI does
        # for a JSON body cut off the same way, instead of logging an unhandled 500.
        raise StarletteHTTPException(400, "There was an error parsing the body") from exc
    fields: dict[str, str] = {}
    upload: UploadFile | None = None
    errors: list[FieldError] = []
    try:
        for name, value in form.multi_items():
            if isinstance(value, UploadFile):
                if name != "file" or upload is not None:
                    errors.append(
                        FieldError(("body", name), "unexpected_file", "Only 'file' takes a file.")
                    )
                else:
                    upload = value
            elif name not in allowed:
                errors.append(FieldError(("body", name), "extra_forbidden", "Unknown field."))
            elif name in fields:
                errors.append(FieldError(("body", name), "duplicate_field", "Sent twice."))
            else:
                fields[name] = value
        if upload is None and not errors:
            errors.append(FieldError(("body", "file"), "missing", "Attach the image as 'file'."))
        if errors:
            raise validation_failed(errors)
    except BaseException:
        await form.close()
        raise
    assert upload is not None
    return fields, upload


@asynccontextmanager
async def spooled_form(
    request: Request,
    allowed: frozenset[str] = _FORM_FIELDS,
) -> AsyncIterator[tuple[dict[str, str], UploadFile]]:
    """Hold a process slot from before the first body read until the spool file closes."""
    limiter: anyio.CapacityLimiter = request.app.state.upload_spool_limiter
    try:
        limiter.acquire_nowait()
    except anyio.WouldBlock as exc:
        raise AppError(
            503, ErrorCode.UPLOAD_BUSY, "All upload slots are busy.", headers={"Retry-After": "1"}
        ) from exc
    try:
        fields, upload = await read_form(request, allowed)
        try:
            yield fields, upload
        finally:
            with anyio.CancelScope(shield=True):
                await upload.close()
    finally:
        limiter.release()


def _upload_fields(raw: dict[str, str]) -> ImageUploadFields:
    data: dict[str, Any] = dict(raw)
    if "is_primary" in data and data["is_primary"] in ("true", "false"):
        data["is_primary"] = data["is_primary"] == "true"
    for name in ("work_id", "release_id", "holding_id", "replaces_image_id"):
        if data.get(name) == "":
            data.pop(name)
    try:
        return ImageUploadFields.model_validate(data)
    except ValidationError as exc:
        raise RequestValidationError(
            [{**e, "loc": ("body", *e["loc"])} for e in exc.errors(include_url=False)]
        ) from exc


def file_sha256(upload: UploadFile) -> str:
    digest = hashlib.sha256()
    upload.file.seek(0)
    while chunk := upload.file.read(_HASH_CHUNK):
        digest.update(chunk)
    upload.file.seek(0)
    return digest.hexdigest()


@router.api_route(
    **spec("POST", "/images", errors=UPLOAD_ERRORS),
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"multipart/form-data": {"schema": _UPLOAD_SCHEMA}},
        }
    },
)
async def upload_image_route(
    request: Request,
    actor: ImageWriter,
    mutation: Annotated[
        MutationRequest,
        Depends(mutation_params(entry("POST", "/images").operation, read_body=False)),
    ],
    settings: AppSettings,
    pipeline: PipelineDep,
) -> Response:
    """Upload a JPEG, PNG, WebP or HEIC/HEIF photo for a Work, Release or Holding. The stored
    master is re-encoded without EXIF/GPS; WebP variants follow from an ``IMAGE_VARIANTS`` job."""
    limiter = upload_limiter(request)
    key = f"{actor.kind.value}:{actor.id}"
    retry = limiter.consume(key)
    if retry is not None:
        raise rate_limited(retry, "Too many image uploads; try again later.")
    async with spooled_form(request) as (raw, upload):
        fields = _upload_fields(raw)
        images.owner_fields(fields)
        size = upload.size if upload.size is not None else 0
        if size > IMAGE_MAX_BYTES:
            raise images.too_large()
        file_sha = await anyio.to_thread.run_sync(file_sha256, upload)
        options = with_fingerprint(
            mutation,
            {},
            {"fields": fields.model_dump(mode="json", exclude_unset=True), "file_sha256": file_sha},
        )
        master = await anyio.to_thread.run_sync(
            images.prepare_image,
            upload.file,
            size,
            limiter=request.app.state.image_decode_limiter,
        )
    command = images.UploadImage(
        _store(settings), fields, master, notify=request.app.state.job_worker.notify
    )
    outcome = await anyio.to_thread.run_sync(pipeline.run, command, actor, options)
    return outcome_response(outcome)


@router.api_route(**spec("GET", "/images/{id}"))
def get_image_route(id: str, _actor: Reader, session: ReadSession) -> JSONResponse:
    """One image (owner, role, master facts, variants, attribution)."""
    view = get_image_view(session, id)
    if view is None:
        raise not_found("image", id)
    return JSONResponse(view)


_VARIANT_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    200: {
        "description": "The WebP variant.",
        "content": {"image/webp": {"schema": {"type": "string", "format": "binary"}}},
    },
    304: {"description": "Not modified (If-None-Match matched the ETag)."},
    **READ_ERRORS,
}


@router.api_route(
    **{**spec("GET", "/images/{id}/variant/{size}"), "responses": _VARIANT_RESPONSES},
    response_class=Response,
)
def get_variant_route(
    id: str,
    size: str,
    request: Request,
    _actor: Reader,
    session: ReadSession,
    settings: AppSettings,
) -> Response:
    """A variant's bytes (``size`` 320 or 1200); ``404`` while the variants are pending."""
    if size not in ("320", "1200"):
        raise not_found("image_variant", f"{id}/{size}")
    row = session.get(Image, id)
    if row is None:
        raise not_found("image", id)
    found = images.read_variant(_store(settings), row, int(size))
    if found is None:
        raise not_found("image_variant", f"{id}/{size}")
    data, variant = found
    etag = f'"{variant["sha256"]}"'
    headers = {
        "Cache-Control": VARIANT_CACHE_CONTROL,
        "ETag": etag,
        "X-Content-Type-Options": "nosniff",
        "Content-Disposition": "inline",
    }
    match = request.headers.get("if-none-match", "")
    if etag in {tag.strip() for tag in match.split(",")}:
        return Response(status_code=304, headers=headers)
    return Response(content=data, media_type="image/webp", headers=headers)


@router.api_route(**spec("PATCH", "/images/{id}"))
def patch_image_route(
    id: str,
    body: ImagePatch,
    actor: ImageWriter,
    mutation: Annotated[MutationRequest, mutation_for("PATCH", "/images/{id}")],
    pipeline: PipelineDep,
) -> Response:
    """Re-role, (un)set primary or reorder an image."""
    return outcome_response(pipeline.run(images.UpdateImage(id, body), actor, mutation.options))


@router.api_route(**spec("DELETE", "/images/{id}"))
def delete_image_route(
    id: str,
    actor: ImageWriter,
    mutation: Annotated[MutationRequest, mutation_for("DELETE", "/images/{id}")],
    settings: AppSettings,
    pipeline: PipelineDep,
) -> Response:
    """Delete an image; its files are retired after the commit."""
    command = images.DeleteImage(_store(settings), id)
    return outcome_response(pipeline.run(command, actor, mutation.options))
