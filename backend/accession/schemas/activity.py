"""Activity session shapes (api-contract §12.4-§12.5; M5-02, M5-03, M5-05, M5-06).

A session is one person's attempt at one Work. ``activity_type`` is derived from the Work and
never sent (§12.1 A12); state changes are a PATCH of ``state`` along the state machine
(domain-model §4.5). TV sessions are series-level (``tracking_level: SERIES``, INV-33).
"""

from __future__ import annotations

from typing import Annotated, Any, ClassVar, Final, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    ValidationInfo,
    WithJsonSchema,
    field_validator,
)
from pydantic_core import PydanticCustomError

from accession.domain.activity import ACTIVITY_STATES, ActivityState, ActivityType, TrackingLevel
from accession.domain.catalog import WORK_TYPES, HoldingStatus, OwnershipKind
from accession.schemas.common import DryRunFields, Page, WarningModel, WriteModel
from accession.schemas.fields import (
    DateText,
    MergePatch,
    OptUuid,
    Revision,
    Uuid,
    blank_to_none,
    is_uuid,
)
from accession.schemas.refs import PersonRef, ReleaseRef, WorkRef
from accession.schemas.search import QueryBool

__all__ = [
    "ACTIVITY_SORTS",
    "ActivityHoldingRef",
    "ActivityQuery",
    "ActivitySession",
    "ActivitySessionCreate",
    "ActivitySessionCreateResponse",
    "ActivitySessionPage",
    "ActivitySessionPatch",
    "ActivitySessionResponse",
    "ActivitySort",
    "ActivitySummary",
    "CompletedCounts",
    "CurrentCounts",
    "PersonActivityPage",
    "PersonActivityQuery",
    "WorkActivityEntry",
]

Permission = Literal["view", "edit"]
ActivitySort = Literal["-activity_on", "activity_on", "-completed_on", "-started_on", "-created_at"]
ACTIVITY_SORTS: Final[tuple[str, ...]] = (
    "-activity_on",
    "activity_on",
    "-completed_on",
    "-started_on",
    "-created_at",
)


def _check_url(value: str) -> str:
    if not (value.startswith("http://") or value.startswith("https://")) or len(value) < 9:
        raise PydanticCustomError("invalid_url", "Use an http:// or https:// URL.")
    return value


ReferenceUrl = Annotated[
    Annotated[str, StringConstraints(max_length=500), BeforeValidator(_check_url)] | None,
    BeforeValidator(blank_to_none),
]


# --------------------------------------------------------------------------- read


class ActivityHoldingRef(BaseModel):
    id: str
    ownership_kind: OwnershipKind
    status: HoldingStatus


class ActivitySession(BaseModel):
    id: str
    person: PersonRef
    work: WorkRef
    activity_type: ActivityType
    state: ActivityState
    #: ``SERIES`` for TV: the state is for the series as a whole, never per episode (INV-33).
    tracking_level: TrackingLevel
    started_on: str | None
    completed_on: str | None
    release: ReleaseRef | None
    holding: ActivityHoldingRef | None
    external_reference_url: str | None
    #: The person's current session for this Work (INV-18).
    is_current: bool
    #: The states a PATCH may move to now; ``[]`` once terminal.
    allowed_transitions: list[ActivityState]
    #: The caller may edit this session (``activity:write`` + an ``edit`` grant).
    can_edit: bool
    revision: int
    created_at: str
    updated_at: str
    created_by: str
    modified_by: str
    ui_url: str


class ActivitySessionResponse(ActivitySession, DryRunFields):
    warnings: list[WarningModel]


class ActivitySessionCreateResponse(ActivitySessionResponse):
    #: ``true`` (status ``200``) when ``complete_open`` moved the person's open session instead
    #: of creating one; ``false`` (status ``201``) for a new session (§12.1 A25).
    moved_open_session: bool


class ActivitySessionPage(Page):
    items: list[ActivitySession]


class CurrentCounts(BaseModel):
    """Works whose current session is in each open state."""

    want_to_read: int
    reading: int
    paused: int
    plan_to_watch: int
    watching: int


class CompletedCounts(BaseModel):
    read: int
    watch: int


class ActivitySummary(BaseModel):
    #: The current year in the household time zone.
    year: int
    #: Today's date in the household time zone.
    today: str
    current: CurrentCounts
    #: ``COMPLETED`` sessions with ``completed_on`` in ``year`` (undated ones are not counted).
    completed_this_year: CompletedCounts
    session_count: int


