"""Image shapes (api-contract §11.6; ADR-0007; M4-06/M4-07). Indexed by ``M4_IMAGE_ROUTES`` and
served from M4 wave 2; ``ImagesSummary`` is the ``images`` field of the catalog detail shapes."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field, StrictBool

from accession.schemas.common import DryRunFields, WarningModel, WriteModel
from accession.schemas.fields import Uuid

__all__ = [
    "IMAGE_MAX_BYTES",
    "IMAGE_MAX_PER_OWNER",
    "IMAGE_MAX_PIXELS",
    "VARIANT_SIZES",
    "ImageDeleteResponse",
    "ImageOwner",
    "ImagePatch",
    "ImageResponse",
    "ImageRole",
    "ImageUploadFields",
    "ImageVariantView",
    "ImageView",
    "ImagesSummary",
]

ImageRole = Literal["COVER", "BACK", "SPINE", "PACKAGING", "CONDITION", "OTHER"]
#: 15 MB per uploaded file (``413 UPLOAD_TOO_LARGE``).
IMAGE_MAX_BYTES = 15 * 1024 * 1024
#: Decoded pixel bound (Pillow ``MAX_IMAGE_PIXELS``; larger is ``422 image_too_many_pixels``).
IMAGE_MAX_PIXELS = 50_000_000
#: Images per owner (Work, Release or Holding); more is ``422 image_limit_reached``.
IMAGE_MAX_PER_OWNER = 50
#: WebP variant widths (px) made by the ``IMAGE_VARIANTS`` job.
VARIANT_SIZES = (320, 1200)


class ImageUploadFields(WriteModel):
    """The non-file parts of the ``multipart/form-data`` body of ``POST /images``: exactly one
    of ``work_id`` / ``release_id`` / ``holding_id``; the file part is ``file``."""

    work_id: Uuid | None = None
    release_id: Uuid | None = None
    holding_id: Uuid | None = None
    role: ImageRole = "COVER"
    is_primary: StrictBool = False
    position: Annotated[int, Field(ge=0, le=999)] = 0
    #: Replace this image of the same owner (the old file is retired after the commit).
    replaces_image_id: Uuid | None = None


class ImageOwner(BaseModel):
    kind: Literal["WORK", "RELEASE", "HOLDING"]
    id: str


class ImageVariantView(BaseModel):
    size: Literal[320, 1200]
    width: int
    height: int
    mime_type: Literal["image/webp"]
    byte_size: int
    #: ``/api/v1/images/{id}/variant/{size}`` (authenticated).
    url: str


class ImageView(BaseModel):
    """One image. Files are served only through the authenticated variant route; there is no
    static URL. ``variants`` is empty until the ``IMAGE_VARIANTS`` job has run."""

    id: str
    owner: ImageOwner
    role: ImageRole
    is_primary: bool
    position: int
    #: The sanitised master (re-encoded, EXIF/GPS stripped, orientation applied).
    mime_type: Literal["image/jpeg", "image/png", "image/webp"]
    width: int
    height: int
    byte_size: int
    sha256: str
    source: Literal["USER_UPLOAD", "PROVIDER"]
    provider: str | None
    attribution: str | None
    source_url: str | None
    variants: list[ImageVariantView]
    #: The ``IMAGE_VARIANTS`` job, while variants are pending (``null`` once ready).
    variants_job_id: str | None
    created_by: str
    created_at: str
    updated_at: str


class ImagesSummary(BaseModel):
    """``images`` on ``WorkDetail`` / ``ReleaseDetail`` / ``HoldingView``: the owner's own images
    in display order (primary first, then ``position``, then oldest first)."""

    total: int
    #: The default cover: the primary image, else the first ``COVER`` image, else ``null``.
    cover_id: str | None
    items: list[ImageView]


class ImageResponse(ImageView, DryRunFields):
    """``201`` of ``POST /images`` and ``200`` of ``PATCH /images/{id}``."""

    warnings: list[WarningModel]


class ImagePatch(WriteModel):
    """``PATCH /images/{id}``: re-role, (un)set primary, reorder. No precondition: an image has
    no revision; making one primary clears the owner's previous primary in the same commit."""

    role: ImageRole | None = None
    is_primary: StrictBool | None = None
    position: Annotated[int, Field(ge=0, le=999)] | None = None


class ImageDeleteResponse(DryRunFields):
    id: str
    deleted: bool
    warnings: list[WarningModel]
