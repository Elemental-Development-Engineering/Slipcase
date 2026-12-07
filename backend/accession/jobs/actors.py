"""Rebuild a job's initiating actor when the job runs (jobs never escalate, D25, plan §10.3).

The ``jobs`` row stores only the actor's kind, id and label. Effective permissions are recomputed
from the current rows, exactly as the request authenticator does (D24): a user's role and profile
grants, or an agent token's scopes ∩ its sponsor's capabilities and grants. A user who has been
disabled, or a token that has been revoked or has expired (or whose sponsor is disabled), can no
longer run anything: :class:`InactiveActor` is raised and the job fails without retry.
"""

from __future__ import annotations

import json
from typing import Final

from sqlalchemy import select
from sqlalchemy.orm import Session

from accession.db.models import AgentToken, AgentTokenPersonAccess, User
from accession.domain.clock import parse_timestamp, utc_now
from accession.security.actor import Actor, ActorKind, Permission
from accession.services.accounts import person_access

__all__ = ["InactiveActor", "resolve_job_actor"]

#: System actor ids allowed to own jobs (the operator CLI and the scheduler).
SYSTEM_ACTORS: Final = frozenset({"admin-cli", "scheduler"})


class InactiveActor(Exception):
    """The initiating actor can no longer act; ``reason`` is a stable code."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"the initiating actor can no longer act ({reason})")
        self.reason = reason

    @property
    def lapsed(self) -> bool:
        """True when a real actor lost the right to act (disabled, revoked, expired, deleted);
        False for an actor identity that never was valid (a forged or unknown system id)."""
        return self.reason != "unknown_actor"


def _user(session: Session, user_id: str) -> Actor:
    user = session.get(User, user_id)
    if user is None:
        raise InactiveActor("user_missing")
    if not user.is_active:
        raise InactiveActor("user_disabled")
    return Actor.for_user(
        user_id=user.id,
        username=user.username,
        role=user.role,
        can_review=bool(user.can_review),
        person_access=person_access(session, user.id),
        auth_method="internal",
    )


def _agent(session: Session, token_id: str) -> Actor:
    row = session.execute(
        select(AgentToken, User)
        .join(User, User.id == AgentToken.sponsor_user_id)
        .where(AgentToken.id == token_id)
    ).one_or_none()
    if row is None:
        raise InactiveActor("token_missing")
    token, sponsor = row
    if token.revoked_at is not None:
        raise InactiveActor("revoked")
    if token.expires_at is not None and parse_timestamp(token.expires_at) <= utc_now():
        raise InactiveActor("expired")
    if not sponsor.is_active:
        raise InactiveActor("sponsor_disabled")
    grants: dict[str, Permission] = {
        pid: "edit" if perm == "edit" else "view"
        for pid, perm in session.execute(
            select(AgentTokenPersonAccess.person_id, AgentTokenPersonAccess.permission).where(
                AgentTokenPersonAccess.token_id == token.id
            )
        ).all()
    }
    return Actor.for_agent(
        token_id=token.id,
        name=token.name,
        token_scopes=json.loads(token.scopes),
        sponsor_user_id=sponsor.id,
        sponsor_username=sponsor.username,
        sponsor_role=sponsor.role,
        sponsor_can_review=bool(sponsor.can_review),
        token_grants=grants,
        sponsor_access=person_access(session, sponsor.id),
        default_person_id=token.default_person_id,
    )


def resolve_job_actor(session: Session, kind: str, actor_id: str) -> Actor:
    """The actor a job runs as, with permissions recomputed now (raises :class:`InactiveActor`)."""
    if kind == ActorKind.USER.value:
        return _user(session, actor_id)
    if kind == ActorKind.AGENT.value:
        return _agent(session, actor_id)
    if kind == ActorKind.SYSTEM.value and actor_id in SYSTEM_ACTORS:
        return Actor.system(actor_id)
    raise InactiveActor("unknown_actor")
