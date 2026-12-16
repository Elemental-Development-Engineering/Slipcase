"""Per-call context shared by the MCP tools and resources (ADR-0009 §4).

The mount authenticates each HTTP request. Tools and resources reuse that request's actor.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI
from mcp.server.mcpserver import Context
from sqlalchemy.orm import Session
from starlette.datastructures import Headers

from slipcase.api.errors import request_id_from_scope
from slipcase.config import Settings, effective_base_url
from slipcase.db.readiness import Readiness
from slipcase.db.session import Database
from slipcase.mcp.auth import bearer_actor
from slipcase.mcp.results import absolutize_ui_urls
from slipcase.security.actor import Actor
from slipcase.security.host_origin import StoredHosts, build_policy
from slipcase.security.origins import Origin, is_allowlist_loopback, parse_host_header
from slipcase.services.accounts import users_exist
from slipcase.services.app_settings import stored_allowed_hosts, stored_base_url

__all__ = ["Call", "begin", "http_scope", "request_id", "validated_request_base_url"]


def validated_request_base_url(
    scope: Mapping[str, Any], settings: Settings, session: Session
) -> str | None:
    """Derive a trustworthy fallback origin from an HTTP request when no ``base_url`` is set.

    Unlike ``HostPolicy.host_allowed`` (which accepts any private IP literal for incoming
    request filtering), link generation requires an explicitly trusted destination:
    loopback (for local same-host callers) or an operator-configured host in
    ``ALLOWED_HOSTS`` / ``Settings → Other addresses`` (``policy.hosts``). Unconfigured
    private IPs and arbitrary ports return ``None`` so links stay safely root-relative.
    """
    stored_base = stored_base_url(session)
    if effective_base_url(settings, stored_base) is not None:
        return None
    raw_headers = scope.get("headers")
    if not raw_headers:
        return None
    raw_host = Headers(scope=dict(scope)).get("host")
    parsed_host = parse_host_header(raw_host)
    if parsed_host is None or parsed_host.port == 0:
        return None
    stored = StoredHosts(stored_base, stored_allowed_hosts(session), users_exist(session))
    policy = build_policy(settings, stored)
    if not policy.configured:
        return None
    if not (is_allowlist_loopback(parsed_host.host) or parsed_host.host in policy.hosts):
        return None
    raw_scheme = str(scope.get("scheme", "")).lower()
    if raw_scheme not in ("http", "https"):
        return None
    state = scope.get("state")
    if isinstance(state, Mapping) and state.get("request_https") is True:
        scheme = "https"
    else:
        scheme = raw_scheme
    port = parsed_host.port if parsed_host.port is not None else (443 if scheme == "https" else 80)
    return Origin(scheme, parsed_host.host, port).serialize()


@dataclass(frozen=True, slots=True)
class Call:
    """What one tool/resource call needs: the app, the agent, request id and HTTP scope."""

    app: FastAPI
    actor: Actor
    request_id: str | None
    scope: Mapping[str, Any] = field(default_factory=dict)

    @property
    def settings(self) -> Settings:
        settings: Settings = self.app.state.settings
        return settings

    def read(self) -> Any:
        readiness: Readiness = self.app.state.readiness
        readiness.require_schema()
        db: Database = self.app.state.db
        return db.read()

    def fallback_base_url(self) -> str | None:
        """Resolve fallback origin once (before a write) without DB reads when env is set."""
        if self.settings.base_url is not None or not self.scope.get("headers"):
            return None
        with self.read() as session:
            return validated_request_base_url(self.scope, self.settings, session)

    def absolutize_ui_urls(self, payload: Any, session: Session) -> Any:
        fallback = validated_request_base_url(self.scope, self.settings, session)
        return absolutize_ui_urls(payload, fallback)


def http_scope(ctx: Context[Any, Any] | None) -> dict[str, Any]:
    if ctx is None:
        return {}
    request = ctx.request_context.request
    scope = getattr(request, "scope", None)
    return scope if isinstance(scope, dict) else {}


def request_id(ctx: Context[Any, Any] | None) -> str | None:
    return request_id_from_scope(http_scope(ctx))


def begin(app: FastAPI, ctx: Context[Any, Any]) -> Call:
    """Use the request actor, resolving credentials here for calls outside the mount."""
    scope = http_scope(ctx)
    authenticated = scope.get("state", {}).get("mcp_actor")
    if isinstance(authenticated, Actor):
        return Call(app, authenticated, request_id_from_scope(scope), scope)
    client = scope.get("client")
    actor = bearer_actor(
        app,
        ctx.headers,
        client=(str(client[0]), int(client[1])) if client else None,
        scheme=str(scope.get("scheme", "http")),
    )
    return Call(app, actor, request_id_from_scope(scope), scope)
