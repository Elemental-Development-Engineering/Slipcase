"""Reference resources: media formats, locations, digital providers, series groups and
``GET /reference-data`` (api-contract §8.17-§8.21; domain-model §4.2-4.3).

``media_formats`` and ``series_groups`` carry no ``revision`` (D5 lists neither), so their
writes take no precondition. Locations and providers are revisioned like Works.
"""

from __future__ import annotations

from typing import Annotated, ClassVar, Literal

from pydantic import BaseModel, Field, StringConstraints

from slipcase.domain.catalog import (
    Condition,
    ContentRole,
    CoverageStatus,
    CreatorRole,
    Cut,
    HoldingStatus,
    IdentifierSource,
    MetadataState,
    OwnershipKind,
    ProviderKind,
    SeriesKind,
    Symbology,
    WorkType,
)
from slipcase.domain.formats import CUSTOM_CODE_PATTERN, FormatKind
from slipcase.schemas.common import ActorRef, DryRunFields, Page, WarningModel, WriteModel
from slipcase.schemas.fields import (
    FormatDisplayName,
    LocationName,
    LocationNotes,
    MergePatch,
    OptUuid,
    ProviderLabel,
    ProviderNotes,
    Revision,
    WebsiteUrl,
)
from slipcase.schemas.identifiers import InputScheme, StoredScheme

__all__ = [
    "DigitalProviderCreate",
    "DigitalProviderPage",
    "DigitalProviderPatch",
    "DigitalProviderRef",
    "DigitalProviderResponse",
    "DigitalProviderView",
    "LocationCreate",
    "LocationDetail",
    "LocationPage",
    "LocationPatch",
    "LocationRef",
    "LocationResponse",
    "LocationView",
    "MediaFormatCreate",
    "MediaFormatPage",
    "MediaFormatPatch",
    "MediaFormatResponse",
    "MediaFormatView",
    "ReferenceData",
    "ReferenceDefaults",
    "ReferenceEnums",
    "ReferenceFormat",
    "ReferenceLocation",
    "ReferencePerson",
    "ReferenceProvider",
    "ReferenceWorkType",
    "SeriesGroupPage",
    "SeriesGroupView",
]

SortOrder = Annotated[int, Field(strict=True, ge=0, le=1_000_000)]
CustomCode = Annotated[str, StringConstraints(pattern=CUSTOM_CODE_PATTERN)]


# --------------------------------------------------------------------------- media formats


class MediaFormatView(BaseModel):
    code: str
    display_name: str
    kind: FormatKind
    built_in: bool
    sort_order: int
    #: Releases listing this format (any holding state).
    release_count: int


class MediaFormatPage(Page):
    items: list[MediaFormatView]


class MediaFormatCreate(WriteModel):
    """``POST /media-formats``: a custom format. Code and kind never change afterwards."""

    code: CustomCode
    display_name: FormatDisplayName
    kind: FormatKind
    sort_order: SortOrder = 1000


class MediaFormatPatch(MergePatch):
    """``PATCH /media-formats/{code}``: a custom format's name and order only (no revision)."""

    non_nullable: ClassVar[frozenset[str]] = frozenset({"display_name", "sort_order"})

    display_name: FormatDisplayName | None = None
    sort_order: SortOrder | None = None


class MediaFormatResponse(MediaFormatView, DryRunFields):
    warnings: list[WarningModel]


# --------------------------------------------------------------------------- locations


class LocationRef(BaseModel):
    id: str
    name: str


class LocationView(BaseModel):
    id: str
    name: str
    parent_id: str | None
    #: Names from the root down to this location, inclusive.
    path: list[str]
    #: 1 for a root location.
    depth: int
    sort_order: int
    notes: str | None
    revision: int
    created_at: str
    updated_at: str
    #: OWNED holdings placed directly here.
    holding_count: int
    #: OWNED holdings here or in any descendant.
    total_holding_count: int
    child_count: int
    ui_url: str


class LocationDetail(LocationView):
    """``GET /locations/{id}``: adds the ancestors (root first) and direct children."""

    ancestors: list[LocationRef]
    children: list[LocationRef]


class LocationPage(Page):
    items: list[LocationView]


