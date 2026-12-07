"""People, users, profile grants and password change, api-contract §12.2-§12.3 (M5-01).

``GET /people`` needs ``catalog:read`` (names are reference data; ``notes`` and
``linked_user`` are admin-only). Every other route here is admin-only except
``POST /auth/password``, which needs a browser session. People and users have no revision, so
``If-Match`` is ``422 precondition_not_supported``. ``POST /users`` and ``POST /auth/password``
carry a password and take no ``Idempotency-Key``.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, Response

from accession.api.deps import get_db
from accession.api.mutation import MutationRequest, mutation_params, outcome_response
from accession.api.v1.auth import secret_route_params
from accession.api.v1.catalog import IfMatch, Limit, Offset, PipelineDep, Reader, ReadSession
from accession.api.v1.contract import WRITE_ERRORS, entry, mutation_for, spec
from accession.db.session import Database
from accession.errors import FieldError, validation_failed
from accession.schemas.common import ErrorEnvelope
from accession.schemas.people import (
    PasswordChange,
    PersonAccessPut,
    PersonCreate,
    PersonPatch,
    UserCreate,
    UserPatch,
)
from accession.security.actor import Actor, ActorKind, Scope, current_actor, require_scope
from accession.security.auth import client_ip, get_auth_state, session_info
from accession.security.passwords import hash_password, verify_password
from accession.security.throttle import rate_limited
from accession.services import people
from accession.services.accounts import get_account
from accession.services.catalog.commands import not_found
from accession.services.pipeline import MutationOptions

__all__ = ["router"]

router = APIRouter(prefix="/api/v1", tags=["people"])

Admin = Annotated[Actor, Depends(require_scope(Scope.ADMIN))]
IncludeInactive = Annotated[Literal["true", "false"] | None, Query()]


# --------------------------------------------------------------------------- people


@router.api_route(**spec("GET", "/people"))
def list_people_route(
    actor: Reader,
    session: ReadSession,
    include_inactive: IncludeInactive = None,
    limit: Limit = 50,
    offset: Offset = 0,
) -> JSONResponse:
    """People by display name. ``permission``/``can_act_for`` are the caller's own grant:
    the data for a profile switcher (with ``GET /auth/me`` ``profiles``)."""
    page = people.person_page(
        session, actor, include_inactive=include_inactive == "true", limit=limit, offset=offset
    )
    return JSONResponse(page)


@router.api_route(**spec("POST", "/people"))
def create_person_route(
    body: PersonCreate,
    actor: Admin,
    mutation: Annotated[MutationRequest, mutation_for("POST", "/people")],
    pipeline: PipelineDep,
) -> Response:
    """A person without a login (a child, a guest). ``Location: /api/v1/people/{id}``."""
    return outcome_response(pipeline.run(people.CreatePerson(body), actor, mutation.options))


@router.api_route(**spec("PATCH", "/people/{id}"))
def patch_person_route(
    id: str,
    body: PersonPatch,
    actor: Admin,
    mutation: Annotated[MutationRequest, mutation_for("PATCH", "/people/{id}")],
    pipeline: PipelineDep,
    if_match: IfMatch = None,
) -> Response:
    """Rename, edit notes, or retire (``is_active: false``) a person. People are never
    deleted; grantees keep reading a retired person's history."""
    command = people.UpdatePerson(id, body, if_match=if_match)
    return outcome_response(pipeline.run(command, actor, mutation.options))


# --------------------------------------------------------------------------- users


@router.api_route(**spec("GET", "/users"))
def list_users_route(
    _actor: Admin,
    session: ReadSession,
    include_inactive: IncludeInactive = None,
    limit: Limit = 50,
    offset: Offset = 0,
) -> JSONResponse:
    """Users by username, each with their linked person and stored profile grants."""
    page = people.user_page(
        session, include_inactive=include_inactive != "false", limit=limit, offset=offset
    )
    return JSONResponse(page)


_CREATE_USER = mutation_params(entry("POST", "/users").operation, idempotent=False)


@router.api_route(**spec("POST", "/users"))
def create_user_route(
    body: UserCreate,
    actor: Admin,
    mutation: Annotated[MutationRequest, Depends(_CREATE_USER)],
    pipeline: PipelineDep,
) -> Response:
    """A login. ``person_id`` links an existing person, ``create_person`` makes one; the linked
    person gets an ``edit`` grant. No ``Idempotency-Key`` (the body holds a password)."""
    return outcome_response(pipeline.run(people.CreateUser(body), actor, mutation.options))


