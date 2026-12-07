"""Provider adapter contract (M4-01): the outbound client policy (security.md T11), throttle,
``provider_cache`` (TTL, negative caching), enablement, failure isolation and the mock adapter.

No test reaches the network: every client is built on an ``httpx.MockTransport`` with a fake
resolver, and the conftest makes the real transport and DNS resolver raise.
"""

from __future__ import annotations

import functools
import gzip
import hashlib
import itertools
import json
import tracemalloc
import zlib
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpcore
import httpx
import pytest

from slipcase.config import Settings
from slipcase.db.session import Database
from slipcase.domain.clock import format_timestamp
from slipcase.main import create_app
from slipcase.providers import (
    ProviderAdapter,
    ProviderCandidate,
    ProviderRateLimited,
    ProviderRegistry,
    ProviderService,
    SuggestedField,
    WorkQuery,
    install_provider_service,
)
from slipcase.providers.base import Provenance, ProviderPolicy
from slipcase.providers.cache import ProviderCacheStore
from slipcase.providers.context import ProviderContext
from slipcase.providers.http import (
    USER_AGENT,
    OutboundClient,
    OutboundError,
    OutboundRefused,
    PinnedBackend,
    PinnedTransport,
    host_allowed,
    pinned,
    system_resolver,
)
from slipcase.providers.mock import MOCK_ADDRESS, MOCK_HOST, MockProvider, MockRecord, MockServer
from slipcase.providers.throttle import ProviderThrottle, ThrottleRegistry, ThrottleState
from slipcase.services.app_settings import store_setting
from tests.conftest import RealNetworkUsed
from tests.factory import make_settings

T0 = datetime(2026, 5, 1, 12, 0, 0, tzinfo=UTC)
ISBN = "9780441172719"
DUNE = MockRecord(
    "m-dune",
    "BOOK",
    "Dune",
    creators=("Frank Herbert",),
    year=1965,
    publisher="Chilton Books",
    language="en",
    identifiers=(("ISBN_13", ISBN),),
    cover=True,
)


class Clock:
    def __init__(self, start: datetime = T0) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now


class Mono:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds


def _resolver(mapping: dict[str, list[str]] | None = None) -> Callable[[str], Sequence[str]]:
    return lambda host: (mapping or {}).get(host, [MOCK_ADDRESS])


def _client(
    handler: Callable[[httpx.Request], httpx.Response], **resolve: list[str]
) -> OutboundClient:
    return OutboundClient(transport=httpx.MockTransport(handler), resolver=_resolver(resolve))


def _json(body: Any, status: int = 200, **headers: str) -> httpx.Response:
    return httpx.Response(
        status,
        content=json.dumps(body).encode(),
        headers={"content-type": "application/json", **headers},
    )


HOSTS = (MOCK_HOST,)
URL = f"https://{MOCK_HOST}/works/1"


# --------------------------------------------------------------------------- outbound policy


def test_requests_carry_the_slipcase_user_agent_without_an_email() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _json({"ok": True})

    response = _client(handler).get(URL, hosts=HOSTS)
    assert response.status == 200 and json.loads(response.content) == {"ok": True}
    ua = seen[0].headers["user-agent"]
    assert ua == USER_AGENT
    assert ua.startswith("Slipcase/") and "github.com/Elemental-Development-Engineering" in ua
    assert "@" not in ua


@pytest.mark.parametrize(
    ("url", "needle"),
    [
        (f"http://{MOCK_HOST}/x", "non-HTTPS"),
        ("https://evil.example/x", "allowlist"),
        (f"https://{MOCK_HOST}:8443/x", "port"),
        (f"https://user:pw@{MOCK_HOST}/x", "credentials"),
    ],
)
def test_policy_refuses_bad_urls_before_any_request(url: str, needle: str) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return _json({})

    with pytest.raises(OutboundRefused, match=needle):
        _client(handler).get(url, hosts=HOSTS)
    assert calls == []


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.5",
        "192.168.1.20",
        "169.254.169.254",
        "::1",
        "::ffff:127.0.0.1",
        "224.0.0.1",
        "0.0.0.0",
        "100.64.0.1",  # shared address space (CGNAT)
        "100.100.100.100",  # Tailscale's MagicDNS
        "192.0.0.1",  # IETF protocol assignments
        "198.18.0.1",  # benchmarking
        "::ffff:10.0.0.1",  # v4-mapped private
        "2002:a00:1::1",  # 6to4 wrapping 10.0.0.1
        "2001:0:4136:e378:8000:63bf:f5ff:fffe",  # Teredo
        "fc00::1",
        "ff02::1",
    ],
)
def test_hosts_resolving_to_non_public_addresses_are_refused(address: str) -> None:
    client = _client(lambda _r: _json({}), **{MOCK_HOST: [MOCK_ADDRESS, address]})
    with pytest.raises(OutboundRefused, match="non-public"):
        client.get(URL, hosts=HOSTS)


