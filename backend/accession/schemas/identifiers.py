"""Identifier request and response shapes (api-contract §8.16; domain-model §4.4, §6).

The rules behind them live in :mod:`accession.domain.identifier_rules`; these models only check
shape. A value is kept exactly as sent (``raw_value``); classification and canonicalisation are
the service's job, so a bad check digit is a ``400 INVALID_IDENTIFIER`` from the service, not a
``422`` from here.
"""

from __future__ import annotations

import json
from typing import Annotated, Any, Literal

from pydantic import BaseModel, StringConstraints, ValidationInfo, field_validator
from pydantic_core import PydanticCustomError

from accession.domain.catalog import IdentifierSource, MetadataState, Symbology
from accession.domain.identifier_rules import BARCODE_INPUT_SCHEMES
from accession.domain.identifiers import split_addon
from accession.schemas.common import DryRunFields, WarningModel, WriteModel
from accession.schemas.fields import CustomLabel, Revision, SourceDetail, StrictBool

__all__ = [
    "MAX_EVIDENCE_BYTES",
    "IdentifierAttachRequest",
    "IdentifierAttachResponse",
    "IdentifierClassification",
    "IdentifierDeleteResponse",
    "IdentifierInput",
    "IdentifierLookupInput",
    "IdentifierLookupResponse",
    "IdentifierMatch",
    "IdentifierOwnerRef",
    "IdentifierSummary",
    "IdentifierView",
    "InputScheme",
    "StoredScheme",
]

StoredScheme = Literal[
    "ISBN_13",
    "UPC_A",
    "EAN_13",
    "EAN_8",
    "GTIN_14",
    "OPEN_LIBRARY_WORK",
    "OPEN_LIBRARY_EDITION",
    "GOOGLE_BOOKS_VOLUME",
    "TMDB_MOVIE",
    "TMDB_TV",
    "CUSTOM",
]
InputScheme = Literal[
    "ISBN_10",
    "ISBN_13",
    "UPC_A",
    "UPC_E",
    "EAN_13",
    "EAN_8",
    "GTIN_14",
    "OPEN_LIBRARY_WORK",
    "OPEN_LIBRARY_EDITION",
    "GOOGLE_BOOKS_VOLUME",
    "TMDB_MOVIE",
    "TMDB_TV",
    "CUSTOM",
]
StoredValidationState = Literal["VALID", "UNCHECKED", "INVALID_CHECKSUM"]

#: Serialized ``evidence`` limit (JSON, UTF-8). Evidence is a note, not a provider payload.
MAX_EVIDENCE_BYTES = 4096

IdentifierValue = Annotated[str, StringConstraints(min_length=1, max_length=64)]
AddonDigits = Annotated[str, StringConstraints(pattern=r"^(?:[0-9]{2}|[0-9]{5})$")]


class IdentifierInput(WriteModel):
    """One identifier to attach (``identifiers[]`` items and the attach routes' body).

    ``value`` is kept verbatim as ``raw_value`` (separators included; a typed add-on token is
    split off into ``evidence.addon``). ``addon`` is a separately read EAN-2/EAN-5 add-on.
    ``accept_invalid`` stores a wrong-check-digit barcode as ``CUSTOM``/``INVALID_CHECKSUM``
    (Release owners only; never for unsupported input).
    """

    scheme: InputScheme
    value: IdentifierValue
    symbology: Symbology | None = None
    source: IdentifierSource = "MANUAL_ENTRY"
    source_detail: SourceDetail = None
    custom_label: CustomLabel = None
    evidence: dict[str, Any] | None = None
    addon: AddonDigits | None = None
    accept_invalid: StrictBool = False

    @field_validator("value")
    @classmethod
    def _value(cls, value: str) -> str:
        if not value.strip():
            raise PydanticCustomError("blank_identifier", "The identifier value is empty.")
        return value

    @field_validator("symbology", "custom_label", "addon", "accept_invalid", "evidence")
    @classmethod
    def _fits_scheme(cls, value: Any, info: ValidationInfo) -> Any:
        scheme = info.data.get("scheme")
        if scheme is None or value is None or value is False:
            return value
        barcode = scheme in BARCODE_INPUT_SCHEMES
        name = info.field_name
        if name == "custom_label" and scheme != "CUSTOM":
            raise PydanticCustomError(
                "custom_label_requires_custom", "custom_label is only for CUSTOM identifiers."
            )
        if name == "symbology" and not (barcode or scheme == "CUSTOM"):
            raise PydanticCustomError(
                "symbology_requires_barcode", "Only barcodes and CUSTOM codes have a symbology."
            )
        if name == "addon" and not barcode:
            raise PydanticCustomError("addon_requires_barcode", "Only barcodes have add-ons.")
        if name == "addon" and isinstance(raw := info.data.get("value"), str):
            typed = split_addon(raw, info.data.get("symbology"))[1]
            if typed is not None and typed != value:
                raise PydanticCustomError(
                    "addon_conflict",
                    "value ends in add-on {typed} but addon is {addon}; send one of them.",
                    {"typed": typed, "addon": value},
                )
        if name == "accept_invalid" and not barcode:
            raise PydanticCustomError(
                "accept_invalid_requires_barcode",
                "accept_invalid applies only to barcodes with a check digit.",
            )
        if name == "evidence":
            size = len(json.dumps(value, separators=(",", ":")).encode())
            if size > MAX_EVIDENCE_BYTES:
                raise PydanticCustomError(
                    "evidence_too_large", "evidence is limited to 4096 bytes of JSON."
                )
            if "addon" in value:
                raise PydanticCustomError(
                    "evidence_addon_reserved", "Send an add-on in the addon field."
                )
        return value


