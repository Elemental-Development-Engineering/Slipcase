"""A photo of a new item sent straight to the AI (api-contract §14.1 I19, M7).

* :func:`prepare_upload` — the upload checks of ``POST /images`` (size, signature, pixel bound,
  full decode, EXIF/GPS/XMP/ICC dropped, orientation applied; :func:`prepare_image`), plus the
  ≤1200 px WebP copy that is what the model receives.
* :func:`stage_upload` — the two files under ``$DATA_DIR/ai-staging/`` (:mod:`slipcase.images.
  staging`), written just before the analysis commits.
* :func:`purge_staging` — housekeeping: removes the send copy of every finished analysis, every
  file of a failed or cancelled one or one already attached, and anything older than
  :data:`STAGING_TTL_SECONDS`.
* :func:`check_attachable` / :func:`attach_staged` — ``attach_analysis_image`` on
  ``POST /catalog-entries`` and ``POST /intake/commit``: the staged master becomes an ordinary
  ``Image`` of the new Release in the commit's transaction (audited ``image.created``).

Nothing here logs or returns a path, a storage key or image bytes.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import IO, Any, Final

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from slipcase.config import Settings
from slipcase.db.models import AuditEvent, Image
from slipcase.db.session import Database
from slipcase.domain.clock import format_timestamp, new_id, parse_timestamp, utc_now
from slipcase.errors import AppError, FieldError, validation_failed
from slipcase.images import codec
from slipcase.images.codec import EncodedImage
from slipcase.images.limits import DECODE_SLOTS
from slipcase.images.staging import (
    AI_STAGING_STATE_MACHINE,
    AiStagingState,
    StagedFile,
    StagingRecord,
    StagingStore,
)
from slipcase.images.store import ImageStore, UnsafeStorageKey
from slipcase.images.views import dedupe_key
from slipcase.jobs import queue
from slipcase.jobs.model import JobRecord, JobState, JobType
from slipcase.security.actor import Actor, ActorKind, Scope, check_scopes
from slipcase.services.audit import AuditEntry
from slipcase.services.pipeline import CommandContext

__all__ = [
    "SEND_SIZE",
    "STAGING_TTL_SECONDS",
    "PreparedUpload",
    "attach_staged",
    "check_attachable",
    "is_attachable",
    "prepare_upload",
    "purge_staging",
    "stage_upload",
    "upload_payload",
]

log = logging.getLogger(__name__)

#: A staged photo is kept at most this long (the TTL sweep removes anything older).
STAGING_TTL_SECONDS: Final = 24 * 3600
#: Width of the copy sent to the model (as the 1200 px variant of a catalog image, I6).
SEND_SIZE: Final = 1200
#: A staged file with no analysis row is removed once it is this old.
_ORPHAN_GRACE_SECONDS: Final = 600

_LOC: Final = ("body", "attach_analysis_image")


@dataclass(frozen=True, slots=True)
class PreparedUpload:
    """A sanitised upload: the master (attachable) and the copy the model receives."""

    master: EncodedImage
    send: EncodedImage


def prepare_upload(fp: IO[bytes], size: int) -> PreparedUpload:
    """The ``POST /images`` checks (``413``/``415``/``422``), then the ≤1200 px WebP copy."""
    from slipcase.services.images import prepare_image  # images → catalog → this module

    master = prepare_image(fp, size)
    with DECODE_SLOTS.slot():
        decoded = codec.load_master(master.data, master.mime_type, fit=SEND_SIZE)
        send = codec.make_variant(decoded, SEND_SIZE)
        del decoded
    return PreparedUpload(master, send)


def upload_payload(upload: PreparedUpload, image_kind: str) -> dict[str, Any]:
    """The job payload's ``upload`` facts (sizes and checksums; never a path or key)."""
    m, s = upload.master, upload.send
    return {
        "image_kind": image_kind,
        "mime_type": m.mime_type,
        "extension": m.extension,
        "sha256": m.sha256,
        "byte_size": m.byte_size,
        "width": m.width,
        "height": m.height,
        "send_sha256": s.sha256,
        "send_byte_size": s.byte_size,
    }


def stage_upload(
    ctx: CommandContext, store: StagingStore, job_id: str, upload: PreparedUpload
) -> None:
    """Write both files just before the commit (never on a dry run, replay or error)."""
    master_key = store.master_key(job_id, upload.master.sha256, upload.master.extension)
    send_key = store.send_key(job_id, upload.send.sha256)

    def remove(key: str) -> None:
        store.delete(key)

    ctx.stage_file(
        partial(store.write, master_key, upload.master.data), partial(remove, master_key)
    )
    ctx.stage_file(partial(store.write, send_key, upload.send.data), partial(remove, send_key))
    record = StagingRecord(AiStagingState.STAGED_FOR_SEND, _expires_at(ctx.now))
    ctx.stage_file(
        partial(store.save_state, job_id, record), partial(remove, f"{job_id}.state.json")
    )


# --------------------------------------------------------------------------- housekeeping


