"""Open Library and TMDB adapters (M4-02, M4-03) over hand-written, realistically shaped JSON.

Every request goes through ``httpx.MockTransport``; nothing reaches the network. The fixtures are
synthetic (fictional titles and check-digit-valid fictional ISBNs) in the shape the live services
answer, including Open Library's ``/isbn/<isbn>.json`` redirect to ``/books/<id>.json``.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from accession.config import Settings
from accession.db.session import Database
from accession.providers import (
    ProviderDisabled,
    ProviderRegistry,
    ProviderService,
    SuggestedField,
    WorkQuery,
)
from accession.providers.base import SUGGESTIBLE_FIELDS, ProviderCandidate, ProviderTimedOut
from accession.providers.http import USER_AGENT, OutboundClient
from accession.providers.mock import MOCK_ADDRESS
from accession.providers.openlibrary import IMAGE_HOSTS, OpenLibraryProvider
from accession.providers.throttle import ProviderThrottle, ThrottleRegistry
from accession.providers.tmdb import TMDB_ATTRIBUTION, TmdbProvider
from tests.factory import make_settings

ISBN = "9780000000019"
JWT = "eyJhbGciOiJIUzI1NiJ9.eyJhdWQiOiJ4In0.c2lnbmF0dXJl"
V3_KEY = "0123456789abcdef0123456789abcdef"

# --------------------------------------------------------------------------- Open Library fixtures

EDITION = {
    "key": "/books/OL90007M",
    "type": {"key": "/type/edition"},
    "title": "The Glass Orchard",
    "authors": [{"key": "/authors/OL90001A"}],
    "publishers": ["Lantern Press", "Second Imprint"],
    "publish_date": "March 2004",
    "edition_name": "Second edition",
    "languages": [{"key": "/languages/fre"}],
    "isbn_13": [ISBN],
    "isbn_10": ["0000000019"],
    "covers": [-1, 5550001],
    "works": [{"key": "/works/OL90002W"}],
    "number_of_pages": 212,
}
WORK = {
    "key": "/works/OL90002W",
    "title": "Glass Orchard",
    "type": {"key": "/type/work"},
    "authors": [{"author": {"key": "/authors/OL90001A"}, "type": {"key": "/type/author_role"}}],
    "description": {"type": "/type/text", "value": "An orchard keeper's year, told in glass."},
    "first_publish_date": "2003",
    "covers": [5550002],
}
AUTHOR = {"key": "/authors/OL90001A", "name": "Mira Example", "type": {"key": "/type/author"}}
SEARCH = {
    "numFound": 3,
    "start": 0,
    "docs": [
        {
            "key": "/works/OL90011W",
            "title": "Glass Orchards of the North",
            "author_name": ["Someone Else"],
            "first_publish_year": 1999,
        },
        {
            "key": "/works/OL90002W",
            "title": "The Glass Orchard",
            "author_name": ["Mira Example"],
            "first_publish_year": 2003,
            "cover_i": 5550002,
        },
        {
            "key": "/works/OL90012W",
            "title": "The Glass Orchard",
            "author_name": ["Other Person"],
            "first_publish_year": 1950,
        },
    ],
}

# --------------------------------------------------------------------------- TMDB fixtures

MOVIE = {
    "id": 9001,
    "title": "The Lantern Keeper",
    "original_title": "The Lantern Keeper",
    "overview": "A keeper tends the last lantern.",
    "release_date": "1993-06-11",
    "original_language": "en",
    "poster_path": "/abcDEF123.jpg",
    "credits": {
        "cast": [{"name": "A. Actor", "job": None}],
        "crew": [
            {"name": "Ben Example", "job": "Director"},
            {"name": "Cy Producer", "job": "Producer"},
        ],
    },
}
TV = {
    "id": 9002,
    "name": "Lantern Hollow",
    "original_name": "Lantern Hollow",
    "overview": "A town, a lantern, a mystery.",
    "first_air_date": "2011-09-26",
    "original_language": "ja",
    "poster_path": "/tvPoster9.png",
    "created_by": [{"name": "Dee Example"}],
}
MOVIE_SEARCH = {
    "page": 1,
    "results": [
        {k: v for k, v in MOVIE.items() if k != "credits"}
        | {"id": 9003, "title": "Lantern Keepers Anonymous", "original_title": "LKA"},
        {k: v for k, v in MOVIE.items() if k != "credits"},
    ],
}
TV_SEARCH = {"page": 1, "results": [TV]}


class Upstream:
    """A fake Open Library + TMDB; records every request."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.status: int | None = None

    def _json(self, body: Any, status: int = 200) -> httpx.Response:
        return httpx.Response(
            status, content=json.dumps(body).encode(), headers={"content-type": "application/json"}
        )

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status is not None:
            return httpx.Response(self.status)
        host, path = request.url.host, request.url.path
        if host == "openlibrary.org":
            if path == f"/isbn/{ISBN}.json":
                return httpx.Response(
                    302, headers={"location": "https://openlibrary.org/books/OL90007M.json"}
                )
            routes = {
                "/books/OL90007M.json": EDITION,
                "/works/OL90002W.json": WORK,
                "/authors/OL90001A.json": AUTHOR,
                "/search.json": SEARCH,
            }
            return self._json(routes[path]) if path in routes else self._json({}, 404)
        if host == "api.themoviedb.org":
            routes = {
                "/3/movie/9001": MOVIE,
                "/3/tv/9002": TV,
                "/3/search/movie": MOVIE_SEARCH,
                "/3/search/tv": TV_SEARCH,
            }
            return self._json(routes[path]) if path in routes else self._json({}, 404)
        return httpx.Response(404)

    def urls(self) -> list[str]:
        return [str(r.url) for r in self.requests]


