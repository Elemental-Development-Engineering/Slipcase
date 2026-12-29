"""Agent tokens: issue, list, show, revoke; M6-07 edit, rotate and the per-token audit read
(D24, ADR-0011, ADR-0006, api-contract §8.10).

Issue-time validation (security.md §4.4 item 1, INV-25), each failure a ``422`` field code:

* ``invalid_name`` / ``name_taken`` (unique among non-revoked tokens);
* ``sponsor_not_found`` / ``sponsor_inactive``;
* ``scopes_required``, ``unknown_scope``, ``scope_not_grantable`` (``admin``,
  ``proposals:approve`` — never grantable in the MVP), ``scope_exceeds_sponsor``;
* ``person_not_found``, ``duplicate_grant``, ``grant_exceeds_sponsor``;
* ``default_person_not_granted``; ``expires_at_in_past``.

The secret exists only in the create response: the row keeps ``public_id`` and SHA-256(secret),
the audit row neither. A dry run validates and returns the same body with ``token: null``.
Revoking an already revoked token changes nothing and returns the same ``200``.

An edit validates only the fields it sends, with the same codes (plus ``grants_required`` for a
null ``person_grants`` and ``sponsor_inactive`` at ``sponsor`` when scopes or grants change under
a disabled sponsor). Editing or rotating a revoked token is ``422`` ``token_revoked``. Rotation
puts a new ``public_id`` and secret on the same row, so the old secret is dead at once.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, ClassVar

from sqlalchemy import Select, and_, case, delete, func, or_, select, update
from sqlalchemy.orm import Session, aliased

from slipcase.db.models import AgentToken, AgentTokenPersonAccess, AuditEvent, Person, User
from slipcase.domain.agent_tokens import (
    REDACTED_SECRET,
    TOKEN_STATE_MACHINE,
    TokenStatus,
    evaluate_token_status,
)
from slipcase.domain.clock import format_timestamp, new_id, parse_timestamp, utc_now
from slipcase.errors import AppError, ErrorCode, FieldError, validation_failed
from slipcase.security.actor import (
    ALL_SCOPES,
    NOT_GRANTABLE_SCOPES,
    Permission,
    Role,
    Scope,
    agent_effective_scopes,
    role_capabilities,
)
from slipcase.security.tokens import generate_token
from slipcase.services.accounts import person_access
from slipcase.services.audit import AuditEntry
from slipcase.services.pipeline import Command, CommandContext, CommandResult

__all__ = [
    "NAME_PATTERN",
    "TOKEN_STATE_MACHINE",
    "CreateAgentToken",
    "RevokeAgentToken",
    "RotateAgentToken",
    "TokenGrant",
    "TokenSpec",
    "TokenStatus",
    "UpdateAgentToken",
    "evaluate_token_status",
    "get_token_view",
    "list_token_audit",
    "list_token_views",
    "ordered_scopes",
    "token_not_found",
]

NAME_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
_SCOPE_ORDER = [s.value for s in Scope]


def ordered_scopes(scopes: Iterable[str]) -> list[str]:
    """Scopes in the canonical order of :class:`Scope` (unknown values last, sorted)."""
    given = set(scopes)
    known = [s for s in _SCOPE_ORDER if s in given]
    return known + sorted(given - set(_SCOPE_ORDER))


def token_not_found(token_id: str) -> AppError:
    return AppError(
        404,
        ErrorCode.NOT_FOUND,
        "Agent token not found.",
        details={"resource_type": "agent_token", "id": token_id},
    )


# --------------------------------------------------------------------------- views

_Sponsor = aliased(User, name="sponsor")
_Creator = aliased(User, name="creator")


def _base_query() -> Select[AgentToken, User, User]:
    return (
        select(AgentToken, _Sponsor, _Creator)
        .join(_Sponsor, _Sponsor.id == AgentToken.sponsor_user_id)
        .join(_Creator, _Creator.id == AgentToken.created_by_user_id)
    )


def _grants(session: Session, token_ids: Sequence[str]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {t: [] for t in token_ids}
    if not token_ids:
        return out
    rows = session.execute(
        select(
            AgentTokenPersonAccess.token_id,
            AgentTokenPersonAccess.person_id,
            AgentTokenPersonAccess.permission,
            Person.display_name,
        )
        .join(Person, Person.id == AgentTokenPersonAccess.person_id)
        .where(AgentTokenPersonAccess.token_id.in_(token_ids))
        .order_by(Person.display_name, AgentTokenPersonAccess.person_id)
    ).all()
    for token_id, person_id, permission, display_name in rows:
        out[token_id].append(
            {"person_id": person_id, "display_name": display_name, "permission": permission}
        )
    return out


def _view(
    token: AgentToken,
    sponsor: User,
    creator: User,
    grants: list[dict[str, Any]],
    now: datetime,
) -> dict[str, Any]:
    scopes = ordered_scopes(json.loads(token.scopes))
    status = evaluate_token_status(token, sponsor, now)
    effective = (
        ordered_scopes(
            agent_effective_scopes(
                scopes,
                sponsor.role,
                bool(sponsor.can_review),
                token_id=token.id,
                sponsor_id=sponsor.id,
            )
        )
        if status is TokenStatus.ACTIVE
        else []
    )
    return {
        "id": token.id,
        "name": token.name,
        "description": token.description,
        "public_id": token.public_id,
        "status": status.value,
        "sponsor": {
            "id": sponsor.id,
            "username": sponsor.username,
            "is_active": bool(sponsor.is_active),
        },
        "scopes": scopes,
        "effective_scopes": effective,
        "person_grants": grants,
        "default_person_id": token.default_person_id,
        "expires_at": token.expires_at,
        "last_used_at": token.last_used_at,
        "created_at": token.created_at,
        "created_by": f"user:{creator.username}",
        "revoked_at": token.revoked_at,
    }


def get_token_view(
    session: Session, token_id: str, *, now: datetime | None = None
) -> dict[str, Any] | None:
    row = session.execute(_base_query().where(AgentToken.id == token_id)).one_or_none()
    if row is None:
        return None
    token, sponsor, creator = row
    return _view(token, sponsor, creator, _grants(session, [token.id])[token.id], now or utc_now())


def list_token_views(
    session: Session,
    *,
    status: TokenStatus | None,
    limit: int,
    offset: int,
    now: datetime | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """A page sorted by ``-created_at, id`` (api-contract §8.10)."""
    when = now or utc_now()
    stamp = format_timestamp(when)
    status_expr = case(
        (AgentToken.revoked_at.is_not(None), TokenStatus.REVOKED.value),
        (
            and_(
                AgentToken.expires_at.is_not(None),
                func.julianday(AgentToken.expires_at) <= func.julianday(stamp),
            ),
            TokenStatus.EXPIRED.value,
        ),
        (_Sponsor.is_active == 0, TokenStatus.SPONSOR_DISABLED.value),
        (AgentToken.secret_sha256 == REDACTED_SECRET, TokenStatus.NEEDS_ROTATION.value),
        else_=TokenStatus.ACTIVE.value,
    )
    query = _base_query()
    if status is not None:
        query = query.where(status_expr == status.value)
    total = int(session.scalar(select(func.count()).select_from(query.subquery())) or 0)
    rows = session.execute(
        query.order_by(AgentToken.created_at.desc(), AgentToken.id).limit(limit).offset(offset)
    ).all()
    grants = _grants(session, [r[0].id for r in rows])
    return [_view(t, s, c, grants[t.id], when) for t, s, c in rows], total


# --------------------------------------------------------------------------- issue


@dataclass(frozen=True, slots=True)
class TokenGrant:
    person_id: str
    permission: Permission


@dataclass(frozen=True, slots=True)
class TokenSpec:
    name: str
    sponsor_user_id: str
    scopes: Sequence[str]
    description: str | None = None
    person_grants: Sequence[TokenGrant] = field(default_factory=tuple)
    default_person_id: str | None = None
    expires_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class _SponsorInfo:
    """What validation needs to know about a token's sponsor."""

    user: User | None
    caps: frozenset[str] = frozenset()
    access: Mapping[str, Permission] = field(default_factory=dict)
    is_admin: bool = False

    @property
    def usable(self) -> bool:
        return self.user is not None and bool(self.user.is_active)


