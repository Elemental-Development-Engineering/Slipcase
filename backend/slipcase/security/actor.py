"""Actor model and authorization seam (security.md §2-3, brief D21, D24, D25).

The authentication work package plugs in by registering an :class:`ActorResolver` on the app::

    from slipcase.security.actor import set_actor_resolver
    set_actor_resolver(app, SessionAndBearerResolver(...))

A resolver turns the request's credentials into an :class:`Actor` (or ``None`` when there are
none) and raises ``AppError(401, UNAUTHENTICATED, details={"reason": ...})`` for bad ones. Routes
depend on :func:`current_actor` or ``require_scope(...)``; they never parse credentials.

Effective permissions are always recomputed by the resolver per request:

* human: capabilities of the role (``ROLE_CAPABILITIES``; ``can_review`` adds
  ``proposals:approve`` for editors), profile access from ``user_person_access`` (admins edit
  every profile implicitly);
* agent: token scopes ∩ sponsor capabilities; token grants ∩ sponsor access.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Literal, Protocol

from fastapi import FastAPI, Request
from joinery.auth.actor import resolve_agent_actor
from joinery.contracts.actor import ActorKind

from slipcase.errors import AppError, ErrorCode
from slipcase.log import actor_label_var

__all__ = [
    "ALL_SCOPES",
    "NOT_GRANTABLE_SCOPES",
    "ROLE_CAPABILITIES",
    "Actor",
    "ActorKind",
    "ActorResolver",
    "NullActorResolver",
    "Permission",
    "Role",
    "Scope",
    "StaticActorResolver",
    "agent_effective_access",
    "agent_effective_scopes",
    "current_actor",
    "get_actor_resolver",
    "optional_actor",
    "require_scope",
    "role_capabilities",
    "set_actor_resolver",
]


class Role(StrEnum):
    ADMIN = "admin"
    EDITOR = "editor"
    VIEWER = "viewer"


class Scope(StrEnum):
    CATALOG_READ = "catalog:read"
    CATALOG_WRITE = "catalog:write"
    ACTIVITY_READ = "activity:read"
    ACTIVITY_WRITE = "activity:write"
    IMAGES_WRITE = "images:write"
    PROPOSALS_WRITE = "proposals:write"
    PROPOSALS_APPROVE = "proposals:approve"
    ADMIN = "admin"


Permission = Literal["view", "edit"]

ALL_SCOPES: frozenset[str] = frozenset(s.value for s in Scope)
#: Never grantable to agent tokens in the MVP (ADR-0006, security.md §3).
NOT_GRANTABLE_SCOPES: frozenset[str] = frozenset({Scope.ADMIN.value, Scope.PROPOSALS_APPROVE.value})

_VIEWER = frozenset({Scope.CATALOG_READ, Scope.ACTIVITY_READ, Scope.ACTIVITY_WRITE})
_EDITOR = _VIEWER | {Scope.CATALOG_WRITE, Scope.IMAGES_WRITE, Scope.PROPOSALS_WRITE}

#: Role capability sets (D21). ``can_review`` adds ``proposals:approve`` to an editor.
ROLE_CAPABILITIES: Mapping[Role, frozenset[str]] = MappingProxyType(
    {
        Role.VIEWER: frozenset(str(s) for s in _VIEWER),
        Role.EDITOR: frozenset(str(s) for s in _EDITOR),
        Role.ADMIN: ALL_SCOPES,
    }
)


def role_capabilities(role: Role | str, can_review: bool = False) -> frozenset[str]:
    caps = ROLE_CAPABILITIES[Role(role)]
    if can_review and Role(role) is Role.EDITOR:
        caps = caps | {Scope.PROPOSALS_APPROVE.value}
    return caps


def agent_effective_scopes(
    token_scopes: Iterable[str],
    sponsor_role: Role | str,
    sponsor_can_review: bool = False,
    *,
    token_id: str,
    sponsor_id: str,
) -> frozenset[str]:
    """Resolve only active tokens, both for display and for request/job execution."""
    role = Role(sponsor_role)
    # A Slipcase token doubles as the agent identity. Review is never delegable.
    return resolve_agent_actor(
        agent_id=token_id,
        credential_id=token_id,
        sponsor_id=sponsor_id,
        agent_disabled=False,
        sponsor_disabled=False,
        sponsor_role=role.value,
        role_scopes={role.value: role_capabilities(role, sponsor_can_review)},
        agent_scopes=frozenset(token_scopes) - NOT_GRANTABLE_SCOPES,
    ).scopes


def agent_effective_access(
    token_grants: Mapping[str, Permission],
    sponsor_access: Mapping[str, Permission],
    *,
    sponsor_is_admin: bool,
) -> dict[str, Permission]:
    """Token grants ∩ sponsor profile access (``edit`` ⊇ ``view``)."""
    out: dict[str, Permission] = {}
    for person_id, permission in token_grants.items():
        sponsor = "edit" if sponsor_is_admin else sponsor_access.get(person_id)
        if sponsor is None:
            continue
        out[person_id] = "edit" if (permission == "edit" and sponsor == "edit") else "view"
    return out


@dataclass(frozen=True, slots=True)
class Actor:
    """The authenticated caller with its effective permissions for this request."""

    kind: ActorKind
    id: str
    label: str
    scopes: frozenset[str]
    #: The human user: the user itself, or the sponsor of an agent token. None for system actors.
    user_id: str | None = None
    username: str | None = None
    role: Role | None = None
    can_review: bool = False
    sponsor_user_id: str | None = None
    person_access: Mapping[str, Permission] = field(default_factory=dict)
    all_profiles: Permission | None = None
    default_person_id: str | None = None
    auth_method: Literal["session", "bearer", "internal"] = "internal"
    extra: Mapping[str, Any] = field(default_factory=dict)

    # ------------------------------------------------------------------ constructors

    @classmethod
    def for_user(
        cls,
        *,
        user_id: str,
        username: str,
        role: Role | str,
        can_review: bool = False,
        person_access: Mapping[str, Permission] | None = None,
        auth_method: Literal["session", "bearer", "internal"] = "session",
        extra: Mapping[str, Any] | None = None,
    ) -> Actor:
        r = Role(role)
        return cls(
            kind=ActorKind.USER,
            id=user_id,
            label=f"user:{username}",
            scopes=role_capabilities(r, can_review),
            user_id=user_id,
            username=username,
            role=r,
            can_review=can_review and r is Role.EDITOR,
            person_access=dict(person_access or {}),
            all_profiles="edit" if r is Role.ADMIN else None,
            auth_method=auth_method,
            extra=dict(extra or {}),
        )

    @classmethod
    def for_agent(
        cls,
        *,
        token_id: str,
        name: str,
        token_scopes: Iterable[str],
        sponsor_user_id: str,
        sponsor_username: str,
        sponsor_role: Role | str,
        sponsor_can_review: bool = False,
        token_grants: Mapping[str, Permission] | None = None,
        sponsor_access: Mapping[str, Permission] | None = None,
        default_person_id: str | None = None,
        extra: Mapping[str, Any] | None = None,
    ) -> Actor:
        r = Role(sponsor_role)
        return cls(
            kind=ActorKind.AGENT,
            id=token_id,
            label=f"agent:{name}",
            scopes=agent_effective_scopes(
                token_scopes, r, sponsor_can_review, token_id=token_id, sponsor_id=sponsor_user_id
            ),
            user_id=sponsor_user_id,
            username=sponsor_username,
            role=r,
            can_review=False,
            sponsor_user_id=sponsor_user_id,
            person_access=agent_effective_access(
                token_grants or {}, sponsor_access or {}, sponsor_is_admin=r is Role.ADMIN
            ),
            default_person_id=default_person_id,
            auth_method="bearer",
            extra=dict(extra or {}),
        )

    @classmethod
    def system(cls, job_type: str, *, scopes: Iterable[str] = ALL_SCOPES) -> Actor:
        """A system actor, e.g. ``system:admin-cli`` for the host operator's ``slipcase-admin``."""
        return cls(
            kind=ActorKind.SYSTEM,
            id=job_type,
            label=f"system:{job_type}",
            scopes=frozenset(scopes),
            all_profiles="edit" if Scope.ADMIN.value in set(scopes) else None,
        )

    # ------------------------------------------------------------------ checks

    def has_scope(self, scope: Scope | str) -> bool:
        return str(scope) in self.scopes

    def profile_permission(self, person_id: str) -> Permission | None:
        if self.all_profiles is not None:
            return self.all_profiles
        return self.person_access.get(person_id)

    def can_view_person(self, person_id: str) -> bool:
        return self.profile_permission(person_id) in ("view", "edit")

    def can_edit_person(self, person_id: str) -> bool:
        return self.profile_permission(person_id) == "edit"

    def ref(self) -> dict[str, str]:
        """``ActorRef`` (api-contract §8.1)."""
        return {"kind": self.kind.value, "id": self.id, "label": self.label}