@pytest.fixture
def upstream() -> Upstream:
    return Upstream()


def _service(db: Database, settings: Settings, upstream: Upstream) -> ProviderService:
    return ProviderService(
        db,
        settings,
        ProviderRegistry(OpenLibraryProvider(), TmdbProvider()),
        http=OutboundClient(
            transport=httpx.MockTransport(upstream.handler), resolver=lambda _h: [MOCK_ADDRESS]
        ),
        throttles=ThrottleRegistry(sleep=lambda _s: None),
    )


@pytest.fixture
def make_service(
    db: Database, tmp_path: Path, upstream: Upstream
) -> Callable[..., ProviderService]:
    def build(**overrides: Any) -> ProviderService:
        values: dict[str, Any] = {"providers_enabled": ("openlibrary", "tmdb")}
        values.update(overrides)
        return _service(db, make_settings(tmp_path, **values), upstream)

    return build


def _field(candidate: ProviderCandidate, key: str) -> SuggestedField:
    return candidate.suggested[key]


# --------------------------------------------------------------------------- Open Library


def test_policy_hosts_attribution_and_no_credentials() -> None:
    policy = OpenLibraryProvider().policy
    assert policy.hosts == ("openlibrary.org",)
    assert policy.requires_credentials == ()
    assert policy.images.allowed and "covers.openlibrary.org" in policy.images.hosts
    assert policy.images.hosts == IMAGE_HOSTS and policy.images.attribution_required
    assert policy.attribution and policy.terms_url.startswith("https://openlibrary.org/")
    assert policy.min_interval > 0  # polite
    assert policy.media_types == ("BOOK",)


def test_isbn_hit_is_an_edition_level_candidate(
    make_service: Callable[..., ProviderService], upstream: Upstream
) -> None:
    outcome = make_service().lookup_identifier("ISBN_13", ISBN)
    assert outcome.failures == () and len(outcome.candidates) == 1
    c = outcome.candidates[0]
    assert c.candidate_kind == "WORK_AND_RELEASE" and c.confidence == "EXACT_IDENTIFIER"
    assert c.provider == "openlibrary" and c.provider_item_id == "OL90007M"
    assert c.lookup == ("ISBN_13", ISBN)
    assert set(c.suggested) <= set(SUGGESTIBLE_FIELDS)
    # the edition's own facts are exact; the Work record's facts are only probable
    assert _field(c, "work.title").value == "The Glass Orchard"
    assert _field(c, "work.title").confidence == "EXACT_IDENTIFIER"
    assert _field(c, "work.creators").value == [{"name": "Mira Example", "role": "AUTHOR"}]
    assert _field(c, "work.description").confidence == "PROBABLE_WORK"
    assert _field(c, "work.original_year").value == 2003
    assert _field(c, "work.original_year").confidence == "PROBABLE_WORK"
    assert _field(c, "release.publisher_or_studio").value == "Lantern Press"
    assert _field(c, "release.release_year").value == 2004
    assert "release.release_date" not in c.suggested  # "March 2004" is not an ISO date
    assert _field(c, "release.edition_name").value == "Second edition"
    assert _field(c, "release.language").value == "fr"
    assert _field(c, "release.identifiers").value == [
        {"scheme": "ISBN_13", "value": ISBN},
        {"scheme": "OPEN_LIBRARY_EDITION", "value": "OL90007M"},
    ]
    assert all(f.evidence for f in c.suggested.values())
    assert c.provenance.attribution == "Data from Open Library (openlibrary.org)"
    assert c.provenance.source_url == "https://openlibrary.org/isbn/9780000000019.json"
    # a repeat is answered from the cache
    before = len(upstream.requests)
    again = make_service().lookup_identifier("ISBN_13", ISBN)
    assert again.candidates[0].provenance.from_cache and len(upstream.requests) == before


