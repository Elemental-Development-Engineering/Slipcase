"""Ephemeral AI photo staging under ``$DATA_DIR/ai-staging/`` (api-contract §14.1 I19).

A photo uploaded straight to ``POST /api/v1/ai/analyses`` is not an ``Image``: it is held here
only for its analysis, with media and lifecycle metadata keyed by the analysis (job) id:

* the sanitised master (``<id>-<sha16>.<jpg|png|webp>``; EXIF/GPS/XMP/ICC already dropped by
  :func:`slipcase.services.images.prepare_image`), which a commit may attach to the new entry;
* the copy sent to the model (``<id>-send-<sha16>.webp``, at most 1200 px wide), removed as soon
  as the job has finished;
* the atomic ``<id>.state.json`` record with the state, UTC expiry and attached image id.

Keys are generated from the job id and the file's SHA-256 only, so nothing a client sends
becomes a path; the same containment checks as :class:`ImageStore` apply (0700 directory, 0600
files, atomic writes, no symlink escape). There is no route that lists or serves these files.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, replace
from enum import StrEnum
from typing import Final

from slipcase.config import Settings
from slipcase.domain.clock import parse_timestamp
from slipcase.domain.state_machine import StateMachine
from slipcase.images.store import ImageStore, UnsafeStorageKey

__all__ = [
    "AI_STAGING_STATE_MACHINE",
    "STAGING_DIR",
    "STAGING_KEY_PATTERN",
    "AiStagingState",
    "StagedFile",
    "StagingRecord",
    "StagingStore",
]

STAGING_DIR: Final = "ai-staging"
_UUID: Final = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
STAGING_KEY_PATTERN: Final = re.compile(
    rf"(?P<id>{_UUID})-(?:(?P<send>send)-)?[0-9a-f]{{16}}\.(?:jpg|png|webp)"
)
_ID: Final = re.compile(_UUID)
_EXTENSIONS: Final = frozenset({"jpg", "png", "webp"})


@dataclass(frozen=True, slots=True)
class StagedFile:
    key: str
    analysis_id: str
    is_send_copy: bool
    mtime: float


class AiStagingState(StrEnum):
    STAGED_FOR_SEND = "STAGED_FOR_SEND"
    AWAITING_ATTACH = "AWAITING_ATTACH"
    ATTACHED = "ATTACHED"
    DISCARDED = "DISCARDED"
    EXPIRED = "EXPIRED"


AI_STAGING_STATE_MACHINE = StateMachine(
    "staged photo",
    {
        AiStagingState.STAGED_FOR_SEND: frozenset(
            {AiStagingState.AWAITING_ATTACH, AiStagingState.DISCARDED, AiStagingState.EXPIRED}
        ),
        AiStagingState.AWAITING_ATTACH: frozenset(
            {AiStagingState.ATTACHED, AiStagingState.DISCARDED, AiStagingState.EXPIRED}
        ),
        AiStagingState.ATTACHED: frozenset(),
        AiStagingState.DISCARDED: frozenset(),
        AiStagingState.EXPIRED: frozenset(),
    },
)


@dataclass(frozen=True, slots=True)
class StagingRecord:
    state: AiStagingState
    expires_at: str
    attached_image_id: str | None = None

    def transition(self, target: AiStagingState, image_id: str | None = None) -> StagingRecord:
        AI_STAGING_STATE_MACHINE.assert_transition(self.state, target)
        if (target is AiStagingState.ATTACHED) != (image_id is not None):
            raise ValueError("attached photos require an image id")
        return replace(self, state=target, attached_image_id=image_id)


class StagingStore(ImageStore):
    key_pattern = re.compile(rf"(?:{STAGING_KEY_PATTERN.pattern}|{_UUID}\.state\.json)")

    def load_state(self, analysis_id: str) -> StagingRecord | None:
        try:
            raw = json.loads(self.read(f"{analysis_id}.state.json"))
        except FileNotFoundError:
            return None
        record = StagingRecord(
            AiStagingState(raw["state"]), raw["expires_at"], raw["attached_image_id"]
        )
        parse_timestamp(record.expires_at)
        return record

    def save_state(self, analysis_id: str, record: StagingRecord) -> None:
        self.write(f"{analysis_id}.state.json", json.dumps(asdict(record)).encode())

    @classmethod
    def for_settings(cls, settings: Settings) -> StagingStore:
        return cls(settings.data_dir / STAGING_DIR)

    @staticmethod
    def master_key(analysis_id: str, sha256: str, extension: str) -> str:
        if not _ID.fullmatch(analysis_id) or extension not in _EXTENSIONS:
            raise UnsafeStorageKey("bad analysis id or extension")
        return f"{analysis_id}-{sha256[:16]}.{extension}"

    @staticmethod
    def send_key(analysis_id: str, sha256: str) -> str:
        if not _ID.fullmatch(analysis_id):
            raise UnsafeStorageKey("bad analysis id")
        return f"{analysis_id}-send-{sha256[:16]}.webp"

    def files(self) -> list[StagedFile]:
        """The staged files (regular files with a generated name; anything else is ignored)."""
        if not self.root.is_dir():
            return []
        found: list[StagedFile] = []
        for entry in self.root.iterdir():
            match = STAGING_KEY_PATTERN.fullmatch(entry.name)
            if match is None or entry.is_symlink() or not entry.is_file():
                continue
            try:
                mtime = entry.stat().st_mtime
            except FileNotFoundError:
                continue
            found.append(StagedFile(entry.name, match["id"], match["send"] is not None, mtime))
        return found

    def purge(self, analysis_id: str, *, send_only: bool = False) -> int:
        """Delete the staged files of one analysis; how many were removed."""
        removed = 0
        for staged in self.files():
            if staged.analysis_id == analysis_id and (staged.is_send_copy or not send_only):
                removed += int(self.delete(staged.key))
        return removed