def test_redirects_are_followed_only_within_the_allowlist() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/a":
            return httpx.Response(302, headers={"location": "/b"})
        if request.url.path == "/b":
            return httpx.Response(301, headers={"location": f"https://{MOCK_HOST}/c"})
        if request.url.path == "/away":
            return httpx.Response(302, headers={"location": "https://evil.example/steal"})
        if request.url.path == "/private":
            return httpx.Response(302, headers={"location": "https://internal.mock.test/x"})
        if request.url.path.startswith("/loop"):
            n = int(request.url.path.removeprefix("/loop") or 0)
            return httpx.Response(302, headers={"location": f"/loop{n + 1}"})
        return _json({"at": request.url.path})

    client = _client(handler, **{"internal.mock.test": ["10.1.1.1"]})
    ok = client.get(f"https://{MOCK_HOST}/a", hosts=HOSTS)
    assert json.loads(ok.content) == {"at": "/c"} and ok.url.endswith("/c")
    with pytest.raises(OutboundRefused, match="allowlist"):
        client.get(f"https://{MOCK_HOST}/away", hosts=HOSTS)
    with pytest.raises(OutboundRefused, match="non-public"):
        client.get(f"https://{MOCK_HOST}/private", hosts=(*HOSTS, "internal.mock.test"))
    with pytest.raises(OutboundRefused, match="too many redirects"):
        client.get(f"https://{MOCK_HOST}/loop", hosts=HOSTS)


def test_openlibrary_cover_redirect_chain_passes_the_image_policy() -> None:
    from slipcase.providers.openlibrary import IMAGE_HOSTS

    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if host == "covers.openlibrary.org":
            return httpx.Response(302, headers={"location": "https://archive.org/download/x/y.jpg"})
        if host == "archive.org":
            return httpx.Response(
                302, headers={"location": "https://ia800204.us.archive.org/view_archive.php?a=1"}
            )
        if host == "ia800204.us.archive.org":
            return httpx.Response(200, content=b"img", headers={"content-type": "image/jpeg"})
        return httpx.Response(500)

    client = _client(handler)
    url = "https://covers.openlibrary.org/b/id/1-L.jpg"
    ok = client.get(url, hosts=IMAGE_HOSTS, accept="image")
    assert ok.content == b"img" and "ia800204.us.archive.org" in ok.url

    def deeper(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "https://a.b.us.archive.org/x"})

    with pytest.raises(OutboundRefused, match="allowlist"):
        _client(deeper).get(url, hosts=IMAGE_HOSTS, accept="image")


def test_size_caps_apply_to_declared_and_streamed_bodies() -> None:
    big = b"[" + b"1," * 600 + b"1]"

    def declared(_r: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=big,
            headers={"content-type": "application/json", "content-length": str(len(big))},
        )

    def streamed(_r: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, stream=httpx.ByteStream(big), headers={"content-type": "application/json"}
        )

    for handler in (declared, streamed):
        with pytest.raises(OutboundError, match="too large"):
            _client(handler).get(URL, hosts=HOSTS, max_bytes=1000)
    assert _client(declared).get(URL, hosts=HOSTS, max_bytes=5000).status == 200


def test_a_trickling_body_is_cut_at_the_total_deadline() -> None:
    # One byte per (fake) second: no single read is slow, but the whole exchange is; the 15 s
    # deadline must stop it on the read that crosses it, not after the whole body arrived.
    mono = Mono()
    served: list[int] = []

    def trickle() -> Iterator[bytes]:
        for i in range(100):
            mono.t += 1.0
            served.append(i)
            yield b" "

    def handler(_r: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, stream=_Trickle(trickle()), headers={"content-type": "application/json"}
        )

    client = OutboundClient(
        transport=httpx.MockTransport(handler), resolver=_resolver(), clock=mono
    )
    with pytest.raises(OutboundError, match="timed out"):
        client.get(URL, hosts=HOSTS)
    assert len(served) <= 16


class _Trickle(httpx.SyncByteStream):
    def __init__(self, chunks: Iterator[bytes]) -> None:
        self._chunks = chunks

    def __iter__(self) -> Iterator[bytes]:
        yield from self._chunks


class TrickleBackend(httpcore.NetworkBackend):
    """A fake socket: the headers at once, then the body one byte per (fake) second."""

    def __init__(self, mono: Mono, body_size: int = 100) -> None:
        self.mono = mono
        self.body_size = body_size
        self.read_timeouts: list[float | None] = []

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.NetworkStream:
        backend = self
        head = (
            f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            f"Content-Length: {self.body_size}\r\n\r\n"
        ).encode()
        pending = [head, *([b" "] * self.body_size)]

        class Stream(httpcore.MockStream):
            def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
                backend.read_timeouts.append(timeout)
                backend.mono.t += 1.0
                return pending.pop(0) if pending else b""

            def write(self, buffer: bytes, timeout: float | None = None) -> None:
                return None

            def start_tls(
                self, ssl_context: Any, server_hostname: str | None = None, timeout: Any = None
            ) -> httpcore.NetworkStream:
                return self

        return Stream([])


def test_the_pinned_transport_bounds_every_socket_read_by_the_deadline() -> None:
    mono = Mono()
    backend = TrickleBackend(mono)
    client = OutboundClient(
        transport=PinnedTransport(network_backend=backend),
        resolver=lambda _h: ["93.184.216.34"],
        clock=mono,
    )
    with pytest.raises(OutboundError, match="timed out"):
        client.get(URL, hosts=HOSTS)
    # Each read was given at most the time left, and none started after the deadline.
    assert len(backend.read_timeouts) <= 16
    lefts = [t for t in backend.read_timeouts if t is not None]
    assert lefts and lefts[-1] <= 1.0
    assert all(b <= a for a, b in itertools.pairwise(lefts))


