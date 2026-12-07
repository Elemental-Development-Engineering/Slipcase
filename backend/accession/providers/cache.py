"""``provider_cache`` read/write with TTLs and negative caching (domain-model §4.6).

One row per ``(provider, cache_key)`` (e.g. ``('openlibrary', 'isbn:9780000000019')``), upserted.
``FOUND`` rows hold the sanitised JSON payload (≤256 KiB; a larger payload is not cached) and its
SHA-256; ``NOT_FOUND`` and ``ERROR`` rows are the negative cache, with the provider's shorter TTLs,
so a missing ISBN or an outage is not re-asked on every scan.

Each call is its own short transaction, never one that is open during a provider request.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final, Literal

from sqlalchemy import delete
from sqlalchemy.orm import Session

from accession.db.models import ProviderCache
from accession.db.session import Database
from accession.domain.clock import format_timestamp, parse_timestamp, utc_now

__all__ = ["CACHE_PAYLOAD_MAX", "CacheEntry", "CacheOutcome", "ProviderCacheStore", "sha256_hex"]

CacheOutcome = Literal["FOUND", "NOT_FOUND", "ERROR"]
CACHE_PAYLOAD_MAX: Final = 256 * 1024
CACHE_KEY_MAX: Final = 500


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True, slots=True)
class CacheEntry:
    provider: str
    cache_key: str
    outcome: CacheOutcome
    http_status: int | None
    payload: Any
    payload_sha256: str | None
    attribution: str | None
    fetched_at: str
    expires_at: str


def _entry(row: ProviderCache) -> CacheEntry:
    return CacheEntry(
        provider=row.provider,
        cache_key=row.cache_key,
        outcome=row.outcome,  # type: ignore[arg-type]
        http_status=row.http_status,
        payload=json.loads(row.payload) if row.payload is not None else None,
        payload_sha256=row.payload_sha256,
        attribution=row.attribution,
        fetched_at=row.fetched_at,
        expires_at=row.expires_at,
    )


class ProviderCacheStore:
    def __init__(self, db: Database, *, clock: Callable[[], datetime] = utc_now) -> None:
        self.db = db
        self.clock = clock

    def get(self, provider: str, cache_key: str) -> CacheEntry | None:
        """The live (unexpired) entry, or ``None``."""
        with self.db.read() as session:
            row = session.get(ProviderCache, (provider, cache_key))
            if row is None or parse_timestamp(row.expires_at) <= self.clock():
                return None
            return _entry(row)

    def put(
        self,
        provider: str,
        cache_key: str,
        *,
        outcome: CacheOutcome,
        ttl_seconds: int,
        http_status: int | None = None,
        payload: Any = None,
        payload_sha256: str | None = None,
        attribution: str | None = None,
    ) -> CacheEntry | None:
        """Upsert an entry. Returns ``None`` (nothing cached) when the key or payload is too big."""
        if len(cache_key) > CACHE_KEY_MAX or ttl_seconds <= 0:
            return None
        encoded: str | None = None
        if payload is not None:
            encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            if len(encoded.encode("utf-8")) > CACHE_PAYLOAD_MAX:
                return None
            payload_sha256 = payload_sha256 or sha256_hex(encoded.encode("utf-8"))
        else:
            payload_sha256 = None
        now = self.clock()
        stamp = format_timestamp(now)
        expires = format_timestamp(now + timedelta(seconds=ttl_seconds))
        attribution = attribution[:500] if attribution else None
        with self.db.write() as session:
            row = session.get(ProviderCache, (provider, cache_key))
            if row is None:
                row = ProviderCache(
                    provider=provider, cache_key=cache_key, created_at=stamp, updated_at=stamp
                )
                session.add(row)
            row.outcome = outcome
            row.http_status = http_status
            row.payload = encoded
            row.payload_sha256 = payload_sha256
            row.attribution = attribution
            row.fetched_at = stamp
            row.expires_at = expires
            row.updated_at = stamp
            session.flush()
            return _entry(row)

    def invalidate(self, provider: str, cache_key: str) -> None:
        with self.db.write() as session:
            session.execute(
                delete(ProviderCache).where(
                    ProviderCache.provider == provider, ProviderCache.cache_key == cache_key
                )
            )


def purge_expired(session: Session, *, now: datetime | None = None) -> int:
    """Delete expired cache rows (housekeeping); returns how many."""
    stamp = format_timestamp(now or utc_now())
    result = session.execute(delete(ProviderCache).where(ProviderCache.expires_at <= stamp))
    return int(getattr(result, "rowcount", 0) or 0)
