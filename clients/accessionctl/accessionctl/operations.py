"""One function per REST route used by the CLI. No argparse, no printing.

Reusable by the future ``accessionctl mcp`` bridge.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from urllib.parse import quote

from accessionctl.client import AccessionClient, ApiError, ApiResponse, JsonObject

_KEY_CHARS = frozenset(chr(c) for c in range(0x21, 0x7F))


def new_idempotency_key() -> str:
    return str(uuid.uuid4())


def validate_idempotency_key(key: str) -> str:
    """Contract section 1.1: 1-200 visible ASCII characters."""
    if not 1 <= len(key) <= 200 or not set(key) <= _KEY_CHARS:
        raise ValueError("idempotency key must be 1-200 visible ASCII characters")
    return key


Params = dict[str, str | int]


def parse_revision(value: str) -> int:
    """Accept ``3``, ``"3"`` or ``W/"3"`` (an ETag copied from a response) as a revision."""
    text = value.strip()
    if text.startswith("W/"):
        text = text[2:]
    text = text.strip('"')
    if not text.isdigit():
        raise ValueError('--if-match must be a revision number such as 3 or "3"')
    return int(text)


def path_of(template: str, *ids: str) -> str:
    """``path_of("/api/v1/works/{}", id)`` with each id percent-encoded."""
    return template.format(*(quote(i, safe="") for i in ids))


def read(
    client: AccessionClient, path: str, params: Mapping[str, str | int] | None = None
) -> ApiResponse:
    """Generic GET used by every M2 read route (api-contract section 8.25)."""
    return client.request("GET", path, params=params)


def read_text(client: AccessionClient, path: str) -> ApiResponse:
    return client.request("GET", path, text=True)


def current_revision(client: AccessionClient, path: str) -> int:
    """GET the resource and return its ``revision`` (the fetch behind ``edit --latest``)."""
    body = client.request("GET", path).body
    revision = body.get("revision")
    if not isinstance(revision, int) or isinstance(revision, bool):
        raise ApiError(
            200, "CLIENT_INVALID_RESPONSE", "the resource has no integer revision to edit against"
        )
    return revision


def write(
    client: AccessionClient,
    method: str,
    path: str,
    body: JsonObject | None,
    *,
    idempotency_key: str,
    dry_run: bool = False,
    if_match: int | None = None,
    review_fallback: bool = False,
) -> ApiResponse:
    """A mutating call: ``Idempotency-Key`` always, ``dry_run=true`` only when asked,
    ``If-Match`` only when a revision is given, ``review_fallback=proposal`` only when asked
    (a review-required write then answers ``202 ProposalFiled`` instead of ``403``)."""
    headers = {"Idempotency-Key": idempotency_key}
    if if_match is not None:
        headers["If-Match"] = f'"{if_match}"'
    params: Params | None = {"dry_run": "true"} if dry_run else None
    if review_fallback:
        params = {**(params or {}), "review_fallback": "proposal"}
    return client.request(method, path, params=params, json_body=body, headers=headers)


def edit(
    client: AccessionClient,
    path: str,
    patch: JsonObject,
    *,
    idempotency_key: str,
    dry_run: bool = False,
    if_match: int | None = None,
    latest: bool = False,
    review_fallback: bool = False,
) -> ApiResponse:
    """PATCH ``path`` against a known revision (``if_match``): a concurrent change gives 409.

    ``latest=True`` fetches the current revision first, which makes the edit last-writer-wins
    (it overwrites concurrent changes). One of the two is required."""
    if if_match is None:
        if not latest:
            raise ValueError("an edit needs if_match=REVISION or latest=True")
        if_match = current_revision(client, path)
    return write(
        client,
        "PATCH",
        path,
        patch,
        idempotency_key=idempotency_key,
        dry_run=dry_run,
        if_match=if_match,
        review_fallback=review_fallback,
    )


def auth_me(client: AccessionClient) -> ApiResponse:
    return client.request("GET", "/api/v1/auth/me")


def search_works(
    client: AccessionClient,
    query: str,
    types: Sequence[str] = (),
    limit: int | None = None,
    offset: int | None = None,
) -> ApiResponse:
    params: dict[str, str | int] = {"q": query}
    if types:
        params["type"] = ",".join(types)
    if limit is not None:
        params["limit"] = limit
    if offset is not None:
        params["offset"] = offset
    return client.request("GET", "/api/v1/search", params=params)


def get_work(client: AccessionClient, work_id: str) -> ApiResponse:
    return client.request("GET", f"/api/v1/works/{quote(work_id, safe='')}")


def create_catalog_entry(
    client: AccessionClient,
    entry: JsonObject,
    *,
    idempotency_key: str,
    dry_run: bool = False,
    review_fallback: bool = False,
) -> ApiResponse:
    # dry_run is only ever sent as "true"; a real write carries no dry_run parameter at all.
    params: dict[str, str | int] | None = {"dry_run": "true"} if dry_run else None
    if review_fallback:
        params = {**(params or {}), "review_fallback": "proposal"}
    return client.request(
        "POST",
        "/api/v1/catalog-entries",
        params=params,
        json_body=entry,
        headers={"Idempotency-Key": idempotency_key},
    )


def create_proposal(
    client: AccessionClient,
    proposal: JsonObject,
    *,
    idempotency_key: str,
    dry_run: bool = False,
) -> ApiResponse:
    return write(
        client,
        "POST",
        "/api/v1/proposals",
        proposal,
        idempotency_key=idempotency_key,
        dry_run=dry_run,
    )


def withdraw_proposal(
    client: AccessionClient,
    proposal_id: str,
    note: str | None,
    *,
    idempotency_key: str,
    dry_run: bool = False,
    if_match: int | None = None,
) -> ApiResponse:
    return write(
        client,
        "POST",
        path_of("/api/v1/proposals/{}/withdraw", proposal_id),
        {"note": note} if note else {},
        idempotency_key=idempotency_key,
        dry_run=dry_run,
        if_match=if_match,
    )
