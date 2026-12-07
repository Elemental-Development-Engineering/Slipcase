"""Images (api-contract §11.6, ADR-0007; M4-06 ingestion, M4-07 storage and variants).

* :func:`prepare_image` — the ingestion checks shared by uploads and provider artwork: size,
  signature, pixel bound, full decode, then a sanitised master (EXIF/GPS/XMP/ICC dropped,
  orientation applied). Pure: never touches ``$DATA_DIR``, so a dry run can run it.
* :class:`UploadImage` / :class:`UpdateImage` / :class:`DeleteImage` — pipeline commands
  (audited ``image.created`` / ``image.updated`` / ``image.deleted``). The master file is written
  by a staged file write just before the commit (the file exists before the row that names it);
  replaced and deleted files are retired after the commit; a dry run writes nothing.
* :class:`ImageVariantsHandler` — the ``IMAGE_VARIANTS`` job (dedupe key ``image:<id>``):
  320 px and 1200 px WebP variants, made from the stored master after its checksum is verified.
* :func:`image_view` / :func:`images_summary` — ``ImageView`` and the ``images`` summary on
  ``WorkDetail`` / ``ReleaseDetail`` / ``HoldingView``.
* :func:`import_provider_image` — a provider's cover (``resolve_image`` + ``get_image``) through
  exactly the same checks, recorded as ``source: PROVIDER`` with provider and attribution.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, replace
from enum import StrEnum
from functools import partial
from typing import IO, Any, ClassVar, Final, Literal

from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from slipcase.config import Settings
from slipcase.db.models import Image
from slipcase.domain.catalog_review import CatalogChange
from slipcase.domain.clock import new_id
from slipcase.domain.state_machine import StateMachine
from slipcase.errors import AppError, ErrorCode, FieldError, validation_failed
from slipcase.images import codec
from slipcase.images.codec import EncodedImage
from slipcase.images.limits import DECODE_SLOTS
from slipcase.images.store import ImageStore, UnsafeStorageKey
from slipcase.images.views import (
    OWNER_COLUMNS,
    OwnerKind,
    dedupe_key,
    image_view,
    owner_of,
    stored_variants,
    variants_job_ids,
)
from slipcase.jobs import queue
from slipcase.jobs.handlers import JobContext, PermanentJobError, RetryableJobError
from slipcase.jobs.model import JobState, JobType
from slipcase.providers.base import ProviderError
from slipcase.providers.service import ProviderService
from slipcase.schemas.images import (
    IMAGE_MAX_BYTES,
    IMAGE_MAX_PER_OWNER,
    VARIANT_SIZES,
    ImagePatch,
    ImageUploadFields,
)
from slipcase.security.actor import Actor, Scope
from slipcase.services.audit import AuditEntry
from slipcase.services.catalog.commands import not_found
from slipcase.services.pipeline import (
    Command,
    CommandContext,
    CommandResult,
    MutationOptions,
    Pipeline,
)
from slipcase.services.portability.gate import MaintenanceGate

__all__ = [
    "IMAGE_VARIANT_STATE_MACHINE",
    "DeleteImage",
    "ImageVariantState",
    "ImageVariantsHandler",
    "UpdateImage",
    "UploadImage",
    "fetch_provider_image",
    "image_variant_state",
    "import_provider_image",
    "prepare_image",
    "too_large",
    "unsupported",
]

log = logging.getLogger(__name__)

_OWNER_TABLES: Final[dict[str, str]] = {
    "WORK": "works",
    "RELEASE": "releases",
    "HOLDING": "holdings",
}


# --------------------------------------------------------------------------- errors


def too_large() -> AppError:
    return AppError(
        413,
        ErrorCode.UPLOAD_TOO_LARGE,
        "The upload is too large.",
        details={"limit_bytes": IMAGE_MAX_BYTES},
        hint=f"Send an image of at most {IMAGE_MAX_BYTES // (1024 * 1024)} MB.",
    )


def unsupported(
    message: str = "Only JPEG, PNG, WebP and HEIC/HEIF images are accepted.",
) -> AppError:
    return AppError(
        415,
        ErrorCode.UNSUPPORTED_MEDIA_TYPE,
        message,
        details={"accepted": list(codec.ACCEPTED_TYPES)},
        hint="Send a JPEG, PNG, WebP or HEIC/HEIF photo.",
    )


def _field(code: str, message: str, loc: tuple[str | int, ...] = ("body", "file")) -> AppError:
    return validation_failed([FieldError(loc, code, message)], reason=code)


# --------------------------------------------------------------------------- ingestion


def prepare_image(fp: IO[bytes], size: int) -> EncodedImage:
    """Validate and sanitise an image file (upload or provider artwork); raise ``413``/``415``/
    ``422``. ``fp`` is read from the start; the name or declared type is never consulted."""
    if size > IMAGE_MAX_BYTES:
        raise too_large()
    if size <= 0:
        raise _field("image_decode_failed", "The file is empty.")
    fp.seek(0)
    head = fp.read(codec.SNIFF_BYTES)
    try:
        kind = codec.sniff(head)
    except codec.UnsupportedImage as exc:
        raise unsupported() from exc
    fp.seek(0)
    try:
        with DECODE_SLOTS.slot():  # bounded process-wide (images/limits.py)
            decoded = codec.decode(fp, kind)
            master = codec.sanitize(decoded, kind)
    except codec.ImageTooManyPixels as exc:
        raise _field(
            "image_too_many_pixels", "The image has more than 50 megapixels; send a smaller one."
        ) from exc
    except codec.ImageError as exc:
        raise _field("image_decode_failed", "The image could not be decoded.") from exc
    # The stored master is always re-encoded, so the sniffed source format would be recorded
    # nowhere else; carry it so UploadImage can log it once the upload has committed (this
    # function also runs for dry runs, replays and uploads that are later rejected).
    return replace(master, source_kind="heic" if kind == "HEIF" else kind.lower())


# --------------------------------------------------------------------------- shared helpers


class ImageVariantState(StrEnum):
    PENDING = "PENDING"
    READY = "READY"
    FAILED = "FAILED"


IMAGE_VARIANT_STATE_MACHINE = StateMachine(
    "image variants",
    {
        ImageVariantState.PENDING: frozenset({ImageVariantState.READY, ImageVariantState.FAILED}),
        ImageVariantState.FAILED: frozenset({ImageVariantState.PENDING}),
        ImageVariantState.READY: frozenset(),
    },
)


def image_variant_state(
    variants: Sequence[Mapping[str, Any]], job_state: JobState | None = None
) -> ImageVariantState:
    if variants:
        return ImageVariantState.READY
    if job_state in (JobState.FAILED, JobState.CANCELLED, JobState.SUCCEEDED):
        return ImageVariantState.FAILED
    return ImageVariantState.PENDING


def _file_keys(row: Image) -> list[str]:
    return [
        row.storage_key,
        *(str(v["storage_key"]) for v in stored_variants(row) if "storage_key" in v),
    ]


def retire_files(store: ImageStore, keys: Iterable[str]) -> None:
    """Delete an image's files after its row is gone (only generated keys inside the images
    directory; anything else is logged and left alone)."""
    for key in keys:
        try:
            store.delete(key)
        except UnsafeStorageKey:
            log.error("refused to retire a file outside the images directory")
        except OSError:
            log.exception("could not retire an image file")


def _cancel_variants(session: Session, image_id: str) -> None:
    job_ids = session.execute(
        text("SELECT id FROM jobs WHERE type = :t AND dedupe_key = :k AND state = :s"),
        {"t": JobType.IMAGE_VARIANTS.value, "k": dedupe_key(image_id), "s": JobState.PENDING},
    ).scalars()
    for job_id in list(job_ids):
        queue.cancel(session, job_id)


def _clear_primary(session: Session, kind: OwnerKind, owner_id: str, now: str) -> None:
    column = getattr(Image, OWNER_COLUMNS[kind])
    session.execute(
        update(Image)
        .where(column == owner_id, Image.is_primary == 1)
        .values(is_primary=0, updated_at=now)
    )


def _audit_snapshot(row: Image) -> dict[str, Any]:
    kind, owner_id = owner_of(row)
    return {
        "owner": {"kind": kind, "id": owner_id},
        "role": row.role,
        "is_primary": bool(row.is_primary),
        "position": row.position,
        "mime_type": row.mime_type,
        "sha256": row.sha256,
        "source": row.source,
        "provider": row.provider,
    }


def _get(session: Session, image_id: str) -> Image:
    row = session.get(Image, image_id)
    if row is None:
        raise not_found("image", image_id)
    return row


def _operation(command: str, target_id: str | None, payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "command": command,
        "target_entity_type": "image",
        "target_id": target_id,
        "expected_revision": None,
        "payload": payload,
    }


# --------------------------------------------------------------------------- upload


@dataclass(frozen=True, slots=True)
class ImageSource:
    source: Literal["USER_UPLOAD", "PROVIDER"] = "USER_UPLOAD"
    provider: str | None = None
    attribution: str | None = None
    source_url: str | None = None


@dataclass(frozen=True, slots=True)
class _UploadPre:
    kind: OwnerKind
    owner_id: str
    replaced_id: str | None
    replaced_primary: bool
    replaced_position: int

    @property
    def catalog_change(self) -> CatalogChange | None:
        """A replacement retires the old image: destructive for the review policy (agents)."""
        return CatalogChange(removes_image=True) if self.replaced_id is not None else None


@dataclass(frozen=True, slots=True)
class _DeletePre:
    image_id: str

    @property
    def catalog_change(self) -> CatalogChange:
        """Deleting an image is destructive and not proposable (api-contract §13.1 P3)."""
        return CatalogChange(removes_image=True)


def owner_fields(fields: ImageUploadFields) -> tuple[OwnerKind, str]:
    candidates: tuple[tuple[OwnerKind, str | None], ...] = (
        ("WORK", fields.work_id),
        ("RELEASE", fields.release_id),
        ("HOLDING", fields.holding_id),
    )
    given = [(kind, value) for kind, value in candidates if value is not None]
    if len(given) != 1:
        raise _field(
            "image_owner_required",
            "Send exactly one of work_id, release_id or holding_id.",
            ("body",),
        )
    return given[0]


class UploadImage(Command):
    """``POST /api/v1/images``: store a sanitised master, queue ``IMAGE_VARIANTS``."""

    name: ClassVar[str] = "UploadImage"
    required_scopes: ClassVar[tuple[Scope | str, ...]] = (Scope.IMAGES_WRITE, Scope.CATALOG_READ)

    def __init__(
        self,
        store: ImageStore,
        fields: ImageUploadFields,
        master: EncodedImage,
        *,
        source: ImageSource | None = None,
        notify: Callable[[], None] | None = None,
    ) -> None:
        self.store = store
        self.fields = fields
        self.master = master
        self.source = source or ImageSource()
        self.notify = notify
        self.image_id = new_id()

    def load_pre_state(self, ctx: CommandContext) -> _UploadPre:
        kind, owner_id = owner_fields(self.fields)
        session = ctx.session
        exists = session.execute(
            text(f"SELECT 1 FROM {_OWNER_TABLES[kind]} WHERE id = :id"),  # noqa: S608 - fixed
            {"id": owner_id},
        ).first()
        if exists is None:
            raise not_found(kind.lower(), owner_id)
        column = getattr(Image, OWNER_COLUMNS[kind])
        replaced: Image | None = None
        if self.fields.replaces_image_id is not None:
            replaced = session.get(Image, self.fields.replaces_image_id)
            if replaced is None or owner_of(replaced) != (kind, owner_id):
                raise _field(
                    "image_owner_mismatch",
                    "replaces_image_id must name an image of the same owner.",
                    ("body", "replaces_image_id"),
                )
        count = int(
            session.execute(
                select(func.count()).select_from(Image).where(column == owner_id)
            ).scalar_one()
        )
        if count - (1 if replaced is not None else 0) >= IMAGE_MAX_PER_OWNER:
            raise _field(
                "image_limit_reached",
                f"This {kind.lower()} already has {IMAGE_MAX_PER_OWNER} images; delete one first.",
                ("body", OWNER_COLUMNS[kind]),
            )
        return _UploadPre(
            kind,
            owner_id,
            replaced.id if replaced is not None else None,
            bool(replaced.is_primary) if replaced is not None else False,
            replaced.position if replaced is not None else 0,
        )

    def proposal_operation(self, pre_state: Any) -> dict[str, Any]:
        payload = self.fields.model_dump(mode="json", exclude_none=True)
        payload["sha256"] = self.master.sha256
        return _operation(self.name, None, payload)

    def execute(self, ctx: CommandContext, pre_state: _UploadPre) -> CommandResult:
        session, now = ctx.session, ctx.now
        fields, master = self.fields, self.master
        kind, owner_id = pre_state.kind, pre_state.owner_id
        is_primary, position = fields.is_primary, fields.position
        if pre_state.replaced_id is not None:
            old = _get(session, pre_state.replaced_id)
            before = _audit_snapshot(old)
            keys = _file_keys(old)
            _cancel_variants(session, old.id)
            session.delete(old)
            session.flush()
            store = self.store
            ctx.after_commit(lambda: retire_files(store, keys))
            ctx.audit(
                AuditEntry(
                    action="image.deleted",
                    entity_type="image",
                    entity_id=pre_state.replaced_id,
                    summary=f"Image replaced by {self.image_id}",
                    before=before,
                    after=None,
                    work_id=owner_id if kind == "WORK" else None,
                )
            )
            # The replacement takes the old image's place unless the request says otherwise.
            if "is_primary" not in fields.model_fields_set:
                is_primary = pre_state.replaced_primary
            if "position" not in fields.model_fields_set:
                position = pre_state.replaced_position
        if is_primary:
            _clear_primary(session, kind, owner_id, now)
        key = self.store.original_key(self.image_id, master.sha256, master.extension)
        source = self.source
        row = Image(
            id=self.image_id,
            work_id=owner_id if kind == "WORK" else None,
            release_id=owner_id if kind == "RELEASE" else None,
            holding_id=owner_id if kind == "HOLDING" else None,
            role=fields.role,
            storage_key=key,
            mime_type=master.mime_type,
            width=master.width,
            height=master.height,
            byte_size=master.byte_size,
            sha256=master.sha256,
            variants="[]",
            source=source.source,
            provider=source.provider,
            attribution=source.attribution,
            source_url=source.source_url,
            is_primary=1 if is_primary else 0,
            position=position,
            created_by_actor=ctx.actor.label,
            created_at=now,
            updated_at=now,
        )
        session.add(row)
        session.flush()
        job = queue.enqueue(
            session,
            job_type=JobType.IMAGE_VARIANTS,
            payload={"image_id": self.image_id},
            actor=ctx.actor,
            dedupe_key=dedupe_key(self.image_id),
        ).job
        store, data = self.store, master.data
        ctx.stage_file(lambda: store.write(key, data), lambda: retire_files(store, [key]))
        if master.source_kind is not None:
            # After the commit only: not on a dry run, an idempotent replay or a rejected upload.
            # V-10 reads this line to confirm a phone really sent HEIC. No user data in it.
            tag = " source=provider" if source.source == "PROVIDER" else ""
            ctx.after_commit(lambda: log.info("image.ingested kind=%s%s", master.source_kind, tag))
        if self.notify is not None:
            ctx.after_commit(self.notify)
        ctx.audit(
            AuditEntry(
                action="image.created",
                entity_type="image",
                entity_id=self.image_id,
                summary=f"{fields.role.capitalize()} image added to {kind.lower()} {owner_id}",
                before=None,
                after=_audit_snapshot(row),
                work_id=owner_id if kind == "WORK" else None,
            )
        )
        return CommandResult(
            body=image_view(row, job.id),
            status=201,
            resource_type="image",
            resource_id=self.image_id,
            headers={"Location": f"/api/v1/images/{self.image_id}"},
        )


# --------------------------------------------------------------------------- patch / delete


class UpdateImage(Command):
    """``PATCH /api/v1/images/{id}``: re-role, (un)set primary, reorder."""

    name: ClassVar[str] = "UpdateImage"
    required_scopes: ClassVar[tuple[Scope | str, ...]] = (Scope.IMAGES_WRITE,)

    def __init__(self, image_id: str, body: ImagePatch) -> None:
        self.image_id = image_id
        self.body = body

    def _changes(self) -> dict[str, Any]:
        given = {name: getattr(self.body, name) for name in self.body.model_fields_set}
        nulls = [name for name, value in given.items() if value is None]
        if nulls:
            raise validation_failed(
                [
                    FieldError(("body", name), "null_not_allowed", f"{name} cannot be null.")
                    for name in sorted(nulls)
                ]
            )
        if not given:
            raise _field(
                "empty_patch", "Send at least one of role, is_primary or position.", ("body",)
            )
        return given

    def load_pre_state(self, ctx: CommandContext) -> str:
        self._changes()
        return _get(ctx.session, self.image_id).id

    def proposal_operation(self, pre_state: Any) -> dict[str, Any]:
        return _operation(
            self.name, self.image_id, self.body.model_dump(mode="json", exclude_unset=True)
        )

    def execute(self, ctx: CommandContext, pre_state: str) -> CommandResult:
        session = ctx.session
        row = _get(session, pre_state)
        changes = self._changes()
        current = {"role": row.role, "is_primary": bool(row.is_primary), "position": row.position}
        changed = {k: v for k, v in changes.items() if current[k] != v}
        job_id = variants_job_ids(session, [row.id]).get(row.id)
        if not changed:
            return CommandResult(
                body=image_view(row, job_id),
                resource_type="image",
                resource_id=row.id,
                mutated=False,
            )
        kind, owner_id = owner_of(row)
        if changed.get("is_primary") is True:
            _clear_primary(session, kind, owner_id, ctx.now)
            session.flush()
        if "role" in changed:
            row.role = changed["role"]
        if "is_primary" in changed:
            row.is_primary = 1 if changed["is_primary"] else 0
        if "position" in changed:
            row.position = changed["position"]
        row.updated_at = ctx.now
        session.flush()
        ctx.audit(
            AuditEntry(
                action="image.updated",
                entity_type="image",
                entity_id=row.id,
                summary=f"Image {', '.join(sorted(changed))} changed",
                before={k: current[k] for k in changed},
                after=dict(changed),
                work_id=owner_id if kind == "WORK" else None,
            )
        )
        return CommandResult(
            body=image_view(row, job_id), resource_type="image", resource_id=row.id
        )


class DeleteImage(Command):
    """``DELETE /api/v1/images/{id}``: the row goes in the transaction, the files after it."""

    name: ClassVar[str] = "DeleteImage"
    required_scopes: ClassVar[tuple[Scope | str, ...]] = (Scope.IMAGES_WRITE,)

    def __init__(self, store: ImageStore, image_id: str) -> None:
        self.store = store
        self.image_id = image_id

    def load_pre_state(self, ctx: CommandContext) -> _DeletePre:
        return _DeletePre(_get(ctx.session, self.image_id).id)

    def proposal_operation(self, pre_state: Any) -> dict[str, Any]:
        return _operation(self.name, self.image_id, {})

    def execute(self, ctx: CommandContext, pre_state: _DeletePre) -> CommandResult:
        session = ctx.session
        image_id = pre_state.image_id
        row = _get(session, image_id)
        kind, owner_id = owner_of(row)
        before = _audit_snapshot(row)
        keys = _file_keys(row)
        _cancel_variants(session, row.id)
        session.delete(row)
        session.flush()
        store = self.store
        ctx.after_commit(lambda: retire_files(store, keys))
        ctx.audit(
            AuditEntry(
                action="image.deleted",
                entity_type="image",
                entity_id=image_id,
                summary=f"Image removed from {kind.lower()} {owner_id}",
                before=before,
                after=None,
                work_id=owner_id if kind == "WORK" else None,
            )
        )
        return CommandResult(
            body={"id": image_id, "deleted": True}, resource_type="image", resource_id=image_id
        )


# --------------------------------------------------------------------------- variants job


@dataclass
class StoreImageVariants(Command):
    name = "StoreImageVariants"
    store: ImageStore
    image_id: str
    master_key: str
    variants: list[tuple[int, EncodedImage]]

    def execute(self, ctx: CommandContext, pre_state: Any) -> CommandResult:
        row = ctx.session.get(Image, self.image_id)
        if row is None or row.storage_key != self.master_key:
            return CommandResult(
                {"image_id": self.image_id, "variants": [], "skipped": "image_deleted"},
                mutated=False,
            )
        done = stored_variants(row)
        current = image_variant_state(done)
        if current is ImageVariantState.READY:
            return CommandResult(
                {"image_id": self.image_id, "variants": sorted(int(v["size"]) for v in done)},
                mutated=False,
            )
        made = []
        for size, variant in self.variants:
            key = self.store.variant_key(self.image_id, size, variant.sha256)
            ctx.stage_file(
                partial(self.store.write, key, variant.data),
                partial(retire_files, self.store, [key]),
            )
            made.append(
                {
                    "size": size,
                    "width": variant.width,
                    "height": variant.height,
                    "mime_type": variant.mime_type,
                    "byte_size": variant.byte_size,
                    "sha256": variant.sha256,
                    "storage_key": key,
                }
            )
        IMAGE_VARIANT_STATE_MACHINE.assert_transition(current, image_variant_state(made))
        row.variants = json.dumps(made, sort_keys=True)
        ctx.audit(
            AuditEntry("image.variants_created", "image", self.image_id, "Created image variants")
        )
        return CommandResult(
            {"image_id": self.image_id, "variants": [size for size, _ in self.variants]}
        )


class ImageVariantsHandler:
    """``IMAGE_VARIANTS``: 320 px and 1200 px WebP variants of one image's master.

    Idempotent: an image that already has variants, or no longer exists, succeeds with nothing
    to do; files written for an image deleted or replaced meanwhile are removed again. Derived
    data only, so it needs no scope beyond an active initiating actor.
    """

    job_type: ClassVar[str] = JobType.IMAGE_VARIANTS.value
    lease_seconds: ClassVar[int] = 120
    reclaim_on_expiry: ClassVar[bool] = True
    required_scopes: ClassVar[tuple[str, ...]] = ()
    #: Variants derive from an upload that was authorised when it happened and write no catalog
    #: data, so a since-disabled or revoked uploader must not leave the image without variants.
    requires_active_actor: ClassVar[bool] = False

    def run(self, ctx: JobContext) -> Mapping[str, Any]:
        image_id = str(ctx.payload.get("image_id", ""))
        db = ctx.services.db
        store = ImageStore.for_settings(ctx.services.settings)
        with db.read() as session:
            row = session.get(Image, image_id)
            if row is None:
                return {"image_id": image_id, "variants": [], "skipped": "image_deleted"}
            key, sha, mime = row.storage_key, row.sha256, row.mime_type
            done = stored_variants(row)
        if image_variant_state(done) is ImageVariantState.READY:
            return {"image_id": image_id, "variants": sorted(int(v["size"]) for v in done)}
        try:
            data = store.read(key)
        except FileNotFoundError as exc:
            raise PermanentJobError(f"the master file of image {image_id} is missing") from exc
        except UnsafeStorageKey as exc:
            raise PermanentJobError(f"image {image_id} has an unsafe storage key") from exc
        except OSError as exc:
            raise RetryableJobError(f"cannot read the master of image {image_id}") from exc
        if hashlib.sha256(data).hexdigest() != sha:
            raise PermanentJobError(f"the master of image {image_id} fails its checksum")
        variants = []
        with DECODE_SLOTS.slot():  # the decoded master is the big allocation: bounded
            try:
                master = codec.load_master(data, mime, fit=max(VARIANT_SIZES))
            except codec.ImageError as exc:
                raise PermanentJobError(
                    f"the master of image {image_id} cannot be decoded"
                ) from exc
            for size in VARIANT_SIZES:
                variant = codec.make_variant(master, size)
                variants.append((size, variant))
                ctx.heartbeat(self.lease_seconds)
            del master
        pipeline = ctx.services.pipeline or Pipeline(db)
        gate = (
            MaintenanceGate(ctx.services.settings.data_dir).mutation()
            if pipeline.gate is None
            else nullcontext()
        )
        try:
            with gate:
                outcome = pipeline.run(
                    StoreImageVariants(store, image_id, key, variants),
                    Actor.system(self.job_type),
                    MutationOptions(operation="IMAGE_VARIANTS"),
                )
        except AppError as exc:
            if exc.code == ErrorCode.MAINTENANCE_IN_PROGRESS:
                raise RetryableJobError(exc.message) from exc
            raise
        return {k: v for k, v in outcome.body.items() if k != "warnings"}


def read_variant(
    store: ImageStore, row: Image, size: int
) -> tuple[bytes, Mapping[str, Any]] | None:
    """The bytes and entry of one variant, or ``None`` while pending / unknown size."""
    entry = next((v for v in stored_variants(row) if int(v["size"]) == size), None)
    if entry is None or "storage_key" not in entry:
        return None
    try:
        return store.read(str(entry["storage_key"])), entry
    except (FileNotFoundError, UnsafeStorageKey):
        log.warning("an image variant file is missing", extra={"detail": row.id})
        return None


# --------------------------------------------------------------------------- provider artwork


@dataclass(frozen=True, slots=True)
class ProviderImage:
    master: EncodedImage
    source: ImageSource


def fetch_provider_image(
    service: ProviderService, provider: str, provider_item_id: str
) -> ProviderImage | None:
    """Fetch an item's cover from an enabled provider and run it through :func:`prepare_image`.

    ``None`` when the provider offers no image; ``503 PROVIDER_UNAVAILABLE`` when it is disabled
    or fails; the same ``413``/``415``/``422`` as an upload when the bytes are not acceptable.
    """
    from slipcase.services.metadata import provider_unavailable

    adapter = next(iter(service.enabled([provider])), None)
    if adapter is None:
        raise provider_unavailable(f"Provider {provider!r} is not enabled.")
    if not adapter.policy.images.allowed:
        raise provider_unavailable(f"{adapter.policy.display_name} images are not ingested.")
    ctx = service.context(adapter)
    try:
        ref = adapter.resolve_image(ctx, provider_item_id)
        if ref is None:
            return None
        response = ctx.get_image(ref.url)
    except ProviderError as exc:
        raise provider_unavailable(str(exc)) from exc
    master = prepare_image(io.BytesIO(response.content), len(response.content))
    attribution = (ref.attribution or adapter.policy.attribution or adapter.policy.display_name)[
        :500
    ]
    source_url = response.url if response.url.startswith("https://") else None
    return ProviderImage(
        master,
        ImageSource(
            source="PROVIDER",
            provider=adapter.policy.name,
            attribution=attribution,
            source_url=source_url[:1000] if source_url else None,
        ),
    )


def import_provider_image(
    *,
    pipeline: Any,
    settings: Settings,
    service: ProviderService,
    actor: Actor,
    options: Any,
    provider: str,
    provider_item_id: str,
    fields: ImageUploadFields,
    notify: Callable[[], None] | None = None,
) -> Any:
    """Import a provider's cover for an owner through the upload command (same checks, same
    audit, ``source: PROVIDER``). Returns the pipeline outcome, or ``None`` when the provider
    has no image for the item."""
    fetched = fetch_provider_image(service, provider, provider_item_id)
    if fetched is None:
        return None
    command = UploadImage(
        ImageStore.for_settings(settings),
        fields,
        fetched.master,
        source=fetched.source,
        notify=notify,
    )
    return pipeline.run(command, actor, options)