def test_user_agent_carries_the_operator_contact(
    make_service: Callable[..., ProviderService], upstream: Upstream
) -> None:
    make_service(openlibrary_contact="ops@example.org\r\nX-Evil: 1").lookup_identifier(
        "ISBN_13", ISBN
    )
    agents = {r.headers["user-agent"] for r in upstream.requests}
    assert len(agents) == 1
    (agent,) = agents
    assert agent.startswith("Accession/") and "ops@example.org" in agent
    assert "\n" not in agent and "X-Evil" in agent  # control characters are gone, text is inert


def test_user_agent_without_contact_is_the_plain_one(
    make_service: Callable[..., ProviderService], upstream: Upstream
) -> None:
    make_service().lookup_identifier("ISBN_13", ISBN)
    assert {r.headers["user-agent"] for r in upstream.requests} == {USER_AGENT}


def test_unknown_isbn_is_an_empty_result(make_service: Callable[..., ProviderService]) -> None:
    outcome = make_service().lookup_identifier("ISBN_13", "9780000000026")
    assert outcome.candidates == () and outcome.failures == ()


def test_title_search_is_work_level_only(make_service: Callable[..., ProviderService]) -> None:
    outcome = make_service().search_work(
        WorkQuery("The Glass Orchard", work_type="BOOK", creator="Mira Example", year=2003)
    )
    assert [c.provider_item_id for c in outcome.candidates] == [
        "OL90002W",  # exact title and creator
        "OL90011W",  # the rest keep Open Library's order (year 2003 matches none of them)
        "OL90012W",  # exact title, other creator: not probable
    ]
    best, loose, other = outcome.candidates
    assert best.confidence == "PROBABLE_WORK"
    assert other.confidence == loose.confidence == "TITLE_ONLY"
    for c in outcome.candidates:
        assert c.candidate_kind == "WORK"
        assert c.confidence != "EXACT_IDENTIFIER" and c.lookup is None
        assert not [k for k in c.suggested if k.startswith("release.")]
        assert set(c.suggested) <= {"work.title", "work.creators", "work.original_year"}
    assert _field(best, "work.original_year").value == 2003
    assert _field(best, "work.original_year").evidence == "first_publish_year: 2003"


def test_search_year_is_a_hint_not_a_filter(make_service: Callable[..., ProviderService]) -> None:
    outcome = make_service().search_work(WorkQuery("The Glass Orchard", year=1950))
    assert [c.provider_item_id for c in outcome.candidates][:2] == ["OL90012W", "OL90002W"]
    assert len(outcome.candidates) == 3


def test_search_for_another_type_asks_nothing(
    make_service: Callable[..., ProviderService], upstream: Upstream
) -> None:
    outcome = make_service(tmdb_api_key=V3_KEY).search_work(
        WorkQuery("The Glass Orchard", work_type="FILM")
    )
    assert not any(r.url.host == "openlibrary.org" for r in upstream.requests)
    assert outcome.providers == ("tmdb",)


def test_fetch_work_edition_and_cover(
    make_service: Callable[..., ProviderService], db: Database
) -> None:
    service = make_service()
    adapter = service.registry.get("openlibrary")
    assert adapter is not None
    ctx = service.context(adapter)
    work = adapter.fetch_work(ctx, "OL90002W")
    assert work is not None and work.candidate_kind == "WORK"
    assert work.confidence == "PROBABLE_WORK" and "release.identifiers" not in work.suggested
    assert _field(work, "work.description").value.startswith("An orchard keeper")
    release = adapter.fetch_release_if_available(ctx, "OL90007M")
    assert release is not None and release.candidate_kind == "RELEASE"
    assert release.confidence == "UNVERIFIED_RELEASE"
    assert not [k for k in release.suggested if k.startswith("work.")]
    assert adapter.fetch_release_if_available(ctx, "OL90002W") is None  # not an edition id
    assert adapter.fetch_work(ctx, "../../etc/passwd") is None
    image = adapter.resolve_image(ctx, "OL90007M")
    assert image is not None
    assert image.url == "https://covers.openlibrary.org/b/id/5550001-L.jpg"
    assert image.attribution == "Data from Open Library (openlibrary.org)"
    work_image = adapter.resolve_image(ctx, "OL90002W")
    assert work_image is not None and work_image.url.endswith("/5550002-L.jpg")


