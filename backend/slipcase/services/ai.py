"""AI-assisted intake (M7-03/M7-04; api-contract §14, ADR-0013).

* :class:`StartAnalysis` — ``POST /api/v1/ai/analyses``: a **person** with ``catalog:write``
  (agents get ``403 HUMAN_REQUIRED``, §14.1 I4) queues one ``AI_CANDIDATE`` job for an uploaded
  image or a description, after the explicit ``send_to_ai: true``. Nothing is sent from the
  request; the job sends it.
* :class:`AiCandidateHandler` — the job: builds the authored request (no secrets, no catalog
  data, no paths), sends it through the M4 outbound client, validates the answer strictly,
  cross-checks the identifiers it read against the catalog and the enabled providers, and stages
  **candidates only** (one ``AI`` candidate, plus ``PROVIDER`` candidates for confirmed
  identifiers). One attempt (``max_attempts: 1``), never reclaimed after a crash (I8).
* :func:`analysis_view` — ``GET /api/v1/ai/analyses/{id}``.

Accepting goes through the M4 routes (:mod:`slipcase.services.metadata`,
:mod:`slipcase.services.catalog.candidates`), which write ``AI_INFERRED`` provenance with the
candidate's ``ai`` facts (:func:`ai_facts`).

Logs carry ids, sizes and codes only (I15).
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, ClassVar, Final

from sqlalchemy.orm import Session

from slipcase.ai.client import AiCallError, AiService
from slipcase.ai.config import ADAPTER, AiConfig
from slipcase.ai.prompt import PROMPT_VERSION
from slipcase.config import Settings
from slipcase.db.models import Holding, Image, MetadataCandidate
from slipcase.domain.clock import format_timestamp, parse_timestamp, utc_now, utc_now_iso
from slipcase.domain.identifier_rules import IdentifierRejected, lookup_key
from slipcase.errors import AppError, ErrorCode, FieldError, validation_failed
from slipcase.images.staging import AiStagingState, StagingStore
from slipcase.images.store import ImageStore, UnsafeStorageKey
from slipcase.images.views import stored_variants
from slipcase.jobs import queue
from slipcase.jobs.handlers import ACTOR_NOT_ALLOWED, JobContext, PermanentJobError
from slipcase.jobs.model import JobRecord, JobState, JobType
from slipcase.providers.base import Provenance, ProviderCandidate, SuggestedField
from slipcase.providers.http import safe_url
from slipcase.schemas.ai import (
    EXTRACTION_SCHEMA_VERSION,
    AiAnalysisCreate,
    AiExtraction,
    AiUploadFields,
)
from slipcase.security.actor import Actor, ActorKind, Scope
from slipcase.services import ai_staging
from slipcase.services.catalog import detail
from slipcase.services.catalog.candidates import ai_facts, candidate_view, stage_candidates
from slipcase.services.catalog.commands import CatalogCommand, not_found
from slipcase.services.catalog.identifiers import local_matches
from slipcase.services.catalog.views import links_for
from slipcase.services.pipeline import CommandContext, CommandResult

__all__ = [
    "AI_JOB_MAX_ATTEMPTS",
    "AiCandidateHandler",
    "StartAnalysis",
    "ai_facts",
    "ai_unavailable",
    "analysis_not_found",
    "analysis_view",
    "human_required",
]

log = logging.getLogger(__name__)

AI_JOB_MAX_ATTEMPTS: Final = 1
#: Provider budget per identifier inside the job (as ``METADATA_FETCH``).
PROVIDER_TIMEOUT: Final = 30.0
MAX_CROSS_CHECKS: Final = 10
#: The image variant sent when it exists (sanitised, small); else the sanitised master.
SEND_VARIANT: Final = 1200

Loc = tuple[str | int, ...]


# --------------------------------------------------------------------------- errors


def ai_unavailable(config: AiConfig) -> AppError:
    reason = config.reason() or "disabled"
    return AppError(
        503,
        ErrorCode.AI_UNAVAILABLE,
        "AI-assisted entry is not available on this server.",
        details={"reason": reason},
        hint="Enter the details by hand; an operator can configure AI_* (docs/deployment.md).",
    )


def human_required(actor: Actor) -> AppError:
    return AppError(
        403,
        ErrorCode.HUMAN_REQUIRED,
        "Only a person signed in can send a photo or description to the AI model.",
        details={"actor_kind": actor.kind.value},
        hint="Ask a household member to start the analysis; agents can read the candidates.",
    )


def analysis_not_found(analysis_id: str) -> AppError:
    return not_found("ai_analysis", analysis_id)


def _field(loc: Loc, code: str, message: str) -> AppError:
    return validation_failed([FieldError(loc, code, message)], reason=code)


# --------------------------------------------------------------------------- the image to send


@dataclass(frozen=True, slots=True)
class _ImageFile:
    storage_key: str
    mime_type: str
    byte_size: int
    sha256: str | None


def _file_to_send(row: Image) -> _ImageFile:
    for variant in stored_variants(row):
        if int(variant["size"]) == SEND_VARIANT and "storage_key" in variant:
            return _ImageFile(
                str(variant["storage_key"]),
                str(variant.get("mime_type") or "image/webp"),
                int(variant.get("byte_size") or 0),
                str(variant["sha256"]) if variant.get("sha256") else None,
            )
    return _ImageFile(row.storage_key, row.mime_type, row.byte_size, row.sha256)


def _image_targets(session: Session, row: Image) -> tuple[str | None, str | None]:
    """``(matched_work_id, matched_release_id)`` for a candidate about this image's owner."""
    release_id: str | None = row.release_id
    if row.holding_id is not None:
        holding = session.get(Holding, row.holding_id)
        release_id = holding.release_id if holding is not None else None
    if row.work_id is not None:
        return row.work_id, None
    if release_id is None:
        return None, None
    works = detail.release_work_ids(session, release_id)
    return (works[0] if len(works) == 1 else None), release_id


