"""In-memory sliding-window throttles (security.md §1 item 5, §4.1-§4.4).

State lives in the single app process and resets on restart (D11), which is acceptable because
the setup code also rotates on every boot (D26). Each limiter keeps at most ``limit`` timestamps
per key and prunes idle keys, so memory stays bounded.
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from collections.abc import Callable

from accession.errors import AppError, ErrorCode

__all__ = ["SlidingWindowLimiter", "rate_limited"]

MAX_KEYS = 10_000


class SlidingWindowLimiter:
    """``limit`` events per ``window`` seconds per key."""

    def __init__(
        self, limit: int, window: float, *, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.limit = limit
        self.window = window
        self.clock = clock
        self._events: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def _prune(self, key: str, now: float) -> deque[float] | None:
        events = self._events.get(key)
        if events is None:
            return None
        while events and events[0] <= now - self.window:
            events.popleft()
        if not events:
            del self._events[key]
            return None
        return events

    def retry_after(self, key: str) -> int | None:
        """Seconds until another event is allowed, or ``None`` when under the limit."""
        with self._lock:
            now = self.clock()
            events = self._prune(key, now)
            if events is None or len(events) < self.limit:
                return None
            return max(1, math.ceil(events[0] + self.window - now))

    def hit(self, key: str) -> None:
        with self._lock:
            now = self.clock()
            events = self._prune(key, now)
            if events is None:
                if len(self._events) >= MAX_KEYS:
                    for other in list(self._events):
                        self._prune(other, now)
                events = self._events.setdefault(key, deque())
            events.append(now)
            while len(events) > self.limit:
                events.popleft()

    def reset(self, key: str | None = None) -> None:
        with self._lock:
            if key is None:
                self._events.clear()
            else:
                self._events.pop(key, None)


def rate_limited(
    retry_after: int, message: str = "Too many attempts; try again later."
) -> AppError:
    return AppError(
        429,
        ErrorCode.RATE_LIMITED,
        message,
        details={"retry_after_seconds": retry_after},
        hint=f"Wait {retry_after} seconds before retrying.",
        headers={"Retry-After": str(retry_after)},
    )