# --------------------------------------------------------------------------- resolution seam


class ActorResolver(Protocol):
    """Pluggable credential → :class:`Actor` resolution (implemented by the auth package).

    Called at most once per request (the result is cached on ``request.state.actor``). Runs in a
    worker thread, so it may use the synchronous database API.
    """

    def resolve(self, request: Request) -> Actor | None: ...


class NullActorResolver:
    """Default until authentication is installed: every request is anonymous."""

    def resolve(self, request: Request) -> Actor | None:
        return None


class StaticActorResolver:
    """Always returns the same actor. For tests and the OpenAPI snapshot."""

    def __init__(self, actor: Actor | None) -> None:
        self.actor = actor

    def resolve(self, request: Request) -> Actor | None:
        return self.actor


def set_actor_resolver(app: FastAPI, resolver: ActorResolver) -> None:
    app.state.actor_resolver = resolver


def get_actor_resolver(app: Any) -> ActorResolver:
    resolver: ActorResolver | None = getattr(app.state, "actor_resolver", None)
    return resolver if resolver is not None else NullActorResolver()


_UNSET = object()


def optional_actor(request: Request) -> Actor | None:
    """FastAPI dependency: the resolved actor or ``None`` (credential errors still raise 401)."""
    cached: object = getattr(request.state, "actor", _UNSET)
    if cached is None or isinstance(cached, Actor):
        return cached
    actor = get_actor_resolver(request.app).resolve(request)
    request.state.actor = actor
    if actor is not None:
        request.state.actor_label = actor.label
        actor_label_var.set(actor.label)
    return actor