# --------------------------------------------------------------------------- the route command


class StartAnalysis(CatalogCommand):
    """``POST /api/v1/ai/analyses`` (api-contract §14.3)."""

    name: ClassVar[str] = "StartAiAnalysis"
    required_scopes: ClassVar[tuple[Scope | str, ...]] = (Scope.CATALOG_WRITE,)

    def __init__(
        self,
        settings: Settings,
        body: AiAnalysisCreate | AiUploadFields,
        notify: Callable[[], None] | None = None,
        *,
        upload: ai_staging.PreparedUpload | None = None,
    ) -> None:
        super().__init__(settings)
        self.body = body
        self.notify = notify
        #: A photo sent with the request (multipart; §14.1 I19), already sanitised.
        self.upload = upload

    def authorize(self, ctx: CommandContext) -> None:
        if ctx.actor.kind is not ActorKind.USER:
            raise human_required(ctx.actor)

    def _upload_pre_state(self, body: AiUploadFields, ctx: CommandContext) -> dict[str, Any]:
        upload = self.upload
        assert upload is not None
        if self.settings.ai_image_transfer == "none":
            raise _field(
                ("body", "file"),
                "image_transfer_disabled",
                "This server sends text descriptions only (AI_IMAGE_TRANSFER=none).",
            )
        if upload.send.byte_size > self.settings.ai_max_image_bytes:
            raise _field(
                ("body", "file"),
                "image_too_large_for_ai",
                f"The photo is larger than the {self.settings.ai_max_image_bytes} bytes this "
                "server sends to the AI model, even at 1200 px; ask the operator to raise "
                "AI_MAX_IMAGE_BYTES.",
            )
        who = f"{ctx.actor.kind.value}:{ctx.actor.id}"
        return {
            "source": "UPLOAD",
            "upload": ai_staging.upload_payload(upload, body.image_kind),
            "dedupe": f"{who}:upload:{upload.master.sha256[:32]}",
        }

    def load_pre_state(self, ctx: CommandContext) -> dict[str, Any]:
        body = self.body
        if body.send_to_ai is not True:
            raise _field(
                ("body", "send_to_ai"),
                "send_to_ai_required",
                "Confirm that the photo or text may be sent to the AI model (send_to_ai: true).",
            )
        if isinstance(body, AiUploadFields):
            config = AiConfig.from_settings(self.settings)
            if not config.usable:
                raise ai_unavailable(config)
            assert config.host is not None and config.model is not None
            upload_state = self._upload_pre_state(body, ctx)
            return {
                "payload": {
                    "model": config.model,
                    "endpoint_host": config.host,
                    "prompt_version": PROMPT_VERSION,
                    "schema_version": EXTRACTION_SCHEMA_VERSION,
                    "work_type": body.work_type,
                    "source": "UPLOAD",
                    "upload": upload_state["upload"],
                },
                "dedupe": upload_state["dedupe"],
            }
        if (body.image_id is None) == (body.description is None):
            raise _field(
                ("body",),
                "exactly_one_source",
                "Send exactly one of image_id and description.",
            )
        config = AiConfig.from_settings(self.settings)
        if not config.usable:
            raise ai_unavailable(config)
        assert config.host is not None and config.model is not None
        payload: dict[str, Any] = {
            "model": config.model,
            "endpoint_host": config.host,
            "prompt_version": PROMPT_VERSION,
            "schema_version": EXTRACTION_SCHEMA_VERSION,
            "work_type": body.work_type,
        }
        who = f"{ctx.actor.kind.value}:{ctx.actor.id}"
        if body.image_id is not None:
            if self.settings.ai_image_transfer == "none":
                raise _field(
                    ("body", "image_id"),
                    "image_transfer_disabled",
                    "This server sends text descriptions only (AI_IMAGE_TRANSFER=none).",
                )
            row = ctx.session.get(Image, body.image_id)
            if row is None:
                raise not_found("image", body.image_id)
            to_send = _file_to_send(row)
            if to_send.byte_size > self.settings.ai_max_image_bytes:
                raise _field(
                    ("body", "image_id"),
                    "image_too_large_for_ai",
                    f"The image is larger than the {self.settings.ai_max_image_bytes} bytes "
                    "this server sends to the AI model; wait for its smaller version, or ask "
                    "the operator to raise AI_MAX_IMAGE_BYTES.",
                )
            payload.update({"source": "IMAGE", "image_id": row.id})
            dedupe = f"{who}:image:{row.id}"
        else:
            assert body.description is not None
            text = body.description.strip()
            if not text:
                raise _field(
                    ("body", "description"), "string_too_short", "The description is empty."
                )
            payload.update({"source": "TEXT", "description": text})
            digest = hashlib.sha256(f"{body.work_type}|{text}".encode()).hexdigest()[:32]
            dedupe = f"{who}:text:{digest}"
        return {"payload": payload, "dedupe": dedupe}

    def execute(self, ctx: CommandContext, pre_state: dict[str, Any]) -> CommandResult:
        result = queue.enqueue(
            ctx.session,
            job_type=JobType.AI_CANDIDATE,
            payload=pre_state["payload"],
            actor=ctx.actor,
            dedupe_key=pre_state["dedupe"],
            max_attempts=AI_JOB_MAX_ATTEMPTS,
        )
        job = result.job
        if self.upload is not None and result.created:
            # Held only for this analysis (I19): not an Image, never listed or served.
            ai_staging.stage_upload(
                ctx, StagingStore.for_settings(self.settings), job.id, self.upload
            )
        if self.notify is not None:
            ctx.after_commit(self.notify)
        return CommandResult(
            body={
                "analysis": analysis_view(ctx.session, job, self.settings),
                "created": result.created,
            },
            status=202,
            resource_type="ai_analysis",
            resource_id=job.id,
            headers={"Location": f"/api/v1/ai/analyses/{job.id}"},
            mutated=False,  # queuing changes no canonical row (no audit, no reindex; I17)
        )