class PersonActivityPage(ActivitySessionPage):
    person: PersonRef
    permission: Permission
    summary: ActivitySummary
    ui_url: str


class WorkActivityEntry(BaseModel):
    """One viewable person's activity on a Work (``WorkDetail.activity``, §12.5)."""

    person: PersonRef
    #: ``false`` for a retired person: their sessions are read-only (``can_edit: false``, A18).
    is_active: bool
    permission: Permission
    activity_type: ActivityType
    current_session: ActivitySession
    session_count: int
    completed_count: int
    last_completed_on: str | None


# --------------------------------------------------------------------------- write


class ActivitySessionCreate(WriteModel):
    #: Optional: the token's default person, else the user's linked person (§12.1 A13).
    person_id: OptUuid = None
    work_id: Uuid
    state: ActivityState
    started_on: DateText = None
    completed_on: DateText = None
    release_id: OptUuid = None
    holding_id: OptUuid = None
    external_reference_url: ReferenceUrl = None
    #: Record a separate terminal session (typically a past read) while the person has an open
    #: one on this Work; without it such a create is ``409 ACTIVE_SESSION_EXISTS`` (§12.1 A7).
    alongside_open: StrictBool = False
    #: Finish the open session instead (§12.1 A25): when the person has an open session on this
    #: Work, move it to the terminal ``state`` along a legal move and set only the fields given
    #: here (``null`` or absent leaves the stored value); with no open session, create as usual.
    complete_open: StrictBool = False


class ActivitySessionPatch(MergePatch):
    non_nullable: ClassVar[frozenset[str]] = frozenset({"state"})

    state: ActivityState | None = None
    started_on: DateText = None
    completed_on: DateText = None
    release_id: OptUuid = None
    holding_id: OptUuid = None
    external_reference_url: ReferenceUrl = None
    expected_revision: Revision | None = None


# --------------------------------------------------------------------------- query


CommaList = Annotated[
    list[str] | None, WithJsonSchema({"type": "string", "description": "Comma-separated list."})
]
_ALLOWED: Final[dict[str, frozenset[str] | None]] = {
    "person_id": None,  # UUIDs
    "state": ACTIVITY_STATES,
    "work_type": WORK_TYPES,
}


def _split(value: Any, info: ValidationInfo) -> Any:
    if value is None:
        return None
    if isinstance(value, list):
        value = ",".join(str(v) for v in value)
    if not isinstance(value, str):
        raise PydanticCustomError(f"invalid_{info.field_name}", "Expected a comma list.")
    items = list(dict.fromkeys(v.strip() for v in value.split(",") if v.strip()))
    allowed = _ALLOWED[info.field_name or ""]
    for item in items:
        ok = item in allowed if allowed is not None else is_uuid(item.lower())
        if not ok:
            hint = f"; use one of {', '.join(sorted(allowed))}" if allowed else ""
            raise PydanticCustomError(
                f"invalid_{info.field_name}",
                "Unknown {name} {item}{hint}.",
                {"name": info.field_name, "item": repr(item), "hint": hint},
            )
    if allowed is None:
        items = [i.lower() for i in items]
    return items or None


class PersonActivityQuery(BaseModel):
    """``GET /people/{id}/activity`` filters: :class:`ActivityQuery` without ``person_id``."""

    model_config = ConfigDict(extra="forbid")

    work_id: Uuid | None = None
    activity_type: ActivityType | None = None
    state: CommaList = None
    work_type: CommaList = None
    current: QueryBool | None = None
    started_from: DateText = None
    started_to: DateText = None
    completed_from: DateText = None
    completed_to: DateText = None
    completed_year: Annotated[int, Field(ge=1, le=9999)] | None = None
    sort: ActivitySort = "-activity_on"
    limit: Annotated[int, Field(ge=1, le=200)] = 50
    offset: Annotated[int, Field(ge=0)] = 0

    @field_validator("state", "work_type", mode="before")
    @classmethod
    def _split_lists(cls, value: Any, info: ValidationInfo) -> Any:
        return _split(value, info)

    def completed_range(self) -> tuple[str | None, str | None]:
        if self.completed_year is not None:
            return f"{self.completed_year:04d}-01-01", f"{self.completed_year:04d}-12-31"
        return self.completed_from, self.completed_to


class ActivityQuery(PersonActivityQuery):
    """``GET /activity-sessions`` filters (§12.5)."""

    person_id: CommaList = None

    @field_validator("person_id", mode="before")
    @classmethod
    def _split_people(cls, value: Any, info: ValidationInfo) -> Any:
        return _split(value, info)
