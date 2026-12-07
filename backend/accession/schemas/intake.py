"""Scan intake shapes (api-contract §9; plan §5.3, M3-04, M3-06, M3-09).

* :class:`ResolveRequest` / :class:`ResolveResult` — ``POST /api/v1/intake/resolve``: classify a
  scanned or typed code and list every local match. Read-only.
* :class:`ResolveBatchRequest` / :class:`ResolveBatchResponse` — ``POST /intake/resolve-batch``:
  up to 50 resolves, one result or one error object per code, in input order.
* :class:`IntakeCommitRequest` / :class:`IntakeCommitResponse` — ``POST /intake/commit``: the
  ``catalog-entries`` body plus the ``scan``; the server classifies the scan itself and stores
  it on the Release in the same transaction.

``symbology`` is free text here (decoders name symbologies differently, ADR-0012): it is evidence
for the classifier, never truth. A symbology that declares an add-on (``EAN-13+5``) gives
``400 INVALID_IDENTIFIER`` with ``ADDON_SYMBOLOGY_UNSUPPORTED``; the add-on goes in ``addon``.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, ValidationInfo, field_validator
from pydantic_core import PydanticCustomError

from accession.domain.catalog import IdentifierSource
from accession.domain.identifier_rules import BARCODE_INPUT_SCHEMES
from accession.domain.identifiers import split_addon
from accession.schemas.catalog import (
    CatalogEntryCreated,
    CatalogEntryRequest,
    CatalogEntryResponse,
)
from accession.schemas.common import ErrorObject, WarningModel, WriteModel
from accession.schemas.fields import StrictBool
from accession.schemas.identifiers import (
    AddonDigits,
    IdentifierClassification,
    IdentifierMatch,
    IdentifierValue,
    IdentifierView,
    InputScheme,
)
from accession.schemas.metadata import MetadataCandidateView

__all__ = [
    "MAX_BATCH_CODES",
    "IntakeCommitCreated",
    "IntakeCommitRequest",
    "IntakeCommitResponse",
    "IntakeScan",
    "MatchStatus",
    "MediaHint",
    "NormalizedIdentifier",
    "ResolveBatchError",
    "ResolveBatchRequest",
    "ResolveBatchResponse",
    "ResolveInput",
    "ResolveRequest",
    "ResolveResult",
]

MAX_BATCH_CODES = 50

MediaHint = Literal["BOOK", "FILM", "TV_SERIES"]
MatchStatus = Literal["OWNED", "KNOWN_RELEASE", "CANDIDATES", "NONE"]
ScanSymbology = Annotated[str, StringConstraints(min_length=1, max_length=32)]


def _blank(value: str) -> str:
    if not value.strip():
        raise PydanticCustomError("blank_identifier", "The code is empty.")
    return value


def _addon(value: str | None, info: ValidationInfo, *, barcode: bool) -> str | None:
    """``addon`` is only for barcodes, and a typed add-on token must agree with it."""
    if value is None:
        return value
    if not barcode:
        raise PydanticCustomError("addon_requires_barcode", "Only barcodes have add-ons.")
    raw = info.data.get("raw_code")
    if isinstance(raw, str):
        typed = split_addon(raw, info.data.get("symbology"))[1]
        if typed is not None and typed != value:
            raise PydanticCustomError(
                "addon_conflict",
                "raw_code ends in add-on {typed} but addon is {addon}; send one of them.",
                {"typed": typed, "addon": value},
            )
    return value


class ResolveRequest(WriteModel):
    """One code to resolve. Only ``raw_code`` is classified; ``addon`` is echoed, never matched.

    ``scheme`` is optional: omit it for a barcode or ISBN (the digits decide). Give a provider
    scheme (``TMDB_MOVIE``, ``OPEN_LIBRARY_WORK``, …) or ``CUSTOM`` to look up such an ID; a
    declared ``UPC_E``/``EAN_8`` only breaks the 8-digit tie when no ``symbology`` is given.
    """

    raw_code: IdentifierValue
    symbology: ScanSymbology | None = None
    scheme: InputScheme | None = None
    addon: AddonDigits | None = None
    media_hint: MediaHint | None = None

    @field_validator("raw_code")
    @classmethod
    def _raw(cls, value: str) -> str:
        return _blank(value)

    @field_validator("addon")
    @classmethod
    def _addon_field(cls, value: str | None, info: ValidationInfo) -> str | None:
        scheme = info.data.get("scheme")
        return _addon(value, info, barcode=scheme is None or scheme in BARCODE_INPUT_SCHEMES)


class ResolveBatchRequest(WriteModel):
    """``POST /intake/resolve-batch``: 1-50 resolve inputs (``422`` outside that range)."""

    codes: Annotated[list[ResolveRequest], Field(min_length=1, max_length=MAX_BATCH_CODES)]


class ResolveInput(BaseModel):
    """Echo of the request. ``addon`` is the separately sent add-on, else a typed one."""

    raw: str
    symbology: str | None
    addon: str | None
    media_hint: MediaHint | None
    scheme: InputScheme | None


class NormalizedIdentifier(BaseModel):
    """One equivalent form of the code (canonical first, then the input and equivalent forms)."""

    scheme: InputScheme
    value: str


class ResolveResult(BaseModel):
    """``200`` of ``POST /intake/resolve`` (api-contract §9.1).

    ``matches`` are **all** local matches (plan §5.3 rule 4), Releases first. ``candidates`` are
    staged provider candidates (M4, api-contract §11.1): only when no local Release matches and a
    provider is enabled; always ``[]`` from ``resolve-batch``.
    """

    input: ResolveInput
    classification: IdentifierClassification
    normalized_identifiers: list[NormalizedIdentifier]
    match_status: MatchStatus
    matches: list[IdentifierMatch]
    candidates: list[MetadataCandidateView]
    needs_review: bool
    warnings: list[WarningModel]


class ResolveBatchError(BaseModel):
    """A code that could not be resolved: the error object the single route would return."""

    error: ErrorObject


class ResolveBatchResponse(BaseModel):
    """``200`` of ``POST /intake/resolve-batch``: one item per code, in input order."""

    results: list[ResolveResult | ResolveBatchError]


class IntakeScan(WriteModel):
    """The scan being committed. The server classifies ``raw_code`` itself (as in resolve).

    ``source`` defaults to ``OPTICAL_SCAN`` when a ``symbology`` is given, else
    ``MANUAL_ENTRY``. ``accept_invalid`` stores a wrong-check-digit code as a flagged
    ``CUSTOM``/``INVALID_CHECKSUM`` identifier (never for unsupported input).
    """

    raw_code: IdentifierValue
    symbology: ScanSymbology | None = None
    addon: AddonDigits | None = None
    media_hint: MediaHint | None = None
    source: IdentifierSource | None = None
    accept_invalid: StrictBool = False

    @field_validator("raw_code")
    @classmethod
    def _raw(cls, value: str) -> str:
        return _blank(value)

    @field_validator("addon")
    @classmethod
    def _addon_field(cls, value: str | None, info: ValidationInfo) -> str | None:
        return _addon(value, info, barcode=True)


class IntakeCommitRequest(CatalogEntryRequest):
    """``POST /intake/commit``: the ``catalog-entries`` body (§8.5, §8.15) plus ``scan``."""

    scan: IntakeScan


class IntakeCommitCreated(CatalogEntryCreated):
    #: True when the scanned identifier was stored by this commit.
    identifier: bool


class IntakeCommitResponse(CatalogEntryResponse):
    """``201`` of ``POST /intake/commit``: the ``catalog-entries`` response plus the scanned
    identifier as stored on the Release."""

    identifier: IdentifierView
    created: IntakeCommitCreated
