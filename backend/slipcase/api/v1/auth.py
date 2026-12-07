"""``POST /auth/login``, ``POST /auth/logout``, ``GET /auth/me`` (api-contract §8.4, D22-D23).

Login and logout carry session secrets in their responses, so they accept no query parameters
and refuse ``Idempotency-Key`` (``422 idempotency_not_supported``). The session cookie is set
exactly as ``slipcase_session=<id>; Path=/; HttpOnly; SameSite=Lax`` on a plain-``http``
request, and as ``__Host-slipcase_session=<id>; Path=/; HttpOnly; SameSite=Lax; Secure`` when
the request is HTTPS.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from slipcase.api.deps import get_db, get_readiness, get_settings, read_session
from slipcase.config import Settings
from slipcase.db.models import AgentToken, Person
from slipcase.db.readiness import Readiness
from slipcase.db.session import Database
from slipcase.errors import AppError, ErrorCode, FieldError, validation_failed
from slipcase.schemas.auth import AuthResponse, LoginRequest, Me
from slipcase.schemas.common import ErrorEnvelope
from slipcase.security.actor import Actor, ActorKind, current_actor
from slipcase.security.auth import (
    active_session_cookie,
    client_ip,
    get_auth_state,
    secure_cookie,
    session_info,
)
from slipcase.security.host_origin import SECURE_SESSION_COOKIE, SESSION_COOKIE
from slipcase.security.origins import parse_origin
from slipcase.security.passwords import normalize_username
from slipcase.services.accounts import get_account
from slipcase.services.agent_tokens import ordered_scopes
from slipcase.services.login import authenticate, complete_login
from slipcase.services.sessions import IssuedSession, delete_session, hash_session_id
from slipcase.services.setup import auth_body

__all__ = [
    "clear_session_cookie",
    "router",
    "secret_route_params",
    "set_session_cookie",
]

log = logging.getLogger("slipcase.auth")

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
    """``__Host-slipcase_session`` over HTTPS, ``slipcase_session`` over plain HTTP."""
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

    def fail() -> AppError:
        log.warning("login failed", extra={"event": "auth.login_failed", "client_ip": ip})
        return _invalid_credentials()

    with state.password_check(user_key, ip):
        authenticated = authenticate(db, username, body.password)
        if authenticated is None:
            raise fail()
        presented = active_session_cookie(request)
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
    log.info("login", extra={"event": "auth.login", "client_ip": ip})
    response = JSONResponse(
        auth_body(result.account, result.issued, derived_base_url=result.derived_base_url)
    )
    secure = secure_cookie(request, result.derived_base_url)
    set_session_cookie(response, result.issued, secure=secure)
    if secure:
        clear_session_cookie(response, secure=True, name=SESSION_COOKIE)
    return response


@router.post(
    "/auth/logout",
    operation_id="logout",
    status_code=204,
    response_class=Response,
    responses={
        401: {"model": ErrorEnvelope},
        403: {"model": ErrorEnvelope},
        422: {"model": ErrorEnvelope},
    },
)
def logout(
    request: Request,
    _params: Annotated[None, Depends(secret_route_params("POST /api/v1/auth/logout"))],
    _actor: Annotated[Actor, Depends(current_actor)],
    db: Annotated[Database, Depends(get_db)],
) -> Response:
    """End the active session for this transport. Requires the session's CSRF token."""
    info = session_info(request)
    if info is None:
        raise AppError(403, ErrorCode.CSRF_FAILED, "Logout requires a browser session.")
    with db.write() as s:
        delete_session(s, info.session_hash)
    log.info("logout", extra={"event": "auth.logout", "client_ip": client_ip(request)})
    response = Response(status_code=204)
    clear_session_cookie(response, secure=request.state.request_https)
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
