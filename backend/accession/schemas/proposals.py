"""Proposal, review and change-feed shapes (api-contract §13; domain-model §4.6).

A proposal operation is one command of the closed set :data:`PROPOSABLE_COMMANDS` with the body
of that command's REST route as ``payload`` (§13.1 P2). The payload is validated by the route's
own request schema in the service layer, so this module types it as an object.
"""

from __future__ import annotations

from typing import Annotated, Any, Final, Literal

from pydantic import BaseModel, Field, StringConstraints

from accession.schemas.catalog import MAX_CONTENTS, EvidenceIdentifier
from accession.schemas.common import ActorRef, DryRunFields, Page, WarningModel, WriteModel
from accession.schemas.fields import Uuid
from accession.schemas.metadata import ConfidenceCategory

__all__ = [
    "CHANGE_ENTITY_TYPES",
    "MAX_OPERATIONS",
    "MAX_SEEN_REVISIONS",
    "PROPOSABLE_COMMANDS",
    "PROPOSAL_SORTS",
    "SKIP_REASONS",
    "ChangeEvent",
    "ChangePage",
    "ChangesQuery",
    "EditedValue",
    "EntityRevision",
    "FieldDiff",
    "FieldResolution",
    "MovedBase",
    "OperationResolution",
    "ProposalApprove",
    "ProposalCommand",
    "ProposalCreate",
    "ProposalEvidence",
    "ProposalEvidenceView",
    "ProposalFiled",
    "ProposalOperationInput",
    "ProposalOperationView",
    "ProposalOrigin",
    "ProposalPage",
    "ProposalQuery",
    "ProposalReject",
    "ProposalResponse",
    "ProposalStatus",
    "ProposalSummary",
    "ProposalView",
    "ProposalWithdraw",
    "ProviderRef",
    "ProviderRefView",
    "SeenRevision",
]

#: The closed command set (§13.1 P2). ``accession.services.proposals.registry`` builds each.
PROPOSABLE_COMMANDS: Final[tuple[str, ...]] = (
    "CreateCatalogEntry",
    "AddWork",
    "UpdateWork",
    "AddRelease",
    "UpdateRelease",
    "AddHolding",
    "UpdateHolding",
    "AttachIdentifier",
    "DeleteIdentifier",
    "CommitIntake",
)
ProposalCommand = Literal[
    "CreateCatalogEntry",
    "AddWork",
    "UpdateWork",
    "AddRelease",
    "UpdateRelease",
    "AddHolding",
    "UpdateHolding",
    "AttachIdentifier",
    "DeleteIdentifier",
    "CommitIntake",
]
ProposalStatus = Literal["PENDING", "APPROVED", "REJECTED", "WITHDRAWN"]
ProposalOrigin = Literal["DIRECT", "REVIEW_FALLBACK"]
TargetType = Literal["work", "release", "holding", "identifier"]
PROPOSAL_SORTS: Final[tuple[str, ...]] = ("created_at", "-created_at")
#: Entity types of the change feed's ``entity_type`` filter (api-contract §13.6).
CHANGE_ENTITY_TYPES: Final[tuple[str, ...]] = (
    "work",
    "release",
    "holding",
    "identifier",
    "media_format",
    "location",
    "digital_provider",
    "series_group",
    "image",
    "metadata_candidate",
    "person",
    "activity_session",
    "proposal",
    "user",
    "agent_token",
    "app_setting",
)

MAX_OPERATIONS: Final = 20
MAX_EVIDENCE_ITEMS: Final = 10
#: Every base a proposal can rely on: per operation its target, an owner and up to
#: ``MAX_CONTENTS`` payload-named Works (R4-01).
MAX_SEEN_REVISIONS: Final = MAX_OPERATIONS * (MAX_CONTENTS + 2)
MAX_RESOLVED_FIELDS: Final = 64
#: Why approval left an operation out (api-contract §13.5), in ``applied_result.skipped``.
SKIP_REASONS: Final[tuple[str, ...]] = (
    "SKIPPED_BY_REVIEWER",
    "KEPT_CURRENT",
    "NO_CHANGE",
    "ALREADY_ATTACHED",
    "ALREADY_DELETED",
)
Note = Annotated[str, StringConstraints(max_length=2000)]

# --------------------------------------------------------------------------- write


