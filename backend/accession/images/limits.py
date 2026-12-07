"""A process-wide bound on concurrent image decodes (ADR-0007 "Ingestion"; M4 R1-09).

Decoding is the expensive part of image work: a small but flat 49 MP RGBA PNG is ~200 MB of
pixels once decoded, and the web server has ~40 worker threads. :data:`DECODE_SLOTS` lets at most
``IMAGE_DECODE_CONCURRENCY`` (default 2) decodes run at once in the process, whichever path they
come from: uploads and provider artwork (:func:`accession.services.images.prepare_image`) and the
``IMAGE_VARIANTS`` job (decoding the master and making both variants). Callers past the limit
wait; nothing is refused.

It is a plain threading primitive because every decode runs on a thread (the upload route's
worker thread, the job worker, a sync route). The upload route also passes an
``anyio.CapacityLimiter`` of the same size to ``to_thread.run_sync``, so uploads waiting for a
slot wait on the event loop instead of each holding a threadpool thread.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Final

__all__ = ["DECODE_SLOTS", "DEFAULT_DECODE_CONCURRENCY", "DecodeSlots"]

DEFAULT_DECODE_CONCURRENCY: Final = 2


class DecodeSlots:
    """A counting limit whose size can be set at start-up (``create_app``)."""

    def __init__(self, limit: int = DEFAULT_DECODE_CONCURRENCY) -> None:
        if limit < 1:
            raise ValueError("the decode limit must be at least 1")
        self._cond = threading.Condition()
        self._limit = limit
        self._busy = 0

    @property
    def limit(self) -> int:
        return self._limit

    @property
    def in_use(self) -> int:
        return self._busy

    def set_limit(self, limit: int) -> None:
        if limit < 1:
            raise ValueError("the decode limit must be at least 1")
        with self._cond:
            self._limit = limit
            self._cond.notify_all()

    @contextmanager
    def slot(self) -> Iterator[None]:
        """Hold one slot for the duration of the block (waits while all are taken)."""
        with self._cond:
            while self._busy >= self._limit:
                self._cond.wait()
            self._busy += 1
        try:
            yield
        finally:
            with self._cond:
                self._busy -= 1
                self._cond.notify()


#: The one limiter of this process.
DECODE_SLOTS: Final = DecodeSlots()
