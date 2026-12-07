"""Catalog request and response shapes (api-contract §8.1, §8.5-§8.9, §8.11-§8.15).

Write models reject unknown fields (``WriteModel``). Text is trimmed; an optional text field that
is blank after trimming is stored as NULL. Field-level rules live here with stable error codes
(``invalid_date``, ``invalid_language_tag``, ``unknown_currency_code``); rules that need the
stored row (INV-04..06 and INV-11 on a PATCH, release date/year, content links, format codes)
are checked by the catalog commands with the pure rules in ``accession.domain``. PATCH bodies
follow JSON merge-patch: an absent field is unchanged, ``null`` clears a nullable field, ``null``
on a required field is a validation error, and an array replaces the whole set.

The M1 classes are extended in place to their M2 shape (api-contract §8.11 lists every change).
Until wave 2 wires a field into its command, setting it gives ``422 m2_field_not_yet_supported``
(``accession.services.catalog.commands.reject_unwired_m2_fields``).

Responses are built as plain dicts by ``accession.services.catalog.views`` (so the idempotency
store can replay them verbatim); the models below document them in OpenAPI and are used by the
contract tests to check every key.
"""

from __future__ import annotations

from typing import Annotated, ClassVar, Literal

from pydantic import BaseModel, Field, StringConstraints

from accession.domain.catalog import (
    Condition,
    ContentRole,
    CoverageStatus,
    CreatorRole,
    Cut,
    HoldingStatus,
    MetadataState,
    OwnershipKind,
    SeriesKind,
    WorkType,
)
from accession.domain.coverage import MAX_SEASON_NUMBER
from accession.domain.formats import MAX_RELEASE_FORMATS, FormatKind
from accession.domain.works import MAX_CREATORS, MAX_SERIES
from accession.schemas.activity import WorkActivityEntry
from accession.schemas.common import DryRunFields, Page, WarningModel, WriteModel
from accession.schemas.fields import (
    Amount,
    ContentNotes,
    CoverageNotes,
    CreatorName,
    CurrencyCode,
    DateText,
    Description,
    DisplayName,
    EditionName,
    EpisodeSubset,
    FormatDescription,
    HoldingNotes,
    LanguageTag,
    OptUuid,
    Packaging,
    Publisher,
    RegionCode,
    ReleaseNotes,
    Revision,
    RoleDetail,
    SeriesLabel,
    SeriesName,
    SortTitle,
    StrictBool,
    TechnicalNotes,
    Title,
    Uuid,
    Year,
)
from accession.schemas.fields import MergePatch as _MergePatch
from accession.schemas.identifiers import (
    IdentifierInput,
    IdentifierSummary,
    IdentifierView,
    InputScheme,
)
from accession.schemas.images import ImagesSummary
from accession.schemas.reference import DigitalProviderRef
from accession.schemas.refs import PersonRef, ReleaseRef, WorkRef

__all__ = [
    "MATCHED_ON",
    "MAX_CONTENTS",
    "MAX_IDENTIFIERS",
    "AdditionalExistingWork",
    "AdditionalNewWork",
    "AiFieldProvenance",
    "CatalogEntryCreated",
    "CatalogEntryRequest",
    "CatalogEntryResponse",
    "ClaimEvidence",
    "CreatorBrief",
    "CreatorInput",
    "CreatorView",
    "EntryHolding",
    "EntryRelease",
    "EntryWork",
    "EvidenceIdentifier",
    "ExistingReleaseRef",
    "ExistingWorkRef",
    "FieldProvenanceEntry",
    "FormatBrief",
    "HoldingBrief",
    "HoldingCreateRequest",
    "HoldingFields",
    "HoldingLocation",
    "HoldingPatch",
    "HoldingResponse",
    "HoldingSummary",
    "HoldingView",
    "MatchedOn",
    "NewReleaseInput",
    "NewWorkInput",
    "PersonRef",
    "ReleaseContentInput",
    "ReleaseContentView",
    "ReleaseCreateRequest",
    "ReleaseDetail",
    "ReleaseFields",
    "ReleaseFormatInput",
    "ReleaseFormatView",
    "ReleaseHoldingPage",
    "ReleasePatch",
    "ReleaseRef",
    "ReleaseResponse",
    "ReleaseSummary",
    "ReleaseSummaryPage",
    "SeasonCoverageInput",
    "SeasonCoverageView",
    "SeasonSummary",
    "SeasonSummaryEntry",
    "SeasonSummaryRelease",
    "SeriesMembershipInput",
    "SeriesMembershipView",
    "WorkCreateRequest",
    "WorkDetail",
    "WorkFields",
    "WorkPage",
    "WorkPatch",
    "WorkRef",
    "WorkResponse",
    "WorkSummary",
]

