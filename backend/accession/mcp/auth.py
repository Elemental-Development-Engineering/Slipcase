"""Bearer-only actor resolution for ``/mcp`` (ADR-0009 §4, security.md §4.4 item 8).

Both the ASGI gate and every tool/resource call resolve the actor here, from the
``Authorization`` header alone: the request is rebuilt with that one header, so a session cookie
can never authenticate ``/mcp``. Resolution goes through the app's registered
:class:`~accession.security.actor.ActorResolver` (the same bearer path as REST: revoked, expired
and sponsor-disabled checks, effective scopes, the invalid-token throttle and the
``last_used_at`` throttle). Nothing is cached between calls, so a revocation applies on the next
call (no contextvars, ADR-0009 §4).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fastapi import FastAPI
from starlette.requests import Request

from accession.errors import AppError, ErrorCode
from accession.security.actor import Actor, check_scopes, get_actor_resolver

__all__ = ["bearer_actor", "missing_bearer", "require_scopes"]


def missing_bearer() -> AppError:
    return AppError(
        401,
        ErrorCode.UNAUTHENTICATED,
        "Authentication is required.",
        details={"reason": "missing"},
        hint="Send Authorization: Bearer <agent token>; /mcp does not accept session cookies.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _bearer_value(headers: Mapping[str, str] | None) -> str | None:
    if not headers:
        return None
    value = headers.get("authorization")
    if value is None:
        return None
    scheme, _, credentials = value.strip().partition(" ")
    if scheme.lower() != "bearer" or not credentials.strip():
        return None
    return value


def bearer_actor(
    app: FastAPI,
    headers: Mapping[str, str] | None,
    *,
    client: tuple[str, int] | None,
    scheme: str,
    query_string: bytes = b"",
) -> Actor:
    """The agent behind ``headers["authorization"]``; raises ``AppError`` (``401``/``429``/``503``).

    Synchronous (database reads); call it from a worker thread. ``query_string`` is passed so a
    token in the URL is rejected exactly as on REST (``422 token_in_query``).
    """
    value = _bearer_value(headers)
    if value is None:
        raise missing_bearer()
    scope: dict[str, Any] = {
        "type": "http",
        "method": "POST",
        "path": "/mcp",
        "raw_path": b"/mcp",
        "root_path": "",
        "scheme": scheme,
        "query_string": query_string,
        "headers": [(b"authorization", value.encode("latin-1"))],
        "client": client,
        "server": None,
        "app": app,
        "state": {},
    }
    actor = get_actor_resolver(app).resolve(Request(scope))
    if actor is None or actor.auth_method != "bearer":
        raise missing_bearer()
    return actor


def require_scopes(actor: Actor, *scopes: str) -> None:
    """``403 INSUFFICIENT_SCOPE`` (same body as REST) unless ``actor`` holds every scope."""
    check_scopes(actor, scopes)