def _load_sponsor(session: Session, user_id: str) -> _SponsorInfo:
    user = session.get(User, user_id)
    if user is None or not user.is_active:
        return _SponsorInfo(user)
    return _SponsorInfo(
        user,
        caps=role_capabilities(user.role, bool(user.can_review)),
        access=person_access(session, user.id),
        is_admin=user.role == Role.ADMIN.value,
    )


def _name_errors(session: Session, name: str, *, except_id: str | None = None) -> list[FieldError]:
    if not NAME_PATTERN.fullmatch(name):
        return [
            FieldError(
                ("body", "name"),
                "invalid_name",
                "Agent names are 1-40 characters: a-z, 0-9, '_' or '-', starting with a "
                "letter or digit.",
            )
        ]
    query = select(AgentToken.id).where(AgentToken.name == name, AgentToken.revoked_at.is_(None))
    if except_id is not None:
        query = query.where(AgentToken.id != except_id)
    if session.scalar(query) is not None:
        return [
            FieldError(("body", "name"), "name_taken", "An active token already uses this name.")
        ]
    return []


def _scope_errors(scopes: Sequence[str], sponsor: _SponsorInfo) -> list[FieldError]:
    errors: list[FieldError] = []
    if not scopes:
        errors.append(
            FieldError(("body", "scopes"), "scopes_required", "Grant at least one scope.")
        )
    for i, scope in enumerate(scopes):
        loc: tuple[str | int, ...] = ("body", "scopes", i)
        if scope not in ALL_SCOPES:
            errors.append(FieldError(loc, "unknown_scope", f"Unknown scope {scope!r}."))
        elif scope in NOT_GRANTABLE_SCOPES:
            errors.append(
                FieldError(
                    loc,
                    "scope_not_grantable",
                    f"{scope} cannot be granted to agent tokens.",
                )
            )
        elif sponsor.usable and scope not in sponsor.caps:
            errors.append(
                FieldError(
                    loc,
                    "scope_exceeds_sponsor",
                    f"The sponsor does not hold {scope}, so the token cannot either.",
                )
            )
    return errors