@router.api_route(**spec("GET", "/users/{id}"))
def get_user_route(id: str, _actor: Admin, session: ReadSession) -> JSONResponse:
    """One user (no ``ETag``: users have no revision)."""
    body = people.user_view(session, id)
    if body is None:
        raise not_found("user", id)
    return JSONResponse(body)


@router.api_route(**spec("PATCH", "/users/{id}"))
def patch_user_route(
    id: str,
    body: UserPatch,
    actor: Admin,
    mutation: Annotated[MutationRequest, mutation_for("PATCH", "/users/{id}")],
    pipeline: PipelineDep,
    if_match: IfMatch = None,
) -> Response:
    """Role, ``can_review``, ``is_active``, ``display_name`` and the linked person. The last
    active admin cannot be demoted or disabled; disabling a user ends their sessions."""
    command = people.UpdateUser(id, body, if_match=if_match)
    return outcome_response(pipeline.run(command, actor, mutation.options))


@router.api_route(**spec("PUT", "/users/{id}/person-access"))
def put_person_access_route(
    id: str,
    body: PersonAccessPut,
    actor: Admin,
    mutation: Annotated[MutationRequest, mutation_for("PUT", "/users/{id}/person-access")],
    pipeline: PipelineDep,
) -> Response:
    """Replace the user's profile grants. Their agent tokens narrow on the next request
    (token grants ∩ sponsor access)."""
    command = people.ReplacePersonAccess(id, body)
    return outcome_response(pipeline.run(command, actor, mutation.options))


# --------------------------------------------------------------------------- password

_PASSWORD_ERRORS: dict[int | str, dict[str, Any]] = {
    **WRITE_ERRORS,
    429: {"model": ErrorEnvelope},
}
_PASSWORD_OPERATION = entry("POST", "/auth/password").operation


def _session_user(request: Request) -> Actor:
    """The caller, who must be a person signed in with a browser session (not a token)."""
    actor = current_actor(request)
    if actor.kind is not ActorKind.USER or actor.user_id is None or session_info(request) is None:
        raise people.password_change_forbidden()
    return actor


@router.api_route(**spec("POST", "/auth/password", errors=_PASSWORD_ERRORS))
def change_password_route(
    request: Request,
    body: PasswordChange,
    _params: Annotated[None, Depends(secret_route_params(_PASSWORD_OPERATION))],
    actor: Annotated[Actor, Depends(_session_user)],
    db: Annotated[Database, Depends(get_db)],
    pipeline: PipelineDep,
) -> Response:
    """Change your own password (browser session + CSRF). A wrong ``current_password`` is
    ``422 invalid_current_password`` and is throttled like login. Every other session of the
    user is signed out; this one stays."""
    info = session_info(request)
    assert info is not None and actor.user_id is not None
    state = get_auth_state(request.app)
    ip = client_ip(request)
    user_key = f"{actor.username}\x00{ip}"
    waits = [
        w
        for w in (
            state.login_user_limiter.retry_after(user_key),
            state.login_ip_limiter.retry_after(ip),
        )
        if w is not None
    ]
    if waits:
        raise rate_limited(max(waits), "Too many failed password checks; try again later.")
    with db.read() as session:
        account = get_account(session, actor.user_id)
    if account is None:
        raise people.password_change_forbidden()
    if not verify_password(account.password_hash, body.current_password).ok:
        state.login_user_limiter.hit(user_key)
        state.login_ip_limiter.hit(ip)
        raise validation_failed(
            [
                FieldError(
                    ("body", "current_password"),
                    "invalid_current_password",
                    "The current password is incorrect.",
                )
            ],
            reason="invalid_current_password",
        )
    errors = people.new_password_errors(body.new_password, account.username)
    if body.new_password == body.current_password:
        errors.append(
            FieldError(
                ("body", "new_password"),
                "password_unchanged",
                "The new password must differ from the current one.",
            )
        )
    if errors:
        raise validation_failed(errors)
    state.login_user_limiter.reset(user_key)
    command = people.ChangePassword(
        account.id, account.username, hash_password(body.new_password), info.session_hash
    )
    options = MutationOptions(
        operation=_PASSWORD_OPERATION, request_id=getattr(request.state, "request_id", None)
    )
    pipeline.run(command, actor, options)
    return Response(status_code=204)
