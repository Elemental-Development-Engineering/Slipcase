"""The TMDB adapter (M4-03; spec §5.2 step 5 and §6.3, ADR-0005).

The Movie Database (https://www.themoviedb.org) describes **works** (a film, a TV series). It
knows nothing about pressings: a TMDB id never identifies a retail disc, so this adapter

* produces **Work-level candidates only** (``candidate_kind = "WORK"``): ``work.title``,
  ``work.description``, ``work.original_year``, ``work.primary_language`` and ``work.creators``
  (directors of a film, creators of a series, from the details record). It **never** suggests a
  ``release.*`` field (format, region, packaging, edition, publisher, identifiers) and
  :meth:`TmdbProvider.fetch_release_if_available` always answers ``None``;
* never claims a UPC/EAN → pressing match: it does not accept barcode schemes at all, so a disc
  scan stays provisional until a person confirms format, packaging and region;
* stays at most ``PROBABLE_WORK`` for a title search (``TITLE_ONLY`` when the title differs); only a
  lookup by a stored ``TMDB_MOVIE`` / ``TMDB_TV`` id is ``EXACT_IDENTIFIER`` (for the Work).

**Credential.** Each installation supplies its own key (spec §6.3): ``TMDB_API_KEY`` in the
environment, else the key an admin saved in Settings → Metadata sources (``$DATA_DIR/secrets/``,
see :mod:`accession.services.provider_credentials`), read on every call. A v4 *API Read
Access Token* (a JWT, starts with ``eyJ``) is sent as ``Authorization: Bearer``; a v3 API key is
sent as the ``api_key`` query parameter, which the outbound client never logs and which is never
part of a cache key or provenance URL. Without a key the provider is not enabled (the service
reports ``missing_credentials``) and a direct call raises
:class:`~accession.providers.base.ProviderDisabled`.

**Attribution** (TMDB terms): "This product uses the TMDB API but is not endorsed or certified by
TMDB." and the TMDB logo linking to https://www.themoviedb.org, shown wherever TMDB data appears.
The text and the terms URL are in the policy, so every candidate's provenance carries them and
``GET /settings`` lists them per provider (api-contract §11).

Provider ids are ``movie:<id>`` and ``tv:<id>`` (TMDB ids overlap between the two kinds).
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any, Final

from accession.providers.base import (
    ConfidenceCategory,
    ImagePolicy,
    ImageRef,
    ProviderCandidate,
    ProviderDisabled,
    ProviderPolicy,
    ProviderTimedOut,
    SuggestedField,
    WorkQuery,
)
from accession.providers.context import FetchResult, ProviderContext
from accession.providers.normalize import clamp, language_tag, normalize_title, year_of

__all__ = ["API_HOST", "IMAGE_HOST", "TMDB_ATTRIBUTION", "TmdbProvider"]

NAME: Final = "tmdb"
API_HOST: Final = "api.themoviedb.org"
IMAGE_HOST: Final = "image.tmdb.org"
BASE: Final = f"https://{API_HOST}/3"
TMDB_ATTRIBUTION: Final = "This product uses the TMDB API but is not endorsed or certified by TMDB."
TERMS_URL: Final = "https://www.themoviedb.org/api-terms-of-use"
CREDENTIAL: Final = "tmdb_api_key"
LANGUAGE: Final = "en-US"

_ITEM: Final = re.compile(r"^(movie|tv):([1-9][0-9]{0,9})$")
_ID: Final = re.compile(r"^[1-9][0-9]{0,9}$")
_SCHEMES: Final = {"TMDB_MOVIE": "movie", "TMDB_TV": "tv"}
_KIND_OF_TYPE: Final = {"FILM": "movie", "TV_SERIES": "tv"}
MAX_CREATORS: Final = 5


class TmdbProvider:
    """Adapter for TMDB API v3 (movie and TV search and details)."""

    def __init__(self) -> None:
        self.policy = ProviderPolicy(
            name=NAME,
            display_name="The Movie Database (TMDB)",
            media_types=("FILM", "TV_SERIES"),
            identifier_schemes=tuple(_SCHEMES),
            hosts=(API_HOST,),
            requires_credentials=(CREDENTIAL,),
            # TMDB documents a soft limit around 40-50 requests a second; stay far below it.
            rate_limit=60,
            rate_window=60.0,
            min_interval=0.25,
            attribution=TMDB_ATTRIBUTION,
            terms_url=TERMS_URL,
            images=ImagePolicy(allowed=True, hosts=(IMAGE_HOST,), attribution_required=True),
        )

    # ------------------------------------------------------------------ http

    def _get(
        self,
        ctx: ProviderContext,
        path: str,
        cache_key: str,
        params: dict[str, str] | None = None,
    ) -> FetchResult:
        key = ctx.credential(CREDENTIAL)
        if not key:
            raise ProviderDisabled(
                NAME, "TMDB needs an API key (save one in Settings or set TMDB_API_KEY)"
            )
        query, headers = self._auth(key, params)
        return ctx.get_json(
            f"{BASE}{path}", cache_key=cache_key, params=query, headers=headers, authenticated=True
        )

    @staticmethod
    def _auth(
        key: str, params: dict[str, str] | None = None
    ) -> tuple[dict[str, str], dict[str, str]]:
        query = dict(params or {})
        headers: dict[str, str] = {}
        if key.startswith("eyJ") and key.count(".") == 2:  # a v4 read access token (JWT)
            headers["Authorization"] = f"Bearer {key}"
        else:
            query["api_key"] = key
        return query, headers

    def check_credential(self, ctx: ProviderContext, key: str) -> None:
        """Prove ``key`` works with one cheap authenticated call (``GET /3/configuration``),
        before Settings stores it. Raises like :meth:`ProviderContext.check_key`."""
        query, headers = self._auth(key)
        ctx.check_key(f"{BASE}/configuration", params=query, headers=headers)

    # ------------------------------------------------------------------ normalization

    @staticmethod
    def _creators(kind: str, details: dict[str, Any]) -> list[dict[str, str]]:
        names: list[str] = []
        if kind == "movie":
            credits = details.get("credits")
            crew = credits.get("crew") if isinstance(credits, dict) else None
            for member in crew if isinstance(crew, list) else []:
                if isinstance(member, dict) and member.get("job") == "Director":
                    name = clamp(member.get("name"), 300)
                    if name and name not in names:
                        names.append(name)
        else:
            for member in details.get("created_by") or []:
                name = clamp(member.get("name"), 300) if isinstance(member, dict) else None
                if name and name not in names:
                    names.append(name)
        role = "DIRECTOR" if kind == "movie" else "CREATOR"
        return [{"name": n, "role": role} for n in names[:MAX_CREATORS]]

    def _candidate(
        self,
        kind: str,
        item: dict[str, Any],
        fetched: FetchResult,
        confidence: ConfidenceCategory,
        *,
        lookup: tuple[str, str] | None = None,
        creators: bool = False,
    ) -> ProviderCandidate | None:
        raw_id = item.get("id")
        if not isinstance(raw_id, int) or isinstance(raw_id, bool) or raw_id < 1:
            return None
        title_key, date_key = (
            ("title", "release_date") if kind == "movie" else ("name", "first_air_date")
        )
        suggested: dict[str, SuggestedField] = {}
        title = clamp(item.get(title_key), 500)
        if title:
            suggested["work.title"] = SuggestedField(title, f"{title_key}: {title}", confidence)
        overview = clamp(item.get("overview"), 10_000)
        if overview:
            suggested["work.description"] = SuggestedField(overview, overview, confidence)
        year = year_of(item.get(date_key))
        if year is not None:
            suggested["work.original_year"] = SuggestedField(
                year, f"{date_key}: {item.get(date_key)}", confidence
            )
        tag = language_tag(item.get("original_language"))
        if tag:
            suggested["work.primary_language"] = SuggestedField(
                tag, f"original_language: {item.get('original_language')}", confidence
            )
        if creators:
            found = self._creators(kind, item)
            if found:
                suggested["work.creators"] = SuggestedField(
                    found,
                    ", ".join(f"{c['name']} ({c['role'].lower()})" for c in found),
                    confidence,
                )
        return ProviderCandidate(
            provider=NAME,
            provider_item_id=f"{kind}:{raw_id}",
            candidate_kind="WORK",  # TMDB describes works, never a pressing
            confidence=confidence,
            suggested=suggested,
            provenance=fetched.provenance(self.policy),
            lookup=lookup,
            cache_key=fetched.cache_key,
        )

    def _details(
        self, ctx: ProviderContext, kind: str, item_id: str
    ) -> tuple[dict[str, Any], FetchResult] | None:
        params = {"language": LANGUAGE}
        if kind == "movie":
            params["append_to_response"] = "credits"
        fetched = self._get(ctx, f"/{kind}/{item_id}", f"{kind}:{item_id}", params)
        if not fetched.found or not isinstance(fetched.payload, dict):
            return None
        return fetched.payload, fetched

    # ------------------------------------------------------------------ the protocol

    def lookup_identifier(
        self, ctx: ProviderContext, scheme: str, value: str
    ) -> Sequence[ProviderCandidate]:
        kind = _SCHEMES.get(scheme)
        if kind is None or not _ID.match(value):
            return []  # barcodes (UPC/EAN/ISBN) are not TMDB identifiers, by design
        found = self._details(ctx, kind, value)
        if found is None:
            return []
        candidate = self._candidate(
            kind, found[0], found[1], "EXACT_IDENTIFIER", lookup=(scheme, value), creators=True
        )
        return [candidate] if candidate else []

    def search_work(self, ctx: ProviderContext, query: WorkQuery) -> Sequence[ProviderCandidate]:
        kinds = (
            [_KIND_OF_TYPE[query.work_type]]
            if query.work_type in _KIND_OF_TYPE
            else ["movie", "tv"]
            if query.work_type is None
            else []
        )
        wanted = normalize_title(query.query)
        ranked: list[tuple[int, ProviderCandidate]] = []
        for kind in kinds:
            params = {"query": query.query, "language": LANGUAGE, "include_adult": "false"}
            key = f"search:{kind}:" + json.dumps({"q": query.query}, sort_keys=True)
            try:
                fetched = self._get(ctx, f"/search/{kind}", key, params)
            except ProviderTimedOut:
                if ranked:
                    break  # out of time after the first kind: return what it found
                raise
            results = (
                fetched.payload.get("results")
                if fetched.found and isinstance(fetched.payload, dict)
                else None
            )
            for item in results if isinstance(results, list) else []:
                if not isinstance(item, dict):
                    continue
                title_key = "title" if kind == "movie" else "name"
                original_key = "original_title" if kind == "movie" else "original_name"
                titles = {normalize_title(str(item.get(title_key) or "")),
                          normalize_title(str(item.get(original_key) or ""))}  # fmt: skip
                # An exact title is "probable", never "exact": a title is not an identifier.
                confidence: ConfidenceCategory = (
                    "PROBABLE_WORK" if wanted and wanted in titles else "TITLE_ONLY"
                )
                candidate = self._candidate(kind, item, fetched, confidence)
                if candidate is None:
                    continue
                date = item.get("release_date" if kind == "movie" else "first_air_date")
                year_off = query.year is not None and year_of(date) != query.year
                ranked.append(
                    (
                        (0 if confidence == "PROBABLE_WORK" else 2) + (1 if year_off else 0),
                        candidate,
                    )
                )
        ranked.sort(key=lambda pair: pair[0])  # stable: TMDB's popularity order within a rank
        return [candidate for _rank, candidate in ranked][: query.limit]

    def fetch_work(self, ctx: ProviderContext, provider_item_id: str) -> ProviderCandidate | None:
        match = _ITEM.match(provider_item_id)
        if match is None:
            return None
        found = self._details(ctx, match.group(1), match.group(2))
        if found is None:
            return None
        return self._candidate(match.group(1), found[0], found[1], "PROBABLE_WORK", creators=True)

    def fetch_release_if_available(
        self, ctx: ProviderContext, provider_item_id: str
    ) -> ProviderCandidate | None:
        """TMDB has no pressings: there is never a Release to offer."""
        return None

    def resolve_image(self, ctx: ProviderContext, provider_item_id: str) -> ImageRef | None:
        match = _ITEM.match(provider_item_id)
        if match is None:
            return None
        found = self._details(ctx, match.group(1), match.group(2))
        poster = found[0].get("poster_path") if found else None
        if not isinstance(poster, str) or not re.fullmatch(
            r"/[A-Za-z0-9_-]{1,100}\.(?:jpg|png)", poster
        ):
            return None
        return ImageRef(
            provider=NAME,
            url=f"https://{IMAGE_HOST}/t/p/w780{poster}",
            attribution=TMDB_ATTRIBUTION,
        )