def _grant_errors(
    session: Session, grants: Sequence[TokenGrant], sponsor: _SponsorInfo
) -> tuple[list[FieldError], set[str]]:
    """Errors for ``grants`` (each within the sponsor's access) and the person ids seen."""
    errors: list[FieldError] = []
    seen: set[str] = set()
    for i, grant in enumerate(grants):
        loc: tuple[str | int, ...] = ("body", "person_grants", i, "person_id")
        if grant.person_id in seen:
            errors.append(FieldError(loc, "duplicate_grant", "This person is listed twice."))
            continue
        seen.add(grant.person_id)
        if session.get(Person, grant.person_id) is None:
            errors.append(FieldError(loc, "person_not_found", "No such person."))
            continue
        if not sponsor.usable or sponsor.is_admin:
            continue
        held = sponsor.access.get(grant.person_id)
        if held is None or (grant.permission == "edit" and held != "edit"):
            errors.append(
                FieldError(
                    ("body", "person_grants", i),
                    "grant_exceeds_sponsor",
                    "The sponsor does not have this access to the person.",
                )
            )
    return errors, seen


def _default_errors(default_person_id: str | None, granted: set[str]) -> list[FieldError]:
    if default_person_id is None or default_person_id in granted:
        return []
    return [
        FieldError(
            ("body", "default_person_id"),
            "default_person_not_granted",
            "The default person must be one of the token's person grants.",
        )
    ]


def _expiry_errors(expires_at: datetime | None, now: datetime) -> list[FieldError]:
    if expires_at is None or expires_at > now:
        return []
    return [
        FieldError(("body", "expires_at"), "expires_at_in_past", "Expiry must be in the future.")
    ]


def _validate_spec(
    session: Session, spec: TokenSpec, created_by_user_id: str, now: datetime
) -> list[FieldError]:
    errors = _name_errors(session, spec.name)

    creator = session.get(User, created_by_user_id)
    if creator is None or not creator.is_active or creator.role != Role.ADMIN.value:
        errors.append(
            FieldError(("actor",), "creator_not_admin", "Tokens are issued by an active admin.")
        )

    sponsor = _load_sponsor(session, spec.sponsor_user_id)
    if sponsor.user is None:
        errors.append(
            FieldError(
                ("body", "sponsor_user_id"),
                "sponsor_not_found",
                "The sponsoring user does not exist.",
            )
        )
    elif not sponsor.usable:
        errors.append(
            FieldError(
                ("body", "sponsor_user_id"), "sponsor_inactive", "The sponsoring user is disabled."
            )
        )

    errors += _scope_errors(spec.scopes, sponsor)
    grant_errors, seen = _grant_errors(session, spec.person_grants, sponsor)
    errors += grant_errors
    errors += _default_errors(spec.default_person_id, seen)
    errors += _expiry_errors(spec.expires_at, now)
    return errors


