"""Setup, auth and agent-token shapes (api-contract §8.3, §8.4, §8.10).

Model names follow the frontend's stand-in types (``SetupStatus``, ``SetupRequest``,
``LoginRequest``, ``User``, ``AuthResponse``, ``Me``) so the generated client is a drop-in.
"""

from __future__ import annotations

from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field

from slipcase.domain.agent_tokens import TokenStatus
from slipcase.schemas.common import ActorRef, DryRunFields, Page, WarningModel, WriteModel

__all__ = [
    "AgentInfo",
    "AgentSponsorRef",
    "AgentTokenCreate",
    "AgentTokenCreateResponse",
    "AgentTokenPage",
    "AgentTokenRevoke",
    "AgentTokenRevokeResponse",
    "AgentTokenView",
    "AuthNotice",
    "AuthResponse",
    "LoginRequest",
    "Me",
    "PersonGrantIn",
    "ProfileAccess",
    "SessionExpiry",
    "SetupBookLookups",
    "SetupRequest",
    "SetupResponse",
    "SetupStatus",
    "User",
]

Role = Literal["admin", "editor", "viewer"]
PermissionLiteral = Literal["view", "edit"]
TokenStatusLiteral = TokenStatus


# --------------------------------------------------------------------------- setup / login


class SetupStatus(BaseModel):
    setup_required: bool


class SetupRequest(WriteModel):
    setup_code: str = Field(max_length=64, description="The XXXX-XXXX-XXXX code from the log.")
    username: str = Field(
        max_length=64, description="Stored lowercase; ^[a-z0-9][a-z0-9._-]{2,31}$."
    )
    password: str = Field(max_length=1024, description="12-256 characters; not the username.")
    display_name: str = Field(max_length=200)
    base_url: str | None = Field(
        default=None,
        max_length=500,
        description="Optional http(s) origin; ignored when the BASE_URL env var is set.",
    )
    confirm_origin_change: bool = Field(
        default=False,
        description="Required when base_url's origin differs from the request's origin.",
    )
    timezone: str | None = Field(
        default=None,
        max_length=64,
        description="IANA time zone name (the browser's, e.g. Europe/Berlin), stored as the "
        "timezone setting. Ignored when the TZ env var is set; an unknown name is 422 "
        "invalid_timezone. Absent, null or empty: nothing is stored.",
    )
    enable_book_lookups: bool = Field(
        default=False,
        strict=True,
        description="Switch on the Open Library provider (providers.openlibrary.enabled, as "
        "Settings does). Ignored when PROVIDERS_ENABLED is set; see book_lookups in the "
        "response.",
    )


class LoginRequest(WriteModel):
    username: str = Field(max_length=256)
    password: str = Field(max_length=1024)


class User(BaseModel):
    id: str
    username: str
    display_name: str
    role: Role
    can_review: bool
    person_id: str | None


class SessionExpiry(BaseModel):
    idle_expires_at: str
    absolute_expires_at: str


class AuthNotice(BaseModel):
    code: Literal["BASE_URL_DERIVED"]
    base_url: str


class AuthResponse(BaseModel):
    """Body of ``POST /setup`` (201) and ``POST /auth/login`` (200)."""

    user: User
    csrf_token: str = Field(description="Send as X-CSRF-Token on unsafe cookie requests.")
    session: SessionExpiry
    notice: AuthNotice | None = Field(
        default=None, description="Set once when this request stored the base URL."
    )


class SetupBookLookups(BaseModel):
    """What setup did about Open Library book lookups (``enable_book_lookups``)."""

    requested: bool = Field(description="The request's enable_book_lookups.")
    enabled: bool = Field(
        description="Open Library is switched on after setup (PROVIDERS_ENABLED when set, else "
        "the stored setting)."
    )
    read_only: bool = Field(
        description="PROVIDERS_ENABLED is set: it decides, and the request was not applied."
    )
    offline: bool = Field(
        description="PROVIDERS_OFFLINE is on: no lookup leaves the server until it is lifted."
    )


class SetupResponse(AuthResponse):
    """``POST /setup`` (201): the login body plus ``book_lookups`` and the mutation
    ``warnings`` array."""

    book_lookups: SetupBookLookups
    warnings: list[WarningModel] = Field(default_factory=list)


class ProfileAccess(BaseModel):
    person_id: str
    display_name: str
    permission: PermissionLiteral


class AgentSponsorRef(BaseModel):
    id: str
    username: str


class AgentInfo(BaseModel):
    name: str
    sponsor: AgentSponsorRef
    expires_at: str | None
    default_person_id: str | None


class Me(BaseModel):
    """``GET /auth/me``: ``user`` + ``csrf_token`` for a session, ``agent`` for a bearer token."""

    actor: ActorRef
    user: User | None = None
    agent: AgentInfo | None = None
    csrf_token: str | None = None
    effective_scopes: list[str]
    profiles: list[ProfileAccess]


# --------------------------------------------------------------------------- agent tokens


class PersonGrantIn(WriteModel):
    person_id: str = Field(max_length=64)
    permission: PermissionLiteral


class AgentTokenCreate(WriteModel):
    name: str = Field(min_length=1, max_length=64, description="^[a-z0-9][a-z0-9_-]{0,39}$")
    description: str | None = Field(default=None, max_length=500)
    sponsor_user_id: str = Field(max_length=64)
    scopes: list[str] = Field(max_length=16)
    person_grants: list[PersonGrantIn] = Field(default_factory=list, max_length=500)
    default_person_id: str | None = Field(default=None, max_length=64)
    expires_at: AwareDatetime | None = None


class AgentTokenRevoke(WriteModel):
    reason: str | None = Field(default=None, max_length=200)


class TokenSponsor(BaseModel):
    id: str
    username: str
    is_active: bool


class TokenPersonGrant(BaseModel):
    person_id: str
    display_name: str
    permission: PermissionLiteral


class AgentTokenView(BaseModel):
    id: str
    name: str
    description: str | None
    public_id: str
    status: TokenStatusLiteral
    sponsor: TokenSponsor
    scopes: list[str]
    effective_scopes: list[str] = Field(
        description="Token scopes ∩ sponsor capabilities now; empty unless ACTIVE."
    )
    person_grants: list[TokenPersonGrant]
    default_person_id: str | None
    expires_at: str | None
    last_used_at: str | None
    created_at: str
    created_by: str
    revoked_at: str | None


class AgentTokenCreateResponse(DryRunFields):
    token: str | None = Field(description="Shown once; null on a dry run.")
    agent_token: AgentTokenView
    warnings: list[WarningModel] = Field(default_factory=list)


class AgentTokenRevokeResponse(AgentTokenView, DryRunFields):
    warnings: list[WarningModel] = Field(default_factory=list)


class AgentTokenPage(Page):
    items: list[AgentTokenView]
