"""Pure helpers for hosts, origins and base URLs (ADR-0010 §4 and "Base URL derivation").

Nothing here touches the network, the database or the request object, so the rules are easy to
unit-test in isolation. Terminology:

* **host**: a lower-case host name or IP literal without a port. IPv6 literals keep their
  brackets (``[::1]``) and a trailing dot is removed (``Example.LAN.`` → ``example.lan``).
* **origin**: ``(scheme, host, effective port)`` as defined by RFC 6454. The effective port of
  ``http`` is 80 and of ``https`` 443 when the URL does not name one.
"""

from __future__ import annotations

import ipaddress
import re
from typing import NamedTuple
from urllib.parse import urlsplit

__all__ = [
    "ALLOWLIST_LOOPBACK_HOSTS",
    "DEFAULT_PORTS",
    "HostHeader",
    "Origin",
    "OriginError",
    "host_from_host_header",
    "is_allowlist_loopback",
    "is_loopback_origin_host",
    "is_private_ip_literal",
    "normalize_allowed_host",
    "normalize_base_url",
    "normalize_host",
    "parse_host_header",
    "parse_origin",
    "request_is_https",
]

DEFAULT_PORTS = {"http": 80, "https": 443}

#: Loopback names that are always in the runtime Host allowlist, on any port (ADR-0010 §4).
ALLOWLIST_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "[::1]"})


class OriginError(ValueError):
    """Raised when a URL or host cannot be used as an origin/host."""


class Origin(NamedTuple):
    scheme: str
    host: str
    port: int

    def serialize(self) -> str:
        """Return ``scheme://host[:port]`` with the default port omitted."""
        if DEFAULT_PORTS.get(self.scheme) == self.port:
            return f"{self.scheme}://{self.host}"
        return f"{self.scheme}://{self.host}:{self.port}"


def normalize_host(value: str) -> str:
    """Normalise a bare host (no port). Raises :class:`OriginError` when it is not one."""
    host = value.strip().lower()
    if host.endswith(".") and not host.endswith(".."):
        host = host[:-1]
    if not host:
        raise OriginError("host is empty")
    if host.startswith("["):
        if not host.endswith("]"):
            raise OriginError(f"invalid IPv6 literal {value!r}")
        try:
            return f"[{ipaddress.IPv6Address(host[1:-1])}]"
        except ValueError as exc:
            raise OriginError(f"invalid IPv6 literal {value!r}") from exc
    if ":" in host:
        # An unbracketed IPv6 literal is normalised to the bracketed form; anything else with a
        # colon is a host:port pair, which is not a bare host.
        try:
            return f"[{ipaddress.IPv6Address(host)}]"
        except ValueError as exc:
            raise OriginError(f"{value!r} must be a bare host name without a port") from exc
    if any(c in host for c in "/?#@ \t\\"):
        raise OriginError(f"{value!r} is not a valid host name")
    return host


class HostHeader(NamedTuple):
    """A parsed ``Host`` header."""

    #: Normalised host (:func:`normalize_host`), used for allowlist and Origin comparisons.
    host: str
    #: The explicit port, or ``None`` when the header names none.
    port: int | None
    #: The host exactly as sent, lower-cased, brackets kept, trailing dot kept. Only this
    #: spelling is judged by :func:`is_private_ip_literal`.
    literal: str


def _parse_port(text: str) -> int | None:
    """A decimal port 0-65535, else ``None``."""
    if not text.isascii() or not text.isdigit() or len(text) > 5:
        return None
    port = int(text)
    return port if port <= 65535 else None


def parse_host_header(value: str | None) -> HostHeader | None:
    """Parse a ``Host`` header value into host and port, or ``None`` if malformed."""
    if not value:
        return None
    raw = value.strip()
    port: int | None = None
    if raw.startswith("["):
        end = raw.find("]")
        if end == -1:
            return None
        rest = raw[end + 1 :]
        if rest:
            if not rest.startswith(":"):
                return None
            port = _parse_port(rest[1:])
            if port is None:
                return None
        raw = raw[: end + 1]
    elif ":" in raw:
        name, _, port_text = raw.rpartition(":")
        port = _parse_port(port_text)
        if port is None or ":" in name:
            return None
        raw = name
    try:
        host = normalize_host(raw)
    except OriginError:
        return None
    return HostHeader(host, port, raw.lower())


