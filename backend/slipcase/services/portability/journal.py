"""The last completed restore. Catalog selection depends only on the current symlink."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Final

from slipcase.fs import atomic_write_bytes, read_small_file

EXIT_RESTORE_REFUSED: Final = 76
OP_PATTERN: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")


def valid_op(op: str) -> bool:
    return OP_PATTERN.fullmatch(op) is not None


class RestoreRecordState(StrEnum):
    NONE = "none"
    COMPLETED = "completed"
    UNREADABLE = "unreadable"


@dataclass(frozen=True)
class RestoreRecord:
    state: RestoreRecordState
    metadata: dict[str, Any] = field(default_factory=dict)


def record_path(data_dir: Path) -> Path:
    return data_dir / "locks" / "restore-record.json"


def read_record(data_dir: Path) -> RestoreRecord:
    try:
        record = json.loads(read_small_file(record_path(data_dir), 1 << 20))
        if (
            not isinstance(record, dict)
            or record.get("state") != RestoreRecordState.COMPLETED
            or not isinstance(record.get("archive_sha256"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", record["archive_sha256"])
            or not isinstance(record.get("generation"), str)
        ):
            raise ValueError("invalid restore record")
        return RestoreRecord(RestoreRecordState.COMPLETED, record)
    except FileNotFoundError:
        return RestoreRecord(RestoreRecordState.NONE)
    except (OSError, ValueError, RecursionError):
        return RestoreRecord(RestoreRecordState.UNREADABLE)


def write_record(data_dir: Path, metadata: dict[str, Any]) -> None:
    atomic_write_bytes(
        record_path(data_dir),
        json.dumps({**metadata, "state": RestoreRecordState.COMPLETED}, sort_keys=True).encode(),
    )
