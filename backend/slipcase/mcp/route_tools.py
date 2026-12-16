"""MCP tools whose arguments are a REST request body (M6-03, M6-04; api-contract §13.7).

A :class:`RouteTool` mirrors one REST route. Its arguments are that route's JSON body, flattened
(each body field is a top-level argument), plus the route's path id (``holding_id`` for
``PATCH /holdings/{id}``) and, for writes, the mutation controls of §5-§6:

* ``dry_run`` (``?dry_run=true``), ``idempotency_key`` (the ``Idempotency-Key`` header) and
  ``review_fallback`` (``?review_fallback=proposal``, ``"proposal"`` or absent).

The body is validated by the REST request model itself (unknown arguments are rejected as REST
rejects unknown body fields), and a write runs the REST route's command through the same
:class:`~slipcase.services.pipeline.Pipeline` with the REST route's idempotency ``operation``
and a fingerprint computed exactly as REST computes it (same method, route, path params, body
and mutation-relevant query). So the MCP surface has no powers of its own: the scopes, profile
grants, revision checks, review policy, audit and idempotency records are the REST ones, and
the result is the REST body (``ProposalFiled`` on the review-fallback path).

``_meta`` on a write result carries the REST status (``201``, ``200`` or ``202``) and whether
the result is an idempotent replay (REST's ``Idempotent-Replayed: true``).

The SDK lists these tools from placeholder registrations whose input schema is replaced by the
body schema; :class:`~slipcase.mcp.server.SlipcaseMCPServer` serves their calls itself, with
the raw arguments, so a merge-patch keeps the difference between an absent and a ``null`` field.
"""

from __future__ import annotations

import functools
import operator
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Annotated, Any, ClassVar, Final, Literal, cast

from fastapi import FastAPI
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.tools import Tool
from mcp_types import CallToolResult, TextContent, ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field, StrictBool, TypeAdapter, ValidationError
from sqlalchemy.exc import OperationalError

from slipcase.config import Settings
from slipcase.db.models import Work
from slipcase.domain import activity as activity_rules
from slipcase.errors import AppError, FieldError, validation_failed
from slipcase.mcp.auth import require_scopes
from slipcase.mcp.context import Call, begin, request_id
from slipcase.mcp.results import (
    absolutize_ui_urls,
    argument_error,
    compact_json,
    error_result,
    normalize_mcp_input_schema,
    output_schema,
    success_result,
)
from slipcase.providers import get_provider_service
from slipcase.schemas.activity import ActivitySessionCreate
from slipcase.schemas.catalog import CatalogEntryRequest, HoldingCreateRequest, HoldingPatch
from slipcase.schemas.intake import ResolveRequest
from slipcase.schemas.proposals import ProposalCreate, ProposalFiled
from slipcase.schemas.registry import API, REVIEWABLE_OPERATIONS, RouteContract, route
from slipcase.services import idempotency, intake, metadata
from slipcase.services.activity import CreateActivitySession
from slipcase.services.catalog import views
from slipcase.services.catalog.commands import (
    AddHolding,
    CreateCatalogEntry,
    UpdateHolding,
)
from slipcase.services.pipeline import (
    Command,
    CommandContext,
    CommandResult,
    MutationOptions,
    MutationOutcome,
    get_pipeline,
)
from slipcase.services.proposals import SubmitProposal
from slipcase.storage import storage_error

__all__ = ["CONTROL_NAMES", "RouteTool", "WriteControls", "listing_tool", "route_tools"]

_KEY_PATTERN: Final = r"^[\x21-\x7E]{1,200}$"

_WRITE = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
)
_UPDATE = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=False
)
_READ = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)


# --------------------------------------------------------------------------- controls


