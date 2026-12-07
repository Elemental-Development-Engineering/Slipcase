"""Scan intake: local resolve, batch resolve and the atomic commit (api-contract §9; plan §5.3).

* :func:`resolve` — ``POST /api/v1/intake/resolve`` (M3-04). Classifies the code
  (:func:`accession.domain.identifiers.classify` with the ``media_hint`` as classifier hint),
  then lists **every** local match with the domain-model §6 lookup rule (barcodes by GTIN-14
  ``match_key``; provider/``CUSTOM`` IDs by scheme + value). It never calls a provider, so it
  works offline, and ``candidates`` is ``[]`` here. Since M4 the route then hands a result with
  no local Release match to :func:`accession.services.metadata.resolve_candidates`, which asks
  the enabled providers and fills ``candidates`` (api-contract §11.2, "Intake resolve"); with
  providers off it stays ``[]``.
* :func:`resolve_batch` — ``POST /intake/resolve-batch`` (M3-09): per-code results or error
  objects, in input order. Read-only like :func:`resolve`.
* :class:`CommitIntake` — ``POST /intake/commit`` (M3-06): the ``catalog-entries`` command
  (:class:`~accession.services.catalog.commands.CreateCatalogEntry`) plus the scanned identifier,
  in one pipeline transaction. The server classifies the scan itself. A new Release gets the
  identifier in its ``identifiers``; an existing Release gets it attached unless it is already
  there. If the code is already on a *different* Release, the commit is ``409
  POSSIBLE_DUPLICATE`` until ``acknowledge_duplicates`` (two phones scanning the same new item).
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Mapping, Sequence
from typing import Any, ClassVar, Final

from sqlalchemy.orm import Session

from accession.config import Settings
from accession.db.models import Release
from accession.domain.catalog import IdentifierSource, Symbology
from accession.domain.identifier_rules import (
    BARCODE_INPUT_SCHEMES,
    IdentifierRejected,
    LookupKey,
    PreparedIdentifier,
    isbn10_for_display,
    lookup_key,
    prepare_identifier,
    reading_keys,
    rejection,
)
from accession.domain.identifiers import (
    WARN_AMBIGUOUS_8_DIGIT,
    ClassifiedIdentifier,
    Hint,
    ValidationState,
    classify,
)
from accession.errors import AppError, ErrorCode, FieldError, error_body, validation_failed
from accession.schemas.catalog import (
    CatalogEntryRequest,
    ClaimEvidence,
    EvidenceIdentifier,
    NewReleaseInput,
)
from accession.schemas.identifiers import IdentifierInput
from accession.schemas.intake import (
    IntakeCommitRequest,
    IntakeScan,
    ResolveBatchRequest,
    ResolveRequest,
)
from accession.security.actor import Scope
from accession.services.catalog import children, detail
from accession.services.catalog.children import IdentifierPlan
from accession.services.catalog.commands import CatalogCommand, CreateCatalogEntry, EntryPreState
from accession.services.catalog.identifiers import classification_view, local_matches
from accession.services.catalog.views import UiLinks
from accession.services.pipeline import CommandContext, CommandResult

__all__ = [
    "MEDIA_HINTS",
    "CommitIntake",
    "classify_scan",
    "normalized_forms",
    "resolve",
    "resolve_batch",
    "scan_identifier",
    "stored_symbology",
]

Loc = tuple[str | int, ...]

#: ``media_hint`` → classifier hint (api-contract §9): ``null`` → ``any``.
MEDIA_HINTS: Final[Mapping[str, Hint]] = {"BOOK": "book", "FILM": "video", "TV_SERIES": "video"}

WARN_TRY_INSIDE_ISBN: Final = "TRY_INSIDE_ISBN"
TRY_INSIDE_ISBN_MESSAGE: Final = (
    "This UPC did not match a book. Mass-market paperbacks often print the ISBN barcode inside "
    "the front cover or on the back page; scan that instead."
)

#: Specific messages for the classifier's rejection codes (the first one present wins).
REJECTION_MESSAGES: Final[Mapping[str, str]] = {
    "EMPTY_INPUT": "The code is empty.",
    "ADDON_SYMBOLOGY_UNSUPPORTED": (
        "The symbology declares an add-on. Send the main code in raw_code and the 2- or 5-digit "
        "add-on in addon."
    ),
    "ADDON_ONLY_SCAN": "Only the 2- or 5-digit add-on was read. Rescan the main barcode.",
    "POSSIBLE_ADDON_UNCONFIRMED": (
        "This looks like a barcode with its add-on run together. Rescan, or send the main code "
        "alone with the add-on in addon."
    ),
    "X_ONLY_VALID_AS_ISBN10_CHECK_DIGIT": "X is only valid as the last character of an ISBN-10.",
    "UNRECOGNIZED_CHARACTERS": (
        "The code has characters that are not digits. Send the digits printed under the barcode, "
        "or give the scheme of a provider ID."
    ),
    "UNSUPPORTED_LENGTH": "A barcode or ISBN has 8, 10, 12, 13 or 14 digits.",
    "UPCE_UNSUPPORTED_NUMBER_SYSTEM": (
        "This UPC-E does not start with 0 or 1, so it cannot be expanded to a UPC-A."
    ),
    "GTIN14_VARIABLE_MEASURE": (
        "A GTIN-14 starting with 9 marks a variable-measure item, not a catalog identifier."
    ),
}
_UNSUPPORTED_HINT: Final = "Rescan, or type the digits printed under the barcode."
_CHECKSUM_RESOLVE_HINT: Final = (
    "Rescan the barcode. To keep the printed code anyway, commit it with "
    "scan.accept_invalid: true (stored as a flagged CUSTOM identifier)."
)
_CHECKSUM_COMMIT_HINT: Final = (
    "Rescan the barcode; to keep the printed code anyway, resend with scan.accept_invalid: true."
)

#: Symbology names as decoders report them (``ean_13``, ``EAN-13``, ``upc_e``…) → stored enum.
_SYMBOLOGY_KEYS: Final[Mapping[str, Symbology]] = {
    "ean13": "EAN_13",
    "ean8": "EAN_8",
    "upca": "UPC_A",
    "upce": "UPC_E",
    "itf14": "ITF_14",
    "itf": "ITF_14",
    "code128": "CODE_128",
}

_SYMBOLOGY_SUBSTRINGS: Final[tuple[tuple[str, Symbology], ...]] = (
    ("upce", "UPC_E"),
    ("ean8", "EAN_8"),
    ("ean13", "EAN_13"),
    ("upca", "UPC_A"),
    ("itf", "ITF_14"),
    ("code128", "CODE_128"),
)

#: Order of the non-canonical forms in ``normalized_identifiers``.
_FORM_ORDER: Final = ("ISBN_13", "ISBN_10", "UPC_A", "UPC_E", "EAN_13", "EAN_8", "GTIN_14")


def stored_symbology(symbology: str | None) -> Symbology | None:
    """The stored ``identifiers.symbology`` for a decoder symbology name (else ``OTHER``)."""
    if symbology is None:
        return None
    key = re.sub(r"[^a-z0-9]", "", symbology.lower())
    if key in _SYMBOLOGY_KEYS:
        return _SYMBOLOGY_KEYS[key]
    # Platform names such as ``org.gs1.UPC-E``, ``UPC-E0`` or ``FORMAT_EAN_8``: the same
    # substring test the classifier uses (``names_8_digit_symbology``), so the stored row keeps
    # the reading resolve showed (M3 review R4-01). 8-digit names are checked first.
    for needle, value in _SYMBOLOGY_SUBSTRINGS:
        if needle in key:
            return value
    return "OTHER"


def _warning(code: str, message: str | None = None) -> dict[str, Any]:
    return {
        "code": code,
        "message": message or children.WARNING_MESSAGES.get(code, code),
        "details": {},
    }


def _reject(
    classified: ClassifiedIdentifier, raw: str, declared: str | None, loc: Loc, *, commit: bool
) -> AppError:
    """``400 INVALID_IDENTIFIER`` for a code that is not ``VALID`` (details as in §8.16)."""
    exc = rejection(classified, raw, declared, loc)
    if classified.validation_state is ValidationState.INVALID_CHECKSUM:
        expected = exc.details.get("expected_check_digit")
        suffix = f" (expected {expected})" if expected is not None else ""
        if commit:
            message = (
                f"The check digit is wrong{suffix}. Rescan, or resend with "
                "scan.accept_invalid: true."
            )
        else:
            message = f"The check digit is wrong{suffix}. Rescan the barcode."
        hint = _CHECKSUM_COMMIT_HINT if commit else _CHECKSUM_RESOLVE_HINT
    else:
        code = next((w for w in classified.warnings if w in REJECTION_MESSAGES), None)
        message = REJECTION_MESSAGES[code] if code else "This value is not a supported identifier."
        hint = _UNSUPPORTED_HINT
    return AppError(400, ErrorCode.INVALID_IDENTIFIER, message, details=exc.details, hint=hint)


def classify_scan(
    raw_code: str,
    symbology: str | None,
    media_hint: str | None,
    loc: Loc,
    *,
    declared: str | None = None,
    allow_invalid: bool = False,
) -> ClassifiedIdentifier:
    """Classify a barcode/ISBN scan; ``400 INVALID_IDENTIFIER`` unless usable.

    ``declared`` (``UPC_E``/``EAN_8``) breaks the 8-digit tie when there is no ``symbology``.
    With ``allow_invalid`` an ``INVALID_CHECKSUM`` code is returned instead of rejected
    (commit with ``accept_invalid``); ``UNSUPPORTED`` input is always rejected.
    """
    hint_symbology = symbology
    if hint_symbology is None and declared in ("UPC_E", "EAN_8"):
        hint_symbology = declared
    classified = classify(raw_code, hint_symbology, MEDIA_HINTS.get(media_hint or "", "any"))
    state = classified.validation_state
    if state is ValidationState.VALID:
        return classified
    if state is ValidationState.INVALID_CHECKSUM and allow_invalid and classified.scheme:
        return classified
    raise _reject(classified, raw_code, declared, (*loc, "raw_code"), commit=allow_invalid)


# --------------------------------------------------------------------------- resolve


def normalized_forms(classified: ClassifiedIdentifier, key: LookupKey) -> list[dict[str, str]]:
    """Canonical form first, then the input form and the equivalents (ISBN-10 for a 978)."""
    assert key.scheme is not None and key.normalized_value is not None
    forms: list[tuple[str, str]] = [(key.scheme, key.normalized_value)]
    others: dict[str, str] = {k.value: v for k, v in classified.equivalents.items()}
    if classified.scheme is not None and classified.normalized_value is not None:
        others[classified.scheme.value] = classified.normalized_value  # the input form
    isbn10 = isbn10_for_display(key.scheme, key.normalized_value)
    if isbn10 is not None:
        others["ISBN_10"] = isbn10
    for scheme in _FORM_ORDER:
        value = others.get(scheme)
        if value is not None and (scheme, value) not in forms:
            forms.append((scheme, value))
    return [{"scheme": s, "value": v} for s, v in forms]


def _status(matches: Sequence[Mapping[str, Any]]) -> tuple[str, bool]:
    """``match_status`` and ``needs_review`` (api-contract §9.1)."""
    releases = [m for m in matches if m["kind"] == "RELEASE"]
    if releases:
        owned = any(m["owned_holding_count"] > 0 for m in releases)
        review = len(releases) > 1 or any(m["metadata_state"] != "VERIFIED" for m in releases)
        return ("OWNED" if owned else "KNOWN_RELEASE"), review
    if matches:
        # A Work-level match never identifies the retail Release (plan §5.3 rules 5-6).
        return "CANDIDATES", True
    return "NONE", False


def resolve(
    session: Session, links: UiLinks, request: ResolveRequest, loc: Loc = ("body",)
) -> dict[str, Any]:
    """``POST /intake/resolve`` for one code. Raises ``400 INVALID_IDENTIFIER``."""
    scheme = request.scheme
    warnings: list[dict[str, Any]] = []
    addon = request.addon
    if scheme is not None and scheme not in BARCODE_INPUT_SCHEMES:
        try:
            key = lookup_key(request.raw_code, scheme)
        except IdentifierRejected as exc:
            details = {**exc.details, "loc": [*loc, "raw_code"]}
            raise AppError(
                400,
                ErrorCode.INVALID_IDENTIFIER,
                exc.message,
                details=details,
                hint="Check the value and its scheme.",
            ) from exc
        assert key.scheme is not None and key.normalized_value is not None
        forms = [{"scheme": key.scheme, "value": key.normalized_value}]
    else:
        classified = classify_scan(
            request.raw_code, request.symbology, request.media_hint, loc, declared=scheme
        )
        canonical = classified.canonical()
        assert canonical is not None
        alt, loose = reading_keys(canonical[0].value, classified.match_keys[0], request.symbology)
        key = LookupKey(
            match_key=classified.match_keys[0],
            alt_match_keys=alt,
            loose_match_keys=loose,
            scheme=canonical[0].value,
            normalized_value=canonical[1],
            classification=classified,
        )
        forms = normalized_forms(classified, key)
        codes = list(classified.warnings)
        if alt and WARN_AMBIGUOUS_8_DIGIT not in codes:
            codes.append(WARN_AMBIGUOUS_8_DIGIT)  # a declared EAN_8 scheme without a symbology
        warnings = [_warning(code, children.CLASSIFIER_MESSAGES.get(code)) for code in codes]
        addon = addon if addon is not None else classified.addon
    matches = local_matches(session, links, key)
    status, needs_review = _status(matches)
    if (
        status == "NONE"
        and request.media_hint == "BOOK"
        and key.classification is not None
        and key.scheme == "UPC_A"
    ):
        warnings.append(_warning(WARN_TRY_INSIDE_ISBN, TRY_INSIDE_ISBN_MESSAGE))
    return {
        "input": {
            "raw": request.raw_code,
            "symbology": request.symbology,
            "addon": addon,
            "media_hint": request.media_hint,
            "scheme": scheme,
        },
        "classification": classification_view(key, scheme),
        "normalized_identifiers": forms,
        "match_status": status,
        "matches": matches,
        "candidates": [],
        "needs_review": needs_review,
        "warnings": warnings,
    }


def resolve_batch(
    session: Session, links: UiLinks, request: ResolveBatchRequest, request_id: str | None
) -> dict[str, Any]:
    """``POST /intake/resolve-batch``: one result or ``{"error": …}`` per code, in order."""
    results: list[dict[str, Any]] = []
    for index, item in enumerate(request.codes):
        try:
            results.append(resolve(session, links, item, ("body", "codes", index)))
        except AppError as exc:
            body = error_body(
                exc.code, exc.message, details=exc.details, hint=exc.hint, request_id=request_id
            )
            results.append(body)
    return {"results": results}


# --------------------------------------------------------------------------- commit


def scan_identifier(scan: IntakeScan) -> tuple[IdentifierInput, PreparedIdentifier]:
    """The identifier the scan stores (``400 INVALID_IDENTIFIER`` at ``body.scan.raw_code``)."""
    loc: Loc = ("body", "scan")
    classified = classify_scan(
        scan.raw_code, scan.symbology, scan.media_hint, loc, allow_invalid=scan.accept_invalid
    )
    assert classified.scheme is not None
    source: IdentifierSource = scan.source or (
        "OPTICAL_SCAN" if scan.symbology is not None else "MANUAL_ENTRY"
    )
    item = IdentifierInput.model_construct(
        scheme=classified.scheme.value,
        value=scan.raw_code,
        symbology=stored_symbology(scan.symbology),
        source=source,
        source_detail=None,
        custom_label=None,
        evidence=None,
        addon=scan.addon,
        accept_invalid=scan.accept_invalid,
    )
    try:
        prepared = prepare_identifier(children.to_domain(item), "RELEASE", loc)
    except IdentifierRejected as exc:  # pragma: no cover - classify_scan already decided
        details = {**exc.details, "loc": [*loc, "raw_code"]}
        raise AppError(
            400, ErrorCode.INVALID_IDENTIFIER, exc.message, details=details, hint=_UNSUPPORTED_HINT
        ) from exc
    return item, prepared


def _entry_request(req: IntakeCommitRequest, scan_item: IdentifierInput) -> CatalogEntryRequest:
    """The ``catalog-entries`` request the commit runs (no re-validation of the client body)."""
    fields: dict[str, Any] = {name: getattr(req, name) for name in CatalogEntryRequest.model_fields}
    release = req.release
    if isinstance(release, NewReleaseInput):
        fields["release"] = release.model_copy(
            update={"identifiers": [*release.identifiers, scan_item]}
        )
    else:
        # The scan is the evidence for the copy: it counts only if the code is already stored on
        # the target Release (catalog_review; an agent's own claim is never evidence).
        claimed = EvidenceIdentifier.model_construct(
            scheme=None, value=req.scan.raw_code, symbology=req.scan.symbology
        )
        items = [*(req.evidence.identifiers if req.evidence else []), claimed]
        fields["evidence"] = ClaimEvidence.model_construct(identifiers=items)
    return CatalogEntryRequest.model_construct(_fields_set=req.model_fields_set, **fields)


def _bump_release(ctx: CommandContext, release_id: str) -> None:
    row = ctx.session.get(Release, release_id)
    assert row is not None
    row.revision = row.revision + 1
    row.modified_by_actor = ctx.actor.label
    row.updated_at = ctx.now
    ctx.session.flush()


class CommitIntake(CatalogCommand):
    """``POST /api/v1/intake/commit`` (M3-06; api-contract §9.3)."""

    name: ClassVar[str] = "CommitIntake"
    required_scopes: ClassVar[tuple[Scope | str, ...]] = (Scope.CATALOG_WRITE,)

    def __init__(
        self,
        settings: Settings,
        request: IntakeCommitRequest,
        *,
        require_idempotency_key: bool = True,
    ) -> None:
        super().__init__(settings)
        self.request = request
        #: ``False`` when applied from an approved proposal, which is applied at most once
        #: (api-contract §13.4 table).
        self.require_idempotency_key = require_idempotency_key
        self._entry: CreateCatalogEntry | None = None
        self._prepared: PreparedIdentifier | None = None

    def authorize(self, ctx: CommandContext) -> None:
        # A confirmed add is always keyed, so a network retry can never add a second copy.
        if self.require_idempotency_key and not ctx.dry_run and ctx.idempotency_key_sha256 is None:
            raise validation_failed(
                [
                    FieldError(
                        ("header", "Idempotency-Key"),
                        "idempotency_key_required",
                        "intake/commit needs an Idempotency-Key (one per confirmed add).",
                    )
                ],
                hint="Send a new Idempotency-Key per confirmed add and reuse it on retries.",
            )

    def load_pre_state(self, ctx: CommandContext) -> EntryPreState:
        item, prepared = scan_identifier(self.request.scan)
        self._prepared = prepared
        self._entry = CreateCatalogEntry(self.settings, _entry_request(self.request, item))
        pre = self._entry.load_pre_state(ctx)
        if pre.release_id is not None and self._same_owner(ctx, pre.release_id) is None:
            pre.catalog_change = dataclasses.replace(
                pre.catalog_change, updates="release", changed_fields=frozenset({"identifiers"})
            )
        return pre

    def proposal_operation(self, pre_state: Any) -> dict[str, Any]:
        return {
            "command": self.name,
            "target_entity_type": None,
            "target_id": None,
            "expected_revision": None,
            "payload": self.request.model_dump(mode="json", exclude_unset=True),
        }

    def _same_owner(self, ctx: CommandContext, release_id: str) -> Any:
        assert self._prepared is not None
        return children.same_owner_row(ctx.session, self._prepared, "RELEASE", release_id)

    def _check_conflicts(self) -> None:
        """The scanned code goes only in ``scan``: a client identifier equal to it is a 422."""
        release = self.request.release
        assert self._prepared is not None
        if not isinstance(release, NewReleaseInput):
            return
        errors: list[FieldError] = []
        for index, item in enumerate(release.identifiers):
            try:
                other = prepare_identifier(children.to_domain(item), "RELEASE")
            except IdentifierRejected:
                continue  # reported by the entry command
            if children.same_identifier(self._prepared, other):
                errors.append(
                    FieldError(
                        ("body", "release", "identifiers", index, "value"),
                        "scan_identifier_conflict",
                        "This is the scanned code; send it only in scan.",
                    )
                )
        if errors:
            raise validation_failed(errors, reason=errors[0].code)

    def execute(self, ctx: CommandContext, pre_state: EntryPreState) -> CommandResult:
        assert self._entry is not None and self._prepared is not None
        self._check_conflicts()
        result = self._entry.execute(ctx, pre_state)
        session = ctx.session
        body = result.body
        release_id: str = body["release"]["id"]
        existing = self._same_owner(ctx, release_id)
        attached = pre_state.release_id is None  # a new Release got it from release.identifiers
        if existing is None:
            assert pre_state.release_id is not None
            if not self.request.acknowledge_duplicates:
                plan = IdentifierPlan(self._prepared, ("body", "scan"))
                matches = children.release_duplicates(session, [plan])
                if matches:
                    raise children.possible_duplicate(matches)
            work_ids = pre_state.release_work_ids
            row = children.stage_identifier(
                ctx,
                self._prepared,
                owner="RELEASE",
                owner_id=release_id,
                audit_work_id=work_ids[0] if work_ids else None,
            )
            _bump_release(ctx, release_id)
            ctx.touch_work(*work_ids)
            identifier_id, attached = row.id, True
        else:
            identifier_id = existing.id
            if not attached:
                children.warn_identifier(
                    ctx, "IDENTIFIER_ALREADY_ATTACHED", {"identifier_id": identifier_id}
                )
        release = session.get(Release, release_id)
        assert release is not None
        body["release"]["revision"] = release.revision
        body["identifier"] = detail.identifier_view(detail.identifier_by_id(session, identifier_id))
        body["created"] = {**body["created"], "identifier": attached}
        return result
