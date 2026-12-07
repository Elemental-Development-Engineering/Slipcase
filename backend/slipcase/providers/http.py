"""The shared outbound HTTP client for providers (security.md T11 and §9).

Every provider request goes through :class:`OutboundClient`:

* **HTTPS only**, to a host on the provider's allowlist (exact names, or a one-label suffix entry
  such as ``.us.archive.org``: see :func:`host_allowed`), on the default port, with no
  user-info in the URL;
* the host's addresses are resolved first and the request is refused when any of them is not
  globally routable unicast (private, shared/CGNAT ``100.64.0.0/10``, loopback, link-local,
  multicast, reserved, unspecified, benchmarking, 6to4/Teredo …; :func:`_public`). The
  connection is then **pinned** to those validated addresses (:class:`PinnedTransport`): the
  TCP connect goes to the checked IP, never to a second DNS answer (no rebinding window), while
  TLS SNI, certificate verification and the ``Host`` header still use the original hostname. A
  connection attempt for a host with no validated pin is refused (fail closed). Every redirect
  hop is resolved, validated and pinned again;
* **no automatic redirects**: at most 3 are followed by hand, each re-validated, and a redirect
  must stay within the same provider's allowlist (never to another host family);
* timeouts of 5 s connect and 15 s for the whole exchange (body included). The total is a
  real deadline, not a per-read timeout: it is checked on every network read and every
  decoded body chunk, and on the pinned transport each socket read, write and TLS handshake is
  given at most the time left (:class:`DeadlineStream`), so a server trickling one byte a second
  is cut at the deadline;
* a **size cap** (2 MB JSON, 15 MB image by default) enforced on ``Content-Length`` and while
  streaming, on the **decoded** body: only ``gzip`` and ``deflate`` are offered
  (``Accept-Encoding``), any other ``Content-Encoding`` is refused, and the body is decompressed
  here, each network read with ``decompressobj().decompress(data, max_length)`` bounded by the
  room left under the cap, so a compression bomb never holds more than the cap plus one read
  (:class:`_BoundedDecoder`; httpx's own decoder inflates a whole read at once);
* a **content-type check** (JSON or an image type);
* User-Agent ``Slipcase/<version> (+https://github.com/Elemental-Development-Engineering/
  Slipcase)`` — never the maintainer's or an operator's e-mail;
* error messages carry the host and path only, never the query string (which may hold a key).

The same client makes the one other outbound call, to the operator's **AI endpoint** (M7,
ADR-0013), through :meth:`OutboundClient.post_json` with an :class:`EndpointPolicy`: the exact
configured host, no redirects, its own deadline and size cap, and by default the same https/443
public-address rule. Only with the operator's explicit opt-in (``AI_ALLOW_PRIVATE_ENDPOINT``)
may it reach a private, shared (``100.64.0.0/10``) or loopback address (:func:`_private_ok`), on
any port, and use plain ``http`` when every address is private; link-local (cloud metadata),
multicast, unspecified and reserved addresses stay refused.

The transport and the resolver are injectable: tests pass an ``httpx.MockTransport`` and a fake
resolver, and the test suite replaces :func:`default_transport` / :func:`system_resolver` with
functions that fail, so no test can reach the real network.
"""

from __future__ import annotations

import ipaddress
import re
import socket
import ssl
import threading
import time
import zlib
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Final
from urllib.parse import urljoin, urlsplit

import httpcore
import httpx

from slipcase import __version__
from slipcase.log import scrub

__all__ = [
    "DEFAULT_JSON_MAX",
    "IMAGE_TYPES",
    "MAX_REDIRECTS",
    "USER_AGENT",
    "DeadlineStream",
    "EndpointPolicy",
    "OutboundClient",
    "OutboundError",
    "OutboundRefused",
    "OutboundResponse",
    "OutboundTimeout",
    "PinnedBackend",
    "PinnedTransport",
    "Resolver",
    "default_transport",
    "host_allowed",
    "pinned",
    "safe_url",
    "system_resolver",
]

REPO_URL: Final = "https://github.com/Elemental-Development-Engineering/Slipcase"
USER_AGENT: Final = f"Slipcase/{__version__} (+{REPO_URL})"
MAX_REDIRECTS: Final = 3
CONNECT_TIMEOUT: Final = 5.0
TOTAL_TIMEOUT: Final = 15.0
DEFAULT_JSON_MAX: Final = 2 * 1024 * 1024
DEFAULT_IMAGE_MAX: Final = 15 * 1024 * 1024
IMAGE_TYPES: Final = frozenset({"image/jpeg", "image/png", "image/webp"})
_REDIRECTS: Final = frozenset({301, 302, 303, 307, 308})
#: Offered on every request; the body is decoded by :class:`_BoundedDecoder`, never by httpx.
ACCEPT_ENCODING: Final = "gzip, deflate"
_IDENTITY: Final = frozenset({"", "identity"})

