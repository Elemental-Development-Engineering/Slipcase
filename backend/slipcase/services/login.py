"""Password login (D22, security.md §4.2, api-contract §8.4, ADR-0010 "Base URL derivation").

:func:`authenticate` verifies the Argon2id hash outside any write transaction (an unknown user
gets a dummy verification, so timing does not reveal usernames). :func:`complete_login` then
runs one ``BEGIN IMMEDIATE`` transaction that:

* re-checks the account is still active;
* upgrades the hash when the Argon2 parameters changed (rehash computed beforehand);
* deletes the session the request presented, if any, and issues a brand-new one (fixation);
* for an admin whose request carried a validated non-loopback ``Origin``, stores ``base_url``
  if — re-checked inside this transaction — it is still unset, audited as
  ``settings.base_url_derived`` (step 3);
* purges expired sessions at most once a day.

Login itself is not a canonical mutation and writes no audit row; failures are logged only.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass

from sqlalchemy import update

from slipcase.config import Settings
from slipcase.db.models import User
from slipcase.db.session import Database
from slipcase.domain.clock import format_timestamp, new_id, utc_now
from slipcase.security.actor import Actor, Role
from slipcase.security.origins import Origin
from slipcase.security.passwords import dummy_verify, hash_password, verify_password
from slipcase.services.accounts import Account, find_account, get_account
from slipcase.services.audit import write_audit_events
from slipcase.services.base_url_derivation import derived_audit_entry, store_derived_base_url
from slipcase.services.portability.gate import MaintenanceGate
from slipcase.services.sessions import (
    IssuedSession,
    create_session,
    delete_session,
    purge_expired_sessions,
)

__all__ = ["Authenticated", "LoginResult", "authenticate", "complete_login"]

PURGE_INTERVAL_SECONDS = 24 * 3600
_purge_lock = threading.Lock()
_last_purge: dict[str, float] = {}


@dataclass(frozen=True, slots=True)
class Authenticated:
    account: Account
    new_hash: str | None


@dataclass(frozen=True, slots=True)
class LoginResult:
    account: Account
    issued: IssuedSession
    derived_base_url: str | None


def authenticate(db: Database, username: str, password: str) -> Authenticated | None:
    """Verify credentials. ``None`` for an unknown, inactive or wrong-password account."""
    with db.read() as session:
        account = find_account(session, username)
    if account is None:
        dummy_verify(password)
        return None
    result = verify_password(account.password_hash, password)
    if not result.ok or not account.is_active:
        return None
    return Authenticated(account, hash_password(password) if result.needs_rehash else None)


def _due_for_purge(key: str) -> bool:
    now = time.monotonic()
    with _purge_lock:
        last = _last_purge.get(key)
        if last is not None and now - last < PURGE_INTERVAL_SECONDS:
            return False
        _last_purge[key] = now
        return True


def complete_login(
    db: Database,
    settings: Settings,
    authenticated: Authenticated,
    *,
    replace_session_hash: str | None,
    origin: Origin | None,
    client_ip: str | None,
    user_agent: str | None,
    request_id: str | None,
) -> LoginResult | None:
    """Create the session (see module docstring). ``None`` if the account went inactive."""
    now = utc_now()
    stamp = format_timestamp(now)
    with MaintenanceGate(settings.data_dir).mutation(), db.write() as session:
        account = get_account(session, authenticated.account.id)
        if account is None or not account.is_active:
            return None
        values: dict[str, str] = {"last_login_at": stamp}
        if authenticated.new_hash is not None:
            values["password_hash"] = authenticated.new_hash
        session.execute(update(User).where(User.id == account.id).values(**values))
        if replace_session_hash is not None:
            delete_session(session, replace_session_hash)
        issued = create_session(
            session, user_id=account.id, now=now, client_ip=client_ip, user_agent=user_agent
        )
        derived: str | None = None
        if account.role == Role.ADMIN.value:
            actor = Actor.for_user(user_id=account.id, username=account.username, role=account.role)
            derived = store_derived_base_url(
                session, settings, origin, actor_label=actor.label, now=stamp
            )
            if derived is not None:
                write_audit_events(
                    session,
                    [derived_audit_entry(derived, source="login")],
                    actor=actor,
                    command_id=new_id(),
                    request_id=request_id,
                    occurred_at=stamp,
                )
        if _due_for_purge(str(db.engine.url)):
            purge_expired_sessions(session, now)
    return LoginResult(account, issued, derived)
