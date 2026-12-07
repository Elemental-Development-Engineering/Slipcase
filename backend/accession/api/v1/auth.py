"""``POST /auth/login``, ``POST /auth/logout``, ``GET /auth/me`` (api-contract §8.4, D22-D23).

Login and logout carry session secrets in their responses, so they accept no query parameters
and refuse ``Idempotency-Key`` (``422 idempotency_not_supported``). The session cookie is set
exactly as ``accession_session=<id>; Path=/; HttpOnly; SameSite=Lax`` on a plain-``http``
request, and as ``__Host-accession_session=<id>; Path=/; HttpOnly; SameSite=Lax; Secure`` when
the request is HTTPS (:func:`accession.security.auth.secure_cookie`, ADR-0014).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from accession.api.deps import get_db, get_readiness, get_settings, read_session
from accession.config import Settings
from accession.db.models import AgentToken, Person
from accession.db.readiness import Readiness
from accession.db.session import Database
from accession.errors import AppError, ErrorCode, FieldError, validation_failed
from accession.schemas.auth import AuthResponse, LoginRequest, Me
from accession.schemas.common import ErrorEnvelope
from accession.security.actor import Actor, ActorKind, current_actor, optional_actor
from accession.security.auth import (
    client_ip,
    get_auth_state,
    presented_sessions,
    secure_cookie,
    session_info,
)
from accession.security.host_origin import SECURE_SESSION_COOKIE, SESSION_COOKIE
from accession.security.origins import parse_origin
from accession.security.passwords import normalize_username
from accession.security.throttle import rate_limited
from accession.services.accounts import get_account
from accession.services.agent_tokens import ordered_scopes
from accession.services.app_settings import stored_base_url
from accession.services.login import authenticate, complete_login
from accession.services.sessions import IssuedSession, delete_session, hash_session_id
from accession.services.setup import auth_body

__all__ = [
    "clear_session_cookie",
    "router",
    "secret_route_params",
    "set_session_cookie",
]

log = logging.getLogger("accession.auth")

router = APIRouter(prefix="/api/v1", tags=["auth"])

ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorEnvelope},
    403: {"model": ErrorEnvelope},
    422: {"model": ErrorEnvelope},
    429: {"model": ErrorEnvelope},
}


def secret_route_params(operation: str) -> Callable[..., None]:
    """Dependency for setup/login/logout: no query parameters, no ``Idempotency-Key``."""

    def dependency(
        request: Request,
        idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    ) -> None:
        errors = [
            FieldError(
                ("query", name), "unknown_query_parameter", f"Unknown query parameter {name!r}."
            )
            for name in dict.fromkeys(request.query_params.keys())
        ]
        if idempotency_key is not None:
            errors.append(
                FieldError(
                    ("header", "Idempotency-Key"),
                    "idempotency_not_supported",
                    "This route does not accept Idempotency-Key (its response holds a secret).",
                )
            )
        if errors:
            raise validation_failed(errors)

    dependency.__name__ = "secret_route_params_" + operation.split(" ")[-1].strip("/").replace(
        "/", "_"
    )
    return dependency


def _cookie_suffix(secure: bool) -> str:
    return "; Path=/; HttpOnly; SameSite=Lax" + ("; Secure" if secure else "")


def session_cookie_name(secure: bool) -> str:
    """``__Host-accession_session`` over HTTPS, ``accession_session`` over plain HTTP."""
    return SECURE_SESSION_COOKIE if secure else SESSION_COOKIE


def set_session_cookie(response: Response, issued: IssuedSession, *, secure: bool) -> None:
    response.headers.append(
        "set-cookie",
        f"{session_cookie_name(secure)}={issued.session_id}{_cookie_suffix(secure)}",
    )


def clear_session_cookie(response: Response, *, secure: bool, name: str | None = None) -> None:
    """Expire ``name`` (default: the cookie this request would set). The ``__Host-`` cookie can
    only be cleared over HTTPS, which is the only place a browser sends it."""
    name = name or session_cookie_name(secure)
    if name == SECURE_SESSION_COOKIE and not secure:
        return
    response.headers.append(
        "set-cookie",
        f"{name}=; Max-Age=0; Expires=Thu, 01 Jan 1970 00:00:00 GMT{_cookie_suffix(secure)}",
    )


def _stored_base_url(db: Database) -> str | None:
    with db.read() as s:
        return stored_base_url(s)


def _invalid_credentials() -> AppError:
    return AppError(
        401,
        ErrorCode.UNAUTHENTICATED,
        "The username or password is incorrect.",
        details={"reason": "invalid_credentials"},
        hint="Check the username and password and try again.",
    )


@router.post(
    "/auth/login",
    operation_id="login",
    response_model=AuthResponse,
    responses=ERRORS,
)
def login(
    request: Request,
    body: LoginRequest,
    _params: Annotated[None, Depends(secret_route_params("POST /api/v1/auth/login"))],
    settings: Annotated[Settings, Depends(get_settings)],
    db: Annotated[Database, Depends(get_db)],
    readiness: Annotated[Readiness, Depends(get_readiness)],
) -> Response:
    """Password login. Unknown user and wrong password give the same ``401``.

    Five failures per username + client IP (or 30 per client IP) within 15 minutes give ``429``.
    An admin login from a non-loopback ``Origin`` stores the base URL if none is configured and
    returns ``notice: {code: BASE_URL_DERIVED}`` (ADR-0010 "Base URL derivation" step 3).
    """
    readiness.require_schema()
    state = get_auth_state(request.app)
    ip = client_ip(request)
    username = normalize_username(body.username)
    user_key = f"{username}\x00{ip}"
    waits = [
        w
        for w in (
            state.login_user_limiter.retry_after(user_key),
            state.login_ip_limiter.retry_after(ip),
        )
        if w is not None
    ]
    if waits:
        raise rate_limited(max(waits), "Too many failed logins; try again later.")

    def fail() -> AppError:
        state.login_user_limiter.hit(user_key)
        state.login_ip_limiter.hit(ip)
        log.warning("login failed", extra={"event": "auth.login_failed", "client_ip": ip})
        return _invalid_credentials()

    authenticated = authenticate(db, username, body.password)
    if authenticated is None:
        raise fail()
    cookies = presented_sessions(request)
    presented = cookies[0][1] if cookies else None
    result = complete_login(
        db,
        settings,
        authenticated,
        replace_session_hash=hash_session_id(presented) if presented else None,
        origin=parse_origin(request.headers.get("origin")),
        client_ip=ip,
        user_agent=request.headers.get("user-agent"),
        request_id=getattr(request.state, "request_id", None),
    )
    if result is None:
        raise fail()
    state.login_user_limiter.reset(user_key)
    log.info("login", extra={"event": "auth.login", "client_ip": ip})
    response = JSONResponse(
        auth_body(result.account, result.issued, derived_base_url=result.derived_base_url)
    )
    set_session_cookie(
        response,
        result.issued,
        secure=secure_cookie(request, settings, _stored_base_url(db)),
    )
    return response


@router.post(
    "/auth/logout",
    operation_id="logout",
    status_code=204,
    response_class=Response,
    responses={403: {"model": ErrorEnvelope}, 422: {"model": ErrorEnvelope}},
)
def logout(
    request: Request,
    _params: Annotated[None, Depends(secret_route_params("POST /api/v1/auth/logout"))],
    settings: Annotated[Settings, Depends(get_settings)],
    db: Annotated[Database, Depends(get_db)],
) -> Response:
    """Delete the session row and expire the cookie (CSRF required). Idempotent: a missing or
    already-expired session also gives ``204``. Bearer requests have no session to end."""
    response = Response(status_code=204)
    authorization = request.headers.get("authorization", "")
    if authorization.strip().lower().startswith("bearer"):
        return response
    cookies = presented_sessions(request)
    if not cookies:
        return response
    try:
        optional_actor(request)  # validates the session and enforces X-CSRF-Token
    except AppError as exc:
        if exc.status != 401:
            raise
    # Every session cookie the browser presented ends, whichever one authenticated: one
    # sign-out signs this browser out of every address of the host, also when the preferred
    # ``__Host-`` cookie is stale and only the plain-http one beside it is still valid. Only the
    # holder of a cookie value can present it, so this never ends anyone else's session.
    with db.write() as s:
        for _name, value in cookies:
            delete_session(s, hash_session_id(value))
    if session_info(request) is not None:
        log.info("logout", extra={"event": "auth.logout", "client_ip": client_ip(request)})
    secure = secure_cookie(request, settings, _stored_base_url(db))
    for name, _value in cookies:
        clear_session_cookie(response, secure=secure, name=name)
    return response


def _profiles(session: Session, actor: Actor) -> list[dict[str, Any]]:
    if actor.all_profiles is not None:
        rows = session.execute(
            select(Person.id, Person.display_name)
            .where(Person.is_active == 1)
            .order_by(Person.display_name, Person.id)
        ).all()
        return [
            {"person_id": pid, "display_name": name, "permission": actor.all_profiles}
            for pid, name in rows
        ]
    if not actor.person_access:
        return []
    rows = session.execute(
        select(Person.id, Person.display_name)
        .where(Person.id.in_(list(actor.person_access)), Person.is_active == 1)
        .order_by(Person.display_name, Person.id)
    ).all()
    return [
        {"person_id": pid, "display_name": name, "permission": actor.person_access[pid]}
        for pid, name in rows
    ]


@router.get(
    "/auth/me",
    operation_id="get_me",
    response_model=Me,
    response_model_exclude_none=True,
    responses={401: {"model": ErrorEnvelope}},
)
def me(
    request: Request,
    actor: Annotated[Actor, Depends(current_actor)],
    session: Annotated[Session, Depends(read_session)],
) -> JSONResponse:
    """The caller: ``user`` + ``csrf_token`` for a session, ``agent`` for a bearer token."""
    body: dict[str, Any] = {"actor": actor.ref()}
    if actor.kind is ActorKind.USER and actor.user_id is not None:
        account = get_account(session, actor.user_id)
        if account is not None:
            body["user"] = account.body()
        info = session_info(request)
        if info is not None:
            body["csrf_token"] = info.csrf_token
    elif actor.kind is ActorKind.AGENT:
        token = session.get(AgentToken, actor.id)
        body["agent"] = {
            "name": actor.label.removeprefix("agent:"),
            "sponsor": {"id": actor.sponsor_user_id, "username": actor.username},
            "expires_at": token.expires_at if token is not None else None,
            "default_person_id": actor.default_person_id,
        }
    body["effective_scopes"] = ordered_scopes(actor.scopes)
    body["profiles"] = _profiles(session, actor)
    return JSONResponse(body)
