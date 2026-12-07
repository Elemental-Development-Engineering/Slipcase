"""HTTP side of the mutation pipeline: query/header parsing, fingerprints, responses.

Use :func:`mutation_params` as a dependency on every mutating route::

    @router.patch("/settings")
    def patch_settings(
        body: SettingsPatch,
        mutation: Annotated[MutationRequest, Depends(mutation_params("PATCH /api/v1/settings"))],
        actor: Annotated[Actor, Depends(require_scope(Scope.ADMIN))],
        pipeline: Annotated[Pipeline, Depends(get_pipeline)],
    ) -> JSONResponse:
        outcome = pipeline.run(UpdateSettings(...), actor, mutation.options)
        return outcome_response(outcome)

It enforces api-contract §1 "Writes": unknown query parameters give ``422`` (so ``dryrun=true``
cannot turn into a real write), booleans accept only ``true``/``false``, ``review_fallback`` only
``proposal``, and ``Idempotency-Key`` is validated (or refused with ``idempotency_not_supported``
on secret-bearing routes). The fingerprint is computed from the parsed JSON body as sent.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, replace
from typing import Annotated, Any, Literal

from fastapi import Header, Query, Request
from fastapi.responses import JSONResponse, Response

from accession.errors import FieldError, validation_failed
from accession.services import idempotency
from accession.services.pipeline import MutationOptions, MutationOutcome

__all__ = ["MutationRequest", "mutation_params", "outcome_response", "with_fingerprint"]

BASE_QUERY = frozenset({"dry_run", "review_fallback"})
BOOLEAN_QUERY = frozenset({"dry_run"})


@dataclass(frozen=True, slots=True)
class MutationRequest:
    options: MutationOptions
    body: Any
    query: dict[str, str]


def _parse_bool(name: str, value: str) -> bool:
    if value == "true":
        return True
    if value == "false":
        return False
    raise validation_failed(
        [FieldError(("query", name), "invalid_boolean", f"{name} must be 'true' or 'false'.")]
    )


def mutation_params(
    operation: str,
    *,
    extra_query: Iterable[str] = (),
    boolean_query: Iterable[str] = (),
    idempotent: bool = True,
    read_body: bool = True,
) -> Callable[..., Awaitable[MutationRequest]]:
    """Build the dependency for ``operation`` (``"<METHOD> <route template>"``).

    ``extra_query`` names route-specific, mutation-relevant query parameters (they are part of
    the idempotency fingerprint); ``boolean_query`` marks which of them are strict booleans.
    ``read_body=False`` (a streamed multipart upload) leaves the body unread; the route then
    computes the fingerprint itself (:func:`with_fingerprint`).
    """
    method, _, route = operation.partition(" ")
    allowed = BASE_QUERY | frozenset(extra_query)
    booleans = BOOLEAN_QUERY | frozenset(boolean_query)

    async def dependency(
        request: Request,
        dry_run: Annotated[bool, Query(description="Validate, then roll back (D18).")] = False,
        review_fallback: Annotated[
            Literal["proposal"] | None,
            Query(description="File a proposal (202) instead of 403 REVIEW_REQUIRED."),
        ] = None,
        idempotency_key: Annotated[
            str | None,
            Header(alias="Idempotency-Key", description="1-200 visible ASCII characters."),
        ] = None,
    ) -> MutationRequest:
        errors: list[FieldError] = []
        query: dict[str, str] = {}
        for name, value in request.query_params.multi_items():
            if name not in allowed:
                errors.append(
                    FieldError(
                        ("query", name),
                        "unknown_query_parameter",
                        f"Unknown query parameter {name!r}.",
                    )
                )
            elif name in query:
                errors.append(
                    FieldError(
                        ("query", name), "duplicate_query_parameter", f"{name!r} given twice."
                    )
                )
            else:
                query[name] = value
        if errors:
            raise validation_failed(errors)
        is_dry_run = False
        for name in booleans & set(query):
            parsed = _parse_bool(name, query[name])
            if name == "dry_run":
                is_dry_run = parsed
        if not idempotent and idempotency_key is not None:
            raise validation_failed(
                [
                    FieldError(
                        ("header", "Idempotency-Key"),
                        "idempotency_not_supported",
                        "This route does not accept Idempotency-Key (its response holds a secret).",
                    )
                ]
            )
        if idempotency_key is not None:
            idempotency.validate_key(idempotency_key)
        body: Any = None
        if read_body:
            raw = await request.body()
            try:
                body = json.loads(raw) if raw else None
            except ValueError:
                body = None  # FastAPI reports the malformed body itself
        fingerprint = None
        if idempotency_key is not None and read_body:
            fingerprint = idempotency.fingerprint(
                method=method,
                route=route,
                path_params=dict(request.path_params),
                body=body,
                query={k: v for k, v in query.items() if k != "dry_run"},
            )
        state = request.scope.get("state") or {}
        options = MutationOptions(
            operation=operation,
            request_id=state.get("request_id"),
            idempotency_key=idempotency_key,
            fingerprint=fingerprint,
            dry_run=is_dry_run,
            review_fallback="proposal" if query.get("review_fallback") == "proposal" else None,
        )
        return MutationRequest(options=options, body=body, query=query)

    return dependency


def with_fingerprint(
    mutation: MutationRequest, path_params: dict[str, Any], body: Any
) -> MutationOptions:
    """The options with the fingerprint of ``body`` (for ``read_body=False`` routes); no-op
    without an ``Idempotency-Key``."""
    options = mutation.options
    if options.idempotency_key is None:
        return options
    method, _, route = options.operation.partition(" ")
    fingerprint = idempotency.fingerprint(
        method=method,
        route=route,
        path_params=path_params,
        body=body,
        query={k: v for k, v in mutation.query.items() if k != "dry_run"},
    )
    return replace(options, fingerprint=fingerprint)


def outcome_response(outcome: MutationOutcome) -> Response:
    headers = dict(outcome.headers)
    if outcome.status == 204:
        return Response(status_code=204, headers=headers)
    return JSONResponse(outcome.body, status_code=outcome.status, headers=headers)
