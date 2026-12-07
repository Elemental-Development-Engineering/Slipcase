"""The Open Library adapter (M4-02; spec §6.3, plan §10.1).

Open Library (https://openlibrary.org) is the primary book provider. It needs no credentials; the
operator may set ``OPENLIBRARY_CONTACT`` (an e-mail or URL), which is appended to the
``User-Agent`` so Open Library can reach whoever runs this installation.

**What a candidate honestly claims** (ADR-0005):

* An **ISBN (or Open Library edition) lookup** that finds an edition is an *edition-level*
  candidate: ``candidate_kind = "WORK_AND_RELEASE"``, overall confidence ``EXACT_IDENTIFIER``. The
  edition's own facts (title, authors, publisher, date, language, identifiers) carry
  ``EXACT_IDENTIFIER``; facts read from the Work record it belongs to (description, first
  publication year) carry ``PROBABLE_WORK``, because Open Library groups editions into Works by
  curation, not by identifier.
* A **title/author search** only ever yields Work-level candidates (``candidate_kind = "WORK"``,
  title, creators and first publication year; never a Release field). An exact title (and creator,
  when one was given) is ``PROBABLE_WORK``; anything else is ``TITLE_ONLY``. Search never says
  ``EXACT_IDENTIFIER``, and never claims an edition from a Work match.
* ``fetch_release_if_available`` on an edition id is ``UNVERIFIED_RELEASE`` (``candidate_kind``
  ``RELEASE``): an edition that exists, not proof that it is the copy on the shelf.

Only :data:`~accession.providers.base.SUGGESTIBLE_FIELDS` are produced, each with the provider
text it came from as evidence. Provider ids: works ``OL…W`` and editions ``OL…M`` (stored as
``OPEN_LIBRARY_WORK`` / ``OPEN_LIBRARY_EDITION``; the edition id is also suggested in
``release.identifiers``).

Images: covers are served from ``covers.openlibrary.org``, which redirects to ``archive.org``
(and from there to a per-item ``ia<N>.us.archive.org`` server). Redirects must stay on the
image policy's exact host list, so the per-item hosts cannot be listed here; see ``IMAGE_HOSTS``.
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
    ProviderPolicy,
    ProviderUnavailable,
    SuggestedField,
    WorkQuery,
)
from accession.providers.context import FetchResult, ProviderContext
from accession.providers.http import USER_AGENT
from accession.providers.normalize import (
    clamp,
    iso_date,
    language_tag,
    normalize_title,
    text_of,
    year_of,
)

__all__ = ["IMAGE_HOSTS", "OPENLIBRARY_HOST", "OpenLibraryProvider"]

NAME: Final = "openlibrary"
OPENLIBRARY_HOST: Final = "openlibrary.org"
COVERS_HOST: Final = "covers.openlibrary.org"
BASE: Final = f"https://{OPENLIBRARY_HOST}"
#: ``covers.openlibrary.org`` answers 302 to ``archive.org/download/…``, which answers 302 to
#: ``ia<N>.us.archive.org/view_archive.php?…`` (checked against the live service). The last hop's
#: host varies per item, so the third hop is covered by a one-label suffix entry
#: (``.us.archive.org`` matches ``ia800204.us.archive.org``, never the bare suffix or deeper names).
IMAGE_HOSTS: Final = (COVERS_HOST, "archive.org", ".us.archive.org")
ATTRIBUTION: Final = "Data from Open Library (openlibrary.org)"
TERMS_URL: Final = "https://openlibrary.org/developers/api"

_WORK_ID: Final = re.compile(r"^OL[1-9][0-9]{0,15}W$")
_EDITION_ID: Final = re.compile(r"^OL[1-9][0-9]{0,15}M$")
_AUTHOR_ID: Final = re.compile(r"^OL[1-9][0-9]{0,15}A$")
_ISBN: Final = re.compile(r"^(?:[0-9]{9}[0-9Xx]|[0-9]{13})$")
MAX_AUTHORS: Final = 3
SEARCH_FIELDS: Final = "key,title,author_name,first_publish_year,cover_i,edition_count"


def _key_id(value: Any) -> str | None:
    """``{"key": "/works/OL1W"}`` (or the bare key string) to ``OL1W``."""
    if isinstance(value, dict):
        value = value.get("key")
    return value.rsplit("/", 1)[-1] if isinstance(value, str) and "/" in value else None


class OpenLibraryProvider:
    """Adapter for Open Library's JSON endpoints (no API key)."""

    def __init__(self) -> None:
        self.policy = ProviderPolicy(
            name=NAME,
            display_name="Open Library",
            media_types=("BOOK",),
            identifier_schemes=("ISBN_10", "ISBN_13", "OPEN_LIBRARY_EDITION", "OPEN_LIBRARY_WORK"),
            hosts=(OPENLIBRARY_HOST,),
            requires_credentials=(),
            # Identified clients may make ~3 requests a second; stay far below that.
            rate_limit=60,
            rate_window=60.0,
            min_interval=0.5,
            attribution=ATTRIBUTION,
            terms_url=TERMS_URL,
            images=ImagePolicy(allowed=True, hosts=IMAGE_HOSTS, attribution_required=True),
        )

    # ------------------------------------------------------------------ http

    @staticmethod
    def user_agent(ctx: ProviderContext) -> str:
        """Our User-Agent plus the operator's contact (control characters removed)."""
        contact = getattr(ctx.settings, "openlibrary_contact", None)
        cleaned = re.sub(r"[\x00-\x1f\x7f()]+", " ", contact or "").strip()
        if not cleaned:
            return USER_AGENT
        return f"{USER_AGENT.rstrip(')')}; {cleaned[:200]})"

    def _get(
        self,
        ctx: ProviderContext,
        path: str,
        cache_key: str,
        params: dict[str, str] | None = None,
    ) -> FetchResult:
        return ctx.get_json(
            f"{BASE}{path}",
            cache_key=cache_key,
            params=params,
            headers={"User-Agent": self.user_agent(ctx)},
        )

    def _authors(self, ctx: ProviderContext, refs: Any) -> list[str]:
        names: list[str] = []
        for ref in refs if isinstance(refs, list) else []:
            author_id = _key_id(
                ref.get("author") if isinstance(ref, dict) and "author" in ref else ref
            )
            if author_id is None or not _AUTHOR_ID.match(author_id) or len(names) >= MAX_AUTHORS:
                continue
            if ctx.out_of_time():
                break  # optional: the candidate is still useful without (more) creators
            try:
                fetched = self._get(ctx, f"/authors/{author_id}.json", f"author:{author_id}")
            except ProviderUnavailable:
                break  # the candidate is still useful without creators
            name = clamp(fetched.payload.get("name"), 300) if fetched.found else None
            if name and name not in names:
                names.append(name)
        return names

    # ------------------------------------------------------------------ candidates

    def _work_fields(
        self,
        work: dict[str, Any],
        names: list[str],
        confidence: ConfidenceCategory,
        *,
        title: str | None = None,
    ) -> dict[str, SuggestedField]:
        out: dict[str, SuggestedField] = {}
        title = title or clamp(work.get("title"), 500)
        if title:
            out["work.title"] = SuggestedField(title, f"title: {title}", confidence)
        if names:
            out["work.creators"] = SuggestedField(
                [{"name": n, "role": "AUTHOR"} for n in names],
                f"authors: {', '.join(names)}",
                confidence,
            )
        description = clamp(text_of(work.get("description")), 10_000)
        if description:
            out["work.description"] = SuggestedField(description, description, confidence)
        year = year_of(work.get("first_publish_date"))
        if year is not None:
            out["work.original_year"] = SuggestedField(
                year, f"first_publish_date: {work.get('first_publish_date')}", confidence
            )
        return out

    def _work_candidate(
        self,
        work: dict[str, Any],
        names: list[str],
        fetched: FetchResult,
        confidence: ConfidenceCategory,
        *,
        lookup: tuple[str, str] | None = None,
    ) -> ProviderCandidate:
        work_id = _key_id(work.get("key"))
        return ProviderCandidate(
            provider=NAME,
            provider_item_id=work_id,
            candidate_kind="WORK",
            confidence=confidence,
            suggested=self._work_fields(work, names, confidence),
            provenance=fetched.provenance(self.policy),
            lookup=lookup,
            cache_key=fetched.cache_key,
        )

    def _release_fields(
        self, edition: dict[str, Any], confidence: ConfidenceCategory
    ) -> dict[str, SuggestedField]:
        out: dict[str, SuggestedField] = {}
        edition_name = clamp(edition.get("edition_name"), 200)
        if edition_name:
            out["release.edition_name"] = SuggestedField(
                edition_name, f"edition_name: {edition_name}", confidence
            )
        publishers = edition.get("publishers")
        publisher = (
            clamp(publishers[0], 200) if isinstance(publishers, list) and publishers else None
        )
        if publisher:
            out["release.publisher_or_studio"] = SuggestedField(
                publisher, f"publishers: {publisher}", confidence
            )
        published = edition.get("publish_date")
        year = year_of(published)
        if year is not None:
            out["release.release_year"] = SuggestedField(
                year, f"publish_date: {published}", confidence
            )
            date = iso_date(published)
            if date:
                out["release.release_date"] = SuggestedField(
                    date, f"publish_date: {published}", confidence
                )
        languages = edition.get("languages")
        code = _key_id(languages[0]) if isinstance(languages, list) and languages else None
        tag = language_tag(code)
        if tag:
            out["release.language"] = SuggestedField(tag, f"languages: {code}", confidence)
        identifiers: list[dict[str, str]] = []
        isbns = edition.get("isbn_13")
        for isbn in isbns if isinstance(isbns, list) else []:
            if isinstance(isbn, str) and re.fullmatch(r"[0-9]{13}", isbn):
                identifiers.append({"scheme": "ISBN_13", "value": isbn})
        edition_id = _key_id(edition.get("key"))
        if edition_id and _EDITION_ID.match(edition_id):
            identifiers.append({"scheme": "OPEN_LIBRARY_EDITION", "value": edition_id})
        if identifiers:
            out["release.identifiers"] = SuggestedField(
                identifiers,
                ", ".join(f"{i['scheme']} {i['value']}" for i in identifiers),
                confidence,
            )
        return out

    def _edition_candidate(
        self,
        ctx: ProviderContext,
        edition: dict[str, Any],
        fetched: FetchResult,
        *,
        lookup: tuple[str, str] | None,
        confidence: ConfidenceCategory,
        with_work: bool,
    ) -> ProviderCandidate:
        """The edition (and, for a lookup by identifier, the Work it belongs to)."""
        edition_id = _key_id(edition.get("key"))
        suggested: dict[str, SuggestedField] = {}
        if with_work:
            work: dict[str, Any] = {}
            work_id = _key_id((edition.get("works") or [None])[0])
            if work_id and _WORK_ID.match(work_id) and not ctx.out_of_time():
                try:
                    found = self._get(ctx, f"/works/{work_id}.json", f"work:{work_id}")
                    work = found.payload if found.found else {}
                except ProviderUnavailable:
                    work = {}
            names = self._authors(ctx, edition.get("authors")) or self._authors(
                ctx, work.get("authors")
            )
            # The edition's own title and authors are exact for this ISBN; the Work's
            # description and first-publication year are the Work record's, hence probable.
            suggested.update(self._work_fields(work, [], "PROBABLE_WORK"))
            suggested.pop("work.title", None)
            exact_title = clamp(edition.get("title"), 500) or clamp(work.get("title"), 500)
            if exact_title:
                suggested["work.title"] = SuggestedField(
                    exact_title, f"title: {exact_title}", confidence
                )
            if names:
                suggested["work.creators"] = SuggestedField(
                    [{"name": n, "role": "AUTHOR"} for n in names],
                    f"authors: {', '.join(names)}",
                    confidence,
                )
            edition_description = clamp(text_of(edition.get("description")), 10_000)
            if edition_description and "work.description" not in suggested:
                suggested["work.description"] = SuggestedField(
                    edition_description, edition_description, confidence
                )
        suggested.update(self._release_fields(edition, confidence))
        return ProviderCandidate(
            provider=NAME,
            provider_item_id=edition_id,
            candidate_kind="WORK_AND_RELEASE" if with_work else "RELEASE",
            confidence=confidence,
            suggested=suggested,
            provenance=fetched.provenance(self.policy),
            lookup=lookup,
            cache_key=fetched.cache_key,
        )

    # ------------------------------------------------------------------ the protocol

    def lookup_identifier(
        self, ctx: ProviderContext, scheme: str, value: str
    ) -> Sequence[ProviderCandidate]:
        lookup = (scheme, value)
        if scheme in ("ISBN_10", "ISBN_13"):
            isbn = value.replace("-", "").upper()
            if not _ISBN.match(isbn):
                return []
            fetched = self._get(ctx, f"/isbn/{isbn}.json", f"isbn:{isbn}")
        elif scheme == "OPEN_LIBRARY_EDITION":
            if not _EDITION_ID.match(value):
                return []
            fetched = self._get(ctx, f"/books/{value}.json", f"edition:{value}")
        elif scheme == "OPEN_LIBRARY_WORK":
            if not _WORK_ID.match(value):
                return []
            fetched = self._get(ctx, f"/works/{value}.json", f"work:{value}")
            if not fetched.found or not isinstance(fetched.payload, dict):
                return []
            names = self._authors(ctx, fetched.payload.get("authors"))
            return [
                self._work_candidate(
                    fetched.payload, names, fetched, "EXACT_IDENTIFIER", lookup=lookup
                )
            ]
        else:
            return []
        if not fetched.found or not isinstance(fetched.payload, dict):
            return []
        return [
            self._edition_candidate(
                ctx,
                fetched.payload,
                fetched,
                lookup=lookup,
                confidence="EXACT_IDENTIFIER",
                with_work=True,
            )
        ]

    def search_work(self, ctx: ProviderContext, query: WorkQuery) -> Sequence[ProviderCandidate]:
        if query.work_type not in (None, "BOOK"):
            return []
        params = {"title": query.query, "fields": SEARCH_FIELDS, "limit": str(query.limit)}
        if query.creator:
            params["author"] = query.creator
        key = "search:" + json.dumps(params, sort_keys=True)
        fetched = self._get(ctx, "/search.json", key, params)
        docs = (
            fetched.payload.get("docs")
            if fetched.found and isinstance(fetched.payload, dict)
            else None
        )
        wanted = normalize_title(query.query)
        creator = normalize_title(query.creator) if query.creator else None
        ranked: list[tuple[int, ProviderCandidate]] = []
        for doc in docs if isinstance(docs, list) else []:
            if not isinstance(doc, dict):
                continue
            work_id = _key_id(doc.get("key"))
            title = clamp(doc.get("title"), 500)
            if not work_id or not _WORK_ID.match(work_id) or not title:
                continue
            raw_names = doc.get("author_name")
            names = (
                [
                    n
                    for n in (clamp(a, 300) for a in raw_names[:MAX_AUTHORS] if isinstance(a, str))
                    if n
                ]
                if isinstance(raw_names, list)
                else []
            )
            title_match = normalize_title(title) == wanted
            creator_match = creator is None or any(
                creator in normalize_title(n) or normalize_title(n) in creator for n in names
            )
            confidence: ConfidenceCategory = (
                "PROBABLE_WORK" if title_match and creator_match else "TITLE_ONLY"
            )
            year = year_of(doc.get("first_publish_year"))
            suggested = self._work_fields(
                {"title": title, "first_publish_date": str(year) if year else None},
                names,
                confidence,
            )
            if year is not None:
                suggested["work.original_year"] = SuggestedField(
                    year, f"first_publish_year: {year}", confidence
                )
            candidate = ProviderCandidate(
                provider=NAME,
                provider_item_id=work_id,
                candidate_kind="WORK",
                confidence=confidence,
                suggested=suggested,
                provenance=fetched.provenance(self.policy),
                cache_key=fetched.cache_key,
            )
            # A year is a ranking hint, not a filter (first-publication years are often off).
            rank = (0 if confidence == "PROBABLE_WORK" else 2) + (
                0 if query.year is None or year == query.year else 1
            )
            ranked.append((rank, candidate))
        ranked.sort(
            key=lambda pair: pair[0]
        )  # stable: Open Library's relevance order within a rank
        return [candidate for _rank, candidate in ranked][: query.limit]

    def fetch_work(self, ctx: ProviderContext, provider_item_id: str) -> ProviderCandidate | None:
        if not _WORK_ID.match(provider_item_id):
            return None
        fetched = self._get(ctx, f"/works/{provider_item_id}.json", f"work:{provider_item_id}")
        if not fetched.found or not isinstance(fetched.payload, dict):
            return None
        names = self._authors(ctx, fetched.payload.get("authors"))
        return self._work_candidate(fetched.payload, names, fetched, "PROBABLE_WORK")

    def fetch_release_if_available(
        self, ctx: ProviderContext, provider_item_id: str
    ) -> ProviderCandidate | None:
        if not _EDITION_ID.match(provider_item_id):
            return None
        fetched = self._get(ctx, f"/books/{provider_item_id}.json", f"edition:{provider_item_id}")
        if not fetched.found or not isinstance(fetched.payload, dict):
            return None
        return self._edition_candidate(
            ctx,
            fetched.payload,
            fetched,
            lookup=None,
            confidence="UNVERIFIED_RELEASE",
            with_work=False,
        )

    def resolve_image(self, ctx: ProviderContext, provider_item_id: str) -> ImageRef | None:
        if _WORK_ID.match(provider_item_id):
            fetched = self._get(ctx, f"/works/{provider_item_id}.json", f"work:{provider_item_id}")
        elif _EDITION_ID.match(provider_item_id):
            fetched = self._get(
                ctx, f"/books/{provider_item_id}.json", f"edition:{provider_item_id}"
            )
        else:
            return None
        covers = (
            fetched.payload.get("covers")
            if fetched.found and isinstance(fetched.payload, dict)
            else None
        )
        for cover in covers if isinstance(covers, list) else []:
            if isinstance(cover, int) and not isinstance(cover, bool) and cover > 0:
                return ImageRef(
                    provider=NAME,
                    url=f"https://{COVERS_HOST}/b/id/{cover}-L.jpg",
                    attribution=ATTRIBUTION,
                )
        return None
