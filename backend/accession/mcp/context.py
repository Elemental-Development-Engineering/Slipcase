"""Per-call context shared by the MCP tools and resources (ADR-0009 §4).

:func:`begin` re-resolves the agent from the call's own ``Authorization`` header on every tool
call and resource read; nothing about the caller is cached between calls.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI
from mcp.server.mcpserver import Context

from accession.api.errors import request_id_from_scope
from accession.config import Settings
from accession.db.readiness import Readiness
from accession.db.session import Database
from accession.mcp.auth import bearer_actor
from accession.security.actor import Actor

__all__ = ["Call", "begin", "http_scope", "request_id"]


@dataclass(frozen=True, slots=True)
class Call:
    """What one tool/resource call needs: the app, the agent and the HTTP request id."""

    app: FastAPI
    actor: Actor
    request_id: str | None

    @property
    def settings(self) -> Settings:
        settings: Settings = self.app.state.settings
        return settings

    def read(self) -> Any:
        readiness: Readiness = self.app.state.readiness
        readiness.require_schema()
        db: Database = self.app.state.db
        return db.read()


def http_scope(ctx: Context[Any, Any] | None) -> dict[str, Any]:
    if ctx is None:
        return {}
    request = ctx.request_context.request
    scope = getattr(request, "scope", None)
    return scope if isinstance(scope, dict) else {}


def request_id(ctx: Context[Any, Any] | None) -> str | None:
    return request_id_from_scope(http_scope(ctx))


def begin(app: FastAPI, ctx: Context[Any, Any]) -> Call:
    """Re-resolve the agent from this call's ``Authorization`` header (raises ``AppError``)."""
    scope = http_scope(ctx)
    client = scope.get("client")
    actor = bearer_actor(
        app,
        ctx.headers,
        client=(str(client[0]), int(client[1])) if client else None,
        scheme=str(scope.get("scheme", "http")),
    )
    return Call(app, actor, request_id_from_scope(scope))