#: ``host -> addresses`` (strings). The default uses the system resolver.
Resolver = Callable[[str], Sequence[str]]


class OutboundError(Exception):
    """The request failed (network, timeout, too large, wrong type). Transient by default."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(scrub(message))
        self.status = status


class OutboundRefused(OutboundError):
    """The outbound policy refused the request (host, scheme, address, redirect)."""


class OutboundTimeout(OutboundError):
    """The exchange did not finish within its deadline (connect, read, or the total)."""


@dataclass(frozen=True, slots=True)
class OutboundResponse:
    status: int
    url: str
    content_type: str
    content: bytes
    headers: Mapping[str, str]


def safe_url(url: str) -> str:
    """``https://host/path`` without query, fragment or user-info (for logs, errors, provenance
    of keyed requests)."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    return f"{parts.scheme}://{host}{parts.path}"


def system_resolver(host: str) -> Sequence[str]:
    try:
        try:
            infos = socket.getaddrinfo(
                host, 443, type=socket.SOCK_STREAM, flags=socket.AI_ADDRCONFIG
            )
        except socket.gaierror:
            infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise OutboundError(f"cannot resolve {host}") from exc
    addresses = dict.fromkeys(str(info[4][0]) for info in infos)
    return sorted(addresses, key=lambda address: ipaddress.ip_address(address).version)


def _public(address: str) -> bool:
    """Whether ``address`` is a globally routable unicast address a provider may live on.

    ``is_global`` (IANA special-purpose registry) is the gate, so shared address space
    (``100.64.0.0/10``: CGNAT and Tailscale, incl. ``100.100.100.100``), ``192.0.0.0/24``,
    benchmarking ``198.18.0.0/15``, documentation ranges, 6to4 and Teredo are all refused, not
    only RFC 1918, loopback and link-local. A v4-mapped IPv6 address is judged by its IPv4 address;
    multicast and reserved addresses (some of which ``is_global`` admits) are refused explicitly,
    and so is any 6to4/Teredo address, whose relay could reach the IPv4 address embedded in it.
    """
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip.sixtofour is not None or ip.teredo is not None:
            return False
    return ip.is_global and not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


#: What ``AI_ALLOW_PRIVATE_ENDPOINT`` admits besides public addresses (ADR-0013): RFC 1918,
#: unique-local IPv6, shared address space (CGNAT/Tailscale) and loopback. Never link-local
#: (``169.254.0.0/16`` holds cloud metadata services), multicast, unspecified or reserved.
PRIVATE_ENDPOINT_NETWORKS: Final = tuple(
    ipaddress.ip_network(n)
    for n in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "::1/128",
        "fc00::/7",
    )
)


