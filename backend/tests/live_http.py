"""HTTP to a real in-process server (``tests.integration.test_mcp.serve``), with one timeout and a
stack dump for slow requests.

Every request made through :func:`request` / :func:`client` / :func:`async_client` gets the one
explicit :data:`TIMEOUT` instead of httpx's 5-second default. A request still waiting after
:data:`SLOW_SECONDS` dumps every thread's stack (the in-process uvicorn thread and its worker
threads included) as a :class:`SlowLiveRequest` warning, so the warnings summary shows whether the
server was running, waiting on a lock or idle. Slowness never fails a test. A request that times
out still fails as before, with a fresh dump attached to the exception as a note.

The dump names the request by method and path only: never headers, query string or body, which
can hold a token.
"""

from __future__ import annotations

import sys
import threading
import traceback
import warnings
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import httpx

__all__ = ["SLOW_SECONDS", "TIMEOUT", "SlowLiveRequest", "async_client", "client", "request"]

#: The one timeout for every request to a live in-process server.
TIMEOUT = 30.0
#: A request still waiting after this long dumps every thread's stack (and carries on).
SLOW_SECONDS = 2.0
_FRAMES_PER_THREAD = 15
_WATCHER = "live-http-watch"


class SlowLiveRequest(UserWarning):
    """A request to the in-process server took longer than :data:`SLOW_SECONDS`."""


def thread_dump(label: str) -> str:
    frames = sys._current_frames()
    out = [f"{label}; {threading.active_count()} threads:"]
    for thread in threading.enumerate():
        frame = frames.get(thread.ident or 0)
        if frame is None or thread.name == _WATCHER:
            continue
        out.append(f"--- thread {thread.name!r} (daemon={thread.daemon})")
        out.append("".join(traceback.format_stack(frame)[-_FRAMES_PER_THREAD:]).rstrip())
    return "\n".join(out)


@contextmanager
def _watched(request: httpx.Request) -> Iterator[None]:
    what = f"{request.method} {request.url.path}"  # never the query string or headers
    done = threading.Event()

    def watch() -> None:
        if not done.wait(SLOW_SECONDS):
            dump = thread_dump(f"{what} still waiting after {SLOW_SECONDS:g}s")
            warnings.warn(SlowLiveRequest(dump), stacklevel=1)

    threading.Thread(target=watch, name=_WATCHER, daemon=True).start()
    try:
        yield
    except httpx.TimeoutException as exc:
        exc.add_note(thread_dump(f"{what} timed out after {TIMEOUT:g}s"))
        raise
    finally:
        done.set()


class _Transport(httpx.HTTPTransport):
    def handle_request(self, request: httpx.Request) -> httpx.Response:
        with _watched(request):
            response = super().handle_request(request)
            response.read()  # the body too: a stall while streaming it is still watched
            return response


class _AsyncTransport(httpx.AsyncHTTPTransport):
    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        with _watched(request):
            response = await super().handle_async_request(request)
            await response.aread()
            return response


def client(**kwargs: Any) -> httpx.Client:
    """An ``httpx.Client`` with :data:`TIMEOUT` and the slow-request dump."""
    return httpx.Client(timeout=TIMEOUT, transport=_Transport(), **kwargs)


def async_client(**kwargs: Any) -> httpx.AsyncClient:
    """An ``httpx.AsyncClient`` with :data:`TIMEOUT` and the slow-request dump."""
    return httpx.AsyncClient(timeout=TIMEOUT, transport=_AsyncTransport(), **kwargs)


def request(method: str, url: str, **kwargs: Any) -> httpx.Response:
    """One request (``httpx.request`` with :data:`TIMEOUT` and the slow-request dump)."""
    with client() as c:
        return c.request(method, url, **kwargs)
