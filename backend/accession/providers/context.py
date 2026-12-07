"""What an adapter is handed for one call: policy-checked, throttled, cached HTTP.

:meth:`ProviderContext.get_json` is the only way an adapter fetches metadata:

1. a live ``provider_cache`` entry answers first (``FOUND`` → the cached payload; ``NOT_FOUND``
   → "nothing"; ``ERROR`` → :class:`ProviderUnavailable` until it expires);
2. with ``PROVIDERS_OFFLINE=true`` a miss is :class:`ProviderUnavailable` (no request);
3. the provider's throttle grants a slot (or raises :class:`ProviderRateLimited`);
4. :class:`~accession.providers.http.OutboundClient` makes the request under the outbound policy;
   when the call has a **deadline** (the 8 s interactive budget, the job's longer one), no
   request starts and no throttle wait is slept once it would be crossed, and each request's
   timeout is capped to the time left (:class:`ProviderTimedOut`, not cached as an error, since
   the provider did nothing wrong). Adapters treat optional sub-fetches (Open Library authors and
   Work record, the second TMDB search kind) as best effort and return what they already have;
5. the answer is cached by outcome (``404``/``410`` → ``NOT_FOUND``; 5xx, timeouts, bad payloads
   → ``ERROR``; ``429`` is not cached but starts the throttle's cooldown; ``401`` to a request
   that carried the provider's key is :class:`ProviderKeyRejected`, not cached, so a corrected
   key works at once; any other ``401``/``403`` is an outage like a 5xx) and returned with its
   provenance (``retrieved_at``, ``source_url`` without the query string, ``payload_sha256`` of the
   bytes received).
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from accession.config import Settings
from accession.domain.clock import format_timestamp, parse_timestamp, utc_now
from accession.providers.base import (
    Provenance,
    ProviderKeyRejected,
    ProviderPolicy,
    ProviderRateLimited,
    ProviderTimedOut,
    ProviderUnavailable,
)
from accession.providers.cache import ProviderCacheStore, sha256_hex
from accession.providers.http import (
    OutboundClient,
    OutboundError,
    OutboundRefused,
    OutboundResponse,
    OutboundTimeout,
    safe_url,
)
from accession.providers.throttle import ProviderThrottle
from accession.services.provider_credentials import resolve_credential

__all__ = ["FetchResult", "ProviderContext"]


@dataclass(frozen=True, slots=True)
class FetchResult:
    found: bool
    payload: Any
    status: int | None
    source_url: str
    retrieved_at: str
    payload_sha256: str | None
    from_cache: bool
    cache_key: str

    def provenance(self, policy: ProviderPolicy) -> Provenance:
        return Provenance(
            provider=policy.name,
            retrieved_at=self.retrieved_at,
            source_url=self.source_url,
            payload_sha256=self.payload_sha256,
            attribution=policy.attribution,
            from_cache=self.from_cache,
        )


def _retry_after(headers: Mapping[str, str]) -> float | None:
    value = headers.get("retry-after", "").strip()
    return float(value) if value.isdigit() else None


@dataclass(slots=True)
class ProviderContext:
    policy: ProviderPolicy
    http: OutboundClient
    throttle: ProviderThrottle
    cache: ProviderCacheStore
    settings: Settings
    offline: bool = False
    clock: Callable[[], datetime] = utc_now
    #: The call's deadline on :attr:`monotonic` (``None``: only the per-request 15 s applies).
    deadline: float | None = None
    monotonic: Callable[[], float] = time.monotonic

    def remaining(self) -> float | None:
        """Seconds left before :attr:`deadline` (``None`` without one; may be <= 0)."""
        return None if self.deadline is None else self.deadline - self.monotonic()

    def out_of_time(self) -> bool:
        left = self.remaining()
        return left is not None and left <= 0

    def _budget(self) -> float | None:
        left = self.remaining()
        if left is not None and left <= 0:
            raise ProviderTimedOut(
                self.policy.name, f"no time left for another {self.policy.display_name} request"
            )
        return left

    def credential(self, name: str) -> str | None:
        """A configured secret (``tmdb_api_key`` …), never logged or cached: the environment
        value, else the one saved in Settings (read on every call, so a change applies at once)."""
        return resolve_credential(self.settings, name)[0]

    def _unavailable(self, message: str, retry_after: float | None = None) -> ProviderUnavailable:
        return ProviderUnavailable(self.policy.name, message, retry_after=retry_after)

    def _key_rejected(self, status: int) -> ProviderKeyRejected:
        return ProviderKeyRejected(
            self.policy.name, f"{self.policy.display_name} refused the API key ({status})"
        )

    def check_key(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        """One authenticated request that only proves a candidate key works (Settings, saving
        a key): never cached, never logged. Returns on ``2xx``; :class:`ProviderKeyRejected` on
        ``401`` only (TMDB's answer to a bad key; a ``403`` can be an edge or regional block and
        says nothing about the key); :class:`ProviderUnavailable` (or a subclass) for anything
        else, offline mode included. ``429``, ``403`` and ``5xx`` start the throttle's cooldown as
        they do for a lookup. The call's deadline bounds it like any other request."""
        if self.offline:
            raise self._unavailable(
                "outbound provider requests are switched off (PROVIDERS_OFFLINE)"
            )
        self.throttle.acquire(budget=self._budget())
        try:
            response = self.http.get(
                url,
                hosts=self.policy.hosts,
                params=params,
                headers=headers,
                accept="json",
                max_bytes=self.policy.max_json_bytes,
                timeout=self._budget(),
            )
        except OutboundError as exc:
            raise self._unavailable(str(exc)) from exc
        status = response.status
        if status == 401:  # the request carried the candidate key: only 401 says it is bad
            raise self._key_rejected(status)
        if status == 429:  # the same backoff as a lookup's 429, so a save cannot hammer the API
            retry = _retry_after(response.headers)
            self.throttle.penalize(retry)
            raise ProviderRateLimited(
                self.policy.name, f"{self.policy.display_name} rate limited the request",
                retry_after=retry,
            )  # fmt: skip
        if status >= 500 or status == 403:
            self.throttle.penalize(_retry_after(response.headers))
        if not 200 <= status < 300:
            raise self._unavailable(f"{self.policy.display_name} answered {status}")

    def _cache_error(self, key: str, status: int | None) -> None:
        self.cache.put(
            self.policy.name, key, outcome="ERROR", ttl_seconds=self.policy.ttl_error,
            http_status=status,
        )  # fmt: skip

    def get_json(
        self,
        url: str,
        *,
        cache_key: str,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        authenticated: bool = False,
    ) -> FetchResult:
        """``authenticated``: the request carries the provider's credential, so a ``401`` is a
        verdict on that key (:class:`ProviderKeyRejected`) rather than an outage."""
        name = self.policy.name
        cached = self.cache.get(name, cache_key)
        if cached is not None:
            if cached.outcome == "ERROR":
                left = (parse_timestamp(cached.expires_at) - self.clock()).total_seconds()
                raise self._unavailable(
                    f"{self.policy.display_name} failed recently; not retried yet",
                    retry_after=max(1.0, left),
                )
            return FetchResult(
                found=cached.outcome == "FOUND",
                payload=cached.payload,
                status=cached.http_status,
                source_url=safe_url(url),
                retrieved_at=cached.fetched_at,
                payload_sha256=cached.payload_sha256,
                from_cache=True,
                cache_key=cache_key,
            )
        if self.offline:
            raise self._unavailable(
                "outbound provider requests are switched off (PROVIDERS_OFFLINE)"
            )
        self.throttle.acquire(budget=self._budget())
        budget = self._budget()
        try:
            response = self.http.get(
                url,
                hosts=self.policy.hosts,
                params=params,
                headers=headers,
                accept="json",
                max_bytes=self.policy.max_json_bytes,
                timeout=budget,
            )
        except OutboundRefused as exc:
            raise self._unavailable(str(exc)) from exc
        except OutboundTimeout as exc:
            if budget is not None and budget < self.http.total_timeout:
                # Cut short by the call's budget, not the provider's own timeout.
                raise ProviderTimedOut(
                    self.policy.name,
                    f"{self.policy.display_name} did not answer within the time left",
                ) from exc
            self._cache_error(cache_key, exc.status)
            raise self._unavailable(str(exc)) from exc
        except OutboundError as exc:
            self._cache_error(cache_key, exc.status)
            raise self._unavailable(str(exc)) from exc
        return self._handle(response, url, cache_key, authenticated)

    def _handle(
        self, response: OutboundResponse, url: str, cache_key: str, authenticated: bool
    ) -> FetchResult:
        name, status = self.policy.name, response.status
        now = format_timestamp(self.clock())
        source = safe_url(url)
        if status in (404, 410):
            self.cache.put(
                name, cache_key, outcome="NOT_FOUND", ttl_seconds=self.policy.ttl_not_found,
                http_status=status,
            )  # fmt: skip
            return FetchResult(False, None, status, source, now, None, False, cache_key)
        if status == 429:
            retry = _retry_after(response.headers)
            self.throttle.penalize(retry)
            raise ProviderRateLimited(
                name, f"{self.policy.display_name} rate limited the request", retry_after=retry
            )
        if status == 401 and authenticated and self.policy.requires_credentials:
            # The key this request carried was refused (TMDB: 401, ``status_code`` 7). Not
            # cached, so a corrected key works at once.
            raise self._key_rejected(status)
        if status >= 500 or status in (401, 403):
            # An outage: 5xx, or a 401/403 that is not about a key we sent (Open Library takes
            # none, so its 403 is a CDN/WAF block; a 403 from TMDB's edge can be a regional
            # block). Cooldown, a short ERROR entry, and the job retries later.
            self.throttle.penalize(_retry_after(response.headers))
            self._cache_error(cache_key, status)
            raise self._unavailable(f"{self.policy.display_name} answered {status}")
        if not 200 <= status < 300:
            self._cache_error(cache_key, status)
            raise self._unavailable(f"{self.policy.display_name} refused the request ({status})")
        try:
            payload = json.loads(response.content)
        except ValueError as exc:
            self._cache_error(cache_key, status)
            raise self._unavailable(f"{self.policy.display_name} sent invalid JSON") from exc
        digest = sha256_hex(response.content)
        self.cache.put(
            name, cache_key, outcome="FOUND", ttl_seconds=self.policy.ttl_found,
            http_status=status, payload=payload, payload_sha256=digest,
            attribution=self.policy.attribution or None,
        )  # fmt: skip
        return FetchResult(True, payload, status, source, now, digest, False, cache_key)

    def get_image(self, url: str) -> OutboundResponse:
        """Fetch image bytes under the provider's image policy (no cache; wave-2 ingestion)."""
        images = self.policy.images
        if not images.allowed:
            raise self._unavailable(f"{self.policy.display_name} images are not ingested")
        if self.offline:
            raise self._unavailable(
                "outbound provider requests are switched off (PROVIDERS_OFFLINE)"
            )
        self.throttle.acquire()
        try:
            response = self.http.get(
                url, hosts=images.hosts, accept="image", max_bytes=images.max_bytes
            )
        except OutboundError as exc:
            raise self._unavailable(str(exc)) from exc
        if response.status != 200:
            raise self._unavailable(f"image request answered {response.status}")
        return response
