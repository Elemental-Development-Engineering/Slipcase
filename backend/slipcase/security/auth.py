"""Credential resolution: session cookie → human, bearer token → agent (D22-D24, D26).

:func:`install_auth` registers :class:`SessionAndBearerResolver` as the app's
:class:`~slipcase.security.actor.ActorResolver` and adds the start-up hook that purges expired
sessions and prints the first-run setup code. Every route that depends on ``current_actor``,
``optional_actor`` or ``require_scope`` goes through :meth:`SessionAndBearerResolver.resolve`,
which is where the CSRF synchronizer token is enforced — so **every** cookie-authenticated
``POST/PUT/PATCH/DELETE`` that needs an actor is protected without any per-route code.

Rules (security.md §4.2-§4.4, api-contract §1.1, §2):

* ``access_token`` / ``token`` query parameters are rejected (``422``): tokens travel only in
  ``Authorization: Bearer``.
* ``Authorization: Bearer …`` wins: cookies are ignored and the request is CSRF-exempt.
  Other ``Authorization`` schemes (e.g. Basic added by a proxy) are ignored.
* Bearer: parse by position, look up ``public_id``, compare SHA-256(secret) in constant time,
  then revoked → expired → sponsor disabled (``401`` with ``details.reason``). Effective scopes
  are token scopes ∩ sponsor capabilities and grants token ∩ sponsor, recomputed per request.
  More than 30 invalid bearer attempts per minute per client IP gives ``429``. ``last_used_at``
  is written at most once a minute. Use over plain HTTP from a non-loopback client is logged as a
  warning once per token per day (not rejected).
* Session cookie: hash lookup; unknown → ``401 invalid``; expired (30 days idle / 90 days
  absolute) → row deleted, ``401 session_expired``; disabled user → sessions deleted,
  ``401 user_disabled``. Unsafe methods then need ``X-CSRF-Token`` equal to the session's token
  (constant time), else ``403 CSRF_FAILED`` (``missing_token`` / ``mismatch``). The idle expiry
  slides at most once a minute.
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import logging
import threading
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import Any, NoReturn

from fastapi import FastAPI, Request
from sqlalchemy import select, update

from slipcase.db.models import AgentToken, AgentTokenPersonAccess, User
from slipcase.db.readiness import Readiness
from slipcase.db.session import Database
from slipcase.domain.agent_tokens import TokenStatus, evaluate_token_status
from slipcase.domain.clock import format_timestamp, parse_timestamp, utc_now
from slipcase.errors import AppError, ErrorCode, FieldError, validation_failed
from slipcase.security.actor import Actor, Permission, set_actor_resolver
from slipcase.security.host_origin import (
    SECURE_SESSION_COOKIE,
    SESSION_COOKIE,
    UNSAFE_METHODS,
    bearer_credentials,
)
from slipcase.security.origins import parse_host_header, parse_origin, request_is_https
from slipcase.security.setup_code import SetupCode
from slipcase.security.throttle import SlidingWindowLimiter, rate_limited
from slipcase.security.tokens import parse_token, secret_matches
from slipcase.services.accounts import person_access, users_exist
from slipcase.services.sessions import (
    delete_session,
    delete_user_sessions,
    hash_session_id,
    load_session,
    purge_expired_sessions,
    touch_session,
)

__all__ = [
    "CSRF_HEADER",
    "AuthState",
    "SessionAndBearerResolver",
    "SessionInfo",
    "active_session_cookie",
    "auth_startup",
    "client_ip",
    "ensure_setup_code",
    "get_auth_state",
    "install_auth",
    "session_info",
]

log = logging.getLogger("slipcase.auth")

CSRF_HEADER = "X-CSRF-Token"
QUERY_TOKEN_PARAMS = ("access_token", "token")
LAST_USED_INTERVAL = timedelta(minutes=1)


@dataclass
class AuthState:
    """Per-process authentication state (in memory; resets on restart, security.md §1.5)."""

    setup_code: SetupCode = field(default_factory=SetupCode)
    #: POST /setup: 10 attempts per client IP per 15 minutes.
    setup_limiter: SlidingWindowLimiter = field(
        default_factory=lambda: SlidingWindowLimiter(10, 15 * 60)
    )
    #: Login failures: 5 per username + client IP per 15 minutes...
    login_user_limiter: SlidingWindowLimiter = field(
        default_factory=lambda: SlidingWindowLimiter(5, 15 * 60)
    )
    #: ...and a ceiling of 30 per client IP across usernames.
    login_ip_limiter: SlidingWindowLimiter = field(
        default_factory=lambda: SlidingWindowLimiter(30, 15 * 60)
    )
    #: Invalid bearer tokens: 30 per client IP per minute.
    bearer_limiter: SlidingWindowLimiter = field(
        default_factory=lambda: SlidingWindowLimiter(30, 60)
    )
    #: token id → UTC date of the last plain-HTTP warning (also read by diagnostics later).
    insecure_bearer_warned: dict[str, str] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)

    # Reservations live only while requests are active. A successful login can clear
    # completed failures without releasing another request's in-flight reservation.
    pending_checks: Counter[str] = field(default_factory=Counter)

    @contextmanager
    def password_check(self, user_key: str, ip: str) -> Iterator[None]:
        with self.lock:
            user_wait = self.login_user_limiter.retry_after(
                user_key, pending=self.pending_checks[user_key]
            )
            ip_wait = self.login_ip_limiter.retry_after(ip, pending=self.pending_checks[ip])
            if wait := max(user_wait or 0, ip_wait or 0):
                raise rate_limited(wait, "Too many failed password checks; try again later.")
            self.pending_checks.update((user_key, ip))
        verified = False
        try:
            yield
            verified = True
        finally:
            with self.lock:
                for key in (user_key, ip):
                    self.pending_checks[key] -= 1
                    if not self.pending_checks[key]:
                        del self.pending_checks[key]
                if verified:
                    self.login_user_limiter.reset(user_key)
                else:
                    self.login_user_limiter.hit(user_key)
                    self.login_ip_limiter.hit(ip)


@dataclass(frozen=True, slots=True)
class SessionInfo:
    """The authenticated session of a cookie request (``request.state.auth_session``)."""

    session_hash: str
    csrf_token: str


def get_auth_state(app: Any) -> AuthState:
    state: AuthState = app.state.auth
    return state


def session_info(request: Request) -> SessionInfo | None:
    value = getattr(request.state, "auth_session", None)
    return value if isinstance(value, SessionInfo) else None


def client_ip(request: Request) -> str:
    """The client address after trusted-proxy rewriting (``ProxyHeadersMiddleware``)."""
    return request.client.host if request.client is not None else "unknown"


def _is_loopback_ip(value: str) -> bool:
    try:
        return ipaddress.ip_address(value.strip("[]")).is_loopback
    except ValueError:
        return False


def _unauthenticated(reason: str, message: str, *, bearer: bool, hint: str) -> AppError:
    return AppError(
        401,
        ErrorCode.UNAUTHENTICATED,
        message,
        details={"reason": reason},
        hint=hint,
        headers={"WWW-Authenticate": "Bearer"} if bearer else None,
    )


def _csrf_failed(reason: str, message: str) -> AppError:
    return AppError(
        403,
        ErrorCode.CSRF_FAILED,
        message,
        details={"reason": reason},
        hint="Send the X-CSRF-Token returned by login, setup or GET /api/v1/auth/me.",
    )


def _reject_query_token(request: Request) -> None:
    present = [name for name in QUERY_TOKEN_PARAMS if name in request.query_params]
    if present:
        raise validation_failed(
            [
                FieldError(
                    ("query", name),
                    "token_in_query",
                    "Tokens are accepted only in the Authorization header.",
                )
                for name in present
            ],
            hint="Send Authorization: Bearer <token> and remove the token from the URL.",
        )


class SessionAndBearerResolver:
    """The production :class:`~slipcase.security.actor.ActorResolver` (see module docs)."""

    def resolve(self, request: Request) -> Actor | None:
        _reject_query_token(request)
        credentials = bearer_credentials(request.headers)
        if credentials is not None:
            return self._bearer(request, credentials)
        cookie = active_session_cookie(request)
        if cookie:
            return self._session(request, cookie)
        return None

    # ------------------------------------------------------------------ helpers

    @staticmethod
    def _db(request: Request) -> Database:
        readiness: Readiness = request.app.state.readiness
        readiness.require_schema()
        db: Database = request.app.state.db
        return db

    # ------------------------------------------------------------------ session cookie

    def _session(self, request: Request, cookie: str) -> Actor:
        db = self._db(request)
        digest = hash_session_id(cookie)
        now = utc_now()
        with db.read() as s:
            record = load_session(s, digest)
            access = person_access(s, record.user_id) if record is not None else {}
        if record is None:
            raise _unauthenticated(
                "invalid",
                "The session is not valid.",
                bearer=False,
                hint="Log in again.",
            )
        if record.expired(now):
            with db.write() as s:
                delete_session(s, digest)
            raise _unauthenticated(
                "session_expired", "The session has expired.", bearer=False, hint="Log in again."
            )
        if not record.is_active:
            with db.write() as s:
                delete_user_sessions(s, record.user_id)
            raise _unauthenticated(
                "user_disabled",
                "This account is disabled.",
                bearer=False,
                hint="Ask an administrator to re-enable the account.",
            )
        if request.method.upper() in UNSAFE_METHODS:
            supplied = request.headers.get(CSRF_HEADER)
            if not supplied:
                raise _csrf_failed("missing_token", "The X-CSRF-Token header is missing.")
            if not hmac.compare_digest(supplied.encode("utf-8"), record.csrf_token.encode("utf-8")):
                raise _csrf_failed("mismatch", "The X-CSRF-Token header does not match.")
        if record.needs_touch(now):
            with db.write() as s:
                touch_session(s, digest, now)
        request.state.auth_session = SessionInfo(digest, record.csrf_token)
        return Actor.for_user(
            user_id=record.user_id,
            username=record.username,
            role=record.role,
            can_review=record.can_review,
            person_access=access,
            auth_method="session",
        )

    # ------------------------------------------------------------------ bearer token

    def _bearer(self, request: Request, credentials: str) -> Actor:
        state = get_auth_state(request.app)
        ip = client_ip(request)
        wait = state.bearer_limiter.retry_after(ip)
        if wait is not None:
            raise rate_limited(wait, "Too many invalid tokens from this address.")
        parsed = parse_token(credentials)
        if parsed is None:
            secret_matches(None, "x" * 43)  # same work as a well-formed miss
            self._invalid(state, ip)
        db = self._db(request)
        with db.read() as s:
            row = s.execute(
                select(AgentToken, User)
                .join(User, User.id == AgentToken.sponsor_user_id)
                .where(AgentToken.public_id == parsed.public_id)
            ).one_or_none()
            token, sponsor = row if row is not None else (None, None)
            if token is None or sponsor is None:
                secret_matches(None, parsed.secret)
                self._invalid(state, ip)
            if not secret_matches(token.secret_sha256, parsed.secret):
                self._invalid(state, ip)
            grants: dict[str, Permission] = {
                pid: "edit" if perm == "edit" else "view"
                for pid, perm in s.execute(
                    select(
                        AgentTokenPersonAccess.person_id, AgentTokenPersonAccess.permission
                    ).where(AgentTokenPersonAccess.token_id == token.id)
                ).all()
            }
            sponsor_access = person_access(s, sponsor.id)
            s.expunge_all()  # keep the loaded attributes usable after the read rolls back
        now = utc_now()
        status = evaluate_token_status(token, sponsor, now)
        if status is TokenStatus.NEEDS_ROTATION:
            self._invalid(state, ip)
        if status is TokenStatus.REVOKED:
            raise _unauthenticated(
                "revoked",
                "This token has been revoked.",
                bearer=True,
                hint="Ask an administrator for a new token.",
            )
        if status is TokenStatus.EXPIRED:
            raise _unauthenticated(
                "expired",
                "This token has expired.",
                bearer=True,
                hint="Ask an administrator for a new token.",
            )
        if status is TokenStatus.SPONSOR_DISABLED:
            raise _unauthenticated(
                "sponsor_disabled",
                "The token's sponsoring user is disabled.",
                bearer=True,
                hint="Ask an administrator to re-enable the sponsor or issue a new token.",
            )
        actor = Actor.for_agent(
            token_id=token.id,
            name=token.name,
            token_scopes=json.loads(token.scopes),
            sponsor_user_id=sponsor.id,
            sponsor_username=sponsor.username,
            sponsor_role=sponsor.role,
            sponsor_can_review=bool(sponsor.can_review),
            token_grants=grants,
            sponsor_access=sponsor_access,
        )
        default = token.default_person_id
        if default is not None and default in actor.person_access:
            actor = _with_default_person(actor, default)
        if token.last_used_at is None or now - parse_timestamp(token.last_used_at) >= (
            LAST_USED_INTERVAL
        ):
            with db.write() as s:
                s.execute(
                    update(AgentToken)
                    .where(AgentToken.id == token.id)
                    .values(last_used_at=format_timestamp(now))
                )
        self._warn_if_insecure(state, request, token.id, actor.label, ip)
        return actor

    @staticmethod
    def _invalid(state: AuthState, ip: str) -> NoReturn:
        state.bearer_limiter.hit(ip)
        log.warning("invalid bearer token", extra={"event": "auth.bearer_invalid", "client_ip": ip})
        raise _unauthenticated(
            "invalid",
            "The token is not valid.",
            bearer=True,
            hint="Send Authorization: Bearer slp_<public>_<secret> with a current token.",
        )

    @staticmethod
    def _warn_if_insecure(
        state: AuthState, request: Request, token_id: str, label: str, ip: str
    ) -> None:
        if request.url.scheme != "http" or _is_loopback_ip(ip):
            return
        today = utc_now().date().isoformat()
        with state.lock:
            if state.insecure_bearer_warned.get(token_id) == today:
                return
            state.insecure_bearer_warned[token_id] = today
        log.warning(
            "agent token used over plain HTTP from a non-loopback client; use HTTPS",
            extra={"event": "auth.bearer_insecure_transport", "client_ip": ip, "detail": label},
        )


def _with_default_person(actor: Actor, person_id: str) -> Actor:
    return replace(actor, default_person_id=person_id)


# --------------------------------------------------------------------------- start-up


def _schema_ready(app: Any) -> bool:
    readiness: Readiness = app.state.readiness
    try:
        readiness.require_schema()
    except AppError:
        return False
    return True


def ensure_setup_code(app: Any, *, claimed: bool | None = None) -> None:
    """Issue (and log) the setup code if none was issued this boot and ``users`` is empty.

    Normally done at start-up; repeated lazily by the setup routes in case the schema was not
    ready at boot (``AUTO_MIGRATE=false`` followed by ``slipcase-admin migrate``).
    """
    state = get_auth_state(app)
    if claimed is None:
        if state.setup_code.consumed or not _schema_ready(app):
            return
        db: Database = app.state.db
        with db.read() as s:
            claimed = users_exist(s)
    with state.lock:
        if claimed:
            state.setup_code.discard()
        elif not state.setup_code.issued:
            state.setup_code.issue_and_announce()


def auth_startup(app: FastAPI) -> None:
    if not _schema_ready(app):
        log.warning("schema not ready; setup code and session purge deferred")
        return
    db: Database = app.state.db
    with db.write() as s:
        purged = purge_expired_sessions(s, utc_now())
    if purged:
        log.info("purged expired sessions", extra={"detail": purged})
    ensure_setup_code(app)


def install_auth(app: FastAPI) -> None:
    """Register the resolver, the auth state and the start-up hook (called by ``create_app``)."""
    app.state.auth = AuthState()
    set_actor_resolver(app, SessionAndBearerResolver())
    app.state.startup_hooks.append(auth_startup)


def active_session_cookie(request: Request) -> str | None:
    name = SECURE_SESSION_COOKIE if request.state.request_https else SESSION_COOKIE
    return request.cookies.get(name)


def secure_cookie(request: Request, committed_base_url: str | None) -> bool:
    """Include a base URL committed during this setup or login in the transport decision."""
    if committed_base_url is None:
        return bool(request.state.request_https)
    host = parse_host_header(request.headers.get("host"))
    return request_is_https(
        request.scope["scheme"],
        host.host if host else None,
        parse_origin(committed_base_url),
        port=host.port if host else None,
    )