class WriteControls(BaseModel):
    """The mutation controls every write tool takes (api-contract §5-§6, §13.7)."""

    model_config = ConfigDict(extra="forbid")

    dry_run: StrictBool = Field(
        default=False,
        description="true: validate everything (scopes, grants, invariants, review policy), "
        "write nothing and return the would-be body with dry_run, requires_review and review.",
    )
    idempotency_key: Annotated[
        str | None,
        Field(
            pattern=_KEY_PATTERN,
            description="1-200 visible ASCII characters. Retrying with the same key and the "
            "same arguments returns the stored result instead of writing twice; the same key "
            "with different arguments is IDEMPOTENCY_MISMATCH. Ignored on a dry run.",
        ),
    ] = None
    review_fallback: Literal["proposal"] | None = Field(
        default=None,
        description='"proposal": if the change needs human review, file it as a proposal and '
        "return {proposal_id, status, origin, reasons, ui_url, warnings} instead of the "
        "REVIEW_REQUIRED error. Needs proposals:write. Omit it to get the error, whose "
        "details.proposal you may pass unchanged to catalog_propose_change.",
    )


CONTROL_NAMES: Final = frozenset(WriteControls.model_fields)


@dataclass(frozen=True, slots=True)
class Parsed:
    """A call's arguments split into the REST request parts."""

    path_id: str | None
    raw_body: dict[str, Any]
    body: Any
    controls: WriteControls | None


@dataclass(frozen=True, slots=True)
class PathArg:
    """The tool argument that carries the route's ``{id}``."""

    name: str
    description: str


Runner = Callable[["RouteTool", Call, Parsed], CallToolResult]


# --------------------------------------------------------------------------- the tool


