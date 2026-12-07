"""Host allowlist and Origin checks (ADR-0010 §4-§5, security.md §4.3 and §5, D23, D28).

Runs before routing on every route, ``/mcp`` included. ``/healthz`` and ``/readyz`` are always
exempt.

**Host allowlist** (runtime, invalidated when host settings change):

* ``ALLOWED_HOSTS`` + Settings → Other addresses (``app_settings.allowed_hosts``) + host of the
  effective base URL (``BASE_URL`` env, else ``app_settings.base_url``), on any port;
* ``localhost`` / ``127.0.0.1`` / ``[::1]`` on any port;
* any **private IP literal** on any port: RFC 1918, CGNAT ``100.64.0.0/10`` (Tailscale), IPv4
  link-local, loopback ``127.0.0.0/8``, IPv6 ULA ``fc00::/7``, link-local ``fe80::/10`` and
  ``::1``, parsed strictly (:func:`~slipcase.security.origins.is_private_ip_literal`). A
  DNS-rebinding attack always puts an attacker-controlled *name* in ``Host``; it cannot produce an
  IP-literal ``Host``. Names and public IP literals still need the allowlist.

A foreign ``Host`` gives ``400 HOST_NOT_ALLOWED``: a small HTML page for a browser navigation
(``GET``/``HEAD`` accepting ``text/html``), the JSON error otherwise. **First-run exemption:**
while the instance is unclaimed (no user exists) and no base URL is configured, the Host check is
not enforced at all. It ends with the first user (setup, ``create-admin``, a restore), whether or
not a base URL was derived: a setup on ``http://localhost`` derives none, and the exemption must
not outlive the claim. While unclaimed, each request checks for the first user. Once claimed,
the middleware caches the stored settings for up to five seconds.

**Origin check** on ``POST/PUT/PATCH/DELETE`` (failure → ``403 CSRF_FAILED``, ``reason: origin``).
Once the instance is claimed or a base URL is configured, an origin matches when it is

* loopback with a loopback Host, on any port; or
* a host from the runtime name allowlist with the effective base URL's scheme and port (the
  base-URL origin, and as before an allowlisted name on the base URL's scheme and port); or
* **the origin the browser addressed**: its host equals the ``Host`` header's host and the ports
  agree (a ``Host`` without a port means the default port of the Origin's scheme), for a ``Host``
  that passed the allowlist.

**Downgrade guard**, for all three: when the request is HTTPS as far as the server can tell
(:func:`~slipcase.security.origins.request_is_https`), a plain-``http`` Origin never matches,
loopback included: a plain-``http`` page (on the base URL, on another port, or a local dev server)
must not drive requests that carry the ``Secure`` HTTPS session.

During the first-run exemption, the Origin's **host** must equal the ``Host`` header's host
(scheme and port are not compared, because a TLS-terminating proxy changes both). In every mode:

* ``Origin: null`` is always rejected;
* cookie-authenticated requests (``slipcase_session`` cookie, no bearer): with no ``Origin`` the
  ``Referer`` origin is checked instead; with neither the request is rejected;
* requests with no credential (login, setup, scripted clients): a present ``Origin``/``Referer``
  must match; with neither the request is accepted;
* bearer requests are exempt, except that ``/mcp`` rejects a **present** non-matching ``Origin``.

The CSRF *token* check (``X-CSRF-Token`` against the session) belongs to the auth package.
If the stored settings cannot be read (e.g. schema not migrated) the middleware fails closed: the
allowlist is ``ALLOWED_HOSTS`` + ``BASE_URL`` (if set) + loopback + private IP
literals, and the Host check is enforced as if claimed.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from time import monotonic
from typing import Any

import anyio.to_thread
from starlette.datastructures import Headers
from starlette.requests import cookie_parser
from starlette.responses import HTMLResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from slipcase.api.errors import error_response, request_id_from_scope
from slipcase.config import Settings, effective_base_url
from slipcase.errors import AppError, ErrorCode
from slipcase.security.blocked_host_page import BLOCKED_HOST_CSP, BLOCKED_HOST_HTML, wants_html
from slipcase.security.origins import (
    DEFAULT_PORTS,
    HostHeader,
    Origin,
    is_allowlist_loopback,
    is_private_ip_literal,
    parse_host_header,
    parse_origin,
    request_is_https,
)

__all__ = [
    "EXEMPT_PATHS",
    "HOST_NOT_ALLOWED_HINT",
    "SECURE_SESSION_COOKIE",
    "SESSION_COOKIE",
    "SESSION_COOKIES",
    "UNSAFE_METHODS",
    "HostOriginMiddleware",
    "HostPolicy",
    "StoredHosts",
    "build_policy",
    "invalidate_hosts_cache",
    "origin_matches",
    "same_origin_as_request",
]

log = logging.getLogger(__name__)

SESSION_COOKIE = "slipcase_session"
#: The session cookie's name when it is set over HTTPS. The ``__Host-`` prefix makes
#: the browser accept it only with ``Secure``, ``Path=/`` and no ``Domain``, and its own name
#: means an HTTPS session never shadows the plain-``http`` one on the same host: cookies are not
#: separated by port, and a browser ignores a plain-``http`` ``Set-Cookie`` whose name matches an
#: existing ``Secure`` cookie (RFC 6265bis §5.7), which would make signing in over ``http``
#: impossible after signing in over ``https``.
SECURE_SESSION_COOKIE = "__Host-slipcase_session"
#: Both names, for the Origin/Referer check.
SESSION_COOKIES = (SECURE_SESSION_COOKIE, SESSION_COOKIE)
EXEMPT_PATHS = frozenset({"/healthz", "/readyz"})
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
HOST_NOT_ALLOWED_HINT = (
    "Open Slipcase at its usual address. An administrator can allow this address under "
    "Settings → Other addresses (or with `slipcase-admin hosts add`, or ALLOWED_HOSTS)."
)


@dataclass(frozen=True, slots=True)
class StoredHosts:
    """What the policy reads from the database: ``app_settings.base_url`` and
    ``allowed_hosts``, and whether a user exists (the instance is claimed)."""

    base_url: str | None = None
    allowed_hosts: tuple[str, ...] = ()
    claimed: bool = False


@dataclass(frozen=True, slots=True)
class HostPolicy:
    #: False during the first-run exemption (unclaimed and no base URL configured anywhere).
    configured: bool
    base: Origin | None
    #: ALLOWED_HOSTS + stored allowed_hosts + base-URL host (loopback and private
    #: IP literals are handled separately).
    hosts: frozenset[str]

    def host_allowed(self, request: HostHeader) -> bool:
        return (
            is_allowlist_loopback(request.host)
            or request.host in self.hosts
            or is_private_ip_literal(request.literal)
        )


def build_policy(
    settings: Settings,
    stored: StoredHosts | None,
    *,
    lookup_failed: bool = False,
) -> HostPolicy:
    """The runtime policy. ``lookup_failed`` (stored settings unreadable) fails closed."""
    hosts = set(settings.allowed_hosts)
    if lookup_failed or stored is None:
        stored = StoredHosts()
        if lookup_failed and settings.base_url is None:
            return HostPolicy(configured=True, base=None, hosts=frozenset(hosts))
    hosts.update(stored.allowed_hosts)
    effective = effective_base_url(settings, stored.base_url)
    if effective is None:
        return HostPolicy(configured=stored.claimed, base=None, hosts=frozenset(hosts))
    base = parse_origin(effective)
    if base is not None:
        hosts.add(base.host)
    return HostPolicy(configured=True, base=base, hosts=frozenset(hosts))


def same_origin_as_request(
    origin: Origin, request: HostHeader | None, *, request_https: bool
) -> bool:
    """True when ``origin`` is the origin the browser addressed (see the module docstring)."""
    if request is None or origin.host != request.host:
        return False
    expected_port = request.port if request.port is not None else DEFAULT_PORTS[origin.scheme]
    if origin.port != expected_port:
        return False
    return origin.scheme == "https" or not request_https


def origin_matches(
    policy: HostPolicy,
    origin: Origin | None,
    request: HostHeader | None,
    *,
    request_https: bool = False,
) -> bool:
    if origin is None:
        return False
    if not policy.configured:
        return request is not None and origin.host == request.host
    if request_https and origin.scheme != "https":
        return False  # the downgrade guard (module docstring), for every rule below
    if is_allowlist_loopback(origin.host):
        return request is not None and is_allowlist_loopback(request.host)
    if (
        policy.base is not None
        and origin.host in policy.hosts
        and origin.scheme == policy.base.scheme
        and origin.port == policy.base.port
    ):
        return True
    if request is None or not policy.host_allowed(request):
        return False
    return same_origin_as_request(origin, request, request_https=request_https)


def _has_session_cookie(headers: Headers) -> bool:
    raw = headers.get("cookie")
    if not raw:
        return False
    # The same parser the auth resolver sees (Starlette's ``Request.cookies``): ``SimpleCookie``
    # gives up on the whole header for input like ``x=a b c; slipcase_session=…`` (R1-19).
    parsed = cookie_parser(raw)
    return any(name in parsed for name in SESSION_COOKIES)


def bearer_credentials(headers: Mapping[str, str]) -> str | None:
    parts = headers.get("authorization", "").split(None, 1)
    if parts and parts[0].lower() == "bearer":
        return parts[1].strip() if len(parts) == 2 else ""
    return None


def _is_mcp(path: str) -> bool:
    return path == "/mcp" or path.startswith("/mcp/")


def origin_failure(
    policy: HostPolicy,
    headers: Headers,
    request: HostHeader | None,
    path: str,
    *,
    request_https: bool = False,
) -> bool:
    """True when an unsafe request fails the Origin rules above."""

    def matches(value: str) -> bool:
        return origin_matches(policy, parse_origin(value), request, request_https=request_https)

    origin_raw = headers.get("origin")
    if bearer_credentials(headers) is not None:
        if _is_mcp(path) and origin_raw is not None:
            return not matches(origin_raw)
        return False
    if origin_raw is not None:
        if origin_raw.strip().lower() == "null":
            return True
        return not matches(origin_raw)
    referer = headers.get("referer")
    if referer is not None:
        return not matches(referer)
    return _has_session_cookie(headers)


# Per-process invalidation signal. Each middleware instance keeps its own database's values.
_hosts_generation = object()


def invalidate_hosts_cache() -> None:
    global _hosts_generation
    _hosts_generation = object()


class HostOriginMiddleware:
    """See the module docstring. ``stored_hosts`` reads ``app_settings`` (sync)."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        settings: Settings,
        stored_hosts: Callable[[], StoredHosts],
    ) -> None:
        self.app = app
        self.settings = settings
        self.stored_hosts = stored_hosts
        self._cached: tuple[object, float, StoredHosts] | None = None

    async def _policy(self) -> HostPolicy:
        try:
            while True:
                generation = _hosts_generation
                cached = self._cached
                if cached and cached[0] is generation and monotonic() < cached[1]:
                    stored = cached[2]
                    break
                stored = await anyio.to_thread.run_sync(self.stored_hosts)
                if generation is _hosts_generation:
                    # A CLI can claim an empty database between requests. Never retain the
                    # permissive first-run policy across that boundary.
                    if stored.claimed:
                        self._cached = generation, monotonic() + 5, stored
                    break
        except Exception:
            log.warning("could not read the stored host settings; failing closed", exc_info=True)
            return build_policy(self.settings, None, lookup_failed=True)
        return build_policy(self.settings, stored)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket") or scope.get("path") in EXEMPT_PATHS:
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        policy = await self._policy()
        raw_host = headers.get("host")
        request = parse_host_header(raw_host)
        if policy.configured and (request is None or not policy.host_allowed(request)):
            if scope["type"] == "http" and wants_html(
                str(scope.get("method", "")), headers.get("accept")
            ):
                await self._blocked_page(scope, receive, send)
                return
            await self._reject(
                scope,
                receive,
                send,
                AppError(
                    400,
                    ErrorCode.HOST_NOT_ALLOWED,
                    "This host name is not allowed.",
                    details={"host": (raw_host or "")[:255]},
                    hint=HOST_NOT_ALLOWED_HINT,
                ),
            )
            return
        https = request_is_https(
            scope.get("scheme", "http"),
            request.host if request else None,
            policy.base,
            port=request.port if request else None,
        )
        scope.setdefault("state", {})["request_https"] = https
        if (
            scope["type"] == "http"
            and scope.get("method") in UNSAFE_METHODS
            and origin_failure(
                policy, headers, request, str(scope.get("path", "")), request_https=https
            )
        ):
            await self._reject(
                scope,
                receive,
                send,
                AppError(
                    403,
                    ErrorCode.CSRF_FAILED,
                    "The request origin is not allowed.",
                    details={"reason": "origin"},
                    hint="Send the request from the app's own origin.",
                ),
            )
            return
        await self.app(scope, receive, send)

    @staticmethod
    async def _blocked_page(scope: Scope, receive: Receive, send: Send) -> None:
        state: dict[str, Any] = scope.setdefault("state", {})
        state["error_code"] = ErrorCode.HOST_NOT_ALLOWED
        response = HTMLResponse(
            BLOCKED_HOST_HTML,
            status_code=400,
            headers={"Content-Security-Policy": BLOCKED_HOST_CSP, "Cache-Control": "no-store"},
        )
        await response(scope, receive, send)

    @staticmethod
    async def _reject(scope: Scope, receive: Receive, send: Send, error: AppError) -> None:
        state: dict[str, Any] = scope.setdefault("state", {})
        state["error_code"] = error.code
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        response = error_response(error, request_id_from_scope(scope))
        await response(scope, receive, send)
