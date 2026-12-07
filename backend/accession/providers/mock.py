"""A deterministic mock provider (tests, demos): a real adapter over a fake HTTP server.

:class:`MockProvider` is an ordinary :class:`~accession.providers.base.ProviderAdapter`: it fetches
through :class:`~accession.providers.context.ProviderContext`, so the outbound policy, throttle,
cache and provenance code all run. :class:`MockServer` serves its records from an
``httpx.MockTransport`` (no network) and records every request it receives::

    server = MockServer([MockRecord("m-1", "BOOK", "Dune", identifiers=[("ISBN_13", "978…")])])
    service = ProviderService(db, settings, ProviderRegistry(MockProvider()),
                              http=server.client())

Endpoints (host ``metadata.mock.test``): ``/identifiers/{scheme}/{value}``, ``/search``,
``/works/{id}``, ``/releases/{id}``; covers on ``covers.mock.test``. It is never registered by
``create_app``; tests install it with :func:`accession.providers.install_provider_service`.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, ClassVar, Final

import httpx

from accession.providers.base import (
    ConfidenceCategory,
    ImagePolicy,
    ImageRef,
    ProviderCandidate,
    ProviderPolicy,
    SuggestedField,
    WorkQuery,
)
from accession.providers.context import FetchResult, ProviderContext
from accession.providers.http import OutboundClient

__all__ = ["MOCK_HOST", "MockProvider", "MockRecord", "MockServer"]

MOCK_HOST: Final = "metadata.mock.test"
MOCK_COVERS_HOST: Final = "covers.mock.test"
#: What the fake resolver answers for the mock hosts (a public documentation-range address
#: would be "reserved", so a globally routable one is used; nothing ever connects to it).
MOCK_ADDRESS: Final = "93.184.216.34"


@dataclass(frozen=True, slots=True)
class MockRecord:
    item_id: str
    work_type: str
    title: str
    creators: tuple[str, ...] = ()
    year: int | None = None
    publisher: str | None = None
    language: str | None = None
    description: str | None = None
    identifiers: tuple[tuple[str, str], ...] = ()
    cover: bool = False

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.item_id,
            "type": self.work_type,
            "title": self.title,
            "authors": list(self.creators),
            "year": self.year,
            "publisher": self.publisher,
            "language": self.language,
            "description": self.description,
            "identifiers": [{"scheme": s, "value": v} for s, v in self.identifiers],
            "cover": f"https://{MOCK_COVERS_HOST}/{self.item_id}.jpg" if self.cover else None,
        }


@dataclass
class MockServer:
    """The fake provider API. ``fail_status`` makes every metadata request answer that status
    (``503``, ``429`` …); ``requests`` lists the URLs received."""

    records: list[MockRecord] = field(default_factory=list)
    fail_status: int | None = None
    retry_after: str | None = None
    requests: list[str] = field(default_factory=list)

    def _json(self, status: int, body: Any) -> httpx.Response:
        return httpx.Response(
            status,
            content=json.dumps(body).encode(),
            headers={"content-type": "application/json"},
        )

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(str(request.url))
        if request.url.host == MOCK_COVERS_HOST:
            return httpx.Response(
                200, content=b"\xff\xd8\xff", headers={"content-type": "image/jpeg"}
            )
        if self.fail_status is not None:
            headers = {"retry-after": self.retry_after} if self.retry_after else {}
            return httpx.Response(self.fail_status, headers=headers)
        parts = [p for p in request.url.path.split("/") if p]
        if parts[:1] == ["identifiers"] and len(parts) == 3:
            scheme, value = parts[1], parts[2]
            items = [r.to_json() for r in self.records if (scheme, value) in r.identifiers]
            return self._json(200, {"items": items}) if items else self._json(404, {})
        if parts == ["search"]:
            q = request.url.params.get("q", "").lower()
            kind = request.url.params.get("type")
            items = [
                r.to_json()
                for r in self.records
                if q in r.title.lower() and (kind is None or r.work_type == kind)
            ]
            return self._json(200, {"items": items})
        if parts[:1] in (["works"], ["releases"]) and len(parts) == 2:
            for record in self.records:
                if record.item_id == parts[1] and (parts[0] == "works" or record.publisher):
                    return self._json(200, record.to_json())
            return self._json(404, {})
        return self._json(404, {})

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    def client(self) -> OutboundClient:
        return OutboundClient(transport=self.transport(), resolver=lambda _host: [MOCK_ADDRESS])


def _creators(names: Iterable[str], work_type: str) -> list[dict[str, str]]:
    role = "AUTHOR" if work_type == "BOOK" else "DIRECTOR"
    return [{"name": n, "role": role} for n in names]


class MockProvider:
    """A provider adapter for the :class:`MockServer` API."""

    DEFAULT_NAME: ClassVar[str] = "mock"

    def __init__(
        self,
        name: str = DEFAULT_NAME,
        *,
        media_types: Sequence[str] = ("BOOK", "FILM", "TV_SERIES"),
        identifier_schemes: Sequence[str] = ("ISBN_10", "ISBN_13", "UPC_A", "EAN_13"),
        requires_credentials: Sequence[str] = (),
        rate_limit: int = 1000,
    ) -> None:
        self.policy = ProviderPolicy(
            name=name,
            display_name="Mock provider",
            media_types=tuple(media_types),
            identifier_schemes=tuple(identifier_schemes),
            hosts=(MOCK_HOST,),
            requires_credentials=tuple(requires_credentials),
            rate_limit=rate_limit,
            attribution="Data from the Accession mock provider",
            terms_url=f"https://{MOCK_HOST}/terms",
            images=ImagePolicy(allowed=True, hosts=(MOCK_COVERS_HOST,)),
        )

    # ------------------------------------------------------------------ normalization

    def _candidate(
        self,
        item: dict[str, Any],
        fetched: FetchResult,
        confidence: ConfidenceCategory,
        *,
        lookup: tuple[str, str] | None = None,
        release: bool = True,
    ) -> ProviderCandidate:
        work_type = str(item.get("type") or "BOOK")
        suggested: dict[str, SuggestedField] = {}

        def put(key: str, value: Any, evidence: Any) -> None:
            if value not in (None, "", []):
                suggested[key] = SuggestedField(value, str(evidence), confidence)

        put("work.title", item.get("title"), f"title: {item.get('title')}")
        put(
            "work.creators",
            _creators(item.get("authors") or [], work_type),
            f"authors: {', '.join(item.get('authors') or [])}",
        )
        put("work.original_year", item.get("year"), f"year: {item.get('year')}")
        put("work.primary_language", item.get("language"), f"language: {item.get('language')}")
        put("work.description", item.get("description"), str(item.get("description")))
        has_release = release and bool(item.get("publisher"))
        if has_release:
            put(
                "release.publisher_or_studio",
                item.get("publisher"),
                f"publisher: {item.get('publisher')}",
            )
            put("release.release_year", item.get("year"), f"year: {item.get('year')}")
            identifiers = [
                {"scheme": i["scheme"], "value": i["value"]} for i in item.get("identifiers") or []
            ]
            put(
                "release.identifiers",
                identifiers,
                ", ".join(f"{i['scheme']} {i['value']}" for i in identifiers),
            )
        return ProviderCandidate(
            provider=self.policy.name,
            provider_item_id=str(item["id"]),
            candidate_kind="WORK_AND_RELEASE" if has_release else "WORK",
            confidence=confidence,
            suggested=suggested,
            provenance=fetched.provenance(self.policy),
            lookup=lookup,
            cache_key=fetched.cache_key,
        )

    # ------------------------------------------------------------------ the protocol

    def _url(self, *path: str) -> str:
        return f"https://{MOCK_HOST}/" + "/".join(path)

    def _get(
        self,
        ctx: ProviderContext,
        url: str,
        *,
        cache_key: str,
        params: dict[str, str] | None = None,
    ) -> FetchResult:
        """Like a keyed adapter (TMDB): a provider built with ``requires_credentials`` sends
        them (``X-Mock-Key``) and says so, so a ``401`` is a verdict on that key."""
        keys = [k for k in (ctx.credential(n) for n in self.policy.requires_credentials) if k]
        headers = {"X-Mock-Key": keys[0]} if keys else None
        return ctx.get_json(
            url, cache_key=cache_key, params=params, headers=headers, authenticated=bool(keys)
        )

    def lookup_identifier(
        self, ctx: ProviderContext, scheme: str, value: str
    ) -> Sequence[ProviderCandidate]:
        fetched = self._get(
            ctx, self._url("identifiers", scheme, value), cache_key=f"id:{scheme}:{value}"
        )
        if not fetched.found:
            return []
        return [
            self._candidate(item, fetched, "EXACT_IDENTIFIER", lookup=(scheme, value))
            for item in fetched.payload.get("items", [])
        ]

    def search_work(self, ctx: ProviderContext, query: WorkQuery) -> Sequence[ProviderCandidate]:
        params = {"q": query.query}
        if query.work_type:
            params["type"] = query.work_type
        key = "search:" + json.dumps(params, sort_keys=True)
        fetched = self._get(ctx, self._url("search"), cache_key=key, params=params)
        if not fetched.found:
            return []
        items = list(fetched.payload.get("items", []))
        if query.year is not None:  # a ranking hint, not a filter (years are often off by one)
            items.sort(key=lambda item: item.get("year") != query.year)
        out: list[ProviderCandidate] = []
        for item in items:
            exact = str(item.get("title", "")).lower() == query.query.lower()
            confidence: ConfidenceCategory = "PROBABLE_WORK" if exact else "TITLE_ONLY"
            out.append(self._candidate(item, fetched, confidence, release=False))
        return out[: query.limit]

    def fetch_work(self, ctx: ProviderContext, provider_item_id: str) -> ProviderCandidate | None:
        fetched = self._get(
            ctx, self._url("works", provider_item_id), cache_key=f"work:{provider_item_id}"
        )
        if not fetched.found:
            return None
        return self._candidate(fetched.payload, fetched, "PROBABLE_WORK", release=False)

    def fetch_release_if_available(
        self, ctx: ProviderContext, provider_item_id: str
    ) -> ProviderCandidate | None:
        fetched = self._get(
            ctx, self._url("releases", provider_item_id), cache_key=f"release:{provider_item_id}"
        )
        if not fetched.found:
            return None
        return self._candidate(fetched.payload, fetched, "UNVERIFIED_RELEASE")

    def resolve_image(self, ctx: ProviderContext, provider_item_id: str) -> ImageRef | None:
        fetched = self._get(
            ctx, self._url("works", provider_item_id), cache_key=f"work:{provider_item_id}"
        )
        cover = fetched.payload.get("cover") if fetched.found else None
        if not cover:
            return None
        return ImageRef(
            provider=self.policy.name, url=str(cover), attribution=self.policy.attribution
        )