def test_open_library_lookup_by_stored_ids(make_service: Callable[..., ProviderService]) -> None:
    service = make_service()
    by_work = service.lookup_identifier("OPEN_LIBRARY_WORK", "OL90002W").candidates
    assert [(c.candidate_kind, c.confidence) for c in by_work] == [("WORK", "EXACT_IDENTIFIER")]
    by_edition = service.lookup_identifier("OPEN_LIBRARY_EDITION", "OL90007M").candidates
    assert [(c.candidate_kind, c.confidence) for c in by_edition] == [
        ("WORK_AND_RELEASE", "EXACT_IDENTIFIER")
    ]
    assert service.lookup_identifier("OPEN_LIBRARY_WORK", "not-an-id").candidates == ()


def test_open_library_outage_is_a_failure_not_an_exception(
    make_service: Callable[..., ProviderService], upstream: Upstream
) -> None:
    upstream.status = 503
    outcome = make_service().lookup_identifier("ISBN_13", ISBN)
    assert outcome.candidates == () and outcome.all_failed
    assert outcome.failures[0].reason == "provider_unavailable"


# --------------------------------------------------------------------------- TMDB


def test_tmdb_policy_attribution_and_credential() -> None:
    policy = TmdbProvider().policy
    assert policy.hosts == ("api.themoviedb.org",)
    assert policy.requires_credentials == ("tmdb_api_key",)
    assert policy.attribution == TMDB_ATTRIBUTION
    assert "not endorsed or certified by TMDB" in policy.attribution
    assert policy.terms_url == "https://www.themoviedb.org/api-terms-of-use"
    assert policy.images.hosts == ("image.tmdb.org",)
    assert set(policy.identifier_schemes) == {"TMDB_MOVIE", "TMDB_TV"}  # never barcodes


def test_tmdb_is_off_without_a_key(
    make_service: Callable[..., ProviderService], upstream: Upstream
) -> None:
    service = make_service()
    status = next(s for s in service.statuses() if s.name == "tmdb")
    assert not status.enabled and status.reason == "missing_credentials"
    outcome = service.search_work(WorkQuery("The Lantern Keeper", work_type="FILM"))
    assert outcome.providers == () and upstream.requests == []
    adapter = service.registry.get("tmdb")
    assert adapter is not None
    with pytest.raises(ProviderDisabled, match="TMDB_API_KEY"):
        adapter.search_work(service.context(adapter), WorkQuery("x"))
    assert upstream.requests == []


def test_tmdb_movie_search_is_probable_work_only(
    make_service: Callable[..., ProviderService], upstream: Upstream
) -> None:
    service = make_service(tmdb_api_key=V3_KEY)
    outcome = service.search_work(
        WorkQuery("The Lantern Keeper", work_type="FILM", year=1993), providers=["tmdb"]
    )
    assert [c.provider_item_id for c in outcome.candidates] == ["movie:9001", "movie:9003"]
    exact, loose = outcome.candidates
    assert exact.confidence == "PROBABLE_WORK" and loose.confidence == "TITLE_ONLY"
    for c in outcome.candidates:
        assert c.candidate_kind == "WORK" and c.confidence != "EXACT_IDENTIFIER"
        assert not [k for k in c.suggested if k.startswith("release.")]
        assert c.provenance.attribution == TMDB_ATTRIBUTION
    assert _field(exact, "work.original_year").value == 1993
    assert _field(exact, "work.primary_language").value == "en"
    assert all("api_key" not in c.provenance.source_url for c in outcome.candidates)
    (request,) = upstream.requests
    assert request.url.path == "/3/search/movie"
    assert request.url.params["api_key"] == V3_KEY and "authorization" not in request.headers


def test_tmdb_v4_token_is_sent_as_a_bearer_header(
    make_service: Callable[..., ProviderService], upstream: Upstream
) -> None:
    make_service(tmdb_api_key=JWT).search_work(
        WorkQuery("Lantern Hollow", work_type="TV_SERIES"), providers=["tmdb"]
    )
    (request,) = upstream.requests
    assert request.headers["authorization"] == f"Bearer {JWT}"
    assert "api_key" not in request.url.params and request.url.path == "/3/search/tv"


