"""M6-07 agent-token administration shapes (api-contract §8.10 "M6 additions").

Edit (``PATCH``), rotate, connection snippets and the per-token audit read. The M1 shapes
(:class:`~accession.schemas.auth.AgentTokenView` and friends) live in :mod:`accession.schemas.auth`.
"""

from __future__ import annotations

from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field

from accession.schemas.auth import AgentTokenView, PersonGrantIn
from accession.schemas.common import ActorRef, DryRunFields, Page, WarningModel, WriteModel

__all__ = [
    "AgentTokenAuditEvent",
    "AgentTokenAuditPage",
    "AgentTokenAuditQuery",
    "AgentTokenPatch",
    "AgentTokenRotateResponse",
    "AgentTokenSnippets",
    "AgentTokenUpdateResponse",
    "ConnectionSnippet",
    "SnippetKind",
]


class AgentTokenPatch(WriteModel):
    """Only the fields sent change. The sponsor is fixed: issue a new token for another sponsor."""

    name: str | None = Field(
        default=None, min_length=1, max_length=64, description="^[a-z0-9][a-z0-9_-]{0,39}$"
    )
    description: str | None = Field(default=None, max_length=500)
    scopes: list[str] | None = Field(
        default=None, max_length=16, description="Replaces the scope set; never admin."
    )
    person_grants: list[PersonGrantIn] | None = Field(
        default=None, max_length=500, description="Replaces the grant set; within the sponsor's."
    )
    default_person_id: str | None = Field(
        default=None, max_length=64, description="One of the (resulting) grants, or null."
    )
    expires_at: AwareDatetime | None = None


class AgentTokenUpdateResponse(AgentTokenView, DryRunFields):
    warnings: list[WarningModel] = Field(default_factory=list)


class AgentTokenRotateResponse(DryRunFields):
    token: str | None = Field(description="The new secret, shown once; null on a dry run.")
    agent_token: AgentTokenView
    warnings: list[WarningModel] = Field(default_factory=list)


SnippetKind = Literal[
    "hermes_http", "hermes_stdio", "mcp_json_http", "mcp_json_stdio", "accessionctl_env"
]


class ConnectionSnippet(BaseModel):
    kind: SnippetKind
    title: str
    language: Literal["yaml", "json", "dotenv"]
    #: Where the text goes, e.g. ``~/.hermes/config.yaml``.
    target: str
    text: str = Field(description="Never contains the token; it references ${ACCESSION_TOKEN}.")


class AgentTokenSnippets(BaseModel):
    token_id: str
    name: str
    base_url: str
    base_url_configured: bool = Field(
        description="False when no base URL is set and base_url is this request's origin."
    )
    mcp_url: str
    mcp_enabled: bool
    token_env_var: Literal["ACCESSION_TOKEN"]
    url_env_var: Literal["ACCESSION_URL"]
    tools: list[str] = Field(description="The MCP tool allowlist the Hermes snippets carry.")
    snippets: list[ConnectionSnippet]


class AgentTokenAuditEvent(BaseModel):
    id: str
    occurred_at: str
    relation: Literal["by_token", "about_token"] = Field(
        description="by_token: the token acted; about_token: someone changed the token."
    )
    actor: ActorRef
    sponsor_user_id: str | None
    action: str
    entity_type: str
    entity_id: str
    work_id: str | None
    person_id: str | None
    proposal_id: str | None
    request_id: str | None
    summary: str


class AgentTokenAuditPage(Page):
    items: list[AgentTokenAuditEvent]


class AgentTokenAuditQuery(BaseModel):
    """Query of ``GET /agent-tokens/{id}/audit-events`` (newest first)."""

    limit: int = Field(default=50, ge=1, le=200)
    offset: int = Field(default=0, ge=0)
