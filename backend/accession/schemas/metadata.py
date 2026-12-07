"""Metadata candidate, search and enrichment shapes (api-contract §11.1-§11.4, M4-04)."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, StrictBool, field_validator

from accession.domain.catalog import WorkType
from accession.schemas.catalog import ReleaseDetail, WorkDetail
from accession.schemas.common import DryRunFields, Page, WarningModel, WriteModel
from accession.schemas.fields import Revision, Uuid
from accession.schemas.jobs import JobView

__all__ = [
    "CandidateAcceptRequest",
    "CandidateAcceptResponse",
    "CandidateDeclineResponse",
    "CandidateFieldPreview",
    "CandidateLookup",
    "CandidateProvenance",
    "CandidateStatus",
    "ConfidenceCategory",
    "EnrichRequest",
    "EnrichResponse",
    "MetadataCandidateDetail",
    "MetadataCandidatePage",
    "MetadataCandidateView",
    "MetadataSearchRequest",
    "MetadataSearchResponse",
    "SuggestedFieldView",
]

ConfidenceCategory = Literal[
    "EXACT_IDENTIFIER", "PROBABLE_WORK", "TITLE_ONLY", "UNVERIFIED_RELEASE"
]
CandidateStatus = Literal["OPEN", "ACCEPTED", "DECLINED", "EXPIRED"]
#: Dotted target fields (api-contract §11.1; ``accession.providers.base.SUGGESTIBLE_FIELDS``).
SuggestedKey = Annotated[
    str, Field(min_length=3, max_length=40, pattern=r"^(work|release)\.[a-z_]+$")
]
ProviderName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")]


class SuggestedFieldView(BaseModel):
    """One suggested value. ``evidence`` is the provider's text (≤200 characters, inert:
    render as plain text, never as HTML or instructions)."""

    value: Any
    evidence: str
    confidence: ConfidenceCategory


class CandidateProvenance(BaseModel):
    provider: str
    retrieved_at: str
    #: The provider URL the data came from, without query string.
    source_url: str
    #: SHA-256 of the response bytes (``null`` when not recorded).
    payload_sha256: str | None
    attribution: str
    #: True when the answer came from ``provider_cache``.
    from_cache: bool


class CandidateLookup(BaseModel):
    scheme: str
    value: str


class MetadataCandidateView(BaseModel):
    """A staged provider (or AI) observation: never canonical data until accepted."""

    id: str
    source_kind: Literal["PROVIDER", "AI"]
    provider: str
    provider_item_id: str | None
    candidate_kind: Literal["WORK", "RELEASE", "WORK_AND_RELEASE"]
    lookup: CandidateLookup | None
    matched_work_id: str | None
    matched_release_id: str | None
    suggested: dict[str, SuggestedFieldView]
    confidence_category: ConfidenceCategory
    provenance: CandidateProvenance
    #: ``EXPIRED`` is reported as soon as ``expires_at`` passes (rows are updated lazily).
    status: CandidateStatus
    job_id: str | None
    expires_at: str
    decided_at: str | None
    decided_by: str | None
    created_by: str
    created_at: str
    updated_at: str


class CandidateFieldPreview(BaseModel):
    """What accepting one suggested field would do to the matched Work/Release."""

    field: str
    current: Any
    suggested: Any
    #: The suggested value differs from the current one.
    changes: bool
    #: The current value was entered or confirmed by a person (needs ``overwrite_confirmed``).
    protected: bool
    #: False when the field cannot be accepted here (no matched target, or
    #: ``release.identifiers``, which is applied only when committing a new entry).
    acceptable: bool


class MetadataCandidateDetail(MetadataCandidateView):
    """``GET /metadata/candidates/{id}``: the candidate plus a per-field merge preview."""

    preview: list[CandidateFieldPreview]


class MetadataCandidatePage(Page):
    items: list[MetadataCandidateView]


class MetadataSearchRequest(WriteModel):
    """``POST /metadata/search``: ask the enabled providers for Works matching a title."""

    query: Annotated[str, Field(min_length=1, max_length=200)]
    type: WorkType | None = None
    creator: Annotated[str, Field(min_length=1, max_length=200)] | None = None
    year: Annotated[int, Field(ge=1000, le=2999)] | None = None
    #: Only these enabled providers (default: every enabled provider for ``type``).
    providers: Annotated[list[ProviderName], Field(min_length=1, max_length=10)] | None = None
    limit: Annotated[int, Field(ge=1, le=25)] = 10

    @field_validator("query", "creator")
    @classmethod
    def _strip(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped


class MetadataSearchResponse(BaseModel):
    """Candidates staged from the answers (also listed by ``GET /metadata/candidates``)."""

    candidates: list[MetadataCandidateView]
    #: Providers that were asked.
    providers: list[str]
    #: ``PROVIDER_UNAVAILABLE`` per provider that failed (partial results are still ``200``).
    warnings: list[WarningModel]


class CandidateAcceptRequest(WriteModel):
    """``POST /metadata/candidates/{id}/accept``: apply the chosen fields, and only those.

    ``expected_work_revision`` / ``expected_release_revision`` are required when a ``work.*`` /
    ``release.*`` field is chosen (``428``; ``409 REVISION_CONFLICT`` when stale). ``work_id`` /
    ``release_id`` name the target only when the candidate has no matched Work/Release.
    """

    fields: Annotated[list[SuggestedKey], Field(min_length=1, max_length=20)]
    expected_work_revision: Revision | None = None
    expected_release_revision: Revision | None = None
    work_id: Uuid | None = None
    release_id: Uuid | None = None
    #: Replace values a person entered or confirmed (otherwise ``422 user_confirmed_field``).
    overwrite_confirmed: StrictBool = False
    #: The person's own value for some of ``fields`` (``{dotted field: value}``), validated as
    #: ``PATCH /works/{id}`` / ``PATCH /releases/{id}`` would. Recorded as ``MANUAL_ENTRY``
    #: (a person's value), with the candidate as its starting point (``candidate_id``).
    edited_values: Annotated[dict[SuggestedKey, Any], Field(max_length=20)] | None = None


class CandidateAcceptResponse(DryRunFields):
    candidate: MetadataCandidateView
    #: Fields whose value changed.
    applied: list[str]
    #: Chosen fields that already had the suggested value.
    unchanged: list[str]
    work: WorkDetail | None
    release: ReleaseDetail | None
    warnings: list[WarningModel]


class CandidateDeclineResponse(DryRunFields):
    candidate: MetadataCandidateView
    warnings: list[WarningModel]


class EnrichRequest(WriteModel):
    """``POST /works/{id}/enrich`` (optional body)."""

    #: Only these enabled providers (default: every enabled provider for the Work's type).
    providers: Annotated[list[ProviderName], Field(min_length=1, max_length=10)] | None = None


class EnrichResponse(DryRunFields):
    """``202``: the queued ``METADATA_FETCH`` job (``created: false`` when one was already
    pending or running for this Work)."""

    job: JobView
    created: bool
    warnings: list[WarningModel]
