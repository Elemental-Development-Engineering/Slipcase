"""Shared request field types (api-contract §1 "Writes"; domain-model §4 bounds).

Text is trimmed; an optional text field that is blank after trimming becomes ``None`` (stored as
NULL). Field-level rules raise stable error codes (``invalid_date``, ``invalid_language_tag``,
``unknown_currency_code``, ``null_not_allowed``). Used by every catalog schema module
(``catalog``, ``identifiers``, ``reference``, ``search``) so they share one vocabulary.
"""

from __future__ import annotations

import re
from typing import Annotated, Any, ClassVar

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationInfo,
    field_validator,
)
from pydantic_core import PydanticCustomError

from accession.domain.catalog import is_currency_code, is_language_tag, is_real_date
from accession.schemas.common import WriteModel

__all__ = [
    "JS_SAFE_INT",
    "UUID_PATTERN",
    "Amount",
    "ContentNotes",
    "CoverageNotes",
    "CreatorName",
    "CurrencyCode",
    "CustomLabel",
    "DateText",
    "Description",
    "DisplayName",
    "EditionName",
    "EpisodeSubset",
    "FormatDescription",
    "FormatDisplayName",
    "HoldingNotes",
    "LanguageTag",
    "LocationName",
    "LocationNotes",
    "MergePatch",
    "OptUuid",
    "Packaging",
    "ProviderLabel",
    "ProviderNotes",
    "Publisher",
    "RegionCode",
    "ReleaseNotes",
    "Revision",
    "RoleDetail",
    "SeriesDescription",
    "SeriesLabel",
    "SeriesName",
    "SortTitle",
    "SourceDetail",
    "StrictBool",
    "TechnicalNotes",
    "Title",
    "Uuid",
    "WebsiteUrl",
    "Year",
    "blank_to_none",
    "is_uuid",
]

UUID_PATTERN = r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
_UUID = re.compile(UUID_PATTERN)
JS_SAFE_INT = 9_007_199_254_740_991


# --------------------------------------------------------------------------- field types


def blank_to_none(value: Any) -> Any:
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return value


def _lower(value: Any) -> Any:
    return value.lower() if isinstance(value, str) else value


def _check_date(value: str) -> str:
    if not is_real_date(value):
        raise PydanticCustomError("invalid_date", "Use a real calendar date as YYYY-MM-DD.")
    return value


def _check_language(value: str) -> str:
    if not is_language_tag(value):
        raise PydanticCustomError(
            "invalid_language_tag", "Use a BCP 47 language tag such as 'en' or 'pt-BR'."
        )
    return value


def _check_currency(value: str) -> str:
    if not is_currency_code(value):
        raise PydanticCustomError(
            "unknown_currency_code", "Use a 3-letter ISO 4217 currency code such as 'USD'."
        )
    return value


Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Uuid = Annotated[str, BeforeValidator(_lower), StringConstraints(pattern=UUID_PATTERN)]
Year = Annotated[int, Field(strict=True, ge=1, le=9999)]
Revision = Annotated[int, Field(strict=True, ge=1)]
Amount = Annotated[int, Field(strict=True, ge=0, le=JS_SAFE_INT)]
DateText = Annotated[
    Annotated[str, AfterValidator(_check_date)] | None, BeforeValidator(blank_to_none)
]
LanguageTag = Annotated[
    Annotated[str, AfterValidator(_check_language)] | None, BeforeValidator(blank_to_none)
]
CurrencyCode = Annotated[
    Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$"), AfterValidator(_check_currency)]
    | None,
    BeforeValidator(blank_to_none),
]
OptUuid = Annotated[Uuid | None, BeforeValidator(blank_to_none)]

# Optional text: trimmed, blank → NULL, bounded (domain-model §4.2-4.3).
SortTitle = Annotated[
    Annotated[str, StringConstraints(max_length=500)] | None, BeforeValidator(blank_to_none)
]
Description = Annotated[
    Annotated[str, StringConstraints(max_length=10_000)] | None, BeforeValidator(blank_to_none)
]
DisplayName = Annotated[
    Annotated[str, StringConstraints(max_length=300)] | None, BeforeValidator(blank_to_none)
]
EditionName = Annotated[
    Annotated[str, StringConstraints(max_length=200)] | None, BeforeValidator(blank_to_none)
]
Publisher = EditionName
RegionCode = Annotated[
    Annotated[str, StringConstraints(max_length=16)] | None, BeforeValidator(blank_to_none)
]
Packaging = Annotated[
    Annotated[str, StringConstraints(max_length=100)] | None, BeforeValidator(blank_to_none)
]
ReleaseNotes = Annotated[
    Annotated[str, StringConstraints(max_length=4000)] | None, BeforeValidator(blank_to_none)
]
HoldingNotes = Annotated[
    Annotated[str, StringConstraints(max_length=2000)] | None, BeforeValidator(blank_to_none)
]


def _non_nullable_schema(schema: dict[str, Any], model: type[BaseModel]) -> None:
    """OpenAPI: show a merge-patch field that may be omitted but not nulled as non-nullable."""
    properties = schema.get("properties", {})
    for name in getattr(model, "non_nullable", ()):
        prop = properties.get(name)
        if not prop or "anyOf" not in prop:
            continue
        branches = [b for b in prop["anyOf"] if b.get("type") != "null"]
        if len(branches) == 1:
            rest = {k: v for k, v in prop.items() if k not in ("anyOf", "default")}
            properties[name] = {**branches[0], **rest}


class MergePatch(WriteModel):
    """JSON merge-patch body: absent = unchanged; ``null`` clears, except on ``non_nullable``
    fields, where it is ``422 null_not_allowed``."""

    model_config = ConfigDict(extra="forbid", json_schema_extra=_non_nullable_schema)
    non_nullable: ClassVar[frozenset[str]] = frozenset()

    @field_validator("*", mode="before")
    @classmethod
    def _reject_null(cls, value: Any, info: ValidationInfo) -> Any:
        if value is None and info.field_name in cls.non_nullable:
            raise PydanticCustomError("null_not_allowed", "This field cannot be cleared.")
        return value


def is_uuid(value: str) -> bool:
    return _UUID.fullmatch(value) is not None


StrictBool = Annotated[bool, Field(strict=True)]


# DB-002 text fields (domain-model §4.2-4.4). Required text is trimmed and non-empty.
CreatorName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
SeriesName = CreatorName
FormatDisplayName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)
]
LocationName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)
]
ProviderLabel = LocationName
RoleDetail = Annotated[
    Annotated[str, StringConstraints(max_length=100)] | None, BeforeValidator(blank_to_none)
]
SourceDetail = RoleDetail
CustomLabel = RoleDetail
SeriesLabel = Annotated[
    Annotated[str, StringConstraints(max_length=50)] | None, BeforeValidator(blank_to_none)
]
FormatDescription = EditionName
TechnicalNotes = Annotated[
    Annotated[str, StringConstraints(max_length=500)] | None, BeforeValidator(blank_to_none)
]
EpisodeSubset = TechnicalNotes
WebsiteUrl = TechnicalNotes
ContentNotes = Annotated[
    Annotated[str, StringConstraints(max_length=1000)] | None, BeforeValidator(blank_to_none)
]
CoverageNotes = ContentNotes
LocationNotes = ContentNotes
ProviderNotes = ContentNotes
SeriesDescription = Annotated[
    Annotated[str, StringConstraints(max_length=2000)] | None, BeforeValidator(blank_to_none)
]