class CreateAgentToken(Command):
    name: ClassVar[str] = "CreateAgentToken"
    required_scopes: ClassVar[tuple[Scope | str, ...]] = (Scope.ADMIN,)

    def __init__(self, spec: TokenSpec, *, created_by_user_id: str) -> None:
        self.spec = spec
        self.created_by_user_id = created_by_user_id

    def proposal_operation(self, pre_state: Any) -> dict[str, Any]:
        return {
            "command": self.name,
            "target_entity_type": None,
            "target_id": None,
            "expected_revision": None,
            "payload": {"name": self.spec.name, "sponsor_user_id": self.spec.sponsor_user_id},
        }

    def execute(self, ctx: CommandContext, pre_state: Any) -> CommandResult:
        session = ctx.session
        now = parse_timestamp(ctx.now)
        spec = self.spec
        errors = _validate_spec(session, spec, self.created_by_user_id, now)
        if errors:
            raise validation_failed(errors, hint="Fix the fields listed in details.errors.")
        issued = generate_token()
        while (
            session.scalar(select(AgentToken.id).where(AgentToken.public_id == issued.public_id))
            is not None
        ):
            issued = generate_token()  # pragma: no cover - 36^12 space
        token_id = new_id()
        scopes = ordered_scopes(spec.scopes)
        expires_at = format_timestamp(spec.expires_at) if spec.expires_at is not None else None
        session.add(
            AgentToken(
                id=token_id,
                public_id=issued.public_id,
                secret_sha256=issued.secret_sha256,
                name=spec.name,
                description=spec.description,
                sponsor_user_id=spec.sponsor_user_id,
                scopes=json.dumps(scopes),
                default_person_id=spec.default_person_id,
                expires_at=expires_at,
                created_by_user_id=self.created_by_user_id,
                created_at=ctx.now,
                updated_at=ctx.now,
            )
        )
        session.flush()
        for grant in spec.person_grants:
            session.add(
                AgentTokenPersonAccess(
                    token_id=token_id,
                    person_id=grant.person_id,
                    permission=grant.permission,
                    created_at=ctx.now,
                )
            )
        session.flush()
        view = get_token_view(session, token_id, now=now)
        assert view is not None
        ctx.audit(
            AuditEntry(
                action="agent_token.created",
                entity_type="agent_token",
                entity_id=token_id,
                summary=f"Agent token agent:{spec.name} issued",
                after={
                    "name": spec.name,
                    "description": spec.description,
                    "public_id": issued.public_id,
                    "sponsor_user_id": spec.sponsor_user_id,
                    "scopes": scopes,
                    "person_grants": [
                        {"person_id": g.person_id, "permission": g.permission}
                        for g in spec.person_grants
                    ],
                    "default_person_id": spec.default_person_id,
                    "expires_at": expires_at,
                },
            )
        )
        return CommandResult(
            body={"token": None if ctx.dry_run else issued.token, "agent_token": view},
            status=201,
            resource_type="agent_token",
            resource_id=token_id,
            headers={"Location": f"/api/v1/agent-tokens/{token_id}"},
        )


# --------------------------------------------------------------------------- revoke