@functools.cache
def _gzip_bomb(megabytes: int = 50) -> bytes:
    """~50 KB of gzip that inflates to ``megabytes`` MiB of zeros (built without holding it)."""
    packer = zlib.compressobj(9, zlib.DEFLATED, 16 + zlib.MAX_WBITS)
    zero = bytes(1024 * 1024)
    return b"".join(packer.compress(zero) for _ in range(megabytes)) + packer.flush()


def _peak_while(call: Callable[[], object]) -> tuple[BaseException | None, int]:
    tracemalloc.start()
    try:
        call()
        error: BaseException | None = None
    except Exception as exc:  # returned to the test
        error = exc
    finally:
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
    return error, peak


CAP = 1_000_000


def test_a_gzip_bomb_is_refused_without_inflating_it_through_mock_transport() -> None:
    bomb = _gzip_bomb()
    assert len(bomb) < 100_000

    def handler(_r: httpx.Request) -> httpx.Response:
        pieces = [bomb[i : i + 65536] for i in range(0, len(bomb), 65536)]
        return httpx.Response(
            200,
            stream=_Trickle(iter(pieces)),
            headers={"content-type": "application/json", "content-encoding": "gzip"},
        )

    client = _client(handler)
    error, peak = _peak_while(lambda: client.get(URL, hosts=HOSTS, max_bytes=CAP))
    assert isinstance(error, OutboundError) and "too large" in str(error)
    assert peak < 4 * CAP  # the cap plus a read, never the 50 MB the body expands to


def test_a_gzip_bomb_is_refused_without_inflating_it_on_the_pinned_transport() -> None:
    bomb = _gzip_bomb()
    response = _http(200, bomb, content_type="application/json", content_encoding="gzip")
    client = _pinned_client(RecordingBackend([response]), [["93.184.216.34"]])
    error, peak = _peak_while(lambda: client.get(URL, hosts=HOSTS, max_bytes=CAP))
    assert isinstance(error, OutboundError) and "too large" in str(error)
    assert peak < 4 * CAP


@pytest.mark.parametrize(
    ("encoding", "pack"),
    [
        ("gzip", lambda b: gzip.compress(b)),
        ("deflate", lambda b: zlib.compress(b)),
        ("deflate", lambda b: zlib.compress(b)[2:-4]),  # raw deflate, no zlib wrapper
        ("identity", lambda b: b),
    ],
)
def test_supported_encodings_decode_and_only_gzip_deflate_are_offered(
    encoding: str, pack: Callable[[bytes], bytes]
) -> None:
    body = json.dumps({"title": "Dune", "pad": "x" * 5000}).encode()
    seen: list[httpx.Request] = []
    backend = RecordingBackend(
        [_http(200, pack(body), content_type="application/json", content_encoding=encoding)]
    )
    client = _pinned_client(backend, [["93.184.216.34"]])
    assert client.get(URL, hosts=HOSTS).content == body
    assert b"Accept-Encoding: gzip, deflate\r\n" in b"".join(backend.sent)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            stream=_Trickle(iter([pack(body)])),
            headers={"content-type": "application/json", "content-encoding": encoding},
        )

    assert _client(handler).get(URL, hosts=HOSTS).content == body
    assert seen[0].headers["accept-encoding"] == "gzip, deflate"


def test_other_content_encodings_and_corrupt_bodies_are_refused() -> None:
    for encoding, payload, needle in (
        ("br", b"\x0b\x02\x80{}\x03", "unsupported content encoding"),
        ("gzip, br", gzip.compress(b"{}"), "unsupported content encoding"),
        ("gzip", b"not gzip at all", "not valid gzip"),
    ):
        response = _http(200, payload, content_type="application/json", content_encoding=encoding)
        client = _pinned_client(RecordingBackend([response]), [["93.184.216.34"]])
        with pytest.raises(OutboundError, match=needle):
            client.get(URL, hosts=HOSTS)


def test_content_type_is_checked() -> None:
    html = lambda _r: httpx.Response(200, content=b"<html>", headers={"content-type": "text/html"})  # noqa: E731
    with pytest.raises(OutboundError, match="content type"):
        _client(html).get(URL, hosts=HOSTS)
    image = lambda _r: httpx.Response(200, content=b"x", headers={"content-type": "image/svg+xml"})  # noqa: E731
    with pytest.raises(OutboundError, match="content type"):
        _client(image).get(URL, hosts=HOSTS, accept="image")