def test_tmdb_search_without_a_type_asks_movies_and_series(
    make_service: Callable[..., ProviderService], upstream: Upstream
) -> None:
    outcome = make_service(tmdb_api_key=V3_KEY).search_work(
        WorkQuery("Lantern Hollow"), providers=["tmdb"]
    )
    assert sorted(r.url.path for r in upstream.requests) == ["/3/search/movie", "/3/search/tv"]
    tv = next(c for c in outcome.candidates if c.provider_item_id == "tv:9002")
    assert tv.confidence == "PROBABLE_WORK" and tv.candidate_kind == "WORK"
    assert _field(tv, "work.original_year").value == 2011
    assert _field(tv, "work.primary_language").value == "ja"


def test_tmdb_details_by_id_give_exact_work_and_never_a_release(
    make_service: Callable[..., ProviderService],
) -> None:
    service = make_service(tmdb_api_key=V3_KEY)
    movie = service.lookup_identifier("TMDB_MOVIE", "9001").candidates
    assert len(movie) == 1
    c = movie[0]
    assert c.candidate_kind == "WORK" and c.confidence == "EXACT_IDENTIFIER"
    assert c.provider_item_id == "movie:9001" and c.lookup == ("TMDB_MOVIE", "9001")
    assert _field(c, "work.creators").value == [{"name": "Ben Example", "role": "DIRECTOR"}]
    assert not [k for k in c.suggested if k.startswith("release.")]
    tv = service.lookup_identifier("TMDB_TV", "9002").candidates[0]
    assert _field(tv, "work.creators").value == [{"name": "Dee Example", "role": "CREATOR"}]
    adapter = service.registry.get("tmdb")
    assert adapter is not None
    ctx = service.context(adapter)
    assert adapter.fetch_release_if_available(ctx, "movie:9001") is None
    fetched = adapter.fetch_work(ctx, "movie:9001")
    assert fetched is not None and fetched.confidence == "PROBABLE_WORK"
    assert adapter.fetch_work(ctx, "9001") is None  # ids carry their kind


@pytest.mark.parametrize("scheme", ["UPC_A", "EAN_13", "ISBN_13", "GTIN_14"])
def test_tmdb_never_matches_a_barcode(
    make_service: Callable[..., ProviderService], upstream: Upstream, scheme: str
) -> None:
    service = make_service(tmdb_api_key=V3_KEY)
    outcome = service.lookup_identifier(scheme, "012345678905", work_type="FILM")
    assert [c for c in outcome.candidates if c.provider == "tmdb"] == []
    assert not any(r.url.host == "api.themoviedb.org" for r in upstream.requests)
    adapter = service.registry.get("tmdb")
    assert adapter is not None
    assert adapter.lookup_identifier(service.context(adapter), scheme, "012345678905") == []


def test_tmdb_poster_reference(make_service: Callable[..., ProviderService]) -> None:
    service = make_service(tmdb_api_key=V3_KEY)
    adapter = service.registry.get("tmdb")
    assert adapter is not None
    image = adapter.resolve_image(service.context(adapter), "movie:9001")
    assert image is not None
    assert image.url == "https://image.tmdb.org/t/p/w780/abcDEF123.jpg"
    assert image.attribution == TMDB_ATTRIBUTION


def test_tmdb_key_never_reaches_the_cache_or_errors(
    make_service: Callable[..., ProviderService], upstream: Upstream, db: Database
) -> None:
    upstream.status = 503
    service = make_service(tmdb_api_key=V3_KEY)
    outcome = service.search_work(WorkQuery("x", work_type="FILM"), providers=["tmdb"])
    assert outcome.all_failed and V3_KEY not in outcome.failures[0].message
    from sqlalchemy import text

    with db.read() as session:
        dump = json.dumps([tuple(r) for r in session.execute(text("SELECT * FROM provider_cache"))])
    assert V3_KEY not in dump


# --------------------------------------------------------------------------- the call budget