class ProviderRef(WriteModel):
    """A provider record the submitter consulted (data for the reviewer only)."""

    provider: Annotated[str, StringConstraints(min_length=1, max_length=40)]
    ref: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    url: Annotated[str, StringConstraints(max_length=500)] | None = None


class ProposalEvidence(WriteModel):
    """Evidence shown to the reviewer (§13.1 P12). Never counts as ``EXACT_IDENTIFIER``: only
    an operation's own ``evidence`` that matches stored identifiers does."""

    identifiers: list[EvidenceIdentifier] = Field(
        default_factory=list, max_length=MAX_EVIDENCE_ITEMS
    )
    image_ids: list[Uuid] = Field(default_factory=list, max_length=MAX_EVIDENCE_ITEMS)
    provider_refs: list[ProviderRef] = Field(default_factory=list, max_length=MAX_EVIDENCE_ITEMS)
    notes: Note | None = None


class ProposalOperationInput(WriteModel):
    """One typed operation (§13.4 table): ``payload`` is the mirrored route's request body."""

    command: ProposalCommand
    target_entity_type: TargetType | None = None
    target_id: Uuid | None = None
    expected_revision: Annotated[int, Field(ge=1)] | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


class ProposalCreate(WriteModel):
    """``POST /api/v1/proposals``, and ``details.proposal`` of ``403 REVIEW_REQUIRED``."""

    rationale: Annotated[str, StringConstraints(max_length=4000)] | None = None
    confidence_category: ConfidenceCategory | None = None
    evidence: ProposalEvidence = Field(default_factory=lambda: ProposalEvidence())
    operations: Annotated[
        list[ProposalOperationInput], Field(min_length=1, max_length=MAX_OPERATIONS)
    ]


class SeenRevision(WriteModel):
    """A revision the reviewer was shown (§13.5): the entity at ``revision`` when they decided."""

    entity_type: Literal["work", "release", "holding"]
    id: Uuid
    revision: Annotated[int, Field(ge=1)]


class EditedValue(WriteModel):
    """The reviewer's own value for a payload field (§13.5); validated by the real command."""

    edited: Any


#: ``"proposed"`` (the filed value), ``"current"`` (keep the record's value: the field is not
#: written; updates only) or ``{"edited": value}``.
FieldResolution = Literal["proposed", "current"] | EditedValue


class OperationResolution(WriteModel):
    """The reviewer's choices for one filed operation, by ``seq`` (§13.5)."""

    seq: Annotated[int, Field(ge=1)]
    #: Leave the whole operation out.
    skip: bool = False
    #: Per payload key; a key not named is ``"proposed"``.
    fields: Annotated[dict[str, FieldResolution], Field(max_length=MAX_RESOLVED_FIELDS)] = Field(
        default_factory=dict
    )


class ProposalApprove(WriteModel):
    """``POST /proposals/{id}/approve`` (§13.1 P8, §13.5): the filed operations, applied by the
    server against the records as they are, with the reviewer's ``resolutions``."""

    note: Note | None = None
    break_glass: bool = False
    #: Per operation; an operation not named is applied as filed.
    resolutions: Annotated[list[OperationResolution], Field(max_length=MAX_OPERATIONS)] = Field(
        default_factory=list
    )
    #: The revisions the reviewer was shown. Every base that moved since filing must be named.
    seen_revisions: Annotated[list[SeenRevision], Field(max_length=MAX_SEEN_REVISIONS)] = Field(
        default_factory=list
    )
    expected_revision: Annotated[int, Field(ge=1)] | None = None


class ProposalReject(WriteModel):
    """``POST /proposals/{id}/reject``."""

    note: Note | None = None
    expected_revision: Annotated[int, Field(ge=1)] | None = None


class ProposalWithdraw(WriteModel):
    """``POST /proposals/{id}/withdraw`` (submitter only)."""

    note: Note | None = None
    expected_revision: Annotated[int, Field(ge=1)] | None = None


class ProposalQuery(BaseModel):
    """``GET /api/v1/proposals`` query (§13.3)."""

    status: str | None = Field(default=None, description="Comma list, e.g. PENDING.")
    origin: ProposalOrigin | None = None
    command: ProposalCommand | None = None
    target_id: Uuid | None = None
    mine: bool = False
    sort: Literal["created_at", "-created_at"] = "-created_at"
    limit: Annotated[int, Field(ge=1, le=200)] = 50
    offset: Annotated[int, Field(ge=0)] = 0