def test_errors_never_carry_the_query_string() -> None:
    def timeout(_r: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    with pytest.raises(OutboundError) as exc:
        _client(timeout).get(URL, hosts=HOSTS, params={"api_key": "sekrit-123"})
    assert "timed out" in str(exc.value)
    assert "sekrit" not in str(exc.value) and "api_key" not in str(exc.value)


def test_the_real_network_is_unreachable_from_tests() -> None:
    with pytest.raises(RealNetworkUsed):
        OutboundClient().get(URL, hosts=HOSTS)
    with pytest.raises(RealNetworkUsed):
        OutboundClient(resolver=_resolver()).get(URL, hosts=HOSTS)


# --------------------------------------------------------------------------- DNS pinning


class RecordingBackend(httpcore.NetworkBackend):
    """A fake network: records where TCP connects and which hostname TLS verifies against,
    and answers every request from canned HTTP/1.1 bytes (no socket is ever opened)."""

    def __init__(self, responses: list[bytes]) -> None:
        self.responses = responses
        self.connects: list[tuple[str, int]] = []
        self.tls_hostnames: list[str | None] = []
        self.sent: list[bytes] = []

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.NetworkStream:
        self.connects.append((host, port))
        backend = self

        class Stream(httpcore.MockStream):
            def write(self, buffer: bytes, timeout: float | None = None) -> None:
                backend.sent.append(buffer)

            def start_tls(
                self, ssl_context: Any, server_hostname: str | None = None, timeout: Any = None
            ) -> httpcore.NetworkStream:
                backend.tls_hostnames.append(server_hostname)
                return self

        return Stream([backend.responses.pop(0)])


def _http(status: int, body: bytes = b"{}", **headers: str) -> bytes:
    lines = [f"HTTP/1.1 {status} X", f"Content-Length: {len(body)}", "Connection: close"]
    lines += [f"{k.replace('_', '-')}: {v}" for k, v in headers.items()]
    return ("\r\n".join(lines) + "\r\n\r\n").encode() + body


def _pinned_client(backend: RecordingBackend, answers: list[list[str]]) -> OutboundClient:
    """A client on the real transport stack whose resolver gives successive ``answers``."""
    queue = list(answers)
    return OutboundClient(
        transport=PinnedTransport(network_backend=backend),
        resolver=lambda _host: queue.pop(0) if queue else ["10.0.0.1"],
    )


def test_connections_go_to_the_validated_address_with_the_hostname_for_tls() -> None:
    backend = RecordingBackend([_http(200, content_type="application/json")])
    client = _pinned_client(backend, [["93.184.216.34"]])
    response = client.get(URL, hosts=HOSTS)
    assert response.status == 200
    assert backend.connects == [("93.184.216.34", 443)]  # the checked IP, not a 2nd lookup
    assert backend.tls_hostnames == [MOCK_HOST]  # SNI + certificate check use the hostname
    assert f"Host: {MOCK_HOST}".encode() in b"".join(backend.sent)


def test_a_rebinding_answer_after_the_check_is_never_used() -> None:
    # The resolver would answer a private address on any second lookup (rebinding); the
    # connection only ever uses the first, validated answer.
    backend = RecordingBackend([_http(200, content_type="application/json")])
    client = _pinned_client(backend, [["93.184.216.34"], ["127.0.0.1"]])
    client.get(URL, hosts=HOSTS)
    assert [host for host, _ in backend.connects] == ["93.184.216.34"]


def test_each_redirect_hop_is_resolved_validated_and_pinned_again() -> None:
    backend = RecordingBackend(
        [
            _http(302, b"", location="/b"),
            _http(200, content_type="application/json"),
        ]
    )
    client = _pinned_client(backend, [["93.184.216.34"], ["93.184.216.35"]])
    assert client.get(f"https://{MOCK_HOST}/a", hosts=HOSTS).status == 200
    assert [h for h, _ in backend.connects] == ["93.184.216.34", "93.184.216.35"]
    rebound = RecordingBackend([_http(302, b"", location="/b")])
    client = _pinned_client(rebound, [["93.184.216.34"], ["192.168.1.10"]])
    with pytest.raises(OutboundRefused, match="non-public"):
        client.get(f"https://{MOCK_HOST}/a", hosts=HOSTS)
    assert [h for h, _ in rebound.connects] == ["93.184.216.34"]  # the hop never connected


@pytest.mark.parametrize(
    ("host", "allowed"),
    [
        ("ia800204.us.archive.org", True),
        ("IA8.US.ARCHIVE.ORG.", True),
        ("covers.openlibrary.org", True),
        ("us.archive.org", False),  # the bare suffix
        ("a.ia8.us.archive.org", False),  # one label only
        ("evil-us.archive.org.attacker.com", False),
        ("us.archive.org.evil.com", False),
        ("xus.archive.org", False),
        ("ia8.us.archive.org.evil.com", False),
        ("-bad.us.archive.org", False),
        ("archive.org", False),
        ("evil.org", False),
    ],
)
def test_suffix_entries_match_exactly_one_label(host: str, allowed: bool) -> None:
    allowlist = ("covers.openlibrary.org", ".us.archive.org", ".org", ".", "..x")
    assert host_allowed(host, allowlist) is allowed


def test_suffix_hosts_are_still_https_public_and_pinned_per_hop() -> None:
    hosts = ("covers.mock.test", ".us.archive.test")
    backend = RecordingBackend(
        [
            _http(302, b"", location="https://ia801.us.archive.test/view?x=1"),
            _http(200, b"\xff\xd8\xff", content_type="image/jpeg"),
        ]
    )
    client = _pinned_client(backend, [["93.184.216.34"], ["93.184.216.40"]])
    response = client.get("https://covers.mock.test/b/1.jpg", hosts=hosts, accept="image")
    assert response.status == 200 and response.url.startswith("https://ia801.us.archive.test/")
    assert [h for h, _ in backend.connects] == ["93.184.216.34", "93.184.216.40"]
    assert backend.tls_hostnames == ["covers.mock.test", "ia801.us.archive.test"]
    for url, needle in (
        ("http://ia801.us.archive.test/x", "non-HTTPS"),
        ("https://ia801.us.archive.test:8443/x", "port"),
        ("https://us.archive.test.evil.example/x", "allowlist"),
    ):
        with pytest.raises(OutboundRefused, match=needle):
            _pinned_client(RecordingBackend([]), [["93.184.216.34"]]).get(url, hosts=hosts)
    private = _pinned_client(RecordingBackend([]), [["10.0.0.7"]])
    with pytest.raises(OutboundRefused, match="non-public"):
        private.get("https://ia9.us.archive.test/x", hosts=hosts)


def test_the_pinned_backend_fails_closed() -> None:
    backend = PinnedBackend(RecordingBackend([]))
    with pytest.raises(httpcore.ConnectError, match="no validated address"):
        backend.connect_tcp(MOCK_HOST, 443)
    with pinned(MOCK_HOST, ["10.0.0.5"]), pytest.raises(httpcore.ConnectError, match="not public"):
        backend.connect_tcp(MOCK_HOST, 443)
    with pinned("other.example", ["93.184.216.34"]), pytest.raises(httpcore.ConnectError):
        backend.connect_tcp(MOCK_HOST, 443)  # a pin is per host
    with pytest.raises(httpcore.ConnectError):
        backend.connect_unix_socket("/var/run/docker.sock")


# --------------------------------------------------------------------------- throttle


def _policy(**overrides: Any) -> ProviderPolicy:
    base: dict[str, Any] = {
        "name": "mock",
        "display_name": "Mock",
        "media_types": ("BOOK",),
        "identifier_schemes": ("ISBN_13",),
        "hosts": HOSTS,
    }
    return ProviderPolicy(**{**base, **overrides})


def test_throttle_window_interval_and_cooldown() -> None:
    mono = Mono()
    throttle = ProviderThrottle(
        _policy(rate_limit=2, rate_window=60, min_interval=0.5),
        clock=mono,
        sleep=mono.sleep,
        max_wait=1.0,
    )
    assert throttle.state() == ThrottleState.OPEN
    throttle.acquire()
    assert throttle.state() == ThrottleState.MIN_INTERVAL
    start = mono.t
    throttle.acquire()  # waits out the 0.5 s spacing (short: it sleeps)
    assert mono.t == pytest.approx(start + 0.5)
    assert throttle.state() == ThrottleState.WINDOW_FULL
    with pytest.raises(ProviderRateLimited) as exc:
        throttle.acquire()  # the window is full for ~59.5 s: too long to wait
    assert exc.value.retry_after is not None and exc.value.retry_after > 50
    mono.t += 61
    throttle.acquire()
    throttle.penalize(120)
    assert throttle.cooldown_remaining() == pytest.approx(120)
    assert throttle.state() == ThrottleState.COOLDOWN
    with pytest.raises(ProviderRateLimited):
        throttle.acquire()


# --------------------------------------------------------------------------- cache


def test_cache_ttl_negative_entries_and_payload_limit(db: Database) -> None:
    clock = Clock()
    store = ProviderCacheStore(db, clock=clock)
    found = store.put(
        "mock", "isbn:1", outcome="FOUND", ttl_seconds=60, http_status=200, payload={"a": 1}
    )
    assert found is not None
    assert found.payload_sha256 == hashlib.sha256(b'{"a":1}').hexdigest()
    store.put("mock", "isbn:2", outcome="NOT_FOUND", ttl_seconds=30, http_status=404)
    assert store.get("mock", "isbn:1").payload == {"a": 1}  # type: ignore[union-attr]
    negative = store.get("mock", "isbn:2")
    assert negative is not None and negative.outcome == "NOT_FOUND" and negative.payload is None
    clock.now = T0 + timedelta(seconds=31)
    assert store.get("mock", "isbn:2") is None and store.get("mock", "isbn:1") is not None
    clock.now = T0 + timedelta(seconds=61)
    assert store.get("mock", "isbn:1") is None
    assert (
        store.put("mock", "big", outcome="FOUND", ttl_seconds=60, payload={"x": "y" * 300_000})
        is None
    )
    # upsert replaces the row
    store.put("mock", "isbn:1", outcome="ERROR", ttl_seconds=10, http_status=503)
    assert store.get("mock", "isbn:1").outcome == "ERROR"  # type: ignore[union-attr]


# --------------------------------------------------------------------------- service


def _service(
    db: Database,
    settings: Settings,
    server: MockServer,
    *adapters: ProviderAdapter,
    clock: Clock | None = None,
    mono: Mono | None = None,
) -> ProviderService:
    mono = mono or Mono()
    return ProviderService(
        db,
        settings,
        ProviderRegistry(*(adapters or (MockProvider(),))),
        http=server.client(),
        throttles=ThrottleRegistry(clock=mono, sleep=mono.sleep),
        clock=clock or Clock(),
        monotonic=mono,
    )


def _enabled(tmp_path: Path, *names: str, **overrides: Any) -> Settings:
    return make_settings(tmp_path, providers_enabled=names or ("mock",), **overrides)


def test_providers_are_off_by_default(db: Database, settings: Settings) -> None:
    server = MockServer([DUNE])
    service = _service(db, settings, server)
    assert service.enabled() == []
    assert [s.reason for s in service.statuses()] == ["not_enabled"]
    outcome = service.lookup_identifier("ISBN_13", ISBN)
    assert outcome.providers == () and outcome.candidates == () and not outcome.all_failed
    assert server.requests == []


def test_enable_through_app_settings_or_env(
    db: Database, settings: Settings, tmp_path: Path
) -> None:
    server = MockServer([DUNE])
    with db.write() as session:
        store_setting(
            session,
            "providers.mock.enabled",
            True,
            actor_label="user:ada",
            now=format_timestamp(T0),
        )
    assert [a.policy.name for a in _service(db, settings, server).enabled()] == ["mock"]
    # The env list wins over the stored setting, and "none" disables everything.
    off = make_settings(tmp_path, providers_enabled=())
    assert _service(db, off, server).enabled() == []
    other = make_settings(tmp_path, providers_enabled=("tmdb",))
    assert _service(db, other, server).enabled() == []


def test_missing_credentials_keep_a_provider_off(db: Database, tmp_path: Path) -> None:
    keyed = MockProvider(requires_credentials=("tmdb_api_key",))
    server = MockServer([DUNE])
    assert (
        _service(db, _enabled(tmp_path), server, keyed).statuses()[0].reason
        == "missing_credentials"
    )
    with_key = _enabled(tmp_path, tmdb_api_key="k-123")
    assert _service(db, with_key, server, keyed).enabled() == [keyed]


def test_lookup_normalizes_and_records_provenance(db: Database, tmp_path: Path) -> None:
    server = MockServer([DUNE])
    service = _service(db, _enabled(tmp_path), server)
    outcome = service.lookup_identifier("ISBN_13", ISBN, work_type="BOOK")
    assert outcome.providers == ("mock",) and outcome.failures == ()
    (candidate,) = outcome.candidates
    assert candidate.confidence == "EXACT_IDENTIFIER" and candidate.lookup == ("ISBN_13", ISBN)
    assert candidate.candidate_kind == "WORK_AND_RELEASE" and candidate.provider_item_id == "m-dune"
    assert candidate.suggested["work.title"].value == "Dune"
    assert candidate.suggested["work.creators"].value == [
        {"name": "Frank Herbert", "role": "AUTHOR"}
    ]
    assert candidate.suggested["release.publisher_or_studio"].value == "Chilton Books"
    assert candidate.suggested["release.identifiers"].value == [
        {"scheme": "ISBN_13", "value": ISBN}
    ]
    body = json.dumps({"items": [DUNE.to_json()]}).encode()
    prov = candidate.provenance
    assert prov.payload_sha256 == hashlib.sha256(body).hexdigest()
    assert prov.source_url == f"https://{MOCK_HOST}/identifiers/ISBN_13/{ISBN}"
    assert prov.retrieved_at == format_timestamp(T0) and not prov.from_cache
    assert prov.attribution.startswith("Data from")
    assert len(server.requests) == 1

    again = service.lookup_identifier("ISBN_13", ISBN).candidates[0]
    assert again.provenance.from_cache and again.provenance.payload_sha256 == prov.payload_sha256
    assert len(server.requests) == 1  # served from provider_cache


def test_not_found_is_cached_negatively(db: Database, tmp_path: Path) -> None:
    server = MockServer([])
    service = _service(db, _enabled(tmp_path), server)
    assert service.lookup_identifier("ISBN_13", "9780000000002").candidates == ()
    assert service.lookup_identifier("ISBN_13", "9780000000002").candidates == ()
    assert len(server.requests) == 1


def test_outage_becomes_a_failure_cached_briefly_with_cooldown(
    db: Database, tmp_path: Path
) -> None:
    server = MockServer([DUNE], fail_status=503)
    clock, mono = Clock(), Mono()
    service = _service(db, _enabled(tmp_path), server, clock=clock, mono=mono)
    outcome = service.lookup_identifier("ISBN_13", ISBN)
    assert outcome.all_failed and outcome.candidates == ()
    (failure,) = outcome.failures
    assert failure.reason == "provider_unavailable" and "503" in failure.message
    warning = failure.warning()
    assert warning["code"] == "PROVIDER_UNAVAILABLE" and warning["details"]["provider"] == "mock"
    # The ERROR entry answers the next call without a request.
    second = service.lookup_identifier("ISBN_13", ISBN)
    assert second.all_failed and second.failures[0].retry_after is not None
    assert len(server.requests) == 1
    # After the error TTL and the cooldown, the provider is asked again.
    server.fail_status = None
    clock.now = T0 + timedelta(minutes=16)
    mono.t += 60
    assert service.lookup_identifier("ISBN_13", ISBN).candidates


def test_rate_limit_from_the_provider_sets_a_cooldown(db: Database, tmp_path: Path) -> None:
    server = MockServer([DUNE], fail_status=429, retry_after="120")
    service = _service(db, _enabled(tmp_path), server)
    (failure,) = service.lookup_identifier("ISBN_13", ISBN).failures
    assert failure.reason == "provider_rate_limited" and failure.retry_after == 120
    server.fail_status = None
    (again,) = service.lookup_identifier("ISBN_13", ISBN).failures  # local cooldown, no request
    assert again.reason == "provider_rate_limited"
    assert len(server.requests) == 1


def _keyed() -> MockProvider:
    """A provider that needs a key and sends it on every request (like TMDB)."""
    return MockProvider(requires_credentials=("tmdb_api_key",))


def test_a_401_to_a_request_that_carried_a_key_is_a_refused_key_and_is_never_cached(
    db: Database, tmp_path: Path
) -> None:
    server = MockServer([DUNE], fail_status=401)
    service = _service(db, _enabled(tmp_path, tmdb_api_key="k" * 32), server, _keyed())
    outcome = service.lookup_identifier("ISBN_13", ISBN)
    (failure,) = outcome.failures
    assert failure.reason == "invalid_credentials" and outcome.all_failed
    assert failure.warning()["details"] == {"provider": "mock", "reason": "invalid_credentials"}
    assert "refused the API key" in failure.message
    # The key is corrected: the very next lookup asks the provider again.
    server.fail_status = None
    assert service.lookup_identifier("ISBN_13", ISBN).candidates
    assert len(server.requests) == 2


@pytest.mark.parametrize("status", [401, 403])
def test_a_keyless_provider_that_refuses_is_down_not_a_refused_key(
    db: Database, tmp_path: Path, status: int
) -> None:
    """Open Library takes no key: a 403 is a CDN/WAF block, an outage like a 5xx (cooldown, a
    short ERROR cache entry, then asked again), never "refused the API key"."""
    server = MockServer([DUNE], fail_status=status)
    clock, mono = Clock(), Mono()
    service = _service(db, _enabled(tmp_path), server, clock=clock, mono=mono)
    outcome = service.lookup_identifier("ISBN_13", ISBN)
    (failure,) = outcome.failures
    assert failure.reason == "provider_unavailable" and outcome.all_failed
    assert str(status) in failure.message and "key" not in failure.message.lower()
    second = service.lookup_identifier("ISBN_13", ISBN)
    assert second.all_failed and second.failures[0].retry_after is not None
    assert len(server.requests) == 1
    server.fail_status = None
    clock.now = T0 + timedelta(minutes=16)
    mono.t += 60
    assert service.lookup_identifier("ISBN_13", ISBN).candidates


def test_a_403_to_a_request_that_carried_a_key_is_not_called_a_refused_key(
    db: Database, tmp_path: Path
) -> None:
    """TMDB answers a bad key with 401 (``status_code`` 7); a 403 from its edge can be a
    regional or WAF block, so it is an outage, not a verdict on the key."""
    server = MockServer([DUNE], fail_status=403)
    service = _service(db, _enabled(tmp_path, tmdb_api_key="k" * 32), server, _keyed())
    (failure,) = service.lookup_identifier("ISBN_13", ISBN).failures
    assert failure.reason == "provider_unavailable" and "key" not in failure.message.lower()


def test_offline_switch_serves_cache_only(db: Database, tmp_path: Path) -> None:
    server = MockServer([DUNE])
    _service(db, _enabled(tmp_path), server).lookup_identifier("ISBN_13", ISBN)
    offline = _service(db, _enabled(tmp_path, providers_offline=True), server)
    assert offline.lookup_identifier("ISBN_13", ISBN).candidates[0].provenance.from_cache
    miss = offline.lookup_identifier("ISBN_13", "9780000000002")
    assert miss.all_failed and "PROVIDERS_OFFLINE" in miss.failures[0].message
    assert len(server.requests) == 1


class Broken(MockProvider):
    def lookup_identifier(
        self, ctx: ProviderContext, scheme: str, value: str
    ) -> Sequence[ProviderCandidate]:
        raise KeyError("adapter bug")


def test_an_adapter_bug_is_isolated_and_the_budget_is_shared(db: Database, tmp_path: Path) -> None:
    server = MockServer([DUNE])
    settings = _enabled(tmp_path, "broken", "mock")
    outcome = _service(db, settings, server, Broken("broken"), MockProvider()).lookup_identifier(
        "ISBN_13", ISBN
    )
    assert outcome.providers == ("broken", "mock")
    assert [f.reason for f in outcome.failures] == ["provider_error"]
    assert len(outcome.candidates) == 1 and not outcome.all_failed

    mono = Mono()

    class Slow(MockProvider):
        def lookup_identifier(
            self, ctx: ProviderContext, scheme: str, value: str
        ) -> Sequence[ProviderCandidate]:
            mono.t += 10
            return []

    slow = _service(
        db, _enabled(tmp_path, "aslow", "mock"), server, Slow("aslow"), MockProvider(), mono=mono
    )
    timed = slow.lookup_identifier("ISBN_13", ISBN, timeout=5)
    assert [(f.provider, f.reason) for f in timed.failures] == [("mock", "timeout")]


def test_scheme_and_media_type_filters(db: Database, tmp_path: Path) -> None:
    server = MockServer([DUNE])
    films = MockProvider(media_types=("FILM",))
    service = _service(db, _enabled(tmp_path), server, films)
    assert service.lookup_identifier("ISBN_13", ISBN, work_type="BOOK").providers == ()
    assert service.lookup_identifier("GTIN_14", "1" * 14).providers == ()
    assert service.any_enabled("FILM") and not service.any_enabled("BOOK")


def test_search_fetch_release_and_image(db: Database, tmp_path: Path) -> None:
    server = MockServer([DUNE, MockRecord("m-2", "BOOK", "Dune Messiah", year=1969)])
    service = _service(db, _enabled(tmp_path), server)
    found = service.search_work(WorkQuery("dune", work_type="BOOK", limit=5)).candidates
    assert [(c.provider_item_id, c.confidence) for c in found] == [
        ("m-dune", "PROBABLE_WORK"),
        ("m-2", "TITLE_ONLY"),
    ]
    assert all(c.candidate_kind == "WORK" for c in found)
    assert service.search_work(WorkQuery("dune", year=1969)).candidates[0].provider_item_id == "m-2"
    work = service.fetch_work("mock", "m-dune")
    assert work is not None and work.suggested["work.original_year"].value == 1965
    adapter = MockProvider()
    ctx = service.context(adapter)
    release = adapter.fetch_release_if_available(ctx, "m-dune")
    assert release is not None and release.confidence == "UNVERIFIED_RELEASE"
    assert adapter.fetch_release_if_available(ctx, "m-2") is None
    image = adapter.resolve_image(ctx, "m-dune")
    assert image is not None and image.url.startswith("https://covers.mock.test/")
    assert ctx.get_image(image.url).content_type == "image/jpeg"


def test_search_interleaves_providers_so_none_fills_the_limit(db: Database, tmp_path: Path) -> None:
    records = [MockRecord(f"m-{i}", "BOOK", f"Dune {i}") for i in range(3)]
    server = MockServer(records)
    service = _service(
        db,
        _enabled(tmp_path, "amock", "bmock"),
        server,
        MockProvider("amock"),
        MockProvider("bmock"),
    )
    outcome = service.search_work(WorkQuery("dune", limit=3))
    assert [(c.provider, c.provider_item_id) for c in outcome.candidates] == [
        ("amock", "m-0"),
        ("bmock", "m-0"),
        ("amock", "m-1"),
        ("bmock", "m-1"),
        ("amock", "m-2"),
        ("bmock", "m-2"),
    ]
    # The caller's limit (POST /metadata/search takes the first `limit`) sees both providers.
    assert {c.provider for c in outcome.candidates[:2]} == {"amock", "bmock"}


def test_result_types_validate() -> None:
    long = SuggestedField("x", "e" * 500, "TITLE_ONLY")
    assert len(long.evidence) == 200 and long.evidence.endswith("…")
    prov = Provenance("mock", "2026-05-01T12:00:00.000Z", "https://x", None, "")
    with pytest.raises(ValueError, match="unknown suggested"):
        ProviderCandidate("mock", "1", "WORK", "TITLE_ONLY", {"work.rating": long}, prov)
    assert isinstance(MockProvider(), ProviderAdapter)
    registry = ProviderRegistry(MockProvider())
    with pytest.raises(ValueError, match="already registered"):
        registry.register(MockProvider())
    with pytest.raises(ValueError, match="invalid provider name"):
        registry.register(MockProvider("Bad-Name"))


def test_app_registers_the_builtin_providers_and_install_swaps_them(tmp_path: Path) -> None:
    app = create_app(make_settings(tmp_path), web_dir=tmp_path / "web")
    assert app.state.providers.registry.names() == ("openlibrary", "tmdb")
    assert app.state.job_services.providers is app.state.providers
    service = ProviderService(app.state.db, app.state.settings, ProviderRegistry(MockProvider()))
    install_provider_service(app, service)
    assert app.state.providers is service and app.state.job_services.providers is service


def test_cross_host_redirect_drops_authorization_for_remaining_hops() -> None:
    seen: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("authorization"))
        locations = ["/next", "https://cdn.mock.test/image", f"https://{MOCK_HOST}/final"]
        if len(seen) <= len(locations):
            return httpx.Response(302, headers={"Location": locations[len(seen) - 1]})
        return _json({})

    client = _client(handler, **{"cdn.mock.test": [MOCK_ADDRESS]})
    client.get(URL, hosts=(*HOSTS, "cdn.mock.test"), headers={"aUtHoRiZaTiOn": "Bearer fixture"})
    assert seen == ["Bearer fixture", "Bearer fixture", None, None]


