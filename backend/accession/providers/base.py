"""The provider adapter contract (M4-01, plan §10.1, ADR-0005).

A metadata provider (Open Library, TMDB, Google Books, a test mock …) is an **adapter**: it turns
a provider's responses into normalized :class:`ProviderCandidate` values and nothing else. It never
touches the database, never writes canonical data and never decides anything: candidates are
staged for review (``metadata_candidates``) and a person (or an agent through the pipeline)
accepts the chosen fields.

Adapters do their HTTP through :meth:`ProviderContext.get_json` / :meth:`ProviderContext.get_bytes`
only. The context applies the outbound policy (host allowlist, HTTPS, private-address refusal,
same-host redirects, timeouts, size caps, content type, User-Agent; security.md T11), the
per-provider throttle and the ``provider_cache`` (TTL and negative caching), and records the
provenance of every response (``retrieved_at``, ``source_url``, ``payload_sha256``). So an adapter
can be swapped, or a mock registered in tests, without any domain change.

Suggested-field keys are dotted target fields (``work.title``, ``work.creators``,
``release.publisher_or_studio``, ``release.identifiers`` …; :data:`SUGGESTIBLE_FIELDS`), each
with the provider's raw ``evidence`` (truncated, never rendered as HTML) and a D8 confidence
category.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar, Final, Literal, Protocol, runtime_checkable

if TYPE_CHECKING:
    from accession.providers.context import ProviderContext

__all__ = [
    "CONFIDENCE_CATEGORIES",
    "EVIDENCE_MAX",
    "SUGGESTIBLE_FIELDS",
    "CandidateKind",
    "ConfidenceCategory",
    "ImagePolicy",
    "ImageRef",
    "Provenance",
    "ProviderAdapter",
    "ProviderCandidate",
    "ProviderDisabled",
    "ProviderError",
    "ProviderKeyRejected",
    "ProviderNotFound",
    "ProviderPolicy",
    "ProviderRateLimited",
    "ProviderTimedOut",
    "ProviderUnavailable",
    "SuggestedField",
    "WorkQuery",
]

ConfidenceCategory = Literal[
    "EXACT_IDENTIFIER", "PROBABLE_WORK", "TITLE_ONLY", "UNVERIFIED_RELEASE"
]
#: D8 order, strongest first.
CONFIDENCE_CATEGORIES: Final[tuple[ConfidenceCategory, ...]] = (
    "EXACT_IDENTIFIER",
    "PROBABLE_WORK",
    "TITLE_ONLY",
    "UNVERIFIED_RELEASE",
)
CandidateKind = Literal["WORK", "RELEASE", "WORK_AND_RELEASE"]

#: Provider text kept as evidence is truncated to this many characters (security.md §7).
EVIDENCE_MAX: Final = 200

#: Dotted target fields a candidate may suggest, with the value shape (api-contract §11.1).
#: Scalars are strings or integers; ``work.creators`` is ``[{name, role}]`` and
#: ``release.identifiers`` is ``[{scheme, value}]``.
SUGGESTIBLE_FIELDS: Final[Mapping[str, str]] = {
    "work.title": "string",
    "work.sort_title": "string",
    "work.description": "string",
    "work.original_year": "integer",
    "work.primary_language": "string",
    "work.creators": "creators",
    "release.display_name": "string",
    "release.edition_name": "string",
    "release.publisher_or_studio": "string",
    "release.release_year": "integer",
    "release.release_date": "string",
    "release.region_code": "string",
    "release.language": "string",
    "release.identifiers": "identifiers",
}


# --------------------------------------------------------------------------- errors


class ProviderError(Exception):
    """Base of provider failures. Messages never carry credentials or query strings."""

    code: ClassVar[str] = "provider_error"

    def __init__(self, provider: str, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.provider = provider
        self.retry_after = retry_after


class ProviderUnavailable(ProviderError):
    """Transient: timeout, connection failure, 5xx, refused by the outbound policy, offline."""

    code: ClassVar[str] = "provider_unavailable"


class ProviderRateLimited(ProviderUnavailable):
    """The provider answered 429, or the local throttle has no slot soon enough."""

    code: ClassVar[str] = "provider_rate_limited"


class ProviderTimedOut(ProviderUnavailable):
    """The call's time budget (api-contract §11.2: 8 s interactive) ran out before this request
    could start or finish. Not cached as a provider error: the provider did nothing wrong."""

    code: ClassVar[str] = "timeout"


class ProviderKeyRejected(ProviderUnavailable):
    """The provider answered ``401``/``403``: it refused the configured API key. Not cached
    (a corrected key must work at once) and not worth retrying until the key changes."""

    code: ClassVar[str] = "invalid_credentials"


class ProviderDisabled(ProviderError):
    """The provider is not enabled (or its credentials are missing)."""

    code: ClassVar[str] = "provider_disabled"


class ProviderNotFound(ProviderError):
    """Used internally for a cached or live ``404`` (callers see an empty result)."""

    code: ClassVar[str] = "provider_not_found"


# --------------------------------------------------------------------------- policy


@dataclass(frozen=True, slots=True)
class ImagePolicy:
    """Whether and how images from this provider may be ingested (ADR-0007 §5)."""

    allowed: bool = False
    #: Exact hostnames, or one-label suffix entries such as ``".us.archive.org"`` (matches
    #: ``ia800204.us.archive.org`` only; :func:`accession.providers.http.host_allowed`).
    hosts: tuple[str, ...] = ()
    max_bytes: int = 15 * 1024 * 1024
    #: Provider images always keep attribution (images.attribution, INV-22).
    attribution_required: bool = True


@dataclass(frozen=True, slots=True)
class ProviderPolicy:
    """Static facts about a provider: what it covers, where it may connect, how hard it may be
    called and for how long answers are cached."""

    name: str
    display_name: str
    #: Work types it can describe (``BOOK``, ``FILM``, ``TV_SERIES`` …).
    media_types: tuple[str, ...]
    #: Identifier input schemes ``lookup_identifier`` understands (``ISBN_13``, ``UPC_A`` …).
    identifier_schemes: tuple[str, ...]
    #: Exact hostnames it may connect to (HTTPS only; redirects must stay within them).
    hosts: tuple[str, ...]
    #: Settings attributes that must be set for the provider to be usable (``tmdb_api_key``).
    requires_credentials: tuple[str, ...] = ()
    #: Throttle: at most ``rate_limit`` requests per ``rate_window`` seconds, and at least
    #: ``min_interval`` seconds between two requests.
    rate_limit: int = 60
    rate_window: float = 60.0
    min_interval: float = 0.0
    #: Cache TTLs (seconds) by outcome: found, not found (negative cache), error.
    ttl_found: int = 30 * 24 * 3600
    ttl_not_found: int = 24 * 3600
    ttl_error: int = 15 * 60
    max_json_bytes: int = 2 * 1024 * 1024
    attribution: str = ""
    terms_url: str = ""
    images: ImagePolicy = field(default_factory=ImagePolicy)


# --------------------------------------------------------------------------- results


@dataclass(frozen=True, slots=True)
class SuggestedField:
    value: Any
    #: The provider text the value came from (inert; ≤ :data:`EVIDENCE_MAX` characters).
    evidence: str
    confidence: ConfidenceCategory

    def __post_init__(self) -> None:
        if len(self.evidence) > EVIDENCE_MAX:
            object.__setattr__(self, "evidence", self.evidence[: EVIDENCE_MAX - 1] + "…")

    def to_json(self) -> dict[str, Any]:
        return {"value": self.value, "evidence": self.evidence, "confidence": self.confidence}


@dataclass(frozen=True, slots=True)
class Provenance:
    """Where a candidate's data came from (``metadata_candidates.provenance``)."""

    provider: str
    retrieved_at: str
    source_url: str
    payload_sha256: str | None
    attribution: str
    from_cache: bool = False

    def to_json(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "retrieved_at": self.retrieved_at,
            "source_url": self.source_url,
            "payload_sha256": self.payload_sha256,
            "attribution": self.attribution,
            "from_cache": self.from_cache,
        }


