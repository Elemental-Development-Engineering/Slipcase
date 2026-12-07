"""Per-provider in-memory throttle (single process, D11; domain-model §4.6 ``provider_cache``).

Each provider gets a sliding window (``rate_limit`` requests per ``rate_window`` seconds), a
minimum spacing (``min_interval``) and a **cooldown** set after a ``429`` (its ``Retry-After``) or
repeated 5xx answers. :meth:`ProviderThrottle.acquire` waits for a slot when the wait is short
(≤ ``max_wait``) and otherwise raises :class:`~accession.providers.base.ProviderRateLimited` with
the delay, so an interactive search never stalls and a job can retry later.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Final

from accession.providers.base import ProviderPolicy, ProviderRateLimited, ProviderTimedOut

__all__ = ["ProviderThrottle", "ThrottleRegistry"]

DEFAULT_MAX_WAIT: Final = 1.0
#: Cooldown after a 5xx when the provider gave no ``Retry-After``.
SERVER_ERROR_COOLDOWN: Final = 30.0


class ProviderThrottle:
    def __init__(
        self,
        policy: ProviderPolicy,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        max_wait: float = DEFAULT_MAX_WAIT,
    ) -> None:
        self.policy = policy
        self.clock = clock
        self.sleep = sleep
        self.max_wait = max_wait
        self._events: deque[float] = deque()
        self._last: float | None = None
        self._cooldown_until = 0.0
        self._lock = threading.Lock()

    def _delay(self, now: float) -> float:
        window = self.policy.rate_window
        while self._events and self._events[0] <= now - window:
            self._events.popleft()
        delay = max(0.0, self._cooldown_until - now)
        if len(self._events) >= self.policy.rate_limit:
            delay = max(delay, self._events[0] + window - now)
        if self._last is not None and self.policy.min_interval > 0:
            delay = max(delay, self._last + self.policy.min_interval - now)
        return delay

    def acquire(self, budget: float | None = None) -> None:
        """Take a request slot, waiting up to ``max_wait`` seconds; else ProviderRateLimited.

        ``budget`` is the time left in the caller's overall deadline: a wait that would use it
        all is not slept but refused with :class:`ProviderTimedOut` (no slot is taken).
        """
        while True:
            with self._lock:
                now = self.clock()
                delay = self._delay(now)
                if delay <= 0:
                    self._events.append(now)
                    self._last = now
                    return
            if delay > self.max_wait:
                raise ProviderRateLimited(
                    self.policy.name,
                    f"{self.policy.display_name} is rate limited; retry in {delay:.0f} s",
                    retry_after=delay,
                )
            if budget is not None and delay >= budget:
                raise ProviderTimedOut(
                    self.policy.name,
                    f"no time left to wait {delay:.1f} s for a {self.policy.display_name} slot",
                )
            self.sleep(delay)

    def penalize(self, retry_after: float | None = None) -> None:
        """Back off after a 429 (``retry_after``) or a 5xx (default cooldown)."""
        seconds = retry_after if retry_after is not None else SERVER_ERROR_COOLDOWN
        with self._lock:
            self._cooldown_until = max(self._cooldown_until, self.clock() + max(0.0, seconds))

    def cooldown_remaining(self) -> float:
        with self._lock:
            return max(0.0, self._cooldown_until - self.clock())


class ThrottleRegistry:
    """One throttle per provider name, created on first use."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        max_wait: float = DEFAULT_MAX_WAIT,
    ) -> None:
        self.clock = clock
        self.sleep = sleep
        self.max_wait = max_wait
        self._throttles: dict[str, ProviderThrottle] = {}
        self._lock = threading.Lock()

    def for_policy(self, policy: ProviderPolicy) -> ProviderThrottle:
        with self._lock:
            throttle = self._throttles.get(policy.name)
            if throttle is None:
                throttle = ProviderThrottle(
                    policy, clock=self.clock, sleep=self.sleep, max_wait=self.max_wait
                )
                self._throttles[policy.name] = throttle
            return throttle