class ChangesQuery(BaseModel):
    """``GET /api/v1/changes`` query (§13.6)."""

    cursor: Annotated[str, StringConstraints(max_length=64)] | None = None
    limit: Annotated[int, Field(ge=1, le=200)] = 50
    entity_type: str | None = Field(default=None, description="Comma list, e.g. holding,release.")
    work_id: Uuid | None = None


# --------------------------------------------------------------------------- read


class FieldDiff(BaseModel):
    field: str
    original: Any
    current: Any
    proposed: Any


class EntityRevision(BaseModel):
    entity_type: str
    id: str
    revision: int
    current_revision: int | None


class MovedBase(BaseModel):
    """A base entity a person (or anyone) changed since the proposal was filed (§13.3)."""

    entity_type: str
    id: str
    revision: int
    current_revision: int | None
    operation_seqs: list[int]
    #: Some operation relies on it without editing it, so no field diff shows the change: the
    #: review UI asks for an explicit acknowledgement before naming it in ``seen_revisions``.
    needs_acknowledgement: bool
    ui_url: str | None


class ProposalOperationView(BaseModel):
    seq: int
    command: str
    target_entity_type: str | None
    target_id: str | None
    expected_revision: int | None
    current_revision: int | None
    stale: bool
    payload: dict[str, Any]
    diff: list[FieldDiff]
    base_revisions: list[EntityRevision]
    #: While pending: the record already has everything this operation sets (and no earlier
    #: operation of the proposal touches it), so approving now would skip it (§13.3).
    already_applied: bool
    result: dict[str, Any] | None


class EvidenceIdentifierView(BaseModel):
    scheme: str | None
    value: str
    symbology: str | None


class ProviderRefView(BaseModel):
    provider: str
    ref: str
    url: str | None


class ProposalEvidenceView(BaseModel):
    identifiers: list[EvidenceIdentifierView]
    image_ids: list[str]
    provider_refs: list[ProviderRefView]
    notes: str | None


class ProposalView(BaseModel):
    """``GET /api/v1/proposals/{id}`` (§13.3)."""

    id: str
    status: ProposalStatus
    origin: ProposalOrigin
    submitter: ActorRef
    sponsor: ActorRef | None
    rationale: str | None
    confidence_category: ConfidenceCategory | None
    evidence: ProposalEvidenceView
    review_reasons: list[str]
    operations: list[ProposalOperationView]
    stale: bool
    moved_bases: list[MovedBase]
    reviewer: ActorRef | None
    reviewed_at: str | None
    review_note: str | None
    break_glass: bool
    modified_by_reviewer: bool
    applied_result: dict[str, Any] | None
    withdrawn_at: str | None
    source_request_id: str | None
    revision: int
    created_at: str
    updated_at: str
    can_decide: bool
    can_withdraw: bool
    ui_url: str


class ProposalResponse(ProposalView, DryRunFields):
    """Proposal write responses: the proposal plus ``warnings``."""

    warnings: list[WarningModel]


class ProposalSummary(BaseModel):
    id: str
    status: ProposalStatus
    origin: ProposalOrigin
    submitter: ActorRef
    sponsor: ActorRef | None
    rationale: str | None
    confidence_category: ConfidenceCategory | None
    review_reasons: list[str]
    commands: list[str]
    operation_count: int
    stale: bool
    reviewer: ActorRef | None
    reviewed_at: str | None
    created_at: str
    updated_at: str
    ui_url: str


class ProposalPage(Page):
    items: list[ProposalSummary]


class ProposalFiled(BaseModel):
    """The ``202`` body of ``?review_fallback=proposal`` (api-contract §6.2, §13.4)."""

    proposal_id: str
    status: ProposalStatus
    origin: ProposalOrigin
    reasons: list[str]
    ui_url: str
    warnings: list[WarningModel]


class ChangeEvent(BaseModel):
    id: str
    occurred_at: str
    action: str
    entity_type: str
    entity_id: str
    work_id: str | None
    person_id: str | None
    actor: ActorRef
    sponsor: ActorRef | None
    proposal_id: str | None
    command_id: str
    summary: str
    fields: list[str]
    ui_url: str | None


class ChangePage(BaseModel):
    items: list[ChangeEvent]
    next_cursor: str
    has_more: bool