#: Bounds on M2 arrays (a request is a household edit, not a bulk import).
MAX_CONTENTS = 50
MAX_IDENTIFIERS = 20
MAX_EVIDENCE_IDENTIFIERS = 10
MAX_COVERAGE_ROWS = 200

MatchedOn = Literal["title", "creators", "series", "releases", "identifiers"]
MATCHED_ON: tuple[MatchedOn, ...] = ("title", "creators", "series", "releases", "identifiers")

FormatCode = Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9_]{0,39}$")]
Quantity = Annotated[int, Field(strict=True, ge=1, le=1000)]
SeasonNumber = Annotated[int, Field(strict=True, ge=0, le=MAX_SEASON_NUMBER)]
SortIndex = Annotated[float, Field(allow_inf_nan=False, ge=-1e9, le=1e9)]
EvidenceValue = Annotated[str, StringConstraints(min_length=1, max_length=64)]


# --------------------------------------------------------------------------- write: nested


class CreatorInput(WriteModel):
    """One ``creators[]`` item; array order is the credit order (``position`` 0..n-1)."""

    name: CreatorName
    role: CreatorRole
    role_detail: RoleDetail = None


class SeriesMembershipInput(WriteModel):
    """One ``series[]`` item: the group is found by ``{name, kind}`` (case-insensitive name)
    or created (warning ``SERIES_CREATED``)."""

    name: SeriesName
    kind: SeriesKind
    label: SeriesLabel = None
    sort_index: SortIndex | None = None


class ReleaseFormatInput(WriteModel):
    """One ``formats[]`` item; array order is the display order. ``quantity: null`` = unknown."""

    code: FormatCode
    quantity: Quantity | None = None
    description: FormatDescription = None
    technical_notes: TechnicalNotes = None


class SeasonCoverageInput(WriteModel):
    """One season of a TV Work in a Release (INV-11/INV-12: stored only as sent)."""

    season_number: SeasonNumber
    coverage_status: CoverageStatus
    verified: StrictBool = False
    episode_subset: EpisodeSubset = None
    notes: CoverageNotes = None


class EvidenceIdentifier(WriteModel):
    """A code the client scanned or read for this change (``EXACT_IDENTIFIER`` evidence)."""

    scheme: InputScheme | None = None
    value: EvidenceValue
    symbology: str | None = Field(default=None, max_length=32)


class ClaimEvidence(WriteModel):
    """``evidence`` on a holding add: only a code that matches an identifier already stored on
    the target Release counts (catalog_review); an agent's own claim is never evidence."""

    identifiers: Annotated[list[EvidenceIdentifier], Field(max_length=MAX_EVIDENCE_IDENTIFIERS)]


Creators = Annotated[list[CreatorInput], Field(max_length=MAX_CREATORS)]
SeriesList = Annotated[list[SeriesMembershipInput], Field(max_length=MAX_SERIES)]
Identifiers = Annotated[list[IdentifierInput], Field(max_length=MAX_IDENTIFIERS)]
Formats = Annotated[list[ReleaseFormatInput], Field(max_length=MAX_RELEASE_FORMATS)]
Coverage = Annotated[list[SeasonCoverageInput], Field(max_length=MAX_COVERAGE_ROWS)]


# --------------------------------------------------------------------------- write: works


class WorkFields(WriteModel):
    """The fields of a new Work (shared by ``work.new``, ``additional_works[]`` and
    ``POST /works``). ``metadata_state`` defaults to ``PROVISIONAL``.

    M2: ``creators``, ``series`` and ``identifiers`` (Work-owned schemes or ``CUSTOM``).
    """

    type: WorkType
    title: Title
    sort_title: SortTitle = None
    description: Description = None
    original_year: Year | None = None
    primary_language: LanguageTag = None
    metadata_state: MetadataState = "PROVISIONAL"
    creators: Creators = Field(default_factory=list)
    series: SeriesList = Field(default_factory=list)
    identifiers: Identifiers = Field(default_factory=list)


class WorkCreateRequest(WorkFields):
    """``POST /api/v1/works`` (M2): a Work with no Releases (INV-02)."""