@dataclass(frozen=True, slots=True)
class ProviderCandidate:
    """One normalized provider answer, ready to be staged as a ``metadata_candidates`` row."""

    provider: str
    provider_item_id: str | None
    candidate_kind: CandidateKind
    confidence: ConfidenceCategory
    suggested: Mapping[str, SuggestedField]
    provenance: Provenance
    #: The identifier this answer was looked up by (input scheme, normalized value).
    lookup: tuple[str, str] | None = None
    cache_key: str | None = None

    def __post_init__(self) -> None:
        unknown = sorted(set(self.suggested) - set(SUGGESTIBLE_FIELDS))
        if unknown:
            raise ValueError(f"unknown suggested fields {unknown}")

    def suggested_json(self) -> dict[str, Any]:
        return {key: value.to_json() for key, value in sorted(self.suggested.items())}


@dataclass(frozen=True, slots=True)
class ImageRef:
    """An image a provider offers for an item (not fetched: ingestion is a separate job)."""

    provider: str
    url: str
    attribution: str
    width: int | None = None
    height: int | None = None


@dataclass(frozen=True, slots=True)
class WorkQuery:
    """``search_work`` input (``POST /metadata/search`` body, api-contract §11.2)."""

    query: str
    work_type: str | None = None
    creator: str | None = None
    year: int | None = None
    limit: int = 10


# --------------------------------------------------------------------------- the protocol


@runtime_checkable
class ProviderAdapter(Protocol):
    """What every provider implements. Each method may raise :class:`ProviderUnavailable`
    (or :class:`ProviderRateLimited`); "nothing found" is an empty list or ``None``."""

    policy: ProviderPolicy

    def lookup_identifier(
        self, ctx: ProviderContext, scheme: str, value: str
    ) -> Sequence[ProviderCandidate]:
        """Candidates for an exact identifier (``scheme`` is an input scheme, ``value`` the
        normalized value). Usually ``EXACT_IDENTIFIER`` confidence."""
        ...

    def search_work(self, ctx: ProviderContext, query: WorkQuery) -> Sequence[ProviderCandidate]:
        """Free-text Work search; ``PROBABLE_WORK`` or ``TITLE_ONLY`` confidence."""
        ...

    def fetch_work(self, ctx: ProviderContext, provider_item_id: str) -> ProviderCandidate | None:
        """The full Work record for one of this provider's ids."""
        ...

    def fetch_release_if_available(
        self, ctx: ProviderContext, provider_item_id: str
    ) -> ProviderCandidate | None:
        """Edition/Release details when the provider has them (else ``None``)."""
        ...

    def resolve_image(self, ctx: ProviderContext, provider_item_id: str) -> ImageRef | None:
        """The best cover image reference for an item, if the provider's policy allows it."""
        ...
