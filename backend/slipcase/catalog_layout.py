"""Bootstrap a catalog generation and validate the active pointer before using it."""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

from slipcase.catalog_lock import CatalogLock
from slipcase.db.engine import make_private_dirs
from slipcase.fs import atomic_symlink_replace, fsync_dir, read_small_file


def active_generation(data_dir: Path) -> Path | None:
    current = data_dir / "current"
    try:
        target = os.readlink(current)
    except FileNotFoundError:
        return None
    if not re.fullmatch(r"catalogs/[a-zA-Z0-9][a-zA-Z0-9_-]*", target):
        raise OSError(f"invalid catalog pointer at {current}")
    generation = data_dir / target
    if generation.parent.is_symlink() or generation.is_symlink() or not generation.is_dir():
        raise OSError(f"invalid catalog generation at {generation}")
    return generation


def bootstrap_catalog(data_dir: Path) -> Path:
    """Called under catalog ownership. Resume an interrupted legacy promotion."""
    generation = active_generation(data_dir)
    if generation is not None:
        return generation
    # Older versions could stop between renaming db/ and images/. Only import a
    # settled legacy layout. Its original version can still finish the operation.
    legacy_record = data_dir / "locks" / "restore-journal.json"
    try:
        record = json.loads(read_small_file(legacy_record, 1 << 20))
        if not isinstance(record, dict) or record.get("state") != "completed":
            raise ValueError("legacy restore did not complete")
    except FileNotFoundError:
        pass
    except (OSError, ValueError, RecursionError) as exc:
        raise OSError(
            f"cannot promote the legacy catalog: check {legacy_record} "
            "with its original Slipcase version"
        ) from exc
    catalogs = data_dir / "catalogs"
    generation = catalogs / "initial"
    if catalogs.is_symlink() or generation.is_symlink():
        raise OSError(f"invalid catalog directory at {catalogs}")
    sources = [(data_dir / name, generation / name) for name in ("db", "images")]
    for legacy, dest in sources:
        if legacy.is_symlink() or dest.is_symlink():
            raise OSError(f"invalid catalog directory at {legacy} or {dest}")
        if legacy.exists() and (dest.exists() or not legacy.is_dir()):
            raise OSError(f"cannot promote {legacy} to {dest}")
        if dest.exists() and not dest.is_dir():
            raise OSError(f"invalid catalog directory at {dest}")
    make_private_dirs(generation)
    for legacy, dest in sources:
        if legacy.exists():
            legacy.rename(dest)
        else:
            dest.mkdir(mode=0o700, exist_ok=True)
    fsync_dir(generation)
    fsync_dir(catalogs)
    atomic_symlink_replace(data_dir / "current", "catalogs/initial")
    return generation


def ensure_catalog_layout(data_dir: Path) -> Path:
    if active_generation(data_dir) is None:
        with CatalogLock(data_dir):
            bootstrap_catalog(data_dir)
    return data_dir / "current"


def sweep_staging(data_dir: Path) -> list[Path]:
    """Remove abandoned extractions while holding catalog ownership."""
    removed = []
    catalogs = data_dir / "catalogs"
    if catalogs.is_symlink():
        raise OSError(f"invalid catalog directory at {catalogs}")
    for path in catalogs.glob(".staging-*"):
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
            removed.append(path)
    return removed
