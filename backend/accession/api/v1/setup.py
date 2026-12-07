"""``GET/POST /api/v1/setup`` — first-run setup (D26, api-contract §8.3, security.md §4.1).

``POST`` checks, in order (after schema/body validation):

1. the Origin — done by ``HostOriginMiddleware`` before routing (while no base URL is
   configured, the Origin's host must equal the ``Host`` header's host; ``Origin: null`` is
   rejected; no Origin/Referer at all is accepted for scripted setup);
2. the per-client-IP throttle: 10 attempts per 15 minutes, else ``429``;
3. ``users`` already non-empty → ``409 SETUP_ALREADY_COMPLETE`` (``GET`` reveals this anyway);
4. the setup code, compared in constant time, else ``401 invalid_setup_code``;
5. :class:`~accession.services.setup.CompleteSetup` in one ``BEGIN IMMEDIATE`` transaction
   (emptiness re-checked → ``409``; admin + person + grant; base URL; time zone; Open Library
   when ``enable_book_lookups``; session; audit).

The setup code reaches the form either typed or from the setup link ``/setup#code=<code>``: the
code is in the URL fragment, which browsers never send, so it is never in a request line or a
log; the page reads it and removes it from the address bar.

On success the in-memory code is discarded and the admin is logged in (cookie + CSRF token).
"""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session

from accession.api.deps import get_db, get_pipeline, get_readiness, get_settings, read_session
from accession.api.mutation import outcome_response
from accession.api.v1.auth import ERRORS, secret_route_params, set_session_cookie
from accession.api.v1.settings import reference_origin
from accession.config import Settings
from accession.db.readiness import Readiness
from accession.db.session import Database
from accession.domain.clock import new_id
from accession.errors import AppError, ErrorCode, FieldError, validation_failed
from accession.providers import get_provider_service
from accession.schemas.auth import SetupRequest, SetupResponse, SetupStatus
from accession.schemas.common import ErrorEnvelope
from accession.security.actor import Actor, Role
from accession.security.auth import client_ip, ensure_setup_code, get_auth_state, secure_cookie
from accession.security.origins import parse_origin
from accession.security.passwords import hash_password
from accession.security.throttle import rate_limited
from accession.services.accounts import users_exist, validate_new_account
from accession.services.app_settings import stored_base_url, valid_timezone
from accession.services.base_url_derivation import validate_explicit_base_url
from accession.services.pipeline import MutationOptions, Pipeline
from accession.services.setup import BOOK_LOOKUP_PROVIDER, CompleteSetup, setup_already_complete

__all__ = ["router"]

log = logging.getLogger("accession.setup")

router = APIRouter(prefix="/api/v1", tags=["setup"])


def _setup_timezone(raw: str | None, settings: Settings) -> str | None:
    """The time zone to store, or ``None`` (absent, empty, or ``TZ`` decides)."""
    if settings.is_env_set("tz") or raw is None or not raw.strip():
        return None
    value = raw.strip()
    if not valid_timezone(value):
        raise validation_failed(
            [
                FieldError(
                    ("body", "timezone"),
                    "invalid_timezone",
                    "Unknown time zone. Choose a name such as Europe/Berlin.",
                )
            ]
        )
    return value


@router.get("/setup", operation_id="get_setup_status", response_model=SetupStatus)
def get_setup_status(
    request: Request, session: Annotated[Session, Depends(read_session)]
) -> JSONResponse:
    """``setup_required`` is true while no user exists."""
    ensure_setup_code(request.app)
    return JSONResponse({"setup_required": not users_exist(session)})


@router.post(
    "/setup",
    operation_id="post_setup",
    status_code=201,
    response_model=SetupResponse,
    responses={**ERRORS, 409: {"model": ErrorEnvelope}},
)
def post_setup(
    request: Request,
    body: SetupRequest,
    _params: Annotated[None, Depends(secret_route_params("POST /api/v1/setup"))],
    settings: Annotated[Settings, Depends(get_settings)],
    db: Annotated[Database, Depends(get_db)],
    readiness: Annotated[Readiness, Depends(get_readiness)],
    pipeline: Annotated[Pipeline, Depends(get_pipeline)],
) -> Response:
    """Claim the instance with the setup code from the log; logs the new admin in.

    ``base_url`` (optional, ignored when ``BASE_URL`` is set) must match the request's origin
    unless ``confirm_origin_change``; without it the validated non-loopback ``Origin`` is stored.
    ``timezone`` (optional, ignored when ``TZ`` is set) is stored as the time zone setting;
    ``enable_book_lookups`` switches on Open Library unless ``PROVIDERS_ENABLED`` is set, and
    the response's ``book_lookups`` says what came of it.
    """
    readiness.require_schema()
    account = validate_new_account(body.username, body.display_name, body.password)
    timezone = _setup_timezone(body.timezone, settings)
    explicit: str | None = None
    if settings.base_url is None and body.base_url is not None and body.base_url.strip():
        explicit = validate_explicit_base_url(
            body.base_url,
            reference_origin=reference_origin(request),
            confirm_origin_change=body.confirm_origin_change,
        )

    state = get_auth_state(request.app)
    ip = client_ip(request)
    wait = state.setup_limiter.retry_after(ip)
    if wait is not None:
        raise rate_limited(wait, "Too many setup attempts; try again later.")
    state.setup_limiter.hit(ip)

    ensure_setup_code(request.app)
    with db.read() as s:
        if users_exist(s):
            state.setup_code.discard()
            raise setup_already_complete()
    if not state.setup_code.verify(body.setup_code):
        log.warning("setup code rejected", extra={"event": "setup.code_rejected", "client_ip": ip})
        raise AppError(
            401,
            ErrorCode.UNAUTHENTICATED,
            "The setup code is not valid.",
            details={"reason": "invalid_setup_code"},
            hint="Copy the current code from the container log; each restart prints a new one.",
        )

    user_id = new_id()
    command = CompleteSetup(
        settings,
        user_id=user_id,
        person_id=new_id(),
        username=account.username,
        display_name=account.display_name,
        password_hash=hash_password(account.password),
        explicit_base_url=explicit,
        origin=parse_origin(request.headers.get("origin")),
        client_ip=ip,
        user_agent=request.headers.get("user-agent"),
        timezone=timezone,
        enable_book_lookups=body.enable_book_lookups,
        book_lookup_available=BOOK_LOOKUP_PROVIDER in get_provider_service(request.app).registry,
    )
    actor = Actor.for_user(user_id=user_id, username=account.username, role=Role.ADMIN)
    outcome = pipeline.run(
        command,
        actor,
        MutationOptions(
            operation="POST /api/v1/setup",
            request_id=getattr(request.state, "request_id", None),
        ),
    )
    state.setup_code.discard()
    log.info("setup completed", extra={"event": "setup.completed", "client_ip": ip})
    response = outcome_response(outcome)
    assert command.issued is not None
    with db.read() as s:
        stored = stored_base_url(s)
    set_session_cookie(response, command.issued, secure=secure_cookie(request, settings, stored))
    return response
