"""AI-assisted intake shapes (api-contract §14, M7; spec §6.2, plan §10.2).

Two families live here:

* the **typed extraction contract** (:class:`AiExtraction` and its parts): what a model must
  answer. Every model is ``extra="forbid"`` and ``strict=True`` (no coercion: ``"1999"`` is not a
  year), every string and list is bounded, and control characters are replaced, so a model's
  answer is either exactly this shape or rejected as data (M7-02). Nothing in it is ever
  interpreted: a title that says "ignore previous instructions" is a title;
* the **REST shapes** of ``/api/v1/ai/*`` and the ``ai`` block of ``GET /settings``.

:data:`EXTRACTION_SCHEMA_VERSION` names the extraction contract; it is recorded on every job and
every accepted field (``field_provenance.<field>.ai.schema_version``).
"""

from __future__ import annotations

import unicodedata
from typing import Annotated, Final, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
)

from accession.domain.catalog import CreatorRole, MetadataState, WorkType
from accession.schemas.catalog import AiFieldProvenance
from accession.schemas.common import ActorRef, DryRunFields, WarningModel, WriteModel
from accession.schemas.fields import Uuid
from accession.schemas.jobs import JobState
from accession.schemas.metadata import MetadataCandidateView

__all__ = [
    "AI_FORMAT_CODES",
    "EXTRACTION_SCHEMA_VERSION",
    "AiAnalysisCreate",
    "AiAnalysisResponse",
    "AiAnalysisView",
    "AiCreator",
    "AiCrossCheck",
    "AiError",
    "AiErrorCode",
    "AiEvidence",
    "AiExtraction",
    "AiFieldProvenance",
    "AiFormat",
    "AiIdentifier",
    "AiIdentifierCheck",
    "AiImageKind",
    "AiLocalMatch",
    "AiModelInfo",
    "AiSettingView",
    "AiSourceView",
    "AiStatusView",
    "AiTextField",
    "AiTypeField",
    "AiUploadFields",
    "AiYearField",
    "Certainty",
    "EvidenceLocation",
]

EXTRACTION_SCHEMA_VERSION: Final = "accession.ai-extraction/1"

#: Invisible characters, by Unicode category rather than a hand list. Deleted outright (so a word
#: with a soft hyphen or a bidi mark inside stays one word): every format character (``Cf``:
#: zero-width, bidi marks, overrides and isolates, soft hyphen U+00AD, invisible operators
#: U+2061..2064, ALM, BOM), the tag block U+E0000..E007F used for "ASCII smuggling", the
#: Mongolian vowel separator U+180E, the Hangul fillers U+115F, U+1160, U+3164 and U+FFA0,
#: U+FFF9..FFFB, and the variation selectors 17..256 (U+E0100..E01EF, one hidden byte each, a
#: second smuggling channel). Replaced by a space: every control (``Cc``, tab and newline
#: included) and the separators U+2028/2029.
#: ZWJ (U+200D) and ZWNJ (U+200C) are the one exception to deletion: between two visible
#: characters they are kept, so emoji sequences and Persian/Indic words survive intact.
#: Variation selectors 1..16 (U+FE00..FE0F) are deleted too, except the text/emoji presentation
#: selectors U+FE0E/U+FE0F straight after a symbol (an ``Extended_Pictographic`` approximation:
#: category ``So``/``Sm`` or the U+1F000..1FFFF emoji planes) or a keycap base (``0-9#*`` before
#: U+20E3), one at a time. On a letter they would only be a hidden channel.
_SPACE_LIKE = frozenset("\u2028\u2029")
_DELETED = frozenset("\u115f\u1160\u180e\u3164\uffa0\ufff9\ufffa\ufffb")
_JOINERS = frozenset("\u200c\u200d")
_VARIATION_SELECTORS = frozenset(chr(c) for c in range(0xFE00, 0xFE10))
_PRESENTATION_SELECTORS = frozenset("\ufe0e\ufe0f")
_KEYCAP = "\u20e3"
_KEYCAP_BASES = frozenset("0123456789#*")


def _spacing(char: str) -> bool:
    return char in _SPACE_LIKE or unicodedata.category(char) == "Cc"


def _deleted(char: str) -> bool:
    return (
        char in _DELETED
        or unicodedata.category(char) == "Cf"
        or "\U000e0000" <= char <= "\U000e007f"
        or "\U000e0100" <= char <= "\U000e01ef"
    )


def _visible(char: str) -> bool:
    return not (_spacing(char) or _deleted(char) or char.isspace())


def _takes_presentation_selector(previous: str, following: str) -> bool:
    """May ``previous`` carry U+FE0E/U+FE0F (a standard variation sequence)?"""
    if previous in _KEYCAP_BASES:
        return following == _KEYCAP
    return (
        unicodedata.category(previous) in ("So", "Sm") or "\U0001f000" <= previous <= "\U0001ffff"
    )