class RevokeAgentToken(Command):
    name: ClassVar[str] = "RevokeAgentToken"
    required_scopes: ClassVar[tuple[Scope | str, ...]] = (Scope.ADMIN,)

    def __init__(self, token_id: str, *, revoked_by_user_id: str, reason: str | None) -> None:
        self.token_id = token_id
        self.revoked_by_user_id = revoked_by_user_id
        self.reason = reason

    def proposal_operation(self, pre_state: Any) -> dict[str, Any]:
        return {
            "command": self.name,
            "target_entity_type": "agent_token",
            "target_id": None,
            "expected_revision": None,
            "payload": {"token_id": self.token_id, "reason": self.reason},
        }

    def execute(self, ctx: CommandContext, pre_state: Any) -> CommandResult:
        session = ctx.session
        now = parse_timestamp(ctx.now)
        token = session.get(AgentToken, self.token_id)
        if token is None:
            raise token_not_found(self.token_id)
        if token.revoked_at is not None:
            view = get_token_view(session, self.token_id, now=now)
            assert view is not None
            return CommandResult(
                body=view, resource_type="agent_token", resource_id=token.id, mutated=False
            )
        if session.get(User, self.revoked_by_user_id) is None:
            raise validation_failed(
                [FieldError(("actor",), "revoker_not_found", "The revoking admin does not exist.")]
            )
        before = get_token_view(session, self.token_id, now=now)
        assert before is not None
        TOKEN_STATE_MACHINE.assert_transition(TokenStatus(before["status"]), TokenStatus.REVOKED)
        session.execute(
            update(AgentToken)
            .where(AgentToken.id == self.token_id)
            .values(
                revoked_at=ctx.now, revoked_by_user_id=self.revoked_by_user_id, updated_at=ctx.now
            )
        )
        session.flush()
        session.expire_all()
        view = get_token_view(session, self.token_id, now=now)
        assert view is not None
        ctx.audit(
            AuditEntry(
                action="agent_token.revoked",
                entity_type="agent_token",
                entity_id=self.token_id,
                summary=f"Agent token agent:{token.name} revoked",
                before={"status": before["status"]},
                after={"status": TokenStatus.REVOKED.value, "reason": self.reason},
            )
        )
        return CommandResult(body=view, resource_type="agent_token", resource_id=self.token_id)


# --------------------------------------------------------------------------- edit (M6-07)


def _token_revoked(token_id: str) -> AppError:
    return validation_failed(
        [FieldError(("path", "token_id"), "token_revoked", "This token has been revoked.")],
        reason="token_revoked",
        hint="A revoked token cannot be changed or rotated; issue a new one.",
    )


def _stored_grants(session: Session, token_id: str) -> list[tuple[str, str]]:
    rows = session.execute(
        select(AgentTokenPersonAccess.person_id, AgentTokenPersonAccess.permission).where(
            AgentTokenPersonAccess.token_id == token_id
        )
    ).all()
    return sorted((person_id, permission) for person_id, permission in rows)


def _null_errors(changes: Mapping[str, Any]) -> list[FieldError]:
    return [
        FieldError(("body", key), code, f"{key} cannot be null; send a value.")
        for key, code in (
            ("name", "invalid_name"),
            ("scopes", "scopes_required"),
            ("person_grants", "grants_required"),
        )
        if key in changes and changes[key] is None
    ]