@dataclass(frozen=True)
class RouteTool:
    """One tool mirroring the REST route ``method path`` (router-relative path)."""

    name: str
    description: str
    method: str
    path: str
    body_model: type[BaseModel]
    run: Runner
    output: tuple[type[BaseModel], ...]
    annotations: ToolAnnotations
    path_arg: PathArg | None = None
    controls: type[WriteControls] | None = WriteControls
    #: Arguments the schema marks required beyond the body's own (the command still decides).
    required: tuple[str, ...] = ()
    #: Authored argument descriptions, and per-property schema overrides (e.g. a narrower enum).
    arg_descriptions: Mapping[str, str] = field(default_factory=dict)
    overrides: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)

    @property
    def contract(self) -> RouteContract:
        return route(self.method, f"{API}{self.path}")

    @property
    def scope(self) -> str:
        return self.contract.scope

    # ------------------------------------------------------------------ schemas

    def input_schema(self) -> dict[str, Any]:
        body = self.body_model.model_json_schema(by_alias=True)
        properties: dict[str, Any] = {}
        required: list[str] = []
        if self.path_arg is not None:
            properties[self.path_arg.name] = {
                "type": "string",
                "description": self.path_arg.description,
            }
            required.append(self.path_arg.name)
        for name, prop in body.get("properties", {}).items():
            prop = {k: v for k, v in prop.items() if k != "title"}
            prop.update(self.overrides.get(name, {}))
            if name in self.arg_descriptions:
                prop["description"] = self.arg_descriptions[name]
            properties[name] = prop
        required += [*body.get("required", []), *self.required]
        defs: dict[str, Any] = dict(body.get("$defs", {}))
        if self.controls is not None:
            controls = self.controls.model_json_schema(by_alias=True)
            for name, prop in controls["properties"].items():
                assert name not in properties, (self.name, name)
                properties[name] = {k: v for k, v in prop.items() if k != "title"}
            defs.update(controls.get("$defs", {}))
        schema: dict[str, Any] = {
            "type": "object",
            "properties": properties,
            "required": list(dict.fromkeys(required)),
            "additionalProperties": False,
        }
        if defs:
            schema["$defs"] = defs
        return normalize_mcp_input_schema(schema)

    def output_schema(self) -> dict[str, Any]:
        if len(self.output) == 1:
            return output_schema(self.output[0])
        union = functools.reduce(operator.or_, cast("Iterable[Any]", self.output))
        schema = TypeAdapter(union).json_schema(mode="serialization")
        return {"type": "object", **schema}

    # ------------------------------------------------------------------ calls

    def call(
        self, app: FastAPI, ctx: Context[Any, Any], arguments: dict[str, Any]
    ) -> CallToolResult:
        """Resolve the agent, check the route's scope, validate, run (sync: a worker thread)."""
        rid = request_id(ctx)
        try:
            call = begin(app, ctx)
            # The REST route's own scope dependency answers before the body is validated.
            require_scopes(call.actor, self.scope)
            parsed = self.parse(arguments)
            fallback_base = call.fallback_base_url()
            result = self.run(self, call, parsed)
            if (
                fallback_base is not None
                and not result.is_error
                and result.structured_content is not None
            ):
                data = absolutize_ui_urls(result.structured_content, fallback_base)
                if data is not result.structured_content:
                    return result.model_copy(
                        update={
                            "content": [TextContent(type="text", text=compact_json(data))],
                            "structured_content": data,
                        }
                    )
            return result
        except AppError as error:
            return error_result(error, rid)
        except (
            OperationalError
        ) as exc:  # a full volume or a busy lock: the REST 503, as a tool error
            mapped = storage_error(exc)
            if mapped is None:
                raise
            return error_result(mapped, rid)

    def parse(self, arguments: Mapping[str, Any]) -> Parsed:
        errors: list[dict[str, Any]] = []
        controls: WriteControls | None = None
        control_names = set(self.controls.model_fields) if self.controls is not None else set()
        path_name = self.path_arg.name if self.path_arg is not None else None
        raw_body = {k: v for k, v in arguments.items() if k not in control_names and k != path_name}
        path_id: str | None = None
        if path_name is not None:
            value = arguments.get(path_name)
            if not isinstance(value, str) or not value:
                errors.append(
                    {"loc": (path_name,), "type": "missing", "msg": "A non-empty id is required."}
                )
            else:
                path_id = value
        if self.controls is not None:
            try:
                controls = self.controls.model_validate(
                    {k: v for k, v in arguments.items() if k in control_names}
                )
            except ValidationError as exc:
                errors += _errors(exc)
        body: Any = None
        try:
            body = self.body_model.model_validate(raw_body)
        except ValidationError as exc:
            errors += _errors(exc)
        if errors:
            raise argument_error(errors)
        return Parsed(path_id, raw_body, body, controls)

    def options(
        self,
        call: Call,
        parsed: Parsed,
        *,
        contract: RouteContract | None = None,
        path_id: str | None = None,
        raw_body: Any = None,
        key: str | None = None,
    ) -> MutationOptions:
        """The REST route's :class:`MutationOptions` (operation, fingerprint) for this call."""
        contract = contract or self.contract
        controls = parsed.controls or WriteControls()
        key = key if key is not None else controls.idempotency_key
        path_id = path_id if path_id is not None else parsed.path_id
        body = raw_body if raw_body is not None else parsed.raw_body
        query = {"review_fallback": "proposal"} if controls.review_fallback else {}
        fingerprint = None
        if key is not None:
            method, _, template = contract.operation.partition(" ")
            fingerprint = idempotency.fingerprint(
                method=method,
                route=template,
                path_params={"id": path_id} if path_id is not None else {},
                body=body,
                query=query,
            )
        return MutationOptions(
            operation=contract.operation,
            request_id=call.request_id,
            idempotency_key=key,
            fingerprint=fingerprint,
            dry_run=controls.dry_run,
            review_fallback=controls.review_fallback,
        )


def _strip_union_tags(loc: tuple[Any, ...]) -> tuple[Any, ...]:
    """``work.new.title`` → ``work.title`` (as REST's ``CatalogRoute`` does for the body)."""
    if len(loc) >= 3 and loc[0] in ("work", "release") and loc[1] in ("new", "existing"):
        return (loc[0], *loc[2:])
    return loc


def _errors(exc: ValidationError) -> list[dict[str, Any]]:
    return [
        {**e, "loc": _strip_union_tags(tuple(e["loc"]))}
        for e in exc.errors(include_url=False, include_input=False)
    ]