class NewWorkInput(WorkFields):
    """``work: {mode: "new", ...}``."""

    mode: Literal["new"]


class ExistingWorkRef(WriteModel):
    mode: Literal["existing"]
    work_id: Uuid


class WorkPatch(_MergePatch):
    """Merge-patch of a Work (api-contract §8.6, §8.12). ``expected_revision`` may replace
    ``If-Match``. ``creators``/``series`` replace the whole set (``[]`` clears; ``null`` is
    ``422 null_not_allowed``). Identifiers change only through their own routes."""

    non_nullable: ClassVar[frozenset[str]] = frozenset(
        {"type", "title", "metadata_state", "creators", "series"}
    )

    type: WorkType | None = None
    title: Title | None = None
    sort_title: SortTitle = None
    description: Description = None
    original_year: Year | None = None
    primary_language: LanguageTag = None
    metadata_state: MetadataState | None = None
    creators: Creators | None = None
    series: SeriesList | None = None
    expected_revision: Revision | None = None


# --------------------------------------------------------------------------- write: releases


class ReleaseFields(WriteModel):
    """A Release's scalar fields."""

    display_name: DisplayName = None
    edition_name: EditionName = None
    publisher_or_studio: Publisher = None
    release_year: Year | None = None
    release_date: DateText = None
    region_code: RegionCode = None
    language: LanguageTag = None
    packaging: Packaging = None
    cut: Cut | None = None
    metadata_state: MetadataState = "PROVISIONAL"
    notes: ReleaseNotes = None


class ReleaseContentInput(WriteModel):
    """One ``contents[]`` item of ``POST /releases`` or a Release PATCH; array order is the
    ``sequence`` (1..n). ``all_seasons_known``/``season_coverage`` apply only to TV Works; in a
    PATCH, omitting them keeps the stored values of a Work already in the Release."""

    work_id: Uuid
    content_role: ContentRole = "MAIN"
    notes: ContentNotes = None
    all_seasons_known: StrictBool | None = None
    season_coverage: Coverage | None = None


class _EntryContentFields(WriteModel):
    """Content-row fields carried by a catalog entry's Works."""

    content_role: ContentRole = "MAIN"
    content_notes: ContentNotes = None
    all_seasons_known: StrictBool | None = None
    season_coverage: Coverage = Field(default_factory=list)


class AdditionalNewWork(_EntryContentFields, NewWorkInput):
    """``additional_works[]``: a new Work placed in the new Release."""


class AdditionalExistingWork(_EntryContentFields, ExistingWorkRef):
    """``additional_works[]``: an existing Work placed in the new Release."""


AdditionalWork = Annotated[AdditionalNewWork | AdditionalExistingWork, Field(discriminator="mode")]
AdditionalWorks = Annotated[list[AdditionalWork], Field(max_length=MAX_CONTENTS - 1)]


class NewReleaseInput(ReleaseFields):
    """``release: {mode: "new", ...}``. The entry's Work is ``release_contents`` seq 1 (with
    ``content_role``, ``content_notes``, ``all_seasons_known``, ``season_coverage``);
    ``additional_works`` follow as seq 2..n in array order (M2)."""

    mode: Literal["new"]
    content_role: ContentRole = "MAIN"
    content_notes: ContentNotes = None
    all_seasons_known: StrictBool | None = None
    season_coverage: Coverage = Field(default_factory=list)
    formats: Formats = Field(default_factory=list)
    identifiers: Identifiers = Field(default_factory=list)
    additional_works: AdditionalWorks = Field(default_factory=list)


class ExistingReleaseRef(WriteModel):
    mode: Literal["existing"]
    release_id: Uuid


class ReleaseCreateRequest(ReleaseFields):
    """``POST /api/v1/releases`` (M2): a Release of existing Works."""

    contents: Annotated[list[ReleaseContentInput], Field(min_length=1, max_length=MAX_CONTENTS)]
    formats: Formats = Field(default_factory=list)
    identifiers: Identifiers = Field(default_factory=list)
    acknowledge_duplicates: StrictBool = False