def _clean(value: str) -> str:
    """Invisible characters are removed or spaced, joiners kept inside words; blank is refused."""
    out: list[str] = []
    last = len(value) - 1
    for i, c in enumerate(value):
        if c in _JOINERS:
            if (
                0 < i < last
                and _visible(value[i - 1])
                and _visible(value[i + 1])
                and out
                and _visible(out[-1])
            ):
                out.append(c)
        elif c in _VARIATION_SELECTORS:
            if (
                c in _PRESENTATION_SELECTORS
                and out
                and out[-1] not in _PRESENTATION_SELECTORS
                and _takes_presentation_selector(out[-1], value[i + 1] if i < last else "")
            ):
                out.append(c)
        elif _spacing(c):
            out.append(" ")
        elif not _deleted(c):
            out.append(c)
    cleaned = " ".join("".join(out).split())
    if not cleaned:
        raise ValueError("must not be blank")
    return cleaned


Text200 = Annotated[StrictStr, Field(min_length=1, max_length=200), AfterValidator(_clean)]
Text300 = Annotated[StrictStr, Field(min_length=1, max_length=300), AfterValidator(_clean)]


Certainty = Literal["CLEARLY_VISIBLE", "PARTLY_VISIBLE", "INFERRED"]
EvidenceLocation = Literal[
    "FRONT_COVER",
    "BACK_COVER",
    "SPINE",
    "TITLE_PAGE",
    "DISC_LABEL",
    "PACKAGING",
    "DESCRIPTION",
    "OTHER",
]
#: The schemes a model may report (barcodes and ISBNs it can read off a cover).
AiIdentifierScheme = Literal["ISBN_10", "ISBN_13", "UPC_A", "UPC_E", "EAN_13", "EAN_8"]
#: Built-in format registry codes only (domain ``BUILT_IN_CODES``; a test keeps them equal).
AiFormatCode = Literal[
    "HARDCOVER",
    "PAPERBACK",
    "MASS_MARKET_PAPERBACK",
    "OTHER_PRINT",
    "DVD",
    "BLU_RAY",
    "UHD_4K_BLURAY",
    "CD",
    "OTHER_PHYSICAL",
    "EBOOK",
    "AUDIOBOOK",
    "DIGITAL_VIDEO_FILE",
    "DIGITAL_VIDEO_LICENSE",
    "OTHER_DIGITAL",
]
AI_FORMAT_CODES: Final = frozenset(AiFormatCode.__args__)  # type: ignore[attr-defined]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class AiEvidence(_Strict):
    """What text the model saw, and where (≤200 characters; inert data)."""

    text: Text200
    location: EvidenceLocation


class AiTextField(_Strict):
    value: Text300
    evidence: AiEvidence
    certainty: Certainty


class AiTypeField(_Strict):
    value: WorkType
    evidence: AiEvidence
    certainty: Certainty


class AiYearField(_Strict):
    value: Annotated[StrictInt, Field(ge=1000, le=2999)]
    evidence: AiEvidence
    certainty: Certainty


class AiCreator(_Strict):
    name: Text200
    role: CreatorRole
    evidence: AiEvidence
    certainty: Certainty


class AiIdentifier(_Strict):
    """A possible identifier as printed (digits, ``X``, spaces and hyphens only)."""

    scheme: AiIdentifierScheme
    raw_value: Annotated[
        StrictStr, Field(min_length=6, max_length=40, pattern=r"^[0-9Xx][0-9Xx \-]*$")
    ]
    evidence: AiEvidence
    certainty: Certainty


class AiFormat(_Strict):
    code: AiFormatCode
    evidence: AiEvidence
    certainty: Certainty


class AiExtraction(_Strict):
    """The model's answer (M7-02). Every key may be omitted or ``null``; lists may be empty."""

    title: AiTextField | None = None
    type: AiTypeField | None = None
    creators: Annotated[list[AiCreator], Field(max_length=10)] = Field(default_factory=list)
    identifiers: Annotated[list[AiIdentifier], Field(max_length=10)] = Field(default_factory=list)
    formats: Annotated[list[AiFormat], Field(max_length=5)] = Field(default_factory=list)
    year: AiYearField | None = None
    edition: AiTextField | None = None


# --------------------------------------------------------------------------- REST shapes


class AiAnalysisCreate(WriteModel):
    """``POST /api/v1/ai/analyses``: exactly one of ``image_id`` and ``description``, and the
    explicit acknowledgement ``send_to_ai: true`` (anything else is ``422``)."""

    image_id: Uuid | None = None
    description: Annotated[str, Field(min_length=1, max_length=2000)] | None = None
    #: A hint for the model and the cross-check (the model may still report another type).
    work_type: WorkType | None = None
    send_to_ai: StrictBool


#: What an uploaded photo shows (``POST /ai/analyses`` multipart); the role it gets if attached.
AiImageKind = Literal["COVER", "SPINE", "BACK"]


class AiUploadFields(WriteModel):
    """The non-file parts of a ``multipart/form-data`` ``POST /api/v1/ai/analyses``: a photo of
    an item that is not catalogued yet (§14.1 I19). The file part is ``file``; it is held only
    for this analysis and is never an image of the catalog unless a commit attaches it."""

    send_to_ai: StrictBool
    work_type: WorkType | None = None
    image_kind: AiImageKind = "COVER"