# --------------------------------------------------------------------------- views


#: The fixed message for ``internal`` (api-contract §14.4); the UI carries the same text.
INTERNAL_MESSAGE: Final = "Something went wrong on the server; you can continue manually."


#: The fixed message for ``actor_not_allowed``; never the raw exception text.
ACTOR_NOT_ALLOWED_MESSAGE: Final = (
    "Your account can no longer run this analysis; ask an administrator or sign in again."
)


def suggested_state(checks: list[dict[str, Any]]) -> str:
    """``PROVISIONAL`` only when there are valid identifiers and every one is confirmed (I12)."""
    valid = [c["status"] for c in checks if c["status"] != "INVALID"]
    ok = bool(valid) and all(st in ("CONFIRMED_LOCAL", "CONFIRMED_PROVIDER") for st in valid)
    return "PROVISIONAL" if ok else "NEEDS_VERIFICATION"


def _error(job: JobRecord) -> dict[str, str] | None:
    if job.state is not JobState.FAILED:
        return None
    code = job.error_code
    if code == ACTOR_NOT_ALLOWED:
        return {"code": code, "message": ACTOR_NOT_ALLOWED_MESSAGE}
    if code == "interrupted":
        return {
            "code": code,
            "message": "The server stopped while the analysis was running; nothing was staged.",
        }
    if code in _ERROR_CODES and code is not None:
        message = (
            (job.last_error or "")
            .removeprefix("PermanentJobError: ")
            .removeprefix("RetryableJobError: ")
            .removeprefix(f"{code}: ")
        )
        return {"code": code, "message": message}
    # Anything else the handler raised: a server fault, not a restart (`interrupted`). The
    # exception text stays in the job's `last_error`; the person gets a fixed message.
    return {"code": "internal", "message": INTERNAL_MESSAGE}