class ReleasePatch(_MergePatch):
    """Merge-patch of a Release (api-contract §8.7, §8.13). ``contents``/``formats`` replace the
    whole set and re-check INV-01, 05, 08, 11."""

    non_nullable: ClassVar[frozenset[str]] = frozenset({"metadata_state", "contents", "formats"})

    display_name: DisplayName = None
    edition_name: EditionName = None
    publisher_or_studio: Publisher = None
    release_year: Year | None = None
    release_date: DateText = None
    region_code: RegionCode = None
    language: LanguageTag = None
    packaging: Packaging = None
    cut: Cut | None = None
    metadata_state: MetadataState | None = None
    notes: ReleaseNotes = None
    contents: (
        Annotated[list[ReleaseContentInput], Field(min_length=1, max_length=MAX_CONTENTS)] | None
    ) = None
    formats: Formats | None = None
    expected_revision: Revision | None = None


# --------------------------------------------------------------------------- write: holdings


class HoldingFields(WriteModel):
    """A new Holding (``holding`` of a catalog entry). ``status`` defaults to ``OWNED``.

    M2: ``location_id`` (PHYSICAL only) and ``digital_provider_id`` (OWNED_FILE /
    STOREFRONT_ENTITLEMENT only), INV-04; the kind must fit the Release's formats, INV-05.
    """

    ownership_kind: OwnershipKind
    status: HoldingStatus = "OWNED"
    owner_person_id: OptUuid = None
    location_id: OptUuid = None
    digital_provider_id: OptUuid = None
    condition: Condition | None = None
    acquired_on: DateText = None
    purchase_amount_minor: Amount | None = None
    currency_code: CurrencyCode = None
    notes: HoldingNotes = None


class HoldingCreateRequest(HoldingFields):
    """``POST /api/v1/holdings``."""

    release_id: Uuid
    evidence: ClaimEvidence | None = None


class HoldingPatch(_MergePatch):
    """Merge-patch of a Holding (api-contract §8.8, §8.14).

    M2: ``location_id``/``digital_provider_id``, and ``ownership_kind`` may change whenever the
    resulting row satisfies INV-04/05/06 (send the matching place change in the same PATCH).
    """

    non_nullable: ClassVar[frozenset[str]] = frozenset({"status", "release_id", "ownership_kind"})

    status: HoldingStatus | None = None
    condition: Condition | None = None
    owner_person_id: OptUuid = None
    location_id: OptUuid = None
    digital_provider_id: OptUuid = None
    acquired_on: DateText = None
    purchase_amount_minor: Amount | None = None
    currency_code: CurrencyCode = None
    notes: HoldingNotes = None
    release_id: Uuid | None = None
    ownership_kind: OwnershipKind | None = None
    expected_revision: Revision | None = None


# --------------------------------------------------------------------------- write: composite


class CatalogEntryRequest(WriteModel):
    """``POST /api/v1/catalog-entries`` (D20). See the validity matrix in api-contract §8.5."""

    work: Annotated[NewWorkInput | ExistingWorkRef, Field(discriminator="mode")] | None = None
    release: Annotated[NewReleaseInput | ExistingReleaseRef, Field(discriminator="mode")]
    holding: HoldingFields | None = None
    #: Resend after ``409 POSSIBLE_DUPLICATE`` to create the Release anyway (M2).
    acknowledge_duplicates: StrictBool = False
    #: Codes the client read for this entry (M2; ``EXACT_IDENTIFIER`` evidence).
    evidence: ClaimEvidence | None = None
    #: M4: an OPEN metadata candidate this entry is built from (api-contract §11.3). Only
    #: ``confirmed_fields`` are taken from it; it is marked ``ACCEPTED`` by the commit.
    candidate_id: Uuid | None = None
    #: M4: dotted fields of the candidate the person confirmed (``work.title``,
    #: ``release.identifiers`` …). Each fills the field when it is absent and must equal it when
    #: sent. Requires ``candidate_id``.
    confirmed_fields: (
        Annotated[
            list[Annotated[str, Field(pattern=r"^(work|release)\.[a-z_]+$")]],
            Field(max_length=20),
        ]
        | None
    ) = None
    #: M7: keep the photo of this AI analysis (one the caller sent with ``POST /ai/analyses``,
    #: §14.1 I19) as the new Release's primary image, in the same transaction. Persons with
    #: ``images:write`` only; needs a new Release.
    attach_analysis_image: Uuid | None = None


# --------------------------------------------------------------------------- read: small refs


class CreatorBrief(BaseModel):
    name: str
    role: CreatorRole


class CreatorView(CreatorBrief):
    role_detail: str | None