def _private_ok(address: str) -> bool:
    """Whether ``address`` is a LAN/loopback address an opted-in AI endpoint may live on."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
        return False
    return any(ip in net for net in PRIVATE_ENDPOINT_NETWORKS if net.version == ip.version)


@dataclass(frozen=True, slots=True)
class EndpointPolicy:
    """The outbound rule for one exact, operator-configured endpoint (the AI endpoint).

    Default: ``https`` on 443 to public addresses only, as for providers. ``allow_private``
    (the operator's explicit opt-in) also admits :func:`_private_ok` addresses, on any port, and
    plain ``http`` when **every** resolved address is private. Redirects are never followed.
    """

    host: str
    allow_private: bool = False


_LABEL: Final = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def host_allowed(host: str, allowlist: Sequence[str]) -> bool:
    """Whether ``host`` is on ``allowlist``.

    An entry is an exact hostname (``covers.openlibrary.org``), or a **one-label suffix entry**
    starting with ``.`` (``.us.archive.org``): it matches ``<label>.us.archive.org`` for exactly
    one DNS label (``ia800204.us.archive.org``), never the bare suffix, never deeper names
    (``a.b.us.archive.org``) and never a name that merely contains it
    (``us.archive.org.evil.com``, ``evil-us.archive.org.attacker.com``). A suffix entry needs at
    least two labels after the dot (``.org`` or ``.com`` are ignored), so it cannot open a TLD.
    """
    name = host.lower().rstrip(".")
    for raw in allowlist:
        entry = raw.lower().rstrip(".")
        if not entry.startswith("."):
            if name == entry:
                return True
            continue
        suffix = entry[1:]
        if suffix.count(".") < 1 or not all(_LABEL.fullmatch(p) for p in suffix.split(".")):
            continue  # a malformed or TLD-wide suffix entry never matches
        label, dot, rest = name.partition(".")
        if dot and rest == suffix and _LABEL.fullmatch(label):
            return True
    return False


def _host_key(host: str) -> str:
    return host.lower().rstrip(".")


_pins = threading.local()
_deadlines = threading.local()


@contextmanager
def _deadline_scope(deadline: float, clock: Callable[[], float]) -> Iterator[None]:
    """Socket operations opened by this thread must finish by ``deadline`` (on ``clock``)."""
    previous = getattr(_deadlines, "value", None)
    _deadlines.value = (deadline, clock)
    try:
        yield
    finally:
        _deadlines.value = previous


class _TooLarge(Exception):
    pass


class _BoundedDecoder:
    """Content-Encoding decoder whose output never exceeds ``limit + 1`` bytes in total.

    Each input piece is inflated with ``max_length`` set to the room left under the cap (plus
    one byte, to detect "over"), looping on ``unconsumed_tail``; the moment the decoded body
    passes the cap :class:`_TooLarge` is raised, so a small compressed body that expands to
    gigabytes costs at most the cap plus one network read of memory.
    """

    def __init__(self, encoding: str, limit: int) -> None:
        self.limit = limit
        self.body = bytearray()
        self._encoding = encoding
        self._zlib: Any = None
        self._first = True
        if encoding in ("gzip", "x-gzip"):
            self._zlib = zlib.decompressobj(16 + zlib.MAX_WBITS)
        elif encoding == "deflate":
            self._zlib = zlib.decompressobj(zlib.MAX_WBITS)

    def _append(self, data: bytes) -> None:
        self.body.extend(data)
        if len(self.body) > self.limit:
            raise _TooLarge

    def _inflate(self, data: bytes) -> None:
        pending = data
        while pending:
            room = self.limit - len(self.body) + 1
            out = self._zlib.decompress(pending, room)
            self._append(out)
            pending = self._zlib.unconsumed_tail
            if self._zlib.eof:
                break  # trailing bytes after the stream end are ignored (as httpx does)

    def feed(self, data: bytes) -> None:
        if not data:
            return
        if self._zlib is None:
            self._append(data)
            return
        if self._first and self._encoding == "deflate":
            self._first = False
            try:
                self._inflate(data)
                return
            except zlib.error:
                # "deflate" is sometimes sent raw, without the zlib wrapper (httpx does this too).
                self._zlib = zlib.decompressobj(-zlib.MAX_WBITS)
        self._first = False
        self._inflate(data)

    def finish(self) -> bytes:
        if self._zlib is not None:
            self._append(self._zlib.flush())
        return bytes(self.body)


class DeadlineStream(httpcore.NetworkStream):
    """A network stream whose reads, writes and TLS handshake never outlast the request deadline.

    httpcore's read timeout is per read, so a server sending one byte a second never trips it.
    Inside a :func:`_deadline_scope` every operation gets ``min(timeout, time left)`` and an
    operation started with no time left raises the matching httpcore timeout without touching the
    socket. Outside a scope (pool housekeeping) the timeouts pass through unchanged.
    """

    def __init__(self, inner: httpcore.NetworkStream) -> None:
        self._inner = inner

    @staticmethod
    def _budget(timeout: float | None, error: type[httpcore.TimeoutException]) -> float | None:
        scope: tuple[float, Callable[[], float]] | None = getattr(_deadlines, "value", None)
        if scope is None:
            return timeout
        deadline, clock = scope
        left = deadline - clock()
        if left <= 0:
            raise error("the request's total time is spent")
        return left if timeout is None else min(timeout, left)

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return self._inner.read(max_bytes, self._budget(timeout, httpcore.ReadTimeout))

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        self._inner.write(buffer, self._budget(timeout, httpcore.WriteTimeout))

    def close(self) -> None:
        self._inner.close()

    def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.NetworkStream:
        budget = self._budget(timeout, httpcore.ConnectTimeout)
        return DeadlineStream(self._inner.start_tls(ssl_context, server_hostname, budget))

    def get_extra_info(self, info: str) -> Any:
        return self._inner.get_extra_info(info)


def _current_pins() -> dict[str, tuple[tuple[str, ...], bool]]:
    pins: dict[str, tuple[tuple[str, ...], bool]] | None = getattr(_pins, "value", None)
    if pins is None:
        pins = {}
        _pins.value = pins
    return pins


@contextmanager
def pinned(host: str, addresses: Sequence[str], *, allow_private: bool = False) -> Iterator[None]:
    """Pin ``host`` to the validated ``addresses`` for connections opened by this thread.

    ``allow_private`` (the AI endpoint's opt-in only) lets the connect re-check accept a
    :func:`_private_ok` address as well as a public one."""
    pins = _current_pins()
    key = _host_key(host)
    previous = pins.get(key)
    pins[key] = (tuple(addresses), allow_private)
    try:
        yield
    finally:
        if previous is None:
            pins.pop(key, None)
        else:
            pins[key] = previous


class PinnedBackend(httpcore.NetworkBackend):
    """Connects to the address :func:`pinned` validated for the host, never to a fresh lookup.

    httpcore passes the URL's hostname to ``connect_tcp``; this backend swaps it for the pinned
    IP (re-checked as public) and leaves ``start_tls`` alone, so SNI and certificate
    verification still use the hostname. No pin for the host → refused. The stream is a
    :class:`DeadlineStream`, so the request's total deadline bounds every socket operation.
    """

    def __init__(self, inner: httpcore.NetworkBackend | None = None) -> None:
        self._inner = inner if inner is not None else httpcore.SyncBackend()

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.NetworkStream:
        pin = _current_pins().get(_host_key(host))
        if not pin or not pin[0]:
            raise httpcore.ConnectError(f"refused {host}: no validated address is pinned")
        addresses, allow_private = pin
        last: Exception | None = None
        for address in addresses:
            if not (_public(address) or (allow_private and _private_ok(address))):
                raise httpcore.ConnectError(f"refused {host}: pinned address is not public")
            try:
                stream = self._inner.connect_tcp(
                    address,
                    port,
                    timeout=DeadlineStream._budget(timeout, httpcore.ConnectTimeout),
                    local_address=local_address,
                    socket_options=socket_options,
                )
                return DeadlineStream(stream)
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                last = exc
        assert last is not None
        raise last

    def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.NetworkStream:
        raise httpcore.ConnectError("unix sockets are never used for provider requests")

    def sleep(self, seconds: float) -> None:
        self._inner.sleep(seconds)


class PinnedTransport(httpx.HTTPTransport):
    """``httpx.HTTPTransport`` whose connections go to the pinned, validated addresses."""

    def __init__(
        self,
        *,
        network_backend: httpcore.NetworkBackend | None = None,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        super().__init__(retries=0, trust_env=False)
        self._pool = httpcore.ConnectionPool(
            ssl_context=ssl_context or httpx.create_ssl_context(trust_env=False),
            max_connections=10,
            max_keepalive_connections=5,
            keepalive_expiry=5.0,
            retries=0,
            network_backend=PinnedBackend(network_backend),
        )


def default_transport() -> httpx.BaseTransport:
    """The real network transport (replaced in tests)."""
    return PinnedTransport()


class OutboundClient:
    """Policy-enforcing GET client shared by every provider (thread-safe; one per app)."""

    def __init__(
        self,
        *,
        transport: httpx.BaseTransport | None = None,
        resolver: Resolver | None = None,
        connect_timeout: float = CONNECT_TIMEOUT,
        total_timeout: float = TOTAL_TIMEOUT,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._transport = transport
        self._resolver = resolver
        self.connect_timeout = connect_timeout
        self.total_timeout = total_timeout
        self._clock = clock
        self._lock = threading.Lock()
        self._client: httpx.Client | None = None

    def _http(self) -> httpx.Client:
        with self._lock:
            if self._client is None:
                self._client = httpx.Client(
                    transport=self._transport
                    if self._transport is not None
                    else default_transport(),
                    follow_redirects=False,
                    timeout=httpx.Timeout(self.total_timeout, connect=self.connect_timeout),
                    headers={"User-Agent": USER_AGENT},
                    trust_env=False,  # never pick up HTTP(S)_PROXY or .netrc credentials
                )
            return self._client

    def close(self) -> None:
        with self._lock:
            if self._client is not None:
                self._client.close()
                self._client = None

    # ------------------------------------------------------------------ policy

    def check_url(self, url: str, hosts: Sequence[str]) -> tuple[str, ...]:
        """Validate ``url`` against the policy; the host's validated (public) addresses."""
        parts = urlsplit(url)
        host = (parts.hostname or "").lower().rstrip(".")
        if parts.scheme != "https":
            raise OutboundRefused(f"refused non-HTTPS URL {safe_url(url)}")
        if parts.username or parts.password:
            raise OutboundRefused("refused a URL with credentials")
        if parts.port not in (None, 443):
            raise OutboundRefused(f"refused non-default port for {host}")
        if not host_allowed(host, hosts):
            raise OutboundRefused(f"refused host {host!r}: not on this provider's allowlist")
        resolver = self._resolver if self._resolver is not None else system_resolver
        addresses = list(resolver(host))
        if not addresses:
            raise OutboundError(f"cannot resolve {host}")
        for address in addresses:
            if not _public(address):
                raise OutboundRefused(f"refused {host}: it resolves to a non-public address")
        return tuple(addresses)

    # ------------------------------------------------------------------ request

    def get(
        self,
        url: str,
        *,
        hosts: Sequence[str],
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        accept: str = "json",
        max_bytes: int | None = None,
        timeout: float | None = None,
    ) -> OutboundResponse:
        """GET ``url``; ``accept`` is ``"json"`` or ``"image"``. 2xx and 4xx responses are
        returned (callers map 404 to "not found"); 5xx, 429 handling is the caller's too.

        ``timeout`` caps the whole exchange (redirects included) below :attr:`total_timeout`:
        the caller's remaining budget (a provider call's deadline)."""
        limit = max_bytes or (DEFAULT_JSON_MAX if accept == "json" else DEFAULT_IMAGE_MAX)
        total = self.total_timeout if timeout is None else min(self.total_timeout, timeout)
        deadline = self._clock() + total
        request_headers = {
            "Accept": "application/json" if accept == "json" else ", ".join(sorted(IMAGE_TYPES)),
            **(headers or {}),
            "Accept-Encoding": ACCEPT_ENCODING,  # only what _BoundedDecoder can bound
        }
        current = str(httpx.URL(url, params=dict(params or {})))
        for _hop in range(MAX_REDIRECTS + 1):
            addresses = self.check_url(current, hosts)
            if self._clock() >= deadline:
                raise OutboundTimeout(f"timed out calling {safe_url(current)}")
            with (
                pinned(urlsplit(current).hostname or "", addresses),
                _deadline_scope(deadline, self._clock),
            ):
                response = self._exchange(current, request_headers, limit, deadline, accept)
            if response.status in _REDIRECTS:
                location = response.headers.get("location")
                if not location:
                    raise OutboundError(f"redirect without Location from {safe_url(current)}")
                target = urljoin(current, location)
                if urlsplit(target).hostname != urlsplit(current).hostname:
                    request_headers = {
                        k: v for k, v in request_headers.items() if k.lower() != "authorization"
                    }
                current = target
                continue
            return response
        raise OutboundRefused(f"too many redirects from {safe_url(url)}")

    def check_endpoint(self, url: str, policy: EndpointPolicy) -> tuple[str, ...]:
        """Validate ``url`` against an :class:`EndpointPolicy`; the validated addresses."""
        parts = urlsplit(url)
        host = (parts.hostname or "").lower().rstrip(".")
        if parts.scheme not in ("https", "http"):
            raise OutboundRefused(f"refused non-HTTP(S) URL {safe_url(url)}")
        if parts.username or parts.password:
            raise OutboundRefused("refused a URL with credentials")
        if host != policy.host.lower().rstrip("."):
            raise OutboundRefused(f"refused host {host!r}: not the configured endpoint")
        default_port = 443 if parts.scheme == "https" else 80
        port = parts.port if parts.port is not None else default_port
        resolver = self._resolver if self._resolver is not None else system_resolver
        addresses = list(resolver(host))
        if not addresses:
            raise OutboundError(f"cannot resolve {host}")
        public = [a for a in addresses if _public(a)]
        private = [a for a in addresses if policy.allow_private and _private_ok(a)]
        if len(public) + len(private) != len(addresses):
            raise OutboundRefused(f"refused {host}: it resolves to a disallowed address")
        if private and len(private) != len(addresses) and (parts.scheme == "http" or port != 443):
            raise OutboundRefused(f"refused {host}: it resolves to public and private addresses")
        if not private:  # a public endpoint: the provider rule (https on 443)
            if parts.scheme != "https":
                raise OutboundRefused(f"refused plain HTTP to the public address of {host}")
            if port != 443:
                raise OutboundRefused(f"refused non-default port for {host}")
        return tuple(addresses)

    def post_json(
        self,
        url: str,
        *,
        policy: EndpointPolicy,
        body: bytes,
        headers: Mapping[str, str] | None = None,
        max_bytes: int = DEFAULT_JSON_MAX,
        timeout: float | None = None,
    ) -> OutboundResponse:
        """POST a JSON ``body`` to ``url`` under ``policy``. Redirects are not followed (a
        ``3xx`` is an :class:`OutboundRefused`); other statuses are returned to the caller.
        ``headers`` may carry an ``Authorization`` value; it is never part of an error."""
        total = self.total_timeout if timeout is None else min(self.total_timeout, timeout)
        deadline = self._clock() + total
        addresses = self.check_endpoint(url, policy)
        request_headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            **(headers or {}),
            "Accept-Encoding": ACCEPT_ENCODING,
        }
        with (
            pinned(urlsplit(url).hostname or "", addresses, allow_private=policy.allow_private),
            _deadline_scope(deadline, self._clock),
        ):
            response = self._exchange(
                url, request_headers, max_bytes, deadline, "json", method="POST", content=body
            )
        if response.status in _REDIRECTS:
            raise OutboundRefused(f"refused a redirect from {safe_url(url)}")
        return response

    def _exchange(
        self,
        url: str,
        headers: Mapping[str, str],
        limit: int,
        deadline: float,
        accept: str,
        *,
        method: str = "GET",
        content: bytes | None = None,
    ) -> OutboundResponse:
        where = safe_url(url)
        left = max(0.001, deadline - self._clock())
        timeout = httpx.Timeout(
            min(self.total_timeout, left), connect=min(self.connect_timeout, left)
        )
        try:
            with self._http().stream(
                method, url, headers=dict(headers), content=content, timeout=timeout
            ) as response:
                status = response.status_code
                lowered = {k.lower(): v for k, v in response.headers.items()}
                if status in _REDIRECTS:
                    return OutboundResponse(status, url, "", b"", lowered)
                declared = lowered.get("content-length")
                if declared is not None and declared.isdigit() and int(declared) > limit:
                    raise OutboundError(f"response from {where} is too large", status=status)
                encoding = lowered.get("content-encoding", "").strip().lower()
                if encoding not in _IDENTITY | {"gzip", "x-gzip", "deflate"}:
                    raise OutboundError(
                        f"unsupported content encoding {encoding[:40]!r} from {where}",
                        status=status,
                    )
                # Raw bytes, one piece per network read: the deadline is checked on every read
                # (the pinned transport also bounds each read itself; see DeadlineStream) and
                # the decoded size cap while inflating (_BoundedDecoder). A response built in
                # memory (an httpx.MockTransport fixture with ``content=``) arrives already read
                # and decoded by httpx; the network transport always streams.
                pieces: Iterable[bytes]
                if response.is_stream_consumed:
                    encoding, pieces = "", [response.content]
                else:
                    pieces = response.iter_raw()
                decoder = _BoundedDecoder("" if encoding in _IDENTITY else encoding, limit)
                try:
                    for raw in pieces:
                        if self._clock() > deadline:
                            raise OutboundTimeout(f"timed out reading {where}", status=status)
                        decoder.feed(raw)
                    if self._clock() > deadline:
                        raise OutboundTimeout(f"timed out reading {where}", status=status)
                    body = decoder.finish()
                except _TooLarge:
                    raise OutboundError(
                        f"response from {where} is too large", status=status
                    ) from None
                except zlib.error as exc:
                    raise OutboundError(
                        f"response from {where} is not valid {encoding}", status=status
                    ) from exc
        except httpx.TimeoutException as exc:
            raise OutboundTimeout(f"timed out calling {where}") from exc
        except httpx.HTTPError as exc:
            raise OutboundError(f"request to {where} failed ({type(exc).__name__})") from exc
        content_type = lowered.get("content-type", "").split(";", 1)[0].strip().lower()
        if 200 <= status < 300:
            if accept == "json" and not (
                content_type == "application/json" or content_type.endswith("+json")
            ):
                raise OutboundError(f"unexpected content type {content_type!r} from {where}")
            if accept == "image" and content_type not in IMAGE_TYPES:
                raise OutboundError(f"unexpected content type {content_type!r} from {where}")
        return OutboundResponse(status, url, content_type, body, lowered)