_ERROR_CODES: Final = frozenset(
    {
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
    }
)


def _candidate(session: Session, candidate_id: Any) -> dict[str, Any] | None:
    if not isinstance(candidate_id, str):
        return None
    row = session.get(MetadataCandidate, candidate_id)
    return candidate_view(row) if row is not None else None


def analysis_view(session: Session, job: JobRecord, settings: Settings) -> dict[str, Any]:
    """``AiAnalysisView`` (api-contract §14.4)."""
    payload, result = job.payload, job.result or {}
    provider_candidates = [
        view
        for view in (_candidate(session, i) for i in result.get("provider_candidate_ids", []))
        if view is not None
    ]
    upload = payload.get("upload") if payload.get("source") == "UPLOAD" else None
    staging = StagingStore.for_settings(settings)
    record = ai_staging.staging_record(staging, session, job) if upload is not None else None
    return {
        "id": job.id,
        "state": job.state.value,
        "source": {
            "kind": payload.get("source", "TEXT"),
            "image_id": payload.get("image_id"),
            "description": payload.get("description"),
            # Facts only: never the staging path, a storage key or the file (I19).
            "image_kind": upload.get("image_kind") if isinstance(upload, dict) else None,
            "attachable": ai_staging.is_attachable(staging, job, record, utc_now_iso())
            if record is not None
            else False,
            "attached_image_id": record.attached_image_id if record else None,
        },
        "model": {
            "model": str(result.get("model", payload.get("model", ""))),
            "endpoint_host": str(result.get("endpoint_host", payload.get("endpoint_host", ""))),
            "prompt_version": str(result.get("prompt_version", payload.get("prompt_version", ""))),
            "schema_version": str(result.get("schema_version", payload.get("schema_version", ""))),
        },
        "actor": {"kind": job.actor_kind, "id": job.actor_id, "label": job.actor_label},
        "created_at": job.created_at,
        "completed_at": job.completed_at,
        "error": _error(job),
        "extraction": result.get("extraction"),
        "cross_check": result.get("cross_check"),
        "candidate": _candidate(session, result.get("candidate_id")),
        "provider_candidates": provider_candidates,
    }


def can_read_analysis(actor: Actor, job: JobRecord) -> bool:
    return (job.actor_kind, job.actor_id) == (actor.kind.value, actor.id) or actor.has_scope(
        Scope.ADMIN
    )


# --------------------------------------------------------------------------- the job


def _evidence(field: Any) -> str:
    return f"{field.evidence.location}: {field.evidence.text} ({field.certainty})"


def _suggestions(
    extraction: AiExtraction, identifiers: list[tuple[dict[str, str], str, bool]]
) -> dict[str, SuggestedField]:
    """The AI candidate's suggested fields (§14.1 I11)."""
    out: dict[str, SuggestedField] = {}
    if extraction.title is not None:
        out["work.title"] = SuggestedField(
            extraction.title.value, _evidence(extraction.title), "TITLE_ONLY"
        )
    if extraction.creators:
        out["work.creators"] = SuggestedField(
            [{"name": c.name, "role": c.role} for c in extraction.creators],
            "; ".join(_evidence(c) for c in extraction.creators),
            "TITLE_ONLY",
        )
    if extraction.year is not None:
        out["release.release_year"] = SuggestedField(
            extraction.year.value, _evidence(extraction.year), "UNVERIFIED_RELEASE"
        )
    if extraction.edition is not None:
        out["release.edition_name"] = SuggestedField(
            extraction.edition.value, _evidence(extraction.edition), "UNVERIFIED_RELEASE"
        )
    if identifiers:
        # Exact only when every identifier in the field is confirmed; one unconfirmed code makes
        # the whole field a release-level guess (§14.1 I11).
        confirmed = all(c for _, _, c in identifiers)
        out["release.identifiers"] = SuggestedField(
            [value for value, _, _ in identifiers],
            "; ".join(e for _, e, _ in identifiers),
            "EXACT_IDENTIFIER" if confirmed else "UNVERIFIED_RELEASE",
        )
    return out