class SeriesMembershipView(BaseModel):
    series_group_id: str
    name: str
    kind: SeriesKind
    label: str | None
    sort_index: float | None


class FormatBrief(BaseModel):
    code: str
    display_name: str
    kind: FormatKind
    quantity: int | None


class ReleaseFormatView(FormatBrief):
    description: str | None
    technical_notes: str | None


class SeasonCoverageView(BaseModel):
    season_number: int
    coverage_status: CoverageStatus
    verified: bool
    episode_subset: str | None
    notes: str | None


class HoldingLocation(BaseModel):
    id: str
    name: str
    #: Names from the root down to this location, inclusive.
    path: list[str]


# --------------------------------------------------------------------------- read: works


class WorkSummary(BaseModel):
    id: str
    type: WorkType
    title: str
    sort_title: str | None
    original_year: int | None
    metadata_state: MetadataState
    revision: int
    release_count: int
    owned_holding_count: int
    creators: list[CreatorBrief]
    #: Format codes of Releases with an OWNED holding (registry sort order).
    owned_formats: list[str]
    #: Search document columns the query matched (``[]`` outside a text search).
    matched_on: list[MatchedOn]
    ui_url: str


class WorkPage(Page):
    items: list[WorkSummary]


class ReleaseSummary(BaseModel):
    id: str
    label: str
    display_name: str | None
    edition_name: str | None
    release_year: int | None
    metadata_state: MetadataState
    owned_holding_count: int
    revision: int
    formats: list[FormatBrief]
    identifiers: list[IdentifierSummary]
    coverage_label: str | None
    ui_url: str


class ReleaseSummaryPage(Page):
    """``GET /works/{id}/releases``."""

    items: list[ReleaseSummary]


class HoldingBrief(BaseModel):
    id: str
    ownership_kind: OwnershipKind
    status: HoldingStatus
    condition: Condition | None
    owner_person: PersonRef | None
    location: HoldingLocation | None
    digital_provider: DigitalProviderRef | None
    revision: int
    ui_url: str


class HoldingSummary(HoldingBrief):
    """A Holding inside Work detail: which Release it is a copy of."""

    release: ReleaseRef


class SeasonSummaryRelease(BaseModel):
    release_id: str
    coverage_status: CoverageStatus
    verified: bool
    episode_subset: str | None


class SeasonSummaryEntry(BaseModel):
    season_number: int
    label: str
    best_status: CoverageStatus
    verified: bool
    releases: list[SeasonSummaryRelease]


class SeasonSummary(BaseModel):
    """TV only: seasons represented across the Work's owned Releases (never "complete series")."""

    seasons: list[SeasonSummaryEntry]
    owned_release_count: int
    releases_not_fully_listed: list[str]
    label: str


class AiFieldProvenance(BaseModel):
    """``field_provenance.<field>.ai``: the model and contract behind a value accepted from an
    AI candidate (M7; api-contract §14)."""

    model: str
    endpoint_host: str
    prompt_version: str
    schema_version: str
    #: The ``AI_CANDIDATE`` job (analysis) that produced the candidate.
    analysis_id: str | None


class FieldProvenanceEntry(BaseModel):
    """Where one field's value came from (``field_provenance``, M4; ADR-0005 §3). A field with
    no entry was entered by a person (treated as user-confirmed)."""

    source: Literal["MANUAL_ENTRY", "PROVIDER", "AI_INFERRED"]
    evidence: str | None
    confidence: str | None
    at: str
    accepted_by: str
    user_confirmed: bool
    candidate_id: str | None
    provider: str | None
    #: Set only for ``AI_INFERRED`` values (M7); ``null`` otherwise.
    ai: AiFieldProvenance | None = None


class WorkDetail(BaseModel):
    id: str
    type: WorkType
    title: str
    sort_title: str | None
    description: str | None
    original_year: int | None
    primary_language: str | None
    metadata_state: MetadataState
    revision: int
    created_at: str
    updated_at: str
    created_by: str
    modified_by: str
    creators: list[CreatorView]
    series: list[SeriesMembershipView]
    identifiers: list[IdentifierView]
    releases: list[ReleaseSummary]
    #: Every Holding of every Release of this Work (all statuses), so a client needs no
    #: per-Release request to show copies.
    holdings: list[HoldingSummary]
    owned_holding_count: int
    owned_formats: list[str]
    season_summary: SeasonSummary | None
    #: M4: per-field provenance (``{}`` when nothing is recorded).
    field_provenance: dict[str, FieldProvenanceEntry]
    #: M4: the Work's own images (api-contract §11.6).
    images: ImagesSummary
    #: M5: one entry per person the caller may view who has a session on this Work; ``null``
    #: without ``activity:read`` and in write responses (api-contract §12.1 A15).
    activity: list[WorkActivityEntry] | None
    ui_url: str


