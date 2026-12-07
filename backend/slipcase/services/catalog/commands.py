"""Public catalog command interface."""

from slipcase.services.catalog.command_base import (
    CatalogCommand,
    UpdatePreState,
    check_revision,
    created,
    expected_revision,
    not_found,
    parse_if_match,
)
from slipcase.services.catalog.entry_commands import CreateCatalogEntry, EntryPreState
from slipcase.services.catalog.holding_commands import HOLDING_FIELDS, AddHolding, UpdateHolding
from slipcase.services.catalog.release_commands import RELEASE_FIELDS, AddRelease, UpdateRelease
from slipcase.services.catalog.work_commands import WORK_FIELDS, AddWork, UpdateWork

__all__ = [
    "HOLDING_FIELDS",
    "RELEASE_FIELDS",
    "WORK_FIELDS",
    "AddHolding",
    "AddRelease",
    "AddWork",
    "CatalogCommand",
    "CreateCatalogEntry",
    "EntryPreState",
    "UpdateHolding",
    "UpdatePreState",
    "UpdateRelease",
    "UpdateWork",
    "check_revision",
    "created",
    "expected_revision",
    "not_found",
    "parse_if_match",
]
