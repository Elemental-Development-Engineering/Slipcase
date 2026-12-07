"""Forwarded-header trust (security.md §4.2, T16; ADR-0010 §4 "Reverse proxies").

``X-Forwarded-For``, ``X-Forwarded-Proto`` and ``X-Forwarded-Host`` are honoured **only** when
the socket peer is in ``TRUSTED_PROXIES``. Forwarded Host also requires ``TRUST_FORWARDED_HOST``.
The client address is the right-most address in
``X-Forwarded-For`` that is not itself a trusted proxy. The rewritten scope (``client``,
``scheme``, ``Host``) is what every inner layer sees, including the Host/Origin checks. Uvicorn's
own proxy-header handling is disabled (``python -m slipcase``) so this is the only copy.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Sequence

from starlette.types import ASGIApp, Receive, Scope, Send

from slipcase.config import IPNetwork

__all__ = ["ProxyHeadersMiddleware", "is_trusted"]


def is_trusted(address: str, networks: Sequence[IPNetwork]) -> bool:
    try:
        ip = ipaddress.ip_address(address.strip().strip("[]"))
    except ValueError:
        return False
    return any(ip in net for net in networks)


def _values(headers: Sequence[tuple[bytes, bytes]], name: bytes) -> list[str]:
    out: list[str] = []
    for key, value in headers:
        if key == name:
            out.extend(p.strip() for p in value.decode("latin-1").split(",") if p.strip())
    return out


class ProxyHeadersMiddleware:
    def __init__(
        self, app: ASGIApp, trusted: Sequence[IPNetwork], trust_forwarded_host: bool = False
    ) -> None:
        self.app = app
        self.trust_forwarded_host = trust_forwarded_host
        self.trusted = tuple(trusted)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        client = scope.get("client")
        if (
            scope["type"] in ("http", "websocket")
            and self.trusted
            and client
            and is_trusted(str(client[0]), self.trusted)
        ):
            scope = self._rewrite(scope)
        await self.app(scope, receive, send)

    def _rewrite(self, scope: Scope) -> Scope:
        headers: list[tuple[bytes, bytes]] = list(scope.get("headers", ()))
        new_scope = dict(scope)
        forwarded_for = []
        for token in _values(headers, b"x-forwarded-for"):
            try:
                forwarded_for.append(str(ipaddress.ip_address(token)))
            except ValueError:
                continue
        if forwarded_for:
            client_ip = forwarded_for[0]
            for address in reversed(forwarded_for):
                if not is_trusted(address, self.trusted):
                    client_ip = address
                    break
            new_scope["client"] = (client_ip.strip("[]"), 0)
        proto = _values(headers, b"x-forwarded-proto")
        if proto and proto[-1].lower() in ("http", "https"):
            scheme = proto[-1].lower()
            if scope["type"] == "websocket":
                scheme = "wss" if scheme == "https" else "ws"
            new_scope["scheme"] = scheme
        forwarded_host = _values(headers, b"x-forwarded-host")
        if self.trust_forwarded_host and forwarded_host:
            headers = [(k, v) for k, v in headers if k != b"host"]
            headers.append((b"host", forwarded_host[-1].encode("latin-1")))
            new_scope["headers"] = headers
        return new_scope