class WorkResponse(WorkDetail, DryRunFields):
    """``POST /works`` (201) and ``PATCH /works/{id}`` (200): the Work plus ``warnings``."""

    warnings: list[WarningModel]


# --------------------------------------------------------------------------- read: releases


class ReleaseContentView(BaseModel):
    work: WorkRef
    sequence: int
    content_role: ContentRole
    notes: str | None
    #: TV Works only (``null`` otherwise).
    all_seasons_known: bool | None
    season_coverage: list[SeasonCoverageView]
    #: TV Works only: the rendered coverage (domain-model §8.5).
    coverage_label: str | None


class ReleaseDetail(BaseModel):
    id: str
    label: str
    display_name: str | None
    edition_name: str | None
    publisher_or_studio: str | None
    release_year: int | None
    release_date: str | None
    region_code: str | None
    language: str | None
    packaging: str | None
    cut: Cut | None
    metadata_state: MetadataState
    notes: str | None
    formats: list[ReleaseFormatView]
    identifiers: list[IdentifierView]
    contents: list[ReleaseContentView]
    coverage_label: str | None
    holdings: list[HoldingBrief]
    revision: int
    created_at: str
    updated_at: str
    created_by: str
    modified_by: str
    #: M4: per-field provenance (``{}`` when nothing is recorded).
    field_provenance: dict[str, FieldProvenanceEntry]
    #: M4: the Release's own images (api-contract §11.6).
    images: ImagesSummary
    ui_url: str


class ReleaseResponse(ReleaseDetail, DryRunFields):
    """``POST /releases`` (201) and ``PATCH /releases/{id}`` (200)."""

    warnings: list[WarningModel]


# --------------------------------------------------------------------------- read: holdings


class HoldingView(BaseModel):
    id: str
    release: ReleaseRef
    works: list[WorkRef]
    ownership_kind: OwnershipKind
    status: HoldingStatus
    owner_person: PersonRef | None
    location: HoldingLocation | None
    digital_provider: DigitalProviderRef | None
    condition: Condition | None
    acquired_on: str | None
    purchase_amount_minor: int | None
    currency_code: str | None
    notes: str | None
    revision: int
    created_at: str
    updated_at: str
    created_by: str
    modified_by: str
    #: M4: the Holding's own images (condition photos etc.; api-contract §11.6).
    images: ImagesSummary
    ui_url: str


class HoldingResponse(HoldingView, DryRunFields):
    """``POST /holdings`` (201) and ``PATCH /holdings/{id}`` (200) response."""

    warnings: list[WarningModel]


class ReleaseHoldingPage(Page):
    """``GET /releases/{id}/holdings``."""

    items: list[HoldingView]


# --------------------------------------------------------------------------- read: entries


class EntryWork(BaseModel):
    id: str
    type: WorkType
    title: str
    metadata_state: MetadataState
    revision: int
    ui_url: str


class EntryRelease(BaseModel):
    id: str
    label: str
    metadata_state: MetadataState
    revision: int
    ui_url: str


class EntryHolding(BaseModel):
    id: str
    ownership_kind: OwnershipKind
    status: HoldingStatus
    revision: int
    ui_url: str


class CatalogEntryCreated(BaseModel):
    work: bool
    release: bool
    holding: bool
    #: One flag per ``additional_works[]`` item (true = created, false = existing).
    additional_works: list[bool]


class CatalogEntryResponse(DryRunFields):
    """``201`` body of ``POST /catalog-entries``.

    ``work`` is the Work named or created by the entry; when ``work`` was omitted it is the
    Release's first content Work (lowest ``sequence``). ``holding`` is null when none was added.
    ``additional_works`` mirrors the request's ``additional_works[]`` (``[]`` otherwise).
    """

    work: EntryWork | None
    additional_works: list[EntryWork]
    release: EntryRelease
    holding: EntryHolding | None
    created: CatalogEntryCreated
    #: M7: the image the ``attach_analysis_image`` photo became (``null`` otherwise).
    attached_image_id: str | None
    warnings: list[WarningModel]
