"""Small reference shapes shared by the catalog and activity schemas (api-contract §8.1).

They live here so :mod:`slipcase.schemas.catalog` (whose ``WorkDetail`` embeds activity) and
:mod:`slipcase.schemas.activity` (whose sessions name a Work, a Release and a person) can both
use them without importing each other. :mod:`slipcase.schemas.catalog` re-exports them.
"""

from __future__ import annotations

from pydantic import BaseModel

from slipcase.domain.catalog import WorkType

__all__ = ["PersonRef", "ReleaseRef", "WorkRef"]


class WorkRef(BaseModel):
    id: str
    type: WorkType
    title: str


class ReleaseRef(BaseModel):
    id: str
    label: str


class PersonRef(BaseModel):
    id: str
    display_name: str