def _drop(store: StagingStore, key: str) -> int:
    try:
        return int(store.delete(key))
    except (UnsafeStorageKey, OSError):
        log.exception("could not remove a staged AI photo")
        return 0


def _expires_at(created_at: str) -> str:
    return format_timestamp(parse_timestamp(created_at) + timedelta(seconds=STAGING_TTL_SECONDS))


def staging_record(store: StagingStore, session: Session, job: JobRecord) -> StagingRecord:
    record = store.load_state(job.id)
    if record is None:
        # Pre-sidecar jobs can still have a live master or an attachment recorded in the job.
        attached = (job.result or {}).get("attached_image_id")
        state = AiStagingState.STAGED_FOR_SEND
        if attached is None and job.state is JobState.SUCCEEDED:
            # Backups exclude staging files. The catalog audit preserves completed attachments.
            attached = session.scalar(
                select(AuditEvent.entity_id)
                .where(
                    AuditEvent.action == "image.created",
                    func.json_extract(AuditEvent.after, "$.analysis_id") == job.id,
                )
                .limit(1)
            )
        if attached:
            state = AiStagingState.ATTACHED
        elif job.state is JobState.SUCCEEDED:
            state = AiStagingState.AWAITING_ATTACH
        elif job.state in (JobState.FAILED, JobState.CANCELLED):
            state = AiStagingState.DISCARDED
        return StagingRecord(state, _expires_at(job.created_at), attached)
    if record.state is AiStagingState.ATTACHED:
        # The private sidecar is published just before SQLite commits. After a process crash
        # the durable image.created audit distinguishes a committed (even later deleted) image.
        committed = session.scalar(
            select(AuditEvent.id)
            .where(
                AuditEvent.entity_id == record.attached_image_id,
                AuditEvent.action == "image.created",
            )
            .limit(1)
        )
        if committed is None and not (job.result or {}).get("attached_image_id"):
            return StagingRecord(AiStagingState.AWAITING_ATTACH, record.expires_at)
    return record


def finish_send(db: Database, settings: Settings, job: JobRecord, *, succeeded: bool) -> None:
    store = StagingStore.for_settings(settings)
    with db.write() as session:
        # Acquire the writer lock before touching the sidecar and fence a reclaimed attempt.
        current = queue.get_job(session, job.id)
        if (
            current is None
            or current.state is not JobState.RUNNING
            or current.attempts != job.attempts
        ):
            return
        record = staging_record(store, session, current)
        if record.state is AiStagingState.STAGED_FOR_SEND:
            target = AiStagingState.AWAITING_ATTACH if succeeded else AiStagingState.DISCARDED
            if parse_timestamp(record.expires_at) <= utc_now():
                target = AiStagingState.EXPIRED
            record = record.transition(target)
            store.save_state(job.id, record)
        store.purge(job.id, send_only=record.state is AiStagingState.AWAITING_ATTACH)


def purge_staging(db: Database, settings: Settings, *, now: float | None = None) -> int:
    """Reconcile staged media with the durable job and its canonical UTC expiry."""
    store = StagingStore.for_settings(settings)
    moment = utc_now() if now is None else datetime.fromtimestamp(now, UTC)
    groups: dict[str, list[StagedFile]] = {}
    for item in store.files():
        groups.setdefault(item.analysis_id, []).append(item)
    removed = 0
    for analysis_id, files in groups.items():
        # Serialize with an entry commit and read the current sidecar under the writer lock.
        with db.write() as session:
            job = queue.get_job(session, analysis_id)
            if job is None or job.type != JobType.AI_CANDIDATE:
                if all(moment.timestamp() - f.mtime > _ORPHAN_GRACE_SECONDS for f in files):
                    removed += sum(_drop(store, f.key) for f in files)
                    store.delete(f"{analysis_id}.state.json")
                continue
            record = staging_record(store, session, job)
            if not AI_STAGING_STATE_MACHINE.is_terminal(record.state):
                target = record.state
                if parse_timestamp(record.expires_at) <= moment:
                    target = AiStagingState.EXPIRED
                elif job.state in (JobState.FAILED, JobState.CANCELLED):
                    target = AiStagingState.DISCARDED
                elif job.state is JobState.SUCCEEDED:
                    target = AiStagingState.AWAITING_ATTACH
                if target is not record.state:
                    record = record.transition(target)
                    store.save_state(job.id, record)
            for f in files:
                if AI_STAGING_STATE_MACHINE.is_terminal(record.state) or (
                    record.state is AiStagingState.AWAITING_ATTACH and f.is_send_copy
                ):
                    removed += _drop(store, f.key)
    return removed


def is_attachable(store: StagingStore, job: JobRecord, record: StagingRecord, now: str) -> bool:
    if job.state is not JobState.SUCCEEDED or record.state is not AiStagingState.AWAITING_ATTACH:
        return False
    upload = job.payload["upload"]
    return parse_timestamp(now) < parse_timestamp(record.expires_at) and store.exists(
        store.master_key(job.id, upload["sha256"], upload["extension"])
    )


