"""Image files under ``$DATA_DIR/images/{originals,variants}/`` (ADR-0007 "Storage"; M4-07).

* Storage keys are **generated** from the image UUID, the variant size and the file's SHA-256;
  nothing a client sends ever becomes a path segment. :data:`KEY_PATTERN` is the only shape a
  key may have, and :meth:`ImageStore.path` refuses anything else, or any key whose resolved path
  leaves the images directory (a planted symlink included), so neither a read nor a delete can
  reach a file outside it.
* Writes are atomic: a private temp file in the target directory, ``fsync``, ``os.replace``.
  Directories are ``0700`` and files ``0600``. A full volume removes the temp file and raises
  ``503 STORAGE_UNAVAILABLE`` (``reason: disk_full``, :func:`accession.storage.disk_full`).
* There is no listing and no static mount: files are served only through the authenticated
  variant route.
"""

from __future__ import annotations

import os
import re
import secrets
from pathlib import Path
from typing import Final

from accession.config import Settings
from accession.db.engine import make_private_dirs
from accession.storage import disk_full, is_disk_full

__all__ = ["KEY_PATTERN", "ImageStore", "UnsafeStorageKey"]

KEY_PATTERN: Final = re.compile(
    r"(?:originals/[0-9a-f]{2}/[0-9a-f-]{36}-[0-9a-f]{16}\.(?:jpg|png|webp)"
    r"|variants/[0-9a-f]{2}/[0-9a-f-]{36}-(?:320|1200)-[0-9a-f]{16}\.webp)"
)
_ID: Final = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_EXTENSIONS: Final = frozenset({"jpg", "png", "webp"})


class UnsafeStorageKey(ValueError):
    """A key that is not one this module generates (never used as a path)."""


class ImageStore:
    #: The only key shape this store reads, writes or deletes.
    key_pattern: re.Pattern[str] = KEY_PATTERN

    def __init__(self, root: Path) -> None:
        self.root = root

    @classmethod
    def for_settings(cls, settings: Settings) -> ImageStore:
        return cls(settings.data_dir / "images")

    # ------------------------------------------------------------------ keys

    @staticmethod
    def original_key(image_id: str, sha256: str, extension: str) -> str:
        if not _ID.fullmatch(image_id) or extension not in _EXTENSIONS:
            raise UnsafeStorageKey("bad image id or extension")
        return f"originals/{image_id[:2]}/{image_id}-{sha256[:16]}.{extension}"

    @staticmethod
    def variant_key(image_id: str, size: int, sha256: str) -> str:
        if not _ID.fullmatch(image_id) or size not in (320, 1200):
            raise UnsafeStorageKey("bad image id or size")
        return f"variants/{image_id[:2]}/{image_id}-{size}-{sha256[:16]}.webp"

    def path(self, key: str) -> Path:
        """The file for ``key``; :class:`UnsafeStorageKey` unless it is a generated key that
        resolves inside the images directory."""
        if not self.key_pattern.fullmatch(key):
            raise UnsafeStorageKey("not a generated storage key")
        root = self.root.resolve()
        candidate = (self.root / key).resolve()
        if not candidate.is_relative_to(root) or candidate == root:
            raise UnsafeStorageKey("storage key leaves the images directory")
        return candidate

    # ------------------------------------------------------------------ files

    def write(self, key: str, data: bytes) -> None:
        """Write ``data`` at ``key`` atomically (mode 0600)."""
        target = self.path(key)
        make_private_dirs(target.parent)
        if not target.parent.resolve().is_relative_to(self.root.resolve()):
            raise UnsafeStorageKey("storage directory leaves the images directory")
        temp = target.parent / f".{target.name}.{secrets.token_hex(8)}.tmp"
        try:
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temp, target)
            except BaseException:
                temp.unlink(missing_ok=True)
                raise
        except OSError as exc:
            if is_disk_full(exc):
                raise disk_full() from exc
            raise
        try:
            dir_fd = os.open(target.parent, os.O_RDONLY)
        except OSError:  # pragma: no cover - platforms without directory fds
            return
        try:
            os.fsync(dir_fd)
        except OSError:  # pragma: no cover
            pass
        finally:
            os.close(dir_fd)

    def read(self, key: str) -> bytes:
        return self.path(key).read_bytes()

    def exists(self, key: str) -> bool:
        try:
            return self.path(key).is_file()
        except UnsafeStorageKey:
            return False

    def delete(self, key: str) -> bool:
        """Remove the file for ``key`` if it is there (True when a file was removed)."""
        target = self.path(key)
        try:
            target.unlink()
        except FileNotFoundError:
            return False
        return True
