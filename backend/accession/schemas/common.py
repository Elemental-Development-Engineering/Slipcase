"""Shared Pydantic shapes (api-contract §3, §3.1, §4, §6.1)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "ActorRef",
    "DryRunFields",
    "ErrorEnvelope",
    "ErrorObject",
    "FieldErrorModel",
    "Page",
    "WarningModel",
    "WriteModel",
]


class WriteModel(BaseModel):
    """Base for write (request) schemas: unknown fields are rejected (D15)."""

    model_config = ConfigDict(extra="forbid")


class FieldErrorModel(BaseModel):
    loc: list[str | int]
    code: str
    message: str


class ErrorObject(BaseModel):
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)
    hint: str | None = None
    request_id: str | None = None


class ErrorEnvelope(BaseModel):
    error: ErrorObject


class WarningModel(BaseModel):
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class ActorRef(BaseModel):
    kind: str
    id: str
    label: str


class ReviewInfo(BaseModel):
    reasons: list[str]
    proposal: dict[str, Any] | None


class DryRunFields(BaseModel):
    """Present only on dry-run responses (api-contract §6.1)."""

    dry_run: bool | None = None
    requires_review: bool | None = None
    review: ReviewInfo | None = None


class Page(BaseModel):
    total: int
    limit: int
    offset: int
