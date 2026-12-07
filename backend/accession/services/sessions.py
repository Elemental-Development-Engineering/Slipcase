"""Server-side human sessions (``user_sessions``; brief D22, D23, security.md §4.2, §6).

* The cookie value is a fresh 32-byte random id (``secrets.token_urlsafe(32)``); only its hex
  SHA-256 is stored (``session_hash``), so a database leak yields no usable sessions.
* Each session carries its own CSRF synchronizer token (32 random bytes, base64url).
* Idle expiry is 30 days, sliding (``last_seen_at`` is refreshed at most once a minute); absolute
  expiry is 90 days from creation. Expired rows are deleted when seen and purged at start-up and
  at most once a day afterwards.
* Logout deletes the row; deactivating a user deletes all of their rows.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from accession.db.models import User, UserSession
from accession.domain.clock import format_timestamp, parse_timestamp

__all__ = [
    "SESSION_ABSOLUTE",
    "SESSION_IDLE",
    "SLIDING_REFRESH",
    "IssuedSession",
    "SessionRecord",
    "create_session",
    "delete_session",
    "delete_user_sessions",
    "hash_session_id",
    "load_session",
    "purge_expired_sessions",
    "touch_session",
]

SESSION_IDLE = timedelta(days=30)
SESSION_ABSOLUTE = timedelta(days=90)
SLIDING_REFRESH = timedelta(minutes=1)
USER_AGENT_MAX = 200


def hash_session_id(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class IssuedSession:
    """A newly created session. ``session_id`` is the cookie value and is never stored."""

    session_id: str
    session_hash: str
    csrf_token: str
    idle_expires_at: str
    absolute_expires_at: str

    def expiry_body(self) -> dict[str, str]:
        return {
            "idle_expires_at": self.idle_expires_at,
            "absolute_expires_at": self.absolute_expires_at,
        }


@dataclass(frozen=True, slots=True)
class SessionRecord:
    session_hash: str
    csrf_token: str
    last_seen_at: datetime
    idle_expires_at: datetime
    absolute_expires_at: datetime
    user_id: str
    username: str
    role: str
    can_review: bool
    is_active: bool

    def expired(self, now: datetime) -> bool:
        return now >= self.idle_expires_at or now >= self.absolute_expires_at

    def needs_touch(self, now: datetime) -> bool:
        return now - self.last_seen_at >= SLIDING_REFRESH


def create_session(
    session: Session,
    *,
    user_id: str,
    now: datetime,
    client_ip: str | None = None,
    user_agent: str | None = None,
) -> IssuedSession:
    raw = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(32)
    created = format_timestamp(now)
    idle = format_timestamp(now + SESSION_IDLE)
    absolute = format_timestamp(now + SESSION_ABSOLUTE)
    digest = hash_session_id(raw)
    session.add(
        UserSession(
            session_hash=digest,
            user_id=user_id,
            csrf_token=csrf,
            created_at=created,
            last_seen_at=created,
            idle_expires_at=idle,
            absolute_expires_at=absolute,
            client_ip=client_ip,
            user_agent=user_agent[:USER_AGENT_MAX] if user_agent else None,
        )
    )
    session.flush()
    return IssuedSession(raw, digest, csrf, idle, absolute)


def load_session(session: Session, session_hash: str) -> SessionRecord | None:
    row = session.execute(
        select(UserSession, User)
        .join(User, User.id == UserSession.user_id)
        .where(UserSession.session_hash == session_hash)
    ).one_or_none()
    if row is None:
        return None
    s, u = row
    return SessionRecord(
        session_hash=s.session_hash,
        csrf_token=s.csrf_token,
        last_seen_at=parse_timestamp(s.last_seen_at),
        idle_expires_at=parse_timestamp(s.idle_expires_at),
        absolute_expires_at=parse_timestamp(s.absolute_expires_at),
        user_id=u.id,
        username=u.username,
        role=u.role,
        can_review=bool(u.can_review),
        is_active=bool(u.is_active),
    )


def touch_session(session: Session, session_hash: str, now: datetime) -> None:
    """Slide the idle expiry (the caller decides whether a minute has passed)."""
    session.execute(
        update(UserSession)
        .where(UserSession.session_hash == session_hash)
        .values(
            last_seen_at=format_timestamp(now), idle_expires_at=format_timestamp(now + SESSION_IDLE)
        )
    )


def delete_session(session: Session, session_hash: str) -> int:
    result = session.execute(delete(UserSession).where(UserSession.session_hash == session_hash))
    return int(getattr(result, "rowcount", 0) or 0)


def delete_user_sessions(session: Session, user_id: str, *, keep: str | None = None) -> int:
    """Delete every session of ``user_id`` (except ``keep``, a session hash)."""
    stmt = delete(UserSession).where(UserSession.user_id == user_id)
    if keep is not None:
        stmt = stmt.where(UserSession.session_hash != keep)
    result = session.execute(stmt)
    return int(getattr(result, "rowcount", 0) or 0)


def purge_expired_sessions(session: Session, now: datetime) -> int:
    stamp = format_timestamp(now)
    result = session.execute(
        delete(UserSession).where(
            (UserSession.idle_expires_at <= stamp) | (UserSession.absolute_expires_at <= stamp)
        )
    )
    return int(getattr(result, "rowcount", 0) or 0)