def write_result(outcome: MutationOutcome) -> CallToolResult:
    """The REST body, with the REST status and replay flag in ``_meta``."""
    result = success_result(outcome.body)
    return CallToolResult(
        content=cast("list[Any]", result.content),
        structured_content=result.structured_content,
        _meta={"status": outcome.status, "idempotent_replayed": outcome.replayed},
    )


def listing_tool(tool: RouteTool) -> Tool:
    """The SDK registration that lists ``tool`` (its calls are served by the server itself)."""

    def placeholder(ctx: Context) -> CallToolResult:  # pragma: no cover - never called
        return CallToolResult(content=[TextContent(type="text", text="")], is_error=True)

    listed = Tool.from_function(
        placeholder, name=tool.name, description=tool.description, annotations=tool.annotations
    )
    listed.parameters = tool.input_schema()
    listed.fn_metadata.output_schema = tool.output_schema()
    return listed


# --------------------------------------------------------------------------- runners


def _pipeline_runner(build: Callable[[Settings, Parsed, Any], Command]) -> Runner:
    def run(tool: RouteTool, call: Call, parsed: Parsed) -> CallToolResult:
        pipeline = get_pipeline(call.app)
        command = build(call.settings, parsed, pipeline)
        return write_result(pipeline.run(command, call.actor, tool.options(call, parsed)))

    return run


def _resolve(tool: RouteTool, call: Call, parsed: Parsed) -> CallToolResult:
    """``POST /intake/resolve``: local matches in a read, then provider candidates (M4)."""
    body: ResolveRequest = parsed.body
    with call.read() as session:  # closed before any provider call, as on REST
        result = intake.resolve(session, views.links_for(session, call.settings), body)
    result = metadata.resolve_candidates(
        call.app.state.db,
        get_provider_service(call.app),
        result,
        actor=call.actor,
        work_type=body.media_hint,
    )
    return success_result(result)


class _CreateOfType(CreateActivitySession):
    """``CreateActivitySession`` limited to one activity type (reading or viewing tool)."""

    other_tool: ClassVar[dict[str, str]] = {
        "READ": "catalog_record_viewing",
        "WATCH": "catalog_record_reading",
    }

    def __init__(self, settings: Settings, body: ActivitySessionCreate, activity_type: str):
        super().__init__(settings, body)
        self.activity_type = activity_type

    def execute(self, ctx: CommandContext, pre_state: Any) -> CommandResult:
        work = ctx.session.get(Work, self.body.work_id)
        if work is not None:
            kind = activity_rules.ACTIVITY_TYPE_OF_WORK[work.type]
            if kind != self.activity_type:
                other = self.other_tool[self.activity_type]
                raise validation_failed(
                    [
                        FieldError(
                            ("body", "work_id"),
                            "work_type_mismatch",
                            f"This Work is a {work.type}; use {other}.",
                        )
                    ]
                )
        return super().execute(ctx, pre_state)


def _activity_runner(activity_type: Literal["READ", "WATCH"]) -> Runner:
    """``POST /activity-sessions`` for one activity type. ``complete_open`` and
    ``alongside_open`` are body fields handled by the command itself (api-contract §12.1 A7,
    A25): the move of an open session is the same command under the call's one idempotency
    key, so a retry replays it and never logs a second session."""
    states = activity_rules.READ_STATES if activity_type == "READ" else activity_rules.WATCH_STATES

    def run(tool: RouteTool, call: Call, parsed: Parsed) -> CallToolResult:
        body: ActivitySessionCreate = parsed.body
        if body.state not in states:
            raise validation_failed(
                [
                    FieldError(
                        ("arguments", "state"),
                        "invalid_state",
                        f"Use one of {', '.join(states)}.",
                    )
                ],
                message="The arguments are not valid.",
            )
        pipeline = get_pipeline(call.app)
        command = _CreateOfType(call.settings, body, activity_type)
        return write_result(pipeline.run(command, call.actor, tool.options(call, parsed)))

    return run