@pytest.mark.parametrize("fallback", [False, True])
def test_system_resolver_prefers_ipv4_and_retries_unsupported_flags(
    monkeypatch: pytest.MonkeyPatch, fallback: bool
) -> None:
    import socket

    calls: list[int] = []

    def resolve(host: str, port: int, *, type: int, flags: int = 0) -> list[Any]:
        calls.append(flags)
        if fallback and flags:
            raise socket.gaierror("flags unsupported")
        return [
            (socket.AF_INET6, type, 0, "", ("2606:4700::1", port, 0, 0)),
            (socket.AF_INET, type, 0, "", ("93.184.216.34", port)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    assert system_resolver("fixture") == ["93.184.216.34", "2606:4700::1"]
    assert calls == ([socket.AI_ADDRCONFIG, 0] if fallback else [socket.AI_ADDRCONFIG])


def test_concurrent_first_use_builds_one_ai_and_one_transport_client(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time
    from concurrent.futures import ThreadPoolExecutor

    from slipcase.ai.client import AiService
    from slipcase.ai.config import AiConfig
    from slipcase.providers import http

    config = AiConfig.from_settings(settings)

    def new_transport() -> httpx.BaseTransport:
        time.sleep(0.01)
        return httpx.MockTransport(lambda req: _json({}))

    def new_client() -> OutboundClient:
        time.sleep(0.01)
        return OutboundClient()

    monkeypatch.setattr(http, "default_transport", new_transport)
    service = AiService(new_client)
    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            clients = list(pool.map(lambda _: service.client(config).http, range(8)))
            transports = list(pool.map(lambda c: c._http(), clients))
        assert len(set(clients)) == len(set(transports)) == 1
    finally:
        service.close()
