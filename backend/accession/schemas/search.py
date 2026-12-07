"""``GET /api/v1/search`` query parameters (api-contract §8.23).

Use as ``query: Annotated[SearchQuery, Query()]`` (FastAPI query-parameter model). Comma lists
arrive as one string (``format=DVD,BLU_RAY``) and are split here; an unknown enum value gives
``422 invalid_<name>`` at ``["query", "<name>"]`` (the M1 codes for ``type``). Unknown query
parameters are rejected (``extra_forbidden``) so a misspelt filter cannot silently widen a
result. Rules that combine filters are in :meth:`SearchQuery.filter_errors`, which the route
raises as ``422 VALIDATION_FAILED``; format codes are checked against the registry by the
service (``unknown_format_code``).
"""

from __future__ import annotations

from typing import Annotated, Any, Final, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationInfo,
    WithJsonSchema,
    field_validator,
)
from pydantic_core import PydanticCustomError

from accession.domain.activity import ACTIVITY_STATES
from accession.domain.catalog import METADATA_STATES, OWNERSHIP_KINDS, WORK_TYPES
from accession.errors import FieldError
from accession.schemas.fields import Uuid

__all__ = ["MISSING_VALUES", "SEARCH_SORTS", "SearchQuery", "SearchSort"]

SearchSort = Literal["relevance", "title", "-title", "year", "-year", "-created_at", "-updated_at"]
SEARCH_SORTS: Final[tuple[str, ...]] = (
    "relevance",
    "title",
    "-title",
    "year",
    "-year",
    "-created_at",
    "-updated_at",
)
MISSING_VALUES: Final = frozenset({"identifiers", "formats", "images"})
_FORMAT_CODE_CHARS: Final = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")

_ALLOWED: Final[dict[str, frozenset[str] | None]] = {
    "type": WORK_TYPES,
    "metadata_state": METADATA_STATES,
    "ownership_kind": OWNERSHIP_KINDS,
    "missing": MISSING_VALUES,
    "format": None,  # format codes: shape here, registry membership in the service
    "owned_formats_only": None,
    "activity_state": ACTIVITY_STATES,
}


def _strict_query_bool(value: Any) -> Any:
    if value in ("true", True):
        return True
    if value in ("false", False):
        return False
    raise PydanticCustomError("invalid_boolean", "Use 'true' or 'false'.")


QueryBool = Annotated[bool, BeforeValidator(_strict_query_bool)]
#: ``original_year`` bounds. Query values arrive as strings, so this is not the strict body
#: ``Year`` (which would reject ``"2010"``); decimals and other text are still rejected.
QueryYear = Annotated[int, Field(ge=1, le=9999)]
CommaList = Annotated[
    list[str] | None, WithJsonSchema({"type": "string", "description": "Comma-separated list."})
]


class SearchQuery(BaseModel):
    """Search filters. Holding-scoped filters (``ownership_kind``, ``location_id``,
    ``digital_provider_id``) and ``owned`` consider only ``OWNED`` holdings, and all of them,
    with ``format``, must hold for the **same** Holding/Release."""

    model_config = ConfigDict(extra="forbid")

    q: Annotated[str | None, Field(max_length=200)] = None
    type: CommaList = None
    format: CommaList = None
    owned_formats_only: CommaList = None
    ownership_kind: CommaList = None
    location_id: Uuid | None = None
    digital_provider_id: Uuid | None = None
    owned: QueryBool | None = None
    metadata_state: CommaList = None
    missing: CommaList = None
    year_from: QueryYear | None = None
    year_to: QueryYear | None = None
    creator: Annotated[str | None, Field(max_length=200)] = None
    series_id: Uuid | None = None
    identifier: Annotated[str | None, Field(max_length=64)] = None
    #: M5: Works this person has activity on (``activity:read`` + a ``view`` grant).
    activity_person_id: Uuid | None = None
    #: M5: the person's **current** session state (INV-18); needs ``activity_person_id``.
    activity_state: CommaList = None
    sort: SearchSort | None = None
    limit: Annotated[int, Field(ge=1, le=200)] = 50
    offset: Annotated[int, Field(ge=0)] = 0

    @field_validator(*_ALLOWED, mode="before")
    @classmethod
    def _split(cls, value: Any, info: ValidationInfo) -> Any:
        if value is None:
            return None
        if isinstance(value, list):
            value = ",".join(str(v) for v in value)
        if not isinstance(value, str):
            raise PydanticCustomError(f"invalid_{info.field_name}", "Expected a comma list.")
        items = list(dict.fromkeys(v.strip() for v in value.split(",") if v.strip()))
        allowed = _ALLOWED[info.field_name or ""]
        for item in items:
            ok = item in allowed if allowed is not None else set(item) <= _FORMAT_CODE_CHARS
            if not ok:
                hint = f"; use one of {', '.join(sorted(allowed))}" if allowed else ""
                raise PydanticCustomError(
                    f"invalid_{info.field_name}",
                    "Unknown {name} {item}{hint}.",
                    {"name": info.field_name, "item": repr(item), "hint": hint},
                )
        return items or None

    @property
    def holding_filters(self) -> list[str]:
        """Names of the set holding-scoped filters."""
        return [
            name
            for name in ("ownership_kind", "location_id", "digital_provider_id")
            if getattr(self, name) is not None
        ]

    @property
    def effective_sort(self) -> SearchSort:
        """``relevance`` with a text query, else ``title`` (or the requested sort)."""
        if self.sort is not None:
            return self.sort
        return "relevance" if self.q and self.q.strip() else "title"

    def filter_errors(self) -> list[FieldError]:
        """Combinations that can never match or are not available (``422``)."""
        errors: list[FieldError] = []

        def conflict(name: str, message: str) -> None:
            errors.append(FieldError(("query", name), "conflicting_filters", message))

        if self.owned is False:
            for name in [*self.holding_filters, "owned_formats_only"]:
                if getattr(self, name) is not None:
                    conflict(name, f"{name} filters owned copies; not with owned=false.")
        if self.owned_formats_only is not None and self.format is not None:
            conflict("format", "Use either format or owned_formats_only.")
        if self.location_id is not None and self.digital_provider_id is not None:
            conflict("digital_provider_id", "A copy has a location or a provider, never both.")
        kinds = set(self.ownership_kind or ())
        if self.location_id is not None and kinds and "PHYSICAL" not in kinds:
            conflict("location_id", "Only PHYSICAL copies have a location.")
        if self.digital_provider_id is not None and kinds == {"PHYSICAL"}:
            conflict("digital_provider_id", "PHYSICAL copies have no digital provider.")
        if self.missing and "images" in self.missing:
            errors.append(
                FieldError(
                    ("query", "missing"),
                    "filter_not_available",
                    "missing=images arrives with images (M4).",
                )
            )
        if (
            self.year_from is not None
            and self.year_to is not None
            and self.year_from > self.year_to
        ):
            errors.append(
                FieldError(("query", "year_to"), "invalid_year_range", "year_to < year_from.")
            )
        if self.sort == "relevance" and not (self.q and self.q.strip()):
            errors.append(
                FieldError(("query", "sort"), "sort_requires_q", "sort=relevance needs q.")
            )
        if self.activity_state is not None and self.activity_person_id is None:
            errors.append(
                FieldError(
                    ("query", "activity_state"),
                    "activity_person_required",
                    "activity_state is a person's status; send activity_person_id too.",
                )
            )
        return errors