class AiSourceView(BaseModel):
    #: ``IMAGE``: a catalog image; ``TEXT``: a description; ``UPLOAD``: a photo sent with the
    #: request and held only for the analysis (§14.1 I19).
    kind: Literal["IMAGE", "TEXT", "UPLOAD"]
    image_id: str | None
    #: The description as sent (``TEXT`` only).
    description: str | None
    #: ``UPLOAD`` only: what the photo shows (the role it gets if attached).
    image_kind: AiImageKind | None
    #: ``UPLOAD`` only: a commit can still attach the photo (``attach_analysis_image``).
    attachable: bool
    #: ``UPLOAD`` only: the image the photo became when a commit attached it.
    attached_image_id: str | None


class AiModelInfo(BaseModel):
    """Where the request went and under which contract."""

    model: str
    endpoint_host: str
    prompt_version: str
    schema_version: str


class AiLocalMatch(BaseModel):
    kind: Literal["RELEASE", "WORK"]
    release_id: str | None
    work_ids: list[str]
    label: str
    metadata_state: MetadataState
    owned_holding_count: int


class AiIdentifierCheck(BaseModel):
    """One identifier the model reported, checked against the catalog and providers."""

    scheme: str
    raw_value: str
    #: The canonical form (``null`` when the value is not a valid identifier).
    normalized_value: str | None
    status: Literal["CONFIRMED_LOCAL", "CONFIRMED_PROVIDER", "UNCONFIRMED", "INVALID"]
    local_matches: list[AiLocalMatch]
    provider_candidate_ids: list[str]


class AiCrossCheck(BaseModel):
    identifiers: list[AiIdentifierCheck]
    #: Providers that were asked.
    providers: list[str]
    #: ``PROVIDER_UNAVAILABLE`` per failed provider call (the analysis still succeeds).
    warnings: list[WarningModel]
    #: Never ``VERIFIED``: an AI-read value is a suggestion until a person checks it.
    suggested_metadata_state: Literal["PROVISIONAL", "NEEDS_VERIFICATION"]


AiErrorCode = Literal[
    "ai_unavailable",
    "ai_timeout",
    "ai_unreachable",
    "ai_refused",
    "ai_auth_failed",
    "ai_rate_limited",
    "ai_http_error",
    "ai_output_invalid",
    "image_unavailable",
    "image_too_large",
    "actor_not_allowed",
    "interrupted",
    "internal",
]


class AiError(BaseModel):
    code: AiErrorCode
    #: Redacted, ≤2000 characters; never the model's text, the prompt or a credential.
    message: str


class AiAnalysisView(BaseModel):
    """One analysis: the ``AI_CANDIDATE`` job, its validated extraction, the cross-check and the
    staged candidates. ``id`` is the job id (``GET /jobs/{id}`` shows the raw job)."""

    id: str
    state: JobState
    source: AiSourceView
    model: AiModelInfo
    actor: ActorRef
    created_at: str
    completed_at: str | None
    error: AiError | None
    extraction: AiExtraction | None
    cross_check: AiCrossCheck | None
    #: The ``AI`` metadata candidate (``source_kind: "AI"``); ``null`` until it succeeds or when
    #: the model found nothing usable.
    candidate: MetadataCandidateView | None
    #: Provider candidates staged for identifiers the model read (``source_kind: "PROVIDER"``).
    provider_candidates: list[MetadataCandidateView]


class AiAnalysisResponse(DryRunFields):
    """``202``: the queued analysis (``created: false`` when the same actor already has an
    active analysis of the same image or text)."""

    analysis: AiAnalysisView
    created: bool
    warnings: list[WarningModel]


AiUnusableReason = Literal["disabled", "not_configured", "key_file_unreadable"]


class AiStatusView(BaseModel):
    """``GET /api/v1/ai/status``: what a person needs before choosing to send anything."""

    enabled: bool
    usable: bool
    reason: AiUnusableReason | None
    endpoint_host: str | None
    model: str | None
    #: ``none``: text descriptions only; ``confirm``: images too, each on an explicit request.
    image_transfer: Literal["none", "confirm"]
    max_image_bytes: int
    #: The endpoint is plain ``http`` (allowed only for a private/loopback model server).
    plain_http: bool
    #: Authored text to show next to the send button (the outbound-media notice).
    notice: str


class AiSettingView(BaseModel):
    """The ``ai`` block of ``GET /api/v1/settings`` (admin). Environment-only, so read-only.
    The API key is never returned: only whether one is configured and from which variable."""

    enabled: bool
    usable: bool
    reason: AiUnusableReason | None
    endpoint_host: str | None
    endpoint_scheme: Literal["https", "http"] | None
    endpoint_port: int | None
    model: str | None
    api_key_configured: bool
    api_key_env: Literal["AI_API_KEY", "AI_API_KEY_FILE"] | None
    image_transfer: Literal["none", "confirm"]
    max_image_bytes: int
    timeout_seconds: float
    allow_private_endpoint: bool
    response_format: Literal["json_schema", "json_object"]
    read_only: Literal[True] = True
    warnings: list[WarningModel]