# --------------------------------------------------------------------------- descriptions

RESOLVE_DESCRIPTION: Final = """\
Resolve a scanned or typed code (barcode, ISBN, or a provider/CUSTOM id with scheme) against the \
catalog without writing anything. Returns classification (the normalized code and its \
equivalent forms), match_status (OWNED, KNOWN_RELEASE, CANDIDATES or NONE), EVERY local match \
(Releases first, each with its ambiguity label and metadata_state), candidates from an enabled \
metadata provider (only when no local Release matches; never verified) and warnings. Several \
matches are ambiguous: show them to the human, never pick one. A wrong check digit is \
INVALID_IDENTIFIER. Same body as POST /api/v1/intake/resolve."""

ADD_HOLDING_DESCRIPTION: Final = """\
Add one owned copy (Holding) of an existing Release. ownership_kind PHYSICAL takes location_id; \
OWNED_FILE / STOREFRONT_ENTITLEMENT take digital_provider_id (ids from \
catalog_get_reference_data). An agent adds directly only to a VERIFIED Release and only with \
evidence.identifiers naming a code stored on it (e.g. the scanned barcode); otherwise the answer \
is REVIEW_REQUIRED (or, with review_fallback="proposal", a filed proposal). Warns ALREADY_OWNED \
when the household owns copies already. Dry-run first when unsure. Returns the Holding with \
warnings and ui_url (POST /api/v1/holdings)."""

UPDATE_HOLDING_DESCRIPTION: Final = """\
Change one Holding: move it (location_id / digital_provider_id), set status (OWNED, \
NO_LONGER_OWNED, LOST), condition, owner, dates, purchase or notes. Send only the fields to \
change; null clears a field. expected_revision is the Holding's current revision (from \
catalog_get_holding): a newer edit is REVISION_CONFLICT, never overwritten. For an agent every \
change needs human review: expect REVIEW_REQUIRED, or use review_fallback="proposal" to file it. \
Several holdings at once = one catalog_propose_change with one operation each, not a loop \
(PATCH /api/v1/holdings/{id})."""

CREATE_ENTRY_DESCRIPTION: Final = """\
Create or link a Work, a Release and optionally a Holding in one step (POST \
/api/v1/catalog-entries). work: {mode:"new", type, title, ...} or {mode:"existing", work_id}; \
release: {mode:"new", display_name, formats, identifiers, ...} or {mode:"existing", \
release_id}; holding: {ownership_kind, location_id, ...}. Never invent an edition, a \
barcode-to-disc mapping or season coverage. An agent writes directly only a Holding on an \
existing VERIFIED Release with matching evidence.identifiers; anything new is reviewed \
(REVIEW_REQUIRED, or a proposal with review_fallback="proposal"). An identifier already on \
another Release is POSSIBLE_DUPLICATE: show it to the human."""

_ACTIVITY_COMMON: Final = """\
person_id defaults to your token's default person; you may log only for people your token may \
edit (catalog_get_reference_data people[].can_act_for), otherwise PROFILE_FORBIDDEN. Never \
invent dates: send started_on / completed_on (YYYY-MM-DD) only when the human gave them. If the \
person already has an open session on this Work the answer is ACTIVE_SESSION_EXISTS (its \
details name the session, its state and revision): ask the human, then retry with \
complete_open=true to finish that session, or alongside_open=true to log a separate past \
session and keep the open one. A reread is a new session once the last one is finished. \
Returns the session; moved_open_session says whether complete_open moved the open one (status \
200) or a new one was logged (201) (POST /api/v1/activity-sessions)."""

RECORD_READING_DESCRIPTION: Final = (
    "Log reading of a book (a BOOK Work) for one person: state WANT_TO_READ, READING, PAUSED, "
    "COMPLETED or DID_NOT_FINISH. The book need not be owned. " + _ACTIVITY_COMMON
)