class IdentifierAttachRequest(IdentifierInput):
    """``POST /releases/{id}/identifiers`` and ``POST /works/{id}/identifiers``.

    ``expected_revision`` (or ``If-Match``) is optional here: when given it must equal the
    owner's current revision.
    """

    expected_revision: Revision | None = None


class IdentifierSummary(BaseModel):
    """Compact form inside ``ReleaseSummary``/``WorkSummary`` lists."""

    id: str
    scheme: StoredScheme
    normalized_value: str
    isbn_10: str | None


class IdentifierView(BaseModel):
    """A stored identifier (``match_key`` is internal and never returned)."""

    id: str
    scheme: StoredScheme
    input_scheme: InputScheme | None
    raw_value: str
    normalized_value: str
    isbn_10: str | None
    symbology: Symbology | None
    source: IdentifierSource
    source_detail: str | None
    custom_label: str | None
    validation_state: StoredValidationState
    evidence: dict[str, Any] | None
    created_at: str
    created_by: str


class IdentifierOwnerRef(BaseModel):
    """The Work or Release an identifier belongs to, after the change."""

    kind: Literal["RELEASE", "WORK"]
    id: str
    revision: int
    ui_url: str


class IdentifierAttachResponse(DryRunFields):
    """``201`` (attached) or ``200`` (already attached: ``created: false``)."""

    identifier: IdentifierView
    owner: IdentifierOwnerRef
    created: bool
    warnings: list[WarningModel]


class IdentifierDeleteResponse(DryRunFields):
    """``200`` from ``DELETE /identifiers/{id}``: the removed row and the owner's new revision."""

    identifier: IdentifierView
    owner: IdentifierOwnerRef
    warnings: list[WarningModel]


class IdentifierLookupInput(BaseModel):
    """Echo of the lookup query."""

    scheme: InputScheme | None
    value: str
    symbology: Symbology | None


class IdentifierClassification(BaseModel):
    """Same shape as ``classification`` in the resolve result (api-contract §9)."""

    input_scheme: InputScheme | None
    scheme: StoredScheme
    normalized_value: str
    validation_state: StoredValidationState
    isbn_10: str | None


class IdentifierMatch(BaseModel):
    """One local match (api-contract §9 ``matches[]`` plus the matched identifier)."""

    kind: Literal["RELEASE", "WORK"]
    release_id: str | None
    work_ids: list[str]
    label: str
    metadata_state: MetadataState
    confidence: Literal["EXACT_IDENTIFIER"]
    source: Literal["local"]
    identifier_id: str
    scheme: StoredScheme
    normalized_value: str
    owned_holding_count: int
    ui_url: str


class IdentifierLookupResponse(BaseModel):
    """``GET /identifiers/lookup``: every local match (unpaginated; plan §5.3 rule 4)."""

    input: IdentifierLookupInput
    classification: IdentifierClassification
    matches: list[IdentifierMatch]
    warnings: list[WarningModel]
