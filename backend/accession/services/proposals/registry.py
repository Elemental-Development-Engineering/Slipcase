"""The closed set of proposable commands (api-contract §13.1 P2, §13.4 table).

Each :class:`OperationSpec` turns a stored operation (``command``, ``target_*``,
``expected_revision``, ``payload``) back into the real domain :class:`Command`, validating the
payload with the request schema of the route the command mirrors. A proposal is therefore
never anything but these commands with these bodies: no SQL, no code, no generic patch.

**Declaring a command proposable** means adding an entry to :data:`OPERATION_SPECS` (and its
name to :data:`accession.schemas.proposals.PROPOSABLE_COMMANDS`): the payload model, which
target types it takes (none for a create) and a builder. The command must be revisioned or
create-only (INV-28), and its ``proposal_operation`` must emit exactly what the builder takes.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final

from pydantic import BaseModel, ValidationError
from sqlalchemy import text
from sqlalchemy.orm import Session

from accession.config import Settings
from accession.errors import AppError, FieldError, validation_failed
from accession.schemas.catalog import (
    CatalogEntryRequest,
    HoldingCreateRequest,
    HoldingPatch,
    ReleaseCreateRequest,
    ReleasePatch,
    WorkCreateRequest,
    WorkPatch,
)
from accession.schemas.common import WriteModel
from accession.schemas.identifiers import IdentifierAttachRequest
from accession.schemas.intake import IntakeCommitRequest
from accession.schemas.proposals import PROPOSABLE_COMMANDS
from accession.services.catalog import detail
from accession.services.catalog.commands import (
    AddHolding,
    AddRelease,
    AddWork,
    CreateCatalogEntry,
    UpdateHolding,
    UpdatePreState,
    UpdateRelease,
    UpdateWork,
)
from accession.services.catalog.identifiers import (
    AttachIdentifier,
    DeleteIdentifier,
    DeletePreState,
    OwnerState,
)
from accession.services.intake import CommitIntake
from accession.services.pipeline import Command

__all__ = [
    "OPERATION_SPECS",
    "DeleteIdentifierPayload",
    "Loc",
    "Operation",
    "OperationSpec",
    "base_references",
    "build_command",
    "current_revision",
    "operation_diff",
    "spec_for",
]

Loc = tuple[str | int, ...]
#: Revisioned tables by entity type (base revisions, api-contract §13.1 P5).
REVISIONED: Final[Mapping[str, str]] = {
    "work": "works",
    "release": "releases",
    "holding": "holdings",
}
#: Payload keys that name an existing revisioned entity.
_REFERENCE_KEYS: Final[Mapping[str, str]] = {
    "work_id": "work",
    "release_id": "release",
    "holding_id": "holding",
}


@dataclass(frozen=True, slots=True)
class Operation:
    """A proposal operation as stored (or as submitted, before validation)."""

    command: str
    target_entity_type: str | None
    target_id: str | None
    expected_revision: int | None
    payload: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {
            "command": self.command,
            "target_entity_type": self.target_entity_type,
            "target_id": self.target_id,
            "expected_revision": self.expected_revision,
            "payload": dict(self.payload),
        }

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> Operation:
        return cls(
            command=str(data["command"]),
            target_entity_type=data.get("target_entity_type"),
            target_id=data.get("target_id"),
            expected_revision=data.get("expected_revision"),
            payload=dict(data.get("payload") or {}),
        )


Builder = Callable[[Settings, Operation, Any], Command]


class DeleteIdentifierPayload(WriteModel):
    """``DeleteIdentifier`` takes no body (``DELETE /identifiers/{id}``)."""


@dataclass(frozen=True, slots=True)
class OperationSpec:
    name: str
    payload_model: type[BaseModel]
    #: Target entity types it takes; empty = a create (no target, no expected revision).
    target_types: tuple[str, ...]
    build: Builder
    #: Payload fields the operation must not carry (the precondition is the operation's).
    forbidden_payload_keys: frozenset[str] = frozenset()

    @property
    def is_create(self) -> bool:
        return not self.target_types


def _if_match(op: Operation) -> str | None:
    return f'"{op.expected_revision}"' if op.expected_revision is not None else None


def _owner_kind(target_type: str | None) -> Any:
    return "WORK" if target_type == "work" else "RELEASE"


OPERATION_SPECS: Final[Mapping[str, OperationSpec]] = {
    spec.name: spec
    for spec in (
        OperationSpec(
            "CreateCatalogEntry",
            CatalogEntryRequest,
            (),
            lambda s, op, p: CreateCatalogEntry(s, p),
        ),
        OperationSpec("AddWork", WorkCreateRequest, (), lambda s, op, p: AddWork(s, p)),
        OperationSpec(
            "UpdateWork",
            WorkPatch,
            ("work",),
            lambda s, op, p: UpdateWork(s, str(op.target_id), p, if_match=_if_match(op)),
            frozenset({"expected_revision"}),
        ),
        OperationSpec("AddRelease", ReleaseCreateRequest, (), lambda s, op, p: AddRelease(s, p)),
        OperationSpec(
            "UpdateRelease",
            ReleasePatch,
            ("release",),
            lambda s, op, p: UpdateRelease(s, str(op.target_id), p, if_match=_if_match(op)),
            frozenset({"expected_revision"}),
        ),
        OperationSpec("AddHolding", HoldingCreateRequest, (), lambda s, op, p: AddHolding(s, p)),
        OperationSpec(
            "UpdateHolding",
            HoldingPatch,
            ("holding",),
            lambda s, op, p: UpdateHolding(s, str(op.target_id), p, if_match=_if_match(op)),
            frozenset({"expected_revision"}),
        ),
        OperationSpec(
            "AttachIdentifier",
            IdentifierAttachRequest,
            ("release", "work"),
            lambda s, op, p: AttachIdentifier(
                s,
                _owner_kind(op.target_entity_type),
                str(op.target_id),
                p,
                if_match=_if_match(op),
            ),
            frozenset({"expected_revision"}),
        ),
        OperationSpec(
            "DeleteIdentifier",
            DeleteIdentifierPayload,
            ("identifier",),
            lambda s, op, p: DeleteIdentifier(s, str(op.target_id), if_match=_if_match(op)),
        ),
        OperationSpec(
            "CommitIntake",
            IntakeCommitRequest,
            (),
            lambda s, op, p: CommitIntake(s, p, require_idempotency_key=False),
        ),
    )
}

if tuple(OPERATION_SPECS) != PROPOSABLE_COMMANDS:  # pragma: no cover - import-time guard
    raise RuntimeError("OPERATION_SPECS and PROPOSABLE_COMMANDS disagree")


def spec_for(command: str) -> OperationSpec | None:
    return OPERATION_SPECS.get(command)


def _invalid(loc: Loc, code: str, message: str) -> AppError:
    return validation_failed([FieldError(loc, code, message)], reason=code)


def build_command(settings: Settings, op: Operation, loc: Loc) -> Command:
    """The domain command of ``op``; ``422`` for an unknown command, a wrong target shape or a
    payload its route schema rejects (``loc`` is the operation's location in the request)."""
    spec = spec_for(op.command)
    if spec is None:
        raise _invalid(
            (*loc, "command"),
            "command_not_proposable",
            f"{op.command!r} cannot be proposed; use one of {', '.join(PROPOSABLE_COMMANDS)}.",
        )
    if spec.is_create:
        if op.target_id is not None or op.target_entity_type is not None:
            raise _invalid(
                (*loc, "target_id"),
                "target_not_allowed",
                f"{op.command} creates a resource: send no target and no expected_revision.",
            )
        if op.expected_revision is not None:
            raise _invalid(
                (*loc, "expected_revision"),
                "target_not_allowed",
                f"{op.command} creates a resource: send no expected_revision.",
            )
    else:
        if op.target_id is None or op.target_entity_type not in spec.target_types:
            raise _invalid(
                (*loc, "target_id"),
                "target_required",
                f"{op.command} needs target_entity_type "
                f"{' or '.join(spec.target_types)} and target_id.",
            )
        if op.expected_revision is None:
            raise _invalid(
                (*loc, "expected_revision"),
                "expected_revision_required",
                f"{op.command} must name the revision it expects (INV-28).",
            )
    bad = sorted(set(op.payload) & spec.forbidden_payload_keys)
    if bad:
        raise _invalid(
            (*loc, "payload", bad[0]),
            "use_operation_expected_revision",
            "Send the expected revision as the operation's expected_revision.",
        )
    try:
        payload = spec.payload_model.model_validate(op.payload)
    except ValidationError as exc:
        raise validation_failed(
            [
                FieldError((*loc, "payload", *e["loc"]), str(e["type"]), str(e["msg"]))
                for e in exc.errors()
            ]
        ) from exc
    return spec.build(settings, op, payload)


# --------------------------------------------------------------------------- describe


def current_revision(session: Session, entity_type: str, entity_id: str) -> int | None:
    table = REVISIONED.get(entity_type)
    if table is None:
        return None
    value = session.execute(
        text(f"SELECT revision FROM {table} WHERE id = :id"),  # noqa: S608 - fixed table names
        {"id": entity_id},
    ).scalar_one_or_none()
    return int(value) if value is not None else None


def _payload_references(value: Any) -> Iterable[tuple[str, str]]:
    if isinstance(value, Mapping):
        for key, item in value.items():
            entity = _REFERENCE_KEYS.get(str(key))
            if entity is not None and isinstance(item, str):
                yield entity, item
            else:
                yield from _payload_references(item)
    elif isinstance(value, list):
        for item in value:
            yield from _payload_references(item)


def base_references(op: Operation, pre_state: Any) -> list[tuple[str, str]]:
    """Every existing revisioned entity ``op`` targets or relies on (api-contract §13.1 P5)."""
    refs: list[tuple[str, str]] = []

    def add(entity_type: str, entity_id: str) -> None:
        if entity_type in REVISIONED and (entity_type, entity_id) not in refs:
            refs.append((entity_type, entity_id))

    if isinstance(pre_state, DeletePreState):
        add(pre_state.owner.kind.lower(), pre_state.owner.id)
    elif isinstance(pre_state, OwnerState):
        add(pre_state.kind.lower(), pre_state.id)
    elif op.target_entity_type is not None and op.target_id is not None:
        add(op.target_entity_type, op.target_id)
    for entity_type, entity_id in _payload_references(op.payload):
        add(entity_type, entity_id)
    return refs


def operation_diff(op: Operation, pre_state: Any, before: Any = None) -> list[dict[str, Any]]:
    """Field-level ``[{field, original, proposed}]`` from the pre-change state.

    ``before`` is the same operation's pre-change state read before *any* operation of the
    proposal was staged: an update's ``original`` is then the stored value before the proposal,
    not the value an earlier operation of the same proposal would leave (api-contract §13.3)."""
    if isinstance(pre_state, UpdatePreState):
        values = before.values if isinstance(before, UpdatePreState) else pre_state.values
        return [
            {"field": key, "original": values.get(key), "proposed": value}
            for key, value in pre_state.changes.items()
        ]
    if isinstance(pre_state, DeletePreState):
        return [
            {
                "field": "identifier",
                "original": detail.identifier_view(pre_state.identifier),
                "proposed": None,
            }
        ]
    if isinstance(pre_state, OwnerState):
        return [{"field": "identifiers", "original": None, "proposed": dict(op.payload)}]
    return [
        {"field": key, "original": None, "proposed": value} for key, value in op.payload.items()
    ]
