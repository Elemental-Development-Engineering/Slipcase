"""A photo of a new item sent straight to the AI (api-contract §14.1 I19, M7).

* :func:`prepare_upload` — the upload checks of ``POST /images`` (size, signature, pixel bound,
  full decode, EXIF/GPS/XMP/ICC dropped, orientation applied; :func:`prepare_image`), plus the
  ≤1200 px WebP copy that is what the model receives.
* :func:`stage_upload` — the two files under ``$DATA_DIR/ai-staging/`` (:mod:`accession.images.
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
import json
import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import IO, Any, Final

from sqlalchemy.orm import Session

from accession.config import Settings
from accession.db.models import Image, Job
from accession.db.session import Database
from accession.domain.clock import new_id, parse_timestamp
from accession.errors import AppError, FieldError, validation_failed
from accession.images import codec
from accession.images.codec import EncodedImage
from accession.images.limits import DECODE_SLOTS
from accession.images.staging import StagingStore
from accession.images.store import ImageStore, UnsafeStorageKey
from accession.images.views import dedupe_key
from accession.jobs import queue
from accession.jobs.model import JobRecord, JobState, JobType
from accession.security.actor import Actor, ActorKind, Scope, check_scopes
from accession.services.audit import AuditEntry
from accession.services.pipeline import CommandContext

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
    from accession.services.images import prepare_image  # images → catalog → this module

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

    def write() -> None:
        store.write(master_key, upload.master.data)
        store.write(send_key, upload.send.data)

    def undo() -> None:
        store.purge(job_id)

    ctx.stage_file(write, undo)


# --------------------------------------------------------------------------- housekeeping


def _drop(store: StagingStore, key: str) -> int:
    try:
        return int(store.delete(key))
    except (UnsafeStorageKey, OSError):
        log.exception("could not remove a staged AI photo")
        return 0


def purge_staging(db: Database, settings: Settings, *, now: float | None = None) -> int:
    """Remove staged photos that are no longer needed; how many files were removed.

    The send copy goes once its job has finished; every file goes when the analysis failed, was
    cancelled, no longer exists, was already attached, or is older than the TTL.
    """
    store = StagingStore.for_settings(settings)
    staged = store.files()
    if not staged:
        return 0
    clock = time.time() if now is None else now
    states: dict[str, tuple[JobState, bool] | None] = {}
    with db.read() as session:
        for analysis_id in {f.analysis_id for f in staged}:
            job = queue.get_job(session, analysis_id)
            states[analysis_id] = (
                (job.state, bool((job.result or {}).get("attached_image_id")))
                if job is not None and job.type == JobType.AI_CANDIDATE.value
                else None
            )
    removed = 0
    for f in staged:
        state = states.get(f.analysis_id)
        age = clock - f.mtime
        if state is None:
            # No analysis: a rolled-back request, or one committing right now (files are
            # written just before the commit), so give it a grace period.
            drop = age > _ORPHAN_GRACE_SECONDS
        else:
            job_state, attached = state
            drop = (
                age > STAGING_TTL_SECONDS
                or attached
                or job_state in (JobState.FAILED, JobState.CANCELLED)
                or (f.is_send_copy and job_state is JobState.SUCCEEDED)
            )
        if drop:
            removed += _drop(store, f.key)
    if removed:
        log.info("purged staged AI photos", extra={"detail": {"files": removed}})
    return removed


# --------------------------------------------------------------------------- attach


def is_attachable(job: JobRecord, now: str) -> bool:
    """A succeeded ``UPLOAD`` analysis whose photo was not attached and is within the TTL."""
    if job.payload.get("source") != "UPLOAD" or job.state is not JobState.SUCCEEDED:
        return False
    if (job.result or {}).get("attached_image_id"):
        return False
    age = parse_timestamp(now) - parse_timestamp(job.created_at)
    return age < timedelta(seconds=STAGING_TTL_SECONDS)


def _refuse(code: str, message: str) -> AppError:
    return validation_failed([FieldError(_LOC, code, message)], reason=code)


def check_attachable(session: Session, actor: Actor, analysis_id: str, now: str) -> JobRecord:
    """``attach_analysis_image``: the caller's own succeeded, unattached photo analysis.

    An agent is ``403 HUMAN_REQUIRED`` (I4); another actor's analysis, an unknown id or one that
    is not a photo analysis is ``404`` (I14); one already attached is ``422
    analysis_image_used``; a failed, unfinished or expired one ``422 analysis_image_unavailable``.
    """
    from accession.services.ai import analysis_not_found, human_required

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
    if (job.result or {}).get("attached_image_id"):
        raise _refuse("analysis_image_used", "This photo was already attached to an entry.")
    if not is_attachable(job, now):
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
    job_row = session.get(Job, job.id)
    assert job_row is not None
    result = dict(job.result or {})
    result.update({"attached_image_id": image_id, "attached_at": now})
    job_row.result = json.dumps(result, sort_keys=True)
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