RECORD_VIEWING_DESCRIPTION: Final = (
    "Log watching of a film or TV series (a FILM or TV_SERIES Work) for one person: state "
    "PLAN_TO_WATCH, WATCHING, COMPLETED or STOPPED. TV is tracked for the series as a whole: "
    "COMPLETED never means every season or episode. " + _ACTIVITY_COMMON
)

PROPOSE_CHANGE_DESCRIPTION: Final = """\
File a change for a human to review (POST /api/v1/proposals). Pass the details.proposal of a \
REVIEW_REQUIRED error unchanged, or build one: operations (1-20) each name a command \
(CreateCatalogEntry, AddWork, UpdateWork, AddRelease, UpdateRelease, AddHolding, UpdateHolding, \
AttachIdentifier, DeleteIdentifier, CommitIntake), target_entity_type / target_id / \
expected_revision for an update (null for a create) and payload = that command's REST body. \
Add a rationale and evidence (identifiers, image_ids, notes) for the reviewer. Every operation \
is validated now as if you made it; nothing changes until a human approves. Returns the \
proposal with its status, diff and ui_url; check it later with catalog_get_proposal."""

_ID = "a UUID"

# --------------------------------------------------------------------------- the tools


def route_tools() -> list[RouteTool]:
    reviewable = (ProposalFiled,)

    def outputs(method: str, path: str) -> tuple[type[BaseModel], ...]:
        contract = route(method, f"{API}{path}")
        assert contract.response is not None
        extra = reviewable if contract.operation in REVIEWABLE_OPERATIONS else ()
        return (contract.response, *extra)

    holding_args = {
        "location_id": "PHYSICAL only: a location id from catalog_get_reference_data.",
        "digital_provider_id": "OWNED_FILE / STOREFRONT_ENTITLEMENT only: a provider id.",
        "owner_person_id": "The owning person's id (people[] in reference data); optional.",
        "acquired_on": "YYYY-MM-DD, only when the human gave it.",
        "purchase_amount_minor": "Price in minor units (cents), with currency_code.",
    }
    activity_args = {
        "person_id": "Whose activity (people[].id); omit for your token's default person.",
        "work_id": "The Work id (from catalog_search).",
        "started_on": "YYYY-MM-DD, only when the human gave it.",
        "completed_on": "YYYY-MM-DD, only when the human gave it; terminal states only.",
        "release_id": "Optional: the edition used (Release id).",
        "holding_id": "Optional: the household copy used (Holding id).",
        "alongside_open": "true: log a separate finished session even though an open one "
        "exists (it stays open). Needs a terminal state. Excludes complete_open.",
        "complete_open": "true: if the person already has an open session on this Work, finish "
        "THAT session instead: move it to state (COMPLETED, DID_NOT_FINISH or STOPPED) along a "
        "legal move, setting only the fields you give (null or omitted keeps its value). With no "
        "open session a new one is logged. Excludes alongside_open. A retry with the same "
        "idempotency_key replays the result.",
    }
    return [
        RouteTool(
            name="catalog_resolve_barcode",
            description=RESOLVE_DESCRIPTION,
            method="POST",
            path="/intake/resolve",
            body_model=ResolveRequest,
            run=_resolve,
            output=outputs("POST", "/intake/resolve"),
            annotations=_READ,
            controls=None,
            arg_descriptions={
                "raw_code": "The code as scanned or typed (digits, ISBN with or without "
                "hyphens, or a provider id).",
                "symbology": "Barcode symbology reported by the scanner, e.g. EAN_13; optional.",
                "scheme": "Omit for a barcode or ISBN (the digits decide); give it for a "
                "provider id or CUSTOM.",
                "addon": "2- or 5-digit add-on, echoed back, never matched.",
                "media_hint": "BOOK, FILM or TV_SERIES: narrows provider candidates.",
            },
        ),
        RouteTool(
            name="catalog_add_holding",
            description=ADD_HOLDING_DESCRIPTION,
            method="POST",
            path="/holdings",
            body_model=HoldingCreateRequest,
            run=_pipeline_runner(lambda s, p, _pl: AddHolding(s, p.body)),
            output=outputs("POST", "/holdings"),
            annotations=_WRITE,
            arg_descriptions={
                "release_id": "The Release id (catalog_get_work releases[] or "
                "catalog_resolve_barcode matches).",
                "evidence": "{identifiers: [{scheme, value}]}: codes read from the item itself; "
                "only a code stored on the Release counts.",
                **holding_args,
            },
        ),
        RouteTool(
            name="catalog_update_holding",
            description=UPDATE_HOLDING_DESCRIPTION,
            method="PATCH",
            path="/holdings/{id}",
            body_model=HoldingPatch,
            run=_pipeline_runner(
                lambda s, p, _pl: UpdateHolding(s, cast("str", p.path_id), p.body, if_match=None)
            ),
            output=outputs("PATCH", "/holdings/{id}"),
            annotations=_UPDATE,
            path_arg=PathArg("holding_id", f"The Holding id ({_ID}, from catalog_get_holding)."),
            required=("expected_revision",),
            arg_descriptions={
                "expected_revision": "The Holding's current revision (catalog_get_holding).",
                "release_id": "Re-point the copy to another Release (reviewed).",
                **holding_args,
            },
        ),
        RouteTool(
            name="catalog_create_entry",
            description=CREATE_ENTRY_DESCRIPTION,
            method="POST",
            path="/catalog-entries",
            body_model=CatalogEntryRequest,
            run=_pipeline_runner(lambda s, p, _pl: CreateCatalogEntry(s, p.body)),
            output=outputs("POST", "/catalog-entries"),
            annotations=_WRITE,
            arg_descriptions={
                "acknowledge_duplicates": "Resend true only after the human confirmed a "
                "POSSIBLE_DUPLICATE is a different item (reviewed for an agent).",
                "evidence": "{identifiers: [{scheme, value}]}: codes read from the item itself.",
                "attach_analysis_image": "Omit: keeping a person's AI photo is for that person "
                "in the web UI (an agent gets 403 HUMAN_REQUIRED).",
            },
        ),
        RouteTool(
            name="catalog_record_reading",
            description=RECORD_READING_DESCRIPTION,
            method="POST",
            path="/activity-sessions",
            body_model=ActivitySessionCreate,
            run=_activity_runner("READ"),
            output=outputs("POST", "/activity-sessions"),
            annotations=_WRITE,
            arg_descriptions=activity_args,
            overrides={"state": {"type": "string", "enum": list(activity_rules.READ_STATES)}},
        ),
        RouteTool(
            name="catalog_record_viewing",
            description=RECORD_VIEWING_DESCRIPTION,
            method="POST",
            path="/activity-sessions",
            body_model=ActivitySessionCreate,
            run=_activity_runner("WATCH"),
            output=outputs("POST", "/activity-sessions"),
            annotations=_WRITE,
            arg_descriptions=activity_args,
            overrides={"state": {"type": "string", "enum": list(activity_rules.WATCH_STATES)}},
        ),
        RouteTool(
            name="catalog_propose_change",
            description=PROPOSE_CHANGE_DESCRIPTION,
            method="POST",
            path="/proposals",
            body_model=ProposalCreate,
            run=_pipeline_runner(lambda s, p, pl: SubmitProposal(s, p.body, pl.review_policy)),
            output=outputs("POST", "/proposals"),
            annotations=_WRITE,
            arg_descriptions={
                "rationale": "Why this change is right (<=4000 characters), for the reviewer.",
                "confidence_category": "Copy it from details.proposal; never claim "
                "EXACT_IDENTIFIER yourself.",
                "evidence": "{identifiers, image_ids, provider_refs, notes} shown to the "
                "reviewer; it is not proof.",
                "operations": "1-20 typed operations, applied together on approval.",
            },
        ),
    ]