def _refuse(code: str, message: str) -> AppError:
    return validation_failed([FieldError(_LOC, code, message)], reason=code)


def check_attachable(
    session: Session, actor: Actor, analysis_id: str, now: str, settings: Settings
) -> JobRecord:
    """``attach_analysis_image``: the caller's own succeeded, unattached photo analysis.

    An agent is ``403 HUMAN_REQUIRED`` (I4); another actor's analysis, an unknown id or one that
    is not a photo analysis is ``404`` (I14); one already attached is ``422
    analysis_image_used``; a failed, unfinished or expired one ``422 analysis_image_unavailable``.
    """
    from slipcase.services.ai import analysis_not_found, human_required

    if actor.kind is not ActorKind.USER:
        raise human_required(actor)
    check_scopes(actor, (Scope.IMAGES_WRITE,))
    job = queue.get_job(session, analysis_id)
    if (
        job is None
        or job.type != JobType.AI_CANDIDATE.value
        or (job.actor_kind, job.actor_id) != (actor.kind.value, actor.id)
        or job.payload.get("source") != "UPLOAD"
    ):
        raise analysis_not_found(analysis_id)
    store = StagingStore.for_settings(settings)
    record = staging_record(store, session, job)
    if record.state is AiStagingState.ATTACHED:
        raise _refuse("analysis_image_used", "This photo was already attached to an entry.")
    if not is_attachable(store, job, record, now):
        raise _refuse(
            "analysis_image_unavailable",
            "This photo can no longer be attached: the analysis did not succeed, or the photo "
            "was discarded (photos are kept for 24 hours). Upload it to the new entry instead.",
        )
    return job


def attach_staged(
    ctx: CommandContext,
    settings: Settings,
    job: JobRecord,
    *,
    release_id: str,
    work_id: str | None = None,
    notify: Any = None,
) -> str:
    """Turn the staged master into an ``Image`` of the new Release (primary, ``position 0``,
    role = the photo's ``image_kind``), queue its variants, mark the analysis attached and
    remove the staged files after the commit. Returns the new image id."""
    upload: Mapping[str, Any] = job.payload.get("upload") or {}
    staging = StagingStore.for_settings(settings)
    try:
        key = staging.master_key(job.id, str(upload["sha256"]), str(upload["extension"]))
        data = staging.read(key)
    except (KeyError, FileNotFoundError, UnsafeStorageKey, OSError) as exc:
        raise _refuse(
            "analysis_image_unavailable",
            "The photo of this analysis is no longer stored; upload it to the new entry instead.",
        ) from exc
    if hashlib.sha256(data).hexdigest() != upload["sha256"]:
        raise _refuse("analysis_image_unavailable", "The stored photo fails its checksum.")
    session, now = ctx.session, ctx.now
    images = ImageStore.for_settings(settings)
    image_id = new_id()
    image_key = images.original_key(image_id, str(upload["sha256"]), str(upload["extension"]))
    role = str(upload.get("image_kind") or "COVER")
    row = Image(
        id=image_id,
        work_id=None,
        release_id=release_id,
        holding_id=None,
        role=role,
        storage_key=image_key,
        mime_type=str(upload["mime_type"]),
        width=int(upload["width"]),
        height=int(upload["height"]),
        byte_size=len(data),
        sha256=str(upload["sha256"]),
        variants="[]",
        source="USER_UPLOAD",
        provider=None,
        attribution=None,
        source_url=None,
        is_primary=1,
        position=0,
        created_by_actor=ctx.actor.label,
        created_at=now,
        updated_at=now,
    )
    session.add(row)
    previous = staging_record(staging, session, job)
    attached = previous.transition(AiStagingState.ATTACHED, image_id)
    session.flush()
    queue.enqueue(
        session,
        job_type=JobType.IMAGE_VARIANTS,
        payload={"image_id": image_id},
        actor=ctx.actor,
        dedupe_key=dedupe_key(image_id),
    )

    def write() -> None:
        images.write(image_key, data)

    def undo() -> None:
        images.delete(image_key)

    ctx.stage_file(write, undo)
    ctx.stage_file(
        partial(staging.save_state, job.id, attached), partial(staging.save_state, job.id, previous)
    )

    def purge() -> None:
        staging.purge(job.id)

    ctx.after_commit(purge)
    if notify is not None:
        ctx.after_commit(notify)
    ctx.audit(
        AuditEntry(
            action="image.created",
            entity_type="image",
            entity_id=image_id,
            summary=f"{role.capitalize()} photo from AI analysis {job.id} kept on release "
            f"{release_id}",
            before=None,
            after={
                "owner": {"kind": "RELEASE", "id": release_id},
                "role": role,
                "is_primary": True,
                "position": 0,
                "mime_type": row.mime_type,
                "sha256": row.sha256,
                "source": "USER_UPLOAD",
                "provider": None,
                "analysis_id": job.id,
            },
            work_id=work_id,
        )
    )
    return image_id