class SlowUpstream:
    """The fake upstream behind a slow network: each request costs ``latency`` fake seconds,
    and a request whose (capped) read timeout is shorter is cut at that timeout, as a real
    transport would cut it. Nothing sleeps for real."""

    def __init__(self, upstream: Upstream, latency: float = 3.0) -> None:
        self.upstream = upstream
        self.latency = latency
        self.t = 1000.0
        self.timeouts: list[float] = []

    def __call__(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds

    def handler(self, request: httpx.Request) -> httpx.Response:
        limit = float(request.extensions["timeout"]["read"])
        self.timeouts.append(limit)
        if limit < self.latency:
            self.t += limit
            raise httpx.ReadTimeout("slow upstream", request=request)
        self.t += self.latency
        return self.upstream.handler(request)


def _slow_service(
    db: Database, tmp_path: Path, slow: SlowUpstream, **overrides: Any
) -> ProviderService:
    values: dict[str, Any] = {"providers_enabled": ("openlibrary", "tmdb")}
    values.update(overrides)
    return ProviderService(
        db,
        make_settings(tmp_path, **values),
        ProviderRegistry(OpenLibraryProvider(), TmdbProvider()),
        http=OutboundClient(
            transport=httpx.MockTransport(slow.handler),
            resolver=lambda _h: [MOCK_ADDRESS],
            clock=slow,
        ),
        throttles=ThrottleRegistry(clock=slow, sleep=slow.sleep),
        monotonic=slow,
    )


def test_a_slow_upstream_cannot_stretch_an_isbn_resolve_past_its_budget(
    db: Database, tmp_path: Path, upstream: Upstream
) -> None:
    # An Open Library ISBN lookup is up to 5 requests (isbn -> books redirect, work, authors).
    # At 3 s each it used to take ~15 s; the 8 s budget now bounds every request inside it.
    slow = SlowUpstream(upstream)
    start = slow.t
    outcome = _slow_service(db, tmp_path, slow).lookup_identifier("ISBN_13", ISBN, timeout=8.0)
    assert slow.t - start <= 8.0 + 1e-6
    assert all(t <= 8.0 for t in slow.timeouts)
    # The edition itself arrived: an honest, edition-level candidate without the Work extras.
    assert outcome.failures == () and len(outcome.candidates) == 1
    c = outcome.candidates[0]
    assert c.confidence == "EXACT_IDENTIFIER" and c.candidate_kind == "WORK_AND_RELEASE"
    assert _field(c, "work.title").value == "The Glass Orchard"
    assert _field(c, "release.publisher_or_studio").value == "Lantern Press"
    assert "work.description" not in c.suggested and "work.original_year" not in c.suggested
    assert not any(r.url.path.startswith("/authors/") for r in upstream.requests)
    # A request cut by the budget is not cached as a provider error: the job retries it.
    job = SlowUpstream(upstream)
    full = _slow_service(db, tmp_path, job).lookup_identifier("ISBN_13", ISBN, timeout=30.0)
    assert full.failures == ()
    assert _field(full.candidates[0], "work.description").confidence == "PROBABLE_WORK"
    assert _field(full.candidates[0], "work.creators").value[0]["name"] == "Mira Example"


def test_the_budget_also_bounds_search_and_keeps_what_arrived(
    db: Database, tmp_path: Path, upstream: Upstream
) -> None:
    slow = SlowUpstream(upstream)
    start = slow.t
    outcome = _slow_service(db, tmp_path, slow, tmdb_api_key=V3_KEY).search_work(
        WorkQuery("The Lantern Keeper"), timeout=8.0
    )
    assert slow.t - start <= 8.0 + 1e-6
    # Open Library (3 s) and TMDB movies (3 s) answered; TV ran out of time: movies are kept.
    assert outcome.failures == ()
    assert {c.provider for c in outcome.candidates} == {"openlibrary", "tmdb"}
    assert "tv:9002" not in {c.provider_item_id for c in outcome.candidates}
    # With nothing left at all, the next provider is a timeout failure, not a hang.
    late = SlowUpstream(upstream, latency=9.0)
    timed = _slow_service(db, tmp_path, late).lookup_identifier("ISBN_13", "9780000000026")
    assert [(f.provider, f.reason) for f in timed.failures] == [("openlibrary", "timeout")]
    assert late.t - 1000.0 <= 8.0 + 1e-6


def test_a_throttle_wait_that_would_cross_the_deadline_is_not_slept() -> None:
    slow = SlowUpstream(Upstream())
    throttle = ProviderThrottle(OpenLibraryProvider().policy, clock=slow, sleep=slow.sleep)
    throttle.acquire()
    before = slow.t
    with pytest.raises(ProviderTimedOut):
        throttle.acquire(budget=0.2)  # 0.5 s spacing needed, 0.2 s left
    assert slow.t == before
    throttle.acquire(budget=5.0)
    assert slow.t == pytest.approx(before + 0.5)
