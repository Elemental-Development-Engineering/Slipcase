"""The provider facade used by intake, metadata search and the ``METADATA_FETCH`` job.

**Which providers run.** None by default (spec §1.1 principle 10: outbound only to providers an
admin enabled). A registered provider is *enabled* when

* ``PROVIDERS_ENABLED`` is set and lists it (the env wins; ``none`` disables all), or
* ``PROVIDERS_ENABLED`` is unset and the ``app_settings`` key ``providers.<name>.enabled`` is
  ``true``;

and, in both cases, every credential its policy requires is configured (``TMDB_API_KEY``).
``PROVIDERS_OFFLINE=true`` keeps the enabled set but makes every cache miss fail without a request.

**Failures never escape.** Each call returns a :class:`ProviderOutcome` with the candidates of the
providers that answered and a :class:`ProviderFailure` for each that did not (timeout, rate limit,
outage, policy refusal, adapter bug). Callers turn failures into ``PROVIDER_UNAVAILABLE``
warnings (resolve, search) or a retry (jobs). No provider call ever runs inside a database
transaction.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Literal

from accession.config import Settings
from accession.db.session import Database
from accession.domain.clock import utc_now
from accession.providers.base import (
    ProviderAdapter,
    ProviderCandidate,
    ProviderDisabled,
    ProviderError,
    ProviderKeyRejected,
    WorkQuery,
)
from accession.providers.cache import ProviderCacheStore
from accession.providers.context import ProviderContext
from accession.providers.http import OutboundClient
from accession.providers.registry import ProviderRegistry
from accession.providers.throttle import ThrottleRegistry
from accession.services.app_settings import credentials_configured, read_setting

__all__ = ["ProviderFailure", "ProviderOutcome", "ProviderService", "ProviderStatus"]

log = logging.getLogger(__name__)

#: Default overall budget of an interactive call (resolve, ``POST /metadata/search``).
INTERACTIVE_TIMEOUT = 8.0
#: Budget of the key check when an API key is saved in Settings.
KEY_CHECK_TIMEOUT = 5.0

KeyCheck = Literal["valid", "rejected", "offline", "unreachable"]


@dataclass(frozen=True, slots=True)
class ProviderFailure:
    provider: str
    #: ``provider_unavailable`` | ``provider_rate_limited`` | ``timeout`` | ``provider_error`` |
    #: ``invalid_credentials`` (the provider answered 401/403: it refused the API key).
    reason: str
    message: str
    retry_after: float | None = None

    def warning(self) -> dict[str, Any]:
        """The ``PROVIDER_UNAVAILABLE`` warning object (api-contract §3.1)."""
        details: dict[str, Any] = {"provider": self.provider, "reason": self.reason}
        if self.retry_after is not None:
            details["retry_after_seconds"] = max(1, round(self.retry_after))
        return {
            "code": "PROVIDER_UNAVAILABLE",
            "message": f"{self.provider}: {self.message}",
            "details": details,
        }


@dataclass(frozen=True, slots=True)
class ProviderOutcome:
    candidates: tuple[ProviderCandidate, ...] = ()
    failures: tuple[ProviderFailure, ...] = ()
    #: Providers that were asked (enabled and applicable).
    providers: tuple[str, ...] = ()

    @property
    def all_failed(self) -> bool:
        return bool(self.providers) and len(self.failures) == len(self.providers)


@dataclass(frozen=True, slots=True)
class ProviderStatus:
    name: str
    display_name: str
    registered: bool
    enabled: bool
    #: Why it is not enabled: ``not_enabled`` | ``missing_credentials`` | ``not_registered``.
    reason: str | None = None
    attribution: str = ""
    terms_url: str = ""


def _interleave(
    candidates: Sequence[ProviderCandidate], providers: Sequence[str]
) -> tuple[ProviderCandidate, ...]:
    """Round-robin by provider order (each provider's own ranking kept), so a caller's ``limit``
    takes the best answer of every provider before the second of any: one provider never fills
    the limit just because its name sorts first."""
    queues = {name: [c for c in candidates if c.provider == name] for name in providers}
    out: list[ProviderCandidate] = []
    while any(queues.values()):
        for name in providers:
            if queues[name]:
                out.append(queues[name].pop(0))
    out.extend(c for c in candidates if c.provider not in queues)
    return tuple(out)


@dataclass(slots=True)
class ProviderService:
    db: Database
    settings: Settings
    registry: ProviderRegistry = field(default_factory=ProviderRegistry)
    http: OutboundClient = field(default_factory=OutboundClient)
    throttles: ThrottleRegistry = field(default_factory=ThrottleRegistry)
    clock: Callable[[], datetime] = utc_now
    monotonic: Callable[[], float] = time.monotonic
    cache: ProviderCacheStore | None = None

    def __post_init__(self) -> None:
        if self.cache is None:
            self.cache = ProviderCacheStore(self.db, clock=self.clock)
        listed = self.settings.providers_enabled or ()
        unknown = [name for name in listed if name not in self.registry]
        if unknown:
            log.warning(
                "PROVIDERS_ENABLED names providers this version does not have",
                extra={"event": "providers.unknown", "detail": unknown},
            )

    # ------------------------------------------------------------------ enablement

    @property
    def offline(self) -> bool:
        return self.settings.providers_offline

    def _missing_credentials(self, adapter: ProviderAdapter) -> bool:
        return not credentials_configured(self.settings, adapter.policy)

    def statuses(self) -> list[ProviderStatus]:
        listed = self.settings.providers_enabled
        stored: dict[str, Any] = {}
        if listed is None and self.registry.names():
            with self.db.read() as session:
                stored = {
                    n: read_setting(session, f"providers.{n}.enabled")
                    for n in self.registry.names()
                }
        out: list[ProviderStatus] = []
        for adapter in self.registry.adapters():
            policy = adapter.policy
            wanted = (
                policy.name in listed if listed is not None else stored.get(policy.name) is True
            )
            reason = None
            if not wanted:
                reason = "not_enabled"
            elif self._missing_credentials(adapter):
                reason = "missing_credentials"
            out.append(
                ProviderStatus(
                    name=policy.name,
                    display_name=policy.display_name,
                    registered=True,
                    enabled=reason is None,
                    reason=reason,
                    attribution=policy.attribution,
                    terms_url=policy.terms_url,
                )
            )
        return out

    def enabled(self, names: Iterable[str] | None = None) -> list[ProviderAdapter]:
        """Enabled adapters (optionally only ``names``), in name order."""
        wanted = set(names) if names is not None else None
        result: list[ProviderAdapter] = []
        for status in self.statuses():
            if status.enabled and (wanted is None or status.name in wanted):
                adapter = self.registry.get(status.name)
                assert adapter is not None
                result.append(adapter)
        return result

    def any_enabled(self, work_type: str | None = None) -> bool:
        return any(work_type is None or work_type in a.policy.media_types for a in self.enabled())

    def context(self, adapter: ProviderAdapter, deadline: float | None = None) -> ProviderContext:
        """A context for one adapter call; ``deadline`` is on :attr:`monotonic`."""
        assert self.cache is not None
        return ProviderContext(
            policy=adapter.policy,
            http=self.http,
            throttle=self.throttles.for_policy(adapter.policy),
            cache=self.cache,
            settings=self.settings,
            offline=self.offline,
            clock=self.clock,
            deadline=deadline,
            monotonic=self.monotonic,
        )

    # ------------------------------------------------------------------ calls

    def _run(
        self,
        adapters: Sequence[ProviderAdapter],
        call: Callable[[ProviderAdapter, ProviderContext], Sequence[ProviderCandidate]],
        timeout: float | None,
    ) -> ProviderOutcome:
        """Run ``call`` per adapter under one shared budget: the deadline is checked between
        providers and handed to each context, so it also bounds every request inside one."""
        deadline = self.monotonic() + timeout if timeout is not None else None
        candidates: list[ProviderCandidate] = []
        failures: list[ProviderFailure] = []
        for adapter in adapters:
            name = adapter.policy.name
            if deadline is not None and self.monotonic() >= deadline:
                failures.append(ProviderFailure(name, "timeout", "no time left for this provider"))
                continue
            try:
                candidates.extend(call(adapter, self.context(adapter, deadline)))
            except ProviderError as exc:
                failures.append(ProviderFailure(name, exc.code, str(exc), exc.retry_after))
            except Exception:  # an adapter bug must not fail the caller
                log.exception("provider adapter raised", extra={"detail": name})
                failures.append(
                    ProviderFailure(name, "provider_error", "the provider adapter failed")
                )
        return ProviderOutcome(
            tuple(candidates), tuple(failures), tuple(a.policy.name for a in adapters)
        )

    def check_credential(
        self, name: str, key: str, *, timeout: float = KEY_CHECK_TIMEOUT
    ) -> KeyCheck:
        """Try a candidate API key with one cheap authenticated call, before it is stored:
        ``valid``, ``rejected`` (the provider answered 401/403), ``offline``
        (``PROVIDERS_OFFLINE``: no request is made) or ``unreachable`` (anything else: timeout,
        outage, rate limit). Bounded by ``timeout``; nothing about the key is logged or cached."""
        adapter = self.registry.get(name)
        check = getattr(adapter, "check_credential", None)
        if adapter is None or check is None:
            return "unreachable"
        if self.offline:
            return "offline"
        try:
            check(self.context(adapter, self.monotonic() + timeout), key)
        except ProviderKeyRejected:
            return "rejected"
        except ProviderError:
            return "unreachable"
        except Exception:  # an adapter bug must not fail the save; the key never reaches the log
            log.warning("provider key check failed", extra={"detail": name})
            return "unreachable"
        return "valid"

    def lookup_identifier(
        self,
        scheme: str,
        value: str,
        *,
        work_type: str | None = None,
        providers: Iterable[str] | None = None,
        timeout: float | None = INTERACTIVE_TIMEOUT,
    ) -> ProviderOutcome:
        adapters = [
            a
            for a in self.enabled(providers)
            if scheme in a.policy.identifier_schemes
            and (work_type is None or work_type in a.policy.media_types)
        ]
        return self._run(adapters, lambda a, ctx: a.lookup_identifier(ctx, scheme, value), timeout)

    def search_work(
        self,
        query: WorkQuery,
        *,
        providers: Iterable[str] | None = None,
        timeout: float | None = INTERACTIVE_TIMEOUT,
    ) -> ProviderOutcome:
        adapters = [
            a
            for a in self.enabled(providers)
            if query.work_type is None or query.work_type in a.policy.media_types
        ]
        outcome = self._run(
            adapters, lambda a, ctx: list(a.search_work(ctx, query))[: query.limit], timeout
        )
        return replace(outcome, candidates=_interleave(outcome.candidates, outcome.providers))

    def fetch_work(self, provider: str, provider_item_id: str) -> ProviderCandidate | None:
        adapter = next(iter(self.enabled([provider])), None)
        if adapter is None:
            raise ProviderDisabled(provider, f"provider {provider!r} is not enabled")
        return adapter.fetch_work(self.context(adapter), provider_item_id)