class LocationCreate(WriteModel):
    name: LocationName
    parent_id: OptUuid = None
    sort_order: SortOrder = 0
    notes: LocationNotes = None


class LocationPatch(MergePatch):
    """``parent_id: null`` moves the location to the root."""

    non_nullable: ClassVar[frozenset[str]] = frozenset({"name", "sort_order"})

    name: LocationName | None = None
    parent_id: OptUuid = None
    sort_order: SortOrder | None = None
    notes: LocationNotes = None
    expected_revision: Revision | None = None


class LocationResponse(LocationDetail, DryRunFields):
    warnings: list[WarningModel]


# --------------------------------------------------------------------------- digital providers


class DigitalProviderRef(BaseModel):
    id: str
    label: str
    kind: ProviderKind


class DigitalProviderView(BaseModel):
    id: str
    label: str
    kind: ProviderKind
    website_url: str | None
    notes: str | None
    revision: int
    created_at: str
    updated_at: str
    #: OWNED holdings that name this provider.
    holding_count: int
    ui_url: str


class DigitalProviderPage(Page):
    items: list[DigitalProviderView]


class DigitalProviderCreate(WriteModel):
    label: ProviderLabel
    kind: ProviderKind
    website_url: WebsiteUrl = None
    notes: ProviderNotes = None


class DigitalProviderPatch(MergePatch):
    non_nullable: ClassVar[frozenset[str]] = frozenset({"label", "kind"})

    label: ProviderLabel | None = None
    kind: ProviderKind | None = None
    website_url: WebsiteUrl = None
    notes: ProviderNotes = None
    expected_revision: Revision | None = None


class DigitalProviderResponse(DigitalProviderView, DryRunFields):
    warnings: list[WarningModel]


# --------------------------------------------------------------------------- series groups


class SeriesGroupView(BaseModel):
    id: str
    name: str
    kind: SeriesKind
    description: str | None
    member_count: int


class SeriesGroupPage(Page):
    items: list[SeriesGroupView]


# --------------------------------------------------------------------------- reference data


class ReferenceWorkType(BaseModel):
    code: WorkType
    display_name: str
    activity_type: Literal["READ", "WATCH"]


class ReferenceFormat(BaseModel):
    code: str
    display_name: str
    kind: FormatKind
    built_in: bool
    sort_order: int


class ReferenceLocation(BaseModel):
    id: str
    name: str
    parent_id: str | None
    path: list[str]
    depth: int


class ReferenceProvider(BaseModel):
    id: str
    label: str
    kind: ProviderKind


class ReferencePerson(BaseModel):
    id: str
    display_name: str
    #: The caller's grant on this person (``None`` = no grant; names are still listed).
    permission: Literal["view", "edit"] | None
    #: True when the caller may record activity for this person (an ``edit`` grant).
    can_act_for: bool


class ReferenceDefaults(BaseModel):
    #: The agent token's ``default_person_id``, or the human's linked person; else null.
    person_id: str | None


class ReferenceEnums(BaseModel):
    """Closed vocabularies (domain-model §3), in documentation order."""

    metadata_states: list[MetadataState]
    content_roles: list[ContentRole]
    cuts: list[Cut]
    ownership_kinds: list[OwnershipKind]
    holding_statuses: list[HoldingStatus]
    conditions: list[Condition]
    creator_roles: list[CreatorRole]
    series_kinds: list[SeriesKind]
    coverage_statuses: list[CoverageStatus]
    format_kinds: list[FormatKind]
    provider_kinds: list[ProviderKind]
    identifier_input_schemes: list[InputScheme]
    identifier_schemes: list[StoredScheme]
    symbologies: list[Symbology]
    identifier_sources: list[IdentifierSource]


class ReferenceData(BaseModel):
    """``GET /reference-data``: everything a client needs to turn names into IDs."""

    generated_at: str
    actor: ActorRef
    #: Server-enforced effective scopes for the caller (token scopes intersected with sponsor role).
    effective_scopes: list[str]
    work_types: list[ReferenceWorkType]
    media_formats: list[ReferenceFormat]
    locations: list[ReferenceLocation]
    digital_providers: list[ReferenceProvider]
    people: list[ReferencePerson]
    defaults: ReferenceDefaults
    enums: ReferenceEnums
