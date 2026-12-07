"""Ephemeral AI photo staging under ``$DATA_DIR/ai-staging/`` (api-contract §14.1 I19).

A photo uploaded straight to ``POST /api/v1/ai/analyses`` is not an ``Image``: it is held here
only for its analysis, as two files keyed by the analysis (job) id:

* the sanitised master (``<id>-<sha16>.<jpg|png|webp>``; EXIF/GPS/XMP/ICC already dropped by
  :func:`accession.services.images.prepare_image`), which a commit may attach to the new entry;
* the copy sent to the model (``<id>-send-<sha16>.webp``, at most 1200 px wide), removed as soon
  as the job has finished.

Keys are generated from the job id and the file's SHA-256 only, so nothing a client sends
becomes a path; the same containment checks as :class:`ImageStore` apply (0700 directory, 0600
files, atomic writes, no symlink escape). There is no route that lists or serves these files.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

from accession.config import Settings
from accession.images.store import ImageStore, UnsafeStorageKey

__all__ = ["STAGING_DIR", "STAGING_KEY_PATTERN", "StagedFile", "StagingStore"]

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


class StagingStore(ImageStore):
    key_pattern = STAGING_KEY_PATTERN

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
