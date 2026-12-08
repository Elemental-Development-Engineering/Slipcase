"""Small reference shapes shared by the catalog and activity schemas (api-contract §8.1).

They live here so :mod:`slipcase.schemas.catalog` (whose ``WorkDetail`` embeds activity) and
:mod:`slipcase.schemas.activity` (whose sessions name a Work, a Release and a person) can both
use them without importing each other. :mod:`slipcase.schemas.catalog` re-exports them.
"""

from __future__ import annotations

from pydantic import BaseModel

from slipcase.domain.catalog import WorkType

__all__ = ["CoverImageRef", "PersonRef", "ReleaseRef", "WorkRef"]


class CoverImageRef(BaseModel):
    image_id: str
    url_320: str | None
    width: int | None
    height: int | None


class WorkRef(BaseModel):
    id: str
    type: WorkType
    title: str
    cover: CoverImageRef | None = None


class ReleaseRef(BaseModel):
    id: str
    label: str


class PersonRef(BaseModel):
    id: str
    display_name: str
