"""Image read models (api-contract §11.6): ``ImageView`` and the ``images`` summary of
``WorkDetail`` / ``ReleaseDetail`` / ``HoldingView`` (M4-07).

Import-light (models and job types only) so the catalog detail builders can use it.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from typing import Any, Final, Literal

from sqlalchemy import bindparam, select, text
from sqlalchemy.orm import Session

from accession.db.models import Image
from accession.jobs.model import ACTIVE_STATES, JobType
from accession.schemas.images import VARIANT_SIZES

__all__ = [
    "IMAGE_ORDER",
    "OWNER_COLUMNS",
    "OwnerKind",
    "dedupe_key",
    "get_image_view",
    "image_view",
    "images_summary",
    "owner_of",
    "stored_variants",
    "variant_url",
    "variants_job_ids",
]

OwnerKind = Literal["WORK", "RELEASE", "HOLDING"]
OWNER_COLUMNS: Final[dict[str, str]] = {
    "WORK": "work_id",
    "RELEASE": "release_id",
    "HOLDING": "holding_id",
}
#: Display order of an owner's images: the primary first, then ``position``, then age.
IMAGE_ORDER: Final = "is_primary DESC, position, created_at, id"


def stored_variants(row: Image) -> list[dict[str, Any]]:
    try:
        stored = json.loads(row.variants or "[]")
    except ValueError:
        return []
    return [v for v in stored if isinstance(v, dict) and v.get("size") in VARIANT_SIZES]


def owner_of(row: Image) -> tuple[OwnerKind, str]:
    if row.work_id is not None:
        return "WORK", row.work_id
    if row.release_id is not None:
        return "RELEASE", row.release_id
    assert row.holding_id is not None
    return "HOLDING", row.holding_id


def variant_url(image_id: str, size: int) -> str:
    return f"/api/v1/images/{image_id}/variant/{size}"


def image_view(row: Image, variants_job_id: str | None) -> dict[str, Any]:
    """``ImageView`` (api-contract §11.6)."""
    kind, owner_id = owner_of(row)
    variants = stored_variants(row)
    return {
        "id": row.id,
        "owner": {"kind": kind, "id": owner_id},
        "role": row.role,
        "is_primary": bool(row.is_primary),
        "position": row.position,
        "mime_type": row.mime_type,
        "width": row.width,
        "height": row.height,
        "byte_size": row.byte_size,
        "sha256": row.sha256,
        "source": row.source,
        "provider": row.provider,
        "attribution": row.attribution,
        "source_url": row.source_url,
        "variants": [
            {
                "size": v["size"],
                "width": v["width"],
                "height": v["height"],
                "mime_type": "image/webp",
                "byte_size": v["byte_size"],
                "url": variant_url(row.id, v["size"]),
            }
            for v in sorted(variants, key=lambda v: int(v["size"]))
        ],
        "variants_job_id": None if variants else variants_job_id,
        "created_by": row.created_by_actor,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def dedupe_key(image_id: str) -> str:
    return f"image:{image_id}"


def variants_job_ids(session: Session, image_ids: Iterable[str]) -> dict[str, str]:
    """The latest ``IMAGE_VARIANTS`` job of each image (an active one when there is one)."""
    keys = {dedupe_key(i): i for i in image_ids}
    if not keys:
        return {}
    rows = session.execute(
        text(
            "SELECT dedupe_key, id, state FROM jobs WHERE type = :t AND dedupe_key IN :keys "
            "ORDER BY created_at, id"
        ).bindparams(bindparam("keys", expanding=True)),
        {"t": JobType.IMAGE_VARIANTS.value, "keys": list(keys)},
    )
    out: dict[str, str] = {}
    active = {s.value for s in ACTIVE_STATES}
    held_active: set[str] = set()
    for key, job_id, state in rows:
        image_id = keys[key]
        if image_id in held_active and state not in active:
            continue
        out[image_id] = job_id
        if state in active:
            held_active.add(image_id)
    return out


def get_image_view(session: Session, image_id: str) -> dict[str, Any] | None:
    row = session.get(Image, image_id)
    if row is None:
        return None
    return image_view(row, variants_job_ids(session, [row.id]).get(row.id))


def images_summary(
    session: Session, kind: OwnerKind, owner_ids: Sequence[str]
) -> dict[str, dict[str, Any]]:
    """The ``images`` summary of each owner: ``{total, cover_id, items}`` (items in display
    order; ``cover_id`` is the primary image, else the first ``COVER``, else ``null``)."""
    out: dict[str, dict[str, Any]] = {
        oid: {"total": 0, "cover_id": None, "items": []} for oid in owner_ids
    }
    if not owner_ids:
        return out
    column = getattr(Image, OWNER_COLUMNS[kind])
    rows = list(
        session.execute(
            select(Image)
            .where(column.in_(list(owner_ids)))
            .order_by(Image.is_primary.desc(), Image.position, Image.created_at, Image.id)
        ).scalars()
    )
    jobs = variants_job_ids(session, [r.id for r in rows if not stored_variants(r)])
    for row in rows:
        summary = out[owner_of(row)[1]]
        summary["items"].append(image_view(row, jobs.get(row.id)))
    for summary in out.values():
        items = summary["items"]
        summary["total"] = len(items)
        primary = next((i for i in items if i["is_primary"]), None)
        cover = primary or next((i for i in items if i["role"] == "COVER"), None)
        summary["cover_id"] = cover["id"] if cover else None
    return out