class UpdateAgentToken(Command):
    """``PATCH /agent-tokens/{id}``: name, description, scopes, person grants, default person and
    expiry. Only the fields sent are validated, against the sponsor's capabilities and access
    *now*; an unchanged grant the sponsor has since lost is narrowed per request, not refused."""

    name: ClassVar[str] = "UpdateAgentToken"
    required_scopes: ClassVar[tuple[Scope | str, ...]] = (Scope.ADMIN,)

    def __init__(self, token_id: str, changes: Mapping[str, Any], *, if_match: str | None) -> None:
        self.token_id = token_id
        self.changes = dict(changes)
        self.if_match = if_match

    def check_precondition(self, ctx: CommandContext, pre_state: Any) -> None:
        if self.if_match is not None:
            raise validation_failed(
                [
                    FieldError(
                        ("header", "If-Match"),
                        "precondition_not_supported",
                        "Agent tokens have no revision; send the change without If-Match.",
                    )
                ]
            )

    def proposal_operation(self, pre_state: Any) -> dict[str, Any]:
        return {
            "command": self.name,
            "target_entity_type": "agent_token",
            "target_id": self.token_id,
            "expected_revision": None,
            "payload": {"fields": sorted(self.changes)},
        }

    def _validate(
        self, session: Session, token: AgentToken, now: datetime
    ) -> tuple[list[str] | None, list[TokenGrant] | None]:
        changes = self.changes
        errors = _null_errors(changes)
        if changes.get("name") is not None:
            errors += _name_errors(session, changes["name"], except_id=token.id)
        sponsor = _load_sponsor(session, token.sponsor_user_id)
        if ("scopes" in changes or "person_grants" in changes) and not sponsor.usable:
            errors.append(
                FieldError(
                    ("sponsor",),
                    "sponsor_inactive",
                    "The sponsoring user is disabled, so scopes and grants cannot change.",
                )
            )
        scopes: list[str] | None = None
        if changes.get("scopes") is not None:
            scopes = list(dict.fromkeys(changes["scopes"]))
            errors += _scope_errors(scopes, sponsor)
        grants: list[TokenGrant] | None = None
        granted = {person_id for person_id, _ in _stored_grants(session, token.id)}
        if changes.get("person_grants") is not None:
            grants = [TokenGrant(g["person_id"], g["permission"]) for g in changes["person_grants"]]
            grant_errors, granted = _grant_errors(session, grants, sponsor)
            errors += grant_errors
        if "default_person_id" in changes or grants is not None:
            default = changes.get("default_person_id", token.default_person_id)
            errors += _default_errors(default, granted)
        if changes.get("expires_at") is not None:
            errors += _expiry_errors(changes["expires_at"], now)
        if errors:
            raise validation_failed(errors, hint="Fix the fields listed in details.errors.")
        return scopes, grants

    def execute(self, ctx: CommandContext, pre_state: Any) -> CommandResult:
        session = ctx.session
        now = parse_timestamp(ctx.now)
        token = session.get(AgentToken, self.token_id)
        if token is None:
            raise token_not_found(self.token_id)
        if token.revoked_at is not None:
            raise _token_revoked(self.token_id)
        changes = self.changes
        if not changes:
            raise validation_failed(
                [FieldError(("body",), "nothing_to_do", "The request changes nothing.")]
            )
        scopes, grants = self._validate(session, token, now)

        before: dict[str, Any] = {
            "name": token.name,
            "description": token.description,
            "scopes": ordered_scopes(json.loads(token.scopes)),
            "person_grants": _stored_grants(session, token.id),
            "default_person_id": token.default_person_id,
            "expires_at": token.expires_at,
        }
        after = dict(before)
        for key in ("name", "description", "default_person_id"):
            if key in changes:
                after[key] = changes[key]
        if scopes is not None:
            after["scopes"] = ordered_scopes(scopes)
        if grants is not None:
            after["person_grants"] = sorted((g.person_id, g.permission) for g in grants)
        if "expires_at" in changes:
            expires = changes["expires_at"]
            after["expires_at"] = format_timestamp(expires) if expires is not None else None
        if before["expires_at"] != after["expires_at"] and token.expires_at is not None:
            sponsor = session.get(User, token.sponsor_user_id)
            assert sponsor is not None
            if evaluate_token_status(token, sponsor, now) is TokenStatus.EXPIRED:
                raise validation_failed(
                    [
                        FieldError(
                            ("body", "expires_at"),
                            "token_expired",
                            "An expired token cannot be reactivated; issue a new token.",
                        )
                    ]
                )
        changed = [k for k in before if before[k] != after[k]]
        if not changed:
            view = get_token_view(session, token.id, now=now)
            assert view is not None
            return CommandResult(
                body=view, resource_type="agent_token", resource_id=token.id, mutated=False
            )

        session.execute(
            update(AgentToken)
            .where(AgentToken.id == token.id)
            .values(
                name=after["name"],
                description=after["description"],
                scopes=json.dumps(after["scopes"]),
                default_person_id=after["default_person_id"],
                expires_at=after["expires_at"],
                updated_at=ctx.now,
            )
        )
        if "person_grants" in changed:
            session.execute(
                delete(AgentTokenPersonAccess).where(AgentTokenPersonAccess.token_id == token.id)
            )
            for person_id, permission in after["person_grants"]:
                session.add(
                    AgentTokenPersonAccess(
                        token_id=token.id,
                        person_id=person_id,
                        permission=permission,
                        created_at=ctx.now,
                    )
                )
        session.flush()
        session.expire_all()
        view = get_token_view(session, self.token_id, now=now)
        assert view is not None

        def shown(values: dict[str, Any]) -> dict[str, Any]:
            out = {k: values[k] for k in changed}
            if "person_grants" in out:
                out["person_grants"] = [
                    {"person_id": p, "permission": perm} for p, perm in out["person_grants"]
                ]
            return out

        ctx.audit(
            AuditEntry(
                action="agent_token.updated",
                entity_type="agent_token",
                entity_id=self.token_id,
                summary=f"Agent token agent:{after['name']} changed: {', '.join(changed)}",
                before=shown(before),
                after=shown(after),
            )
        )
        return CommandResult(body=view, resource_type="agent_token", resource_id=self.token_id)


