"""``GET/PATCH /api/v1/settings`` (admin; api-contract §7, ADR-0010)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session

from slipcase.api.deps import get_pipeline, get_settings, read_session
from slipcase.api.mutation import MutationRequest, mutation_params, outcome_response
from slipcase.config import Settings
from slipcase.providers import ProviderPolicy, get_provider_service
from slipcase.schemas.common import ErrorEnvelope
from slipcase.schemas.runtime import (
    ProviderCredentialPut,
    SettingsPatch,
    SettingsResponse,
    SettingsUpdateResponse,
)
from slipcase.security.actor import Actor, Scope, require_scope
from slipcase.security.origins import Origin, parse_origin
from slipcase.services.app_settings import (
    SetProviderCredential,
    UpdateSettings,
    load_snapshot,
    provider_not_found,
    settings_view,
)
from slipcase.services.pipeline import Pipeline

__all__ = ["reference_origin", "router"]

router = APIRouter(prefix="/api/v1", tags=["settings"])

ERRORS: dict[int | str, dict[str, object]] = {
    401: {"model": ErrorEnvelope},
    403: {"model": ErrorEnvelope},
    409: {"model": ErrorEnvelope},
    422: {"model": ErrorEnvelope},
}


def _policies(request: Request) -> list[ProviderPolicy]:
    return [a.policy for a in get_provider_service(request.app).registry.adapters()]


def reference_origin(request: Request) -> Origin | None:
    """The request's reference origin (ADR-0010 "Base URL derivation" step 2).

    The validated ``Origin`` (``HostOriginMiddleware`` already rejected a non-matching one), else
    the ``Referer`` origin, else ``None`` for non-browser clients.
    """
    origin = request.headers.get("origin")
    if origin is not None:
        return parse_origin(origin)
    referer = request.headers.get("referer")
    return parse_origin(referer) if referer is not None else None


@router.get("/settings", response_model=SettingsResponse, responses=ERRORS)
def get_settings_route(
    request: Request,
    _actor: Annotated[Actor, Depends(require_scope(Scope.ADMIN))],
    settings: Annotated[Settings, Depends(get_settings)],
    session: Annotated[Session, Depends(read_session)],
) -> JSONResponse:
    return JSONResponse(settings_view(settings, load_snapshot(session), _policies(request)))


@router.patch("/settings", response_model=SettingsUpdateResponse, responses=ERRORS)
def patch_settings_route(
    request: Request,
    body: SettingsPatch,
    actor: Annotated[Actor, Depends(require_scope(Scope.ADMIN))],
    mutation: Annotated[MutationRequest, Depends(mutation_params("PATCH /api/v1/settings"))],
    settings: Annotated[Settings, Depends(get_settings)],
    pipeline: Annotated[Pipeline, Depends(get_pipeline)],
) -> Response:
    """Change ``base_url`` / ``timezone`` / ``mcp_enabled`` / ``allowed_hosts`` / ``providers``.
    Values set by environment variables are read-only (``ALLOWED_HOSTS`` is merged with
    ``allowed_hosts`` instead).

    A ``base_url`` whose origin differs from the request's origin needs
    ``confirm_origin_change: true`` (else ``422 base_url_origin_mismatch``). Audited as
    ``settings.updated``; the new allowlist applies from the next request.
    """
    changes = body.model_dump(exclude_unset=True, exclude={"confirm_origin_change"})
    command = UpdateSettings(
        settings,
        changes,
        confirm_origin_change=body.confirm_origin_change,
        reference_origin=reference_origin(request),
        providers=_policies(request),
    )
    return outcome_response(pipeline.run(command, actor, mutation.options))


def _policy(request: Request, name: str) -> ProviderPolicy:
    adapter = get_provider_service(request.app).registry.get(name)
    if adapter is None:
        raise provider_not_found(name)
    return adapter.policy


CREDENTIAL_ERRORS: dict[int | str, dict[str, object]] = {**ERRORS, 404: {"model": ErrorEnvelope}}


@router.put(
    "/settings/providers/{name}/credential",
    operation_id="put_provider_credential",
    response_model=SettingsUpdateResponse,
    responses=CREDENTIAL_ERRORS,
)
def put_provider_credential(
    request: Request,
    name: str,
    body: ProviderCredentialPut,
    actor: Annotated[Actor, Depends(require_scope(Scope.ADMIN))],
    mutation: Annotated[
        MutationRequest,
        Depends(
            mutation_params("PUT /api/v1/settings/providers/{name}/credential", idempotent=False)
        ),
    ],
    settings: Annotated[Settings, Depends(get_settings)],
    pipeline: Annotated[Pipeline, Depends(get_pipeline)],
) -> Response:
    """Save or replace a provider's API key (TMDB) in Settings; write-only.

    Stored in ``$DATA_DIR/secrets/`` (0600), never in the database, never returned, logged,
    audited, exported or backed up; the provider uses it from its next call. ``TMDB_API_KEY``
    in the environment wins (``422 setting_read_only``). A value that is not shaped like a v3
    API key or v4 token is ``422 invalid_api_key``; a provider that takes no key is
    ``422 credentials_not_supported``; an unknown provider is ``404``. ``Idempotency-Key`` is
    refused.

    The key is first tried with one cheap authenticated request to the provider (at most 5 s):
    refused (``401``/``403``) is ``422 invalid_credentials`` and nothing is stored; no answer,
    or ``PROVIDERS_OFFLINE`` (no request is made), stores it with a ``KEY_NOT_CHECKED`` warning
    (``details.reason`` ``unreachable`` | ``offline``). Unless ``PROVIDERS_ENABLED`` is set, the
    first key saved also switches the provider on (audited as ``settings.updated`` on
    ``providers.<name>.enabled``). The body is the settings view.
    """
    command = SetProviderCredential(
        settings, _policy(request, name), body.api_key, providers=_policies(request)
    )
    value = command.validated()
    if value is not None and not mutation.options.dry_run:
        command.check = get_provider_service(request.app).check_credential(name, value)
    return outcome_response(pipeline.run(command, actor, mutation.options))


@router.delete(
    "/settings/providers/{name}/credential",
    operation_id="delete_provider_credential",
    response_model=SettingsUpdateResponse,
    responses=CREDENTIAL_ERRORS,
)
def delete_provider_credential(
    request: Request,
    name: str,
    actor: Annotated[Actor, Depends(require_scope(Scope.ADMIN))],
    mutation: Annotated[
        MutationRequest,
        Depends(
            mutation_params("DELETE /api/v1/settings/providers/{name}/credential", idempotent=False)
        ),
    ],
    settings: Annotated[Settings, Depends(get_settings)],
    pipeline: Annotated[Pipeline, Depends(get_pipeline)],
) -> Response:
    """Remove the key saved in Settings (no-op when none is saved). Read-only while
    ``TMDB_API_KEY`` is set. Unless ``PROVIDERS_ENABLED`` is set, this also switches the
    provider off (audited as ``settings.updated`` on ``providers.<name>.enabled``)."""
    command = SetProviderCredential(
        settings, _policy(request, name), None, providers=_policies(request)
    )
    return outcome_response(pipeline.run(command, actor, mutation.options))