def host_from_host_header(value: str | None) -> str | None:
    """Extract the normalised host from a ``Host`` header value, or ``None`` if malformed."""
    parsed = parse_host_header(value)
    return None if parsed is None else parsed.host


#: Address ranges whose IP-literal ``Host`` is always accepted once a base URL is configured
#: (security.md §5): RFC 1918, shared/CGNAT (Tailscale), IPv4 link-local and loopback.
PRIVATE_IPV4_NETWORKS = tuple(
    ipaddress.IPv4Network(n)
    for n in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "100.64.0.0/10",
        "169.254.0.0/16",
        "127.0.0.0/8",
    )
)
#: IPv6 unique-local, link-local and loopback.
PRIVATE_IPV6_NETWORKS = tuple(
    ipaddress.IPv6Network(n) for n in ("fc00::/7", "fe80::/10", "::1/128")
)

_DOTTED_QUAD = re.compile(r"[0-9]{1,3}(?:\.[0-9]{1,3}){3}")


def is_private_ip_literal(literal: str) -> bool:
    """True when ``literal`` (a host as written in ``Host``) is a private IP literal.

    Strict on purpose: an IPv4 address must be the canonical dotted quad (no leading zeros,
    integer, octal or hex forms, short forms or trailing dot); an IPv6 address must be
    bracketed and carry no zone id. A v4-mapped IPv6 address is judged by its IPv4 address.
    Anything else, every name included, is ``False``.
    """
    if literal.startswith("[") and literal.endswith("]"):
        inner = literal[1:-1]
        if "%" in inner:
            return False
        try:
            v6 = ipaddress.IPv6Address(inner)
        except ValueError:
            return False
        if v6.ipv4_mapped is not None:
            return any(v6.ipv4_mapped in net for net in PRIVATE_IPV4_NETWORKS)
        return any(v6 in net for net in PRIVATE_IPV6_NETWORKS)
    if not _DOTTED_QUAD.fullmatch(literal):
        return False
    try:
        v4 = ipaddress.IPv4Address(literal)
    except ValueError:
        return False
    if str(v4) != literal:
        return False
    return any(v4 in net for net in PRIVATE_IPV4_NETWORKS)


def request_is_https(
    scheme: str, host: str | None, base: Origin | None, *, port: int | None = None
) -> bool:
    """Whether a request is HTTPS as far as the server can tell.

    ``scheme`` is the ASGI scheme after trusted-proxy handling (``ProxyHeadersMiddleware``).
    A request is also HTTPS when the effective base URL is ``https`` and the request's host is
    the base URL's host: that covers a TLS-terminating proxy that is not in ``TRUSTED_PROXIES``.
    When the ``Host`` header names a ``port`` it must be the base URL's port too: with automatic
    HTTPS the base URL can be ``https://192.168.1.20:8443`` while ``http://192.168.1.20:8080``
    is the same host in plain HTTP (ADR-0014).

    Known limit, fails closed: with ``https://host`` (default port) as the base URL, a plain
    request to ``http://host`` on port 80 also counts as HTTPS, because its ``Host: host`` is
    exactly what an untrusted TLS-terminating proxy forwards, on the same plain listener; the
    two cannot be told apart without trusting the proxy (deployment.md §7, ``BASE_URL``).
    """
    if scheme in ("https", "wss"):
        return True
    if base is None or base.scheme != "https" or host is None or host != base.host:
        return False
    return port is None or port == base.port


#: Limits for one Settings → Other addresses entry (RFC 1035 lengths).
MAX_HOST_LENGTH = 253
MAX_LABEL_LENGTH = 63
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?")