class AiCandidateHandler:
    """``AI_CANDIDATE``: one model request, strict validation, cross-check, candidates only."""

    job_type: ClassVar[str] = JobType.AI_CANDIDATE.value
    lease_seconds: ClassVar[int] = 420  # > the 300 s maximum AI_TIMEOUT_SECONDS + provider calls
    reclaim_on_expiry: ClassVar[bool] = False  # never re-send after a crash (I8)
    required_scopes: ClassVar[tuple[str, ...]] = (Scope.CATALOG_WRITE.value,)

    def run(self, ctx: JobContext) -> Mapping[str, Any]:
        upload = ctx.payload.get("source") == "UPLOAD"
        try:
            result = self._run(ctx)
        except AiCallError as exc:
            log.info(
                "ai analysis failed",
                extra={"event": "ai.failed", "detail": {"id": ctx.job.id, "code": exc.code}},
            )
            if upload:
                self._purge(ctx, send_only=False)
            raise PermanentJobError(f"{exc.code}: {exc.message}", code=exc.code) from None
        except BaseException:
            if upload:
                self._purge(ctx, send_only=False)
            raise
        if upload:
            # Sent: the model's copy goes now; the master waits for a commit to attach it (I19).
            self._purge(ctx, send_only=True)
        return result

    @staticmethod
    def _purge(ctx: JobContext, *, send_only: bool) -> None:
        try:
            ai_staging.finish_send(
                ctx.services.db, ctx.services.settings, ctx.job, succeeded=send_only
            )
        except OSError:
            log.exception("could not remove a staged AI photo")

    def _upload_source(self, ctx: JobContext) -> tuple[str, bytes]:
        """The ≤1200 px copy of a photo sent with the request (I19)."""
        upload = ctx.payload.get("upload")
        settings = ctx.services.settings
        if not isinstance(upload, dict) or not isinstance(upload.get("send_sha256"), str):
            raise PermanentJobError("the job has no staged photo")
        store = StagingStore.for_settings(settings)
        try:
            with ctx.services.db.read() as session:
                record = ai_staging.staging_record(store, session, ctx.job)
            if (
                record.state is not AiStagingState.STAGED_FOR_SEND
                or parse_timestamp(record.expires_at) <= utc_now()
            ):
                raise AiCallError("image_unavailable", "The uploaded photo is no longer available.")
            data = store.read(store.send_key(ctx.job.id, upload["send_sha256"]))
        except (FileNotFoundError, UnsafeStorageKey) as exc:
            raise AiCallError(
                "image_unavailable", "The uploaded photo is no longer stored."
            ) from exc
        except OSError as exc:
            raise AiCallError("image_unavailable", "The uploaded photo cannot be read.") from exc
        if hashlib.sha256(data).hexdigest() != upload["send_sha256"]:
            raise AiCallError("image_unavailable", "The uploaded photo fails its checksum.")
        if len(data) > settings.ai_max_image_bytes:
            raise AiCallError(
                "image_too_large",
                f"The image is larger than AI_MAX_IMAGE_BYTES ({settings.ai_max_image_bytes}).",
            )
        return "image/webp", data

    # ------------------------------------------------------------------ steps

    def _source(
        self, ctx: JobContext
    ) -> tuple[tuple[str, bytes] | None, str | None, str | None, str | None]:
        """``(image, description, matched_work_id, matched_release_id)``."""
        payload = ctx.payload
        if payload.get("source") == "TEXT":
            text = payload.get("description")
            if not isinstance(text, str) or not text:
                raise PermanentJobError("the job has no description")
            return None, text, None, None
        if payload.get("source") == "UPLOAD":
            return self._upload_source(ctx), None, None, None
        image_id = str(payload.get("image_id", ""))
        settings = ctx.services.settings
        with ctx.services.db.read() as session:
            row = session.get(Image, image_id)
            if row is None:
                raise AiCallError("image_unavailable", f"Image {image_id} no longer exists.")
            to_send = _file_to_send(row)
            work_id, release_id = _image_targets(session, row)
        if to_send.byte_size > settings.ai_max_image_bytes:
            raise AiCallError(
                "image_too_large",
                f"The image is larger than AI_MAX_IMAGE_BYTES ({settings.ai_max_image_bytes}).",
            )
        try:
            data = ImageStore.for_settings(settings).read(to_send.storage_key)
        except (FileNotFoundError, UnsafeStorageKey) as exc:
            raise AiCallError(
                "image_unavailable", f"The file of image {image_id} is missing."
            ) from exc
        except OSError as exc:
            raise AiCallError("image_unavailable", f"Image {image_id} cannot be read.") from exc
        if to_send.sha256 is not None and hashlib.sha256(data).hexdigest() != to_send.sha256:
            raise AiCallError("image_unavailable", f"Image {image_id} fails its checksum.")
        if len(data) > settings.ai_max_image_bytes:
            raise AiCallError(
                "image_too_large",
                f"The image is larger than AI_MAX_IMAGE_BYTES ({settings.ai_max_image_bytes}).",
            )
        return (to_send.mime_type, data), None, work_id, release_id

    def _run(self, ctx: JobContext) -> Mapping[str, Any]:
        if ctx.actor.kind is not ActorKind.USER:
            raise AiCallError("actor_not_allowed", "Only a person can run an AI analysis.")
        settings = ctx.services.settings
        config = AiConfig.from_settings(settings)
        service = ctx.services.extras.get("ai")
        if not config.usable or not isinstance(service, AiService):
            raise AiCallError(
                "ai_unavailable",
                "AI-assisted entry was switched off or is not configured; nothing was sent.",
            )
        assert config.host is not None and config.model is not None
        image, description, work_id, release_id = self._source(ctx)
        work_type = ctx.payload.get("work_type")
        answer = service.client(config).extract(
            image=image,
            description=description,
            work_type=work_type if isinstance(work_type, str) else None,
        )
        del image, description
        log.info(
            "ai analysis answered",
            extra={
                "event": "ai.answered",
                "detail": {
                    "id": ctx.job.id,
                    "request_bytes": answer.request_bytes,
                    "response_bytes": answer.response_bytes,
                    "duration_ms": answer.duration_ms,
                },
            },
        )
        ctx.heartbeat(self.lease_seconds)
        extraction = answer.extraction
        # The person's hint wins over the model's reading for the provider cross-check.
        if not isinstance(work_type, str):
            work_type = extraction.type.value if extraction.type is not None else None
        return self._stage(
            ctx, config, answer.response_sha256, extraction, work_type, work_id, release_id,
            answer.request_bytes, answer.response_bytes,
        )  # fmt: skip

    def _stage(
        self,
        ctx: JobContext,
        config: AiConfig,
        response_sha256: str,
        extraction: AiExtraction,
        work_type: Any,
        work_id: str | None,
        release_id: str | None,
        request_bytes: int,
        response_bytes: int,
    ) -> Mapping[str, Any]:
        db = ctx.services.db
        settings = ctx.services.settings
        checks: list[dict[str, Any]] = []
        keys: list[tuple[int, Any]] = []
        with db.read() as session:
            links = links_for(session, settings)
            for index, item in enumerate(extraction.identifiers[:MAX_CROSS_CHECKS]):
                check: dict[str, Any] = {
                    "scheme": item.scheme,
                    "raw_value": item.raw_value,
                    "normalized_value": None,
                    "status": "INVALID",
                    "local_matches": [],
                    "provider_candidate_ids": [],
                }
                checks.append(check)
                try:
                    key = lookup_key(item.raw_value, item.scheme)
                except IdentifierRejected:
                    continue
                check["scheme"] = key.scheme
                check["normalized_value"] = key.normalized_value
                matches = local_matches(session, links, key)
                check["local_matches"] = [
                    {
                        "kind": m["kind"],
                        "release_id": m["release_id"],
                        "work_ids": m["work_ids"],
                        "label": m["label"],
                        "metadata_state": m["metadata_state"],
                        "owned_holding_count": m["owned_holding_count"],
                    }
                    for m in matches
                ]
                check["status"] = "CONFIRMED_LOCAL" if matches else "UNCONFIRMED"
                keys.append((index, key))
        # Providers, outside any transaction (as intake resolve and METADATA_FETCH).
        providers = ctx.services.providers
        asked: set[str] = set()
        warnings: list[dict[str, Any]] = []
        staged_provider: list[tuple[int, ProviderCandidate]] = []
        if providers is not None and providers.enabled():
            for index, key in keys:
                if any(m["kind"] == "RELEASE" for m in checks[index]["local_matches"]):
                    continue
                outcome = providers.lookup_identifier(
                    key.scheme,
                    key.normalized_value,
                    work_type=work_type if isinstance(work_type, str) else None,
                    timeout=PROVIDER_TIMEOUT,
                )
                asked |= set(outcome.providers)
                warnings.extend(f.warning() for f in outcome.failures)
                staged_provider.extend((index, c) for c in outcome.candidates)
                ctx.heartbeat(self.lease_seconds)
        now = utc_now()
        stamp = format_timestamp(now)
        provider_ids: list[str] = []
        with db.write() as session:
            for index, candidate in staged_provider:
                rows = stage_candidates(
                    session, [candidate], actor_label=ctx.job.actor_label, now=now,
                    job_id=ctx.job.id,
                )  # fmt: skip
                for row in rows:
                    if row.id not in checks[index]["provider_candidate_ids"]:
                        checks[index]["provider_candidate_ids"].append(row.id)
                    if row.id not in provider_ids:
                        provider_ids.append(row.id)
                    if checks[index]["status"] == "UNCONFIRMED":
                        checks[index]["status"] = "CONFIRMED_PROVIDER"
            identifiers = [
                (
                    {"scheme": c["scheme"], "value": c["normalized_value"]},
                    _evidence(extraction.identifiers[i]),
                    c["status"] in ("CONFIRMED_LOCAL", "CONFIRMED_PROVIDER"),
                )
                for i, c in enumerate(checks)
                if c["status"] != "INVALID"
            ]
            suggested = _suggestions(extraction, identifiers)
            candidate_id: str | None = None
            if suggested:
                has_work = any(k.startswith("work.") for k in suggested)
                has_release = any(k.startswith("release.") for k in suggested)
                kind = (
                    "WORK_AND_RELEASE" if has_work and has_release
                    else "WORK" if has_work else "RELEASE"
                )  # fmt: skip
                ai_candidate = ProviderCandidate(
                    provider=ADAPTER,
                    provider_item_id=None,
                    candidate_kind=kind,  # type: ignore[arg-type]
                    confidence="TITLE_ONLY" if "work.title" in suggested else "UNVERIFIED_RELEASE",
                    suggested=suggested,
                    provenance=Provenance(
                        provider=ADAPTER,
                        retrieved_at=stamp,
                        source_url=safe_url(config.chat_url),
                        payload_sha256=response_sha256,
                        attribution=f"Suggested by AI model {config.model}; not verified.",
                    ),
                )
                (row,) = stage_candidates(
                    session, [ai_candidate], actor_label=ctx.job.actor_label, now=now,
                    matched_work_id=work_id, matched_release_id=release_id, job_id=ctx.job.id,
                )  # fmt: skip
                provenance = json.loads(row.provenance)
                provenance["ai"] = {
                    "model": config.model,
                    "endpoint_host": config.host,
                    "prompt_version": PROMPT_VERSION,
                    "schema_version": EXTRACTION_SCHEMA_VERSION,
                    "analysis_id": ctx.job.id,
                }
                row.provenance = json.dumps(provenance, sort_keys=True)
                session.flush()
                candidate_id = row.id
        cross_check = {
            "identifiers": checks,
            "providers": sorted(asked),
            "warnings": warnings,
            "suggested_metadata_state": suggested_state(checks),
        }
        log.info(
            "ai analysis staged",
            extra={
                "event": "ai.staged",
                "detail": {
                    "id": ctx.job.id,
                    "candidate_id": candidate_id,
                    "provider_candidates": len(provider_ids),
                },
            },
        )
        return {
            "model": config.model,
            "endpoint_host": config.host,
            "prompt_version": PROMPT_VERSION,
            "schema_version": EXTRACTION_SCHEMA_VERSION,
            "extraction": extraction.model_dump(mode="json"),
            "cross_check": cross_check,
            "candidate_id": candidate_id,
            "provider_candidate_ids": provider_ids,
            "response_sha256": response_sha256,
            "request_bytes": request_bytes,
            "response_bytes": response_bytes,
        }
