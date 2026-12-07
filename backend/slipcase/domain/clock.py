"""Time and identifier conventions (brief D3, D4)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

__all__ = ["format_timestamp", "new_id", "parse_timestamp", "utc_now", "utc_now_iso"]


def utc_now() -> datetime:
    return datetime.now(UTC)


def format_timestamp(value: datetime) -> str:
    """UTC ISO 8601, millisecond precision, ``Z`` suffix: ``2026-11-07T14:03:22.120Z``."""
    if value.tzinfo is None:
        raise ValueError("timestamps must be timezone-aware")
    return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_timestamp(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def utc_now_iso(offset: timedelta | None = None) -> str:
    now = utc_now()
    return format_timestamp(now + offset if offset else now)


def new_id() -> str:
    """A lowercase UUIDv4 string (36 characters)."""
    return str(uuid.uuid4())