def normalize_allowed_host(value: str) -> str:
    """Validate one stored "other address" and return its normalised host.

    Accepts a DNS host name (ASCII letters, digits and hyphens; punycode for international
    names), a canonical IPv4 address or an IPv6 address (bracketed or not, no zone id). Rejects
    schemes, paths, ports, wildcards, credentials and anything a browser would parse as a
    number but is not a canonical IPv4 address. Raises :class:`OriginError` with a short
    message that can be shown to a person.
    """
    text = value.strip().lower()
    if not text:
        raise OriginError("Enter an address.")
    if "://" in text or "/" in text:
        raise OriginError("Enter only the host name, without http:// or a path.")
    if "*" in text:
        raise OriginError("Wildcards are not supported; list each name.")
    if text.startswith("[") or text.count(":") > 1:
        inner = text[1:-1] if text.startswith("[") and text.endswith("]") else text
        if "%" in inner or (text.startswith("[") and not text.endswith("]")):
            raise OriginError("Enter an IPv6 address without a port or zone id.")
        try:
            return f"[{ipaddress.IPv6Address(inner)}]"
        except ValueError as exc:
            raise OriginError("This is not a valid IPv6 address.") from exc
    if ":" in text:
        raise OriginError("Leave out the port; the address works on any port.")
    if not text.isascii():
        raise OriginError("Use the xn-- (punycode) form of an international name.")
    if text.endswith(".") and not text.endswith(".."):
        text = text[:-1]
    if len(text) > MAX_HOST_LENGTH:
        raise OriginError(f"A host name has at most {MAX_HOST_LENGTH} characters.")
    labels = text.split(".")
    last = labels[-1]
    if last.isdigit() or last.startswith("0x"):
        # A browser reads such a host as an IPv4 address, so only the canonical form is allowed.
        if _DOTTED_QUAD.fullmatch(text):
            try:
                address = ipaddress.IPv4Address(text)
            except ValueError:
                address = None
            if address is not None and str(address) == text:
                return text
        raise OriginError("This is not a valid IPv4 address.")
    for label in labels:
        if len(label) > MAX_LABEL_LENGTH or not _LABEL.fullmatch(label):
            raise OriginError(
                "Use only letters, digits, hyphens and dots, e.g. nas.lan or "
                "catalog.tail1234.ts.net."
            )
    return text


def parse_origin(value: str | None) -> Origin | None:
    """Parse an ``Origin`` header value (or any absolute http(s) URL) into an :class:`Origin`.

    Returns ``None`` for ``null``, empty, non-http(s) or malformed values. Path, query and
    fragment are ignored, which makes this usable for the origin of a ``Referer``.
    """
    if not value:
        return None
    text = value.strip()
    if text.lower() == "null":
        return None
    try:
        parts = urlsplit(text)
        scheme = parts.scheme.lower()
        if scheme not in DEFAULT_PORTS or not parts.netloc or "@" in parts.netloc:
            return None
        hostname = parts.hostname
        port = parts.port
    except ValueError:
        return None
    if not hostname:
        return None
    try:
        host = normalize_host(f"[{hostname}]" if ":" in hostname else hostname)
    except OriginError:
        return None
    return Origin(scheme, host, port if port is not None else DEFAULT_PORTS[scheme])


def normalize_base_url(value: str) -> str:
    """Validate and normalise a base URL to its serialised origin.

    The base URL must be an absolute ``http`` or ``https`` URL naming a host and optional port,
    with no credentials, query, fragment or path other than ``/``. The result has a lower-case
    host and omits the default port, e.g. ``HTTPS://Catalog.LAN:443/`` → ``https://catalog.lan``.
    """
    text = value.strip()
    try:
        parts = urlsplit(text)
        _ = parts.port  # raises ValueError for an out-of-range port
    except ValueError as exc:
        raise OriginError(f"{value!r} is not a valid URL: {exc}") from exc
    if parts.scheme.lower() not in DEFAULT_PORTS:
        raise OriginError("base URL must start with http:// or https://")
    if "@" in parts.netloc:
        raise OriginError("base URL must not contain credentials")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise OriginError("base URL must be an origin only (no path, query or fragment)")
    origin = parse_origin(text)
    if origin is None:
        raise OriginError(f"{value!r} is not a valid http(s) origin")
    return origin.serialize()


def is_allowlist_loopback(host: str) -> bool:
    """True for the loopback names that are always in the Host allowlist."""
    return host in ALLOWLIST_LOOPBACK_HOSTS


def is_loopback_origin_host(host: str) -> bool:
    """Loopback test used by Base URL derivation (ADR-0010, step 1).

    ``localhost`` or ``*.localhost``, any address in ``127.0.0.0/8``, ``::1`` or ``0.0.0.0``,
    compared case-insensitively with a trailing dot removed. A ``base_url`` is never derived from
    such an origin.
    """
    try:
        h = normalize_host(host)
    except OriginError:
        return False
    if h == "localhost" or h.endswith(".localhost"):
        return True
    literal = h[1:-1] if h.startswith("[") else h
    try:
        address = ipaddress.ip_address(literal)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    if isinstance(address, ipaddress.IPv4Address):
        return address in ipaddress.IPv4Network("127.0.0.0/8") or str(address) == "0.0.0.0"  # noqa: S104
    return address == ipaddress.IPv6Address("::1")