def current_actor(request: Request) -> Actor:
    """FastAPI dependency: the authenticated actor, else ``401 UNAUTHENTICATED`` (``missing``)."""
    actor = optional_actor(request)
    if actor is None:
        headers = {"WWW-Authenticate": "Bearer"} if _wants_bearer(request) else {}
        raise AppError(
            401,
            ErrorCode.UNAUTHENTICATED,
            "Authentication is required.",
            details={"reason": "missing"},
            hint="Log in, or send Authorization: Bearer <token>.",
            headers=headers,
        )
    return actor


def _wants_bearer(request: Request) -> bool:
    return "cookie" not in request.headers or request.headers.get("authorization") is not None


def insufficient_scope(actor: Actor, required: str) -> AppError:
    return AppError(
        403,
        ErrorCode.INSUFFICIENT_SCOPE,
        f"This action requires the {required} capability.",
        details={"required_scope": required, "effective_scopes": sorted(actor.scopes)},
        hint="Ask an administrator for the required scope; there is no fallback identity.",
    )


def check_scopes(actor: Actor, scopes: Iterable[Scope | str]) -> None:
    for scope in scopes:
        if not actor.has_scope(scope):
            raise insufficient_scope(actor, str(scope))


def require_scope(*scopes: Scope | str) -> Callable[[Request], Actor]:
    """Dependency factory: the actor must hold every listed effective capability."""
    required = tuple(str(s) for s in scopes)

    def dependency(request: Request) -> Actor:
        actor = current_actor(request)
        check_scopes(actor, required)
        return actor

    dependency.__name__ = "require_scope_" + "_".join(s.replace(":", "_") for s in required)
    return dependency