# --------------------------------------------------------------------------- rotate (M6-07)


class RotateAgentToken(Command):
    """``POST /agent-tokens/{id}/rotate``: a new ``public_id`` and secret on the same row
    (ADR-0011 §5). The old token fails on its next request (its ``public_id`` no longer exists,
    ``401 invalid``); ``last_used_at`` restarts at null so the page shows when the new secret
    is first used."""

    name: ClassVar[str] = "RotateAgentToken"
    required_scopes: ClassVar[tuple[Scope | str, ...]] = (Scope.ADMIN,)

    def __init__(self, token_id: str) -> None:
        self.token_id = token_id

    def proposal_operation(self, pre_state: Any) -> dict[str, Any]:
        return {
            "command": self.name,
            "target_entity_type": "agent_token",
            "target_id": self.token_id,
            "expected_revision": None,
            "payload": {},
        }

    def execute(self, ctx: CommandContext, pre_state: Any) -> CommandResult:
        session = ctx.session
        now = parse_timestamp(ctx.now)
        token = session.get(AgentToken, self.token_id)
        if token is None:
            raise token_not_found(self.token_id)
        if token.revoked_at is not None:
            raise _token_revoked(self.token_id)
        sponsor = session.get(User, token.sponsor_user_id)
        assert sponsor is not None
        old_status = evaluate_token_status(token, sponsor, now)
        if old_status is TokenStatus.NEEDS_ROTATION:
            TOKEN_STATE_MACHINE.assert_transition(old_status, TokenStatus.ACTIVE)
        old_public_id = token.public_id
        issued = generate_token()
        while (
            session.scalar(select(AgentToken.id).where(AgentToken.public_id == issued.public_id))
            is not None
        ):
            issued = generate_token()  # pragma: no cover - 36^12 space
        session.execute(
            update(AgentToken)
            .where(AgentToken.id == self.token_id)
            .values(
                public_id=issued.public_id,
                secret_sha256=issued.secret_sha256,
                last_used_at=None,
                rotated_at=ctx.now,
                updated_at=ctx.now,
            )
        )
        session.flush()
        session.expire_all()
        view = get_token_view(session, self.token_id, now=now)
        assert view is not None
        ctx.audit(
            AuditEntry(
                action="agent_token.rotated",
                entity_type="agent_token",
                entity_id=self.token_id,
                summary=f"Agent token agent:{view['name']} rotated",
                before={"public_id": old_public_id},
                after={"public_id": issued.public_id},
            )
        )
        return CommandResult(
            body={"token": None if ctx.dry_run else issued.token, "agent_token": view},
            resource_type="agent_token",
            resource_id=self.token_id,
        )


# --------------------------------------------------------------------------- audit (M6-07)


def list_token_audit(
    session: Session, token_id: str, *, limit: int, offset: int
) -> tuple[list[dict[str, Any]], int]:
    """Audit events by the token (``actor_id``) or about it (``entity_id``), newest first."""
    by_token = and_(AuditEvent.actor_kind == "agent", AuditEvent.actor_id == token_id)
    about_token = and_(AuditEvent.entity_type == "agent_token", AuditEvent.entity_id == token_id)
    where = or_(by_token, about_token)
    total = int(session.scalar(select(func.count()).select_from(AuditEvent).where(where)) or 0)
    rows = session.scalars(
        select(AuditEvent).where(where).order_by(AuditEvent.seq.desc()).limit(limit).offset(offset)
    ).all()
    return [
        {
            "id": e.id,
            "occurred_at": e.occurred_at,
            "relation": (
                "by_token" if e.actor_kind == "agent" and e.actor_id == token_id else "about_token"
            ),
            "actor": {"kind": e.actor_kind, "id": e.actor_id, "label": e.actor_label},
            "sponsor_user_id": e.sponsor_user_id,
            "action": e.action,
            "entity_type": e.entity_type,
            "entity_id": e.entity_id,
            "work_id": e.work_id,
            "person_id": e.person_id,
            "proposal_id": e.proposal_id,
            "request_id": e.request_id,
            "summary": e.summary,
        }
        for e in rows
    ], total
