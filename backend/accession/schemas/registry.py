"""Route → schema index for the M2 catalog surface (api-contract §8.25) and M3 intake (§9).

One :class:`RouteContract` per REST route that is new in M2 or whose shapes change in M2. Wave 2
builds each route from its entry (request/query/response models, success status, scope,
idempotency, dry run, precondition) and ``tests/contract/test_m2_contract.py`` checks this index
against the §7 route table and the §8.11-§8.24 examples (api-contract section numbers), so the
code, the OpenAPI snapshot and the document cannot drift apart silently.

:data:`M3_ROUTES` indexes the M3 scan-intake routes the same way (``tests/contract/
test_m3_contract.py``). The two resolve routes are ``POST`` reads: no idempotency, no dry run.

:data:`M4_ROUTES` indexes the M4 metadata and job routes (api-contract §11.1-§11.5) and
:data:`M4_IMAGE_ROUTES` the image routes (§11.6), which are specified now and served from M4 wave
2 (``tests/contract/test_m4_contract.py``). ``POST /metadata/search`` is a rate-limited ``POST``
read; ``GET /jobs/{id}`` has scope ``initiator_or_admin`` (the job's own actor, or an admin).



:data:`M5_ROUTES` indexes the M5 people, users/grants and activity routes (api-contract §12;
``tests/contract/test_m5_contract.py``). ``POST /users`` and ``POST /auth/password`` carry a
password, so they take no ``Idempotency-Key`` (§12.1 A20); people and users have no revision, so
their ``PATCH`` rejects ``If-Match`` (A19).

:data:`M6_REVIEW_ROUTES` indexes the M6 proposal, review and change-feed routes (api-contract §13;
``tests/contract/test_m6_contract.py``). :data:`REVIEWABLE_OPERATIONS` are the catalog writes the
review policy may divert (``?review_fallback=proposal`` → ``202 ProposalFiled``, §6.2, §13.4).

:data:`M6_AGENT_TOKEN_ROUTES` indexes the M6-07 agent-token administration routes (api-contract
§8.10 "M6 additions"; ``tests/contract/test_m6_agent_tokens_contract.py``). ``POST …/rotate``
returns a secret, so it takes no ``Idempotency-Key``.

:data:`M8_ROUTES` indexes the M8 export and backup routes (api-contract §15;
``tests/contract/test_m8_contract.py``), all admin-only.

:data:`M7_ROUTES` indexes the M7 AI-assisted intake routes (api-contract §14;
``tests/contract/test_m7_contract.py``). ``POST /ai/analyses`` is for persons only (scope
``catalog:write`` plus a user actor; agents get ``403 HUMAN_REQUIRED``); ``GET /ai/analyses/{id}``
is the initiating actor's or an admin's.

``/mcp`` (M2-12) is not listed: it is a JSON-RPC mount, not a REST route (ADR-0009).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

from pydantic import BaseModel

from accession.schemas.activity import (
    ActivityQuery,
    ActivitySession,
    ActivitySessionCreate,
    ActivitySessionCreateResponse,
    ActivitySessionPage,
    ActivitySessionPatch,
    ActivitySessionResponse,
    PersonActivityPage,
    PersonActivityQuery,
)
from accession.schemas.agent_tokens import (
    AgentTokenAuditPage,
    AgentTokenAuditQuery,
    AgentTokenPatch,
    AgentTokenRotateResponse,
    AgentTokenSnippets,
    AgentTokenUpdateResponse,
)
from accession.schemas.ai import (
    AiAnalysisCreate,
    AiAnalysisResponse,
    AiAnalysisView,
    AiStatusView,
)
from accession.schemas.catalog import (
    CatalogEntryRequest,
    CatalogEntryResponse,
    HoldingCreateRequest,
    HoldingPatch,
    HoldingResponse,
    HoldingView,
    ReleaseCreateRequest,
    ReleaseDetail,
    ReleaseHoldingPage,
    ReleasePatch,
    ReleaseResponse,
    ReleaseSummaryPage,
    WorkCreateRequest,
    WorkDetail,
    WorkPage,
    WorkPatch,
    WorkResponse,
)
from accession.schemas.identifiers import (
    IdentifierAttachRequest,
    IdentifierAttachResponse,
    IdentifierDeleteResponse,
    IdentifierLookupResponse,
)
from accession.schemas.images import (
    ImageDeleteResponse,
    ImagePatch,
    ImageResponse,
    ImageUploadFields,
    ImageView,
)
from accession.schemas.intake import (
    IntakeCommitRequest,
    IntakeCommitResponse,
    ResolveBatchRequest,
    ResolveBatchResponse,
    ResolveRequest,
    ResolveResult,
)
from accession.schemas.jobs import JobPage, JobView
from accession.schemas.metadata import (
    CandidateAcceptRequest,
    CandidateAcceptResponse,
    CandidateDeclineResponse,
    EnrichRequest,
    EnrichResponse,
    MetadataCandidateDetail,
    MetadataCandidatePage,
    MetadataSearchRequest,
    MetadataSearchResponse,
)
from accession.schemas.people import (
    PasswordChange,
    PersonAccessPut,
    PersonCreate,
    PersonPage,
    PersonPatch,
    PersonResponse,
    UserCreate,
    UserPage,
    UserPatch,
    UserResponse,
    UserView,
)
from accession.schemas.portability import BackupQueued, BackupStatus, ExportQuery
from accession.schemas.proposals import (
    ChangePage,
    ChangesQuery,
    ProposalApprove,
    ProposalCreate,
    ProposalPage,
    ProposalQuery,
    ProposalReject,
    ProposalResponse,
    ProposalView,
    ProposalWithdraw,
)
from accession.schemas.reference import (
    DigitalProviderCreate,
    DigitalProviderPage,
    DigitalProviderPatch,
    DigitalProviderResponse,
    DigitalProviderView,
    LocationCreate,
    LocationDetail,
    LocationPage,
    LocationPatch,
    LocationResponse,
    MediaFormatCreate,
    MediaFormatPage,
    MediaFormatPatch,
    MediaFormatResponse,
    MediaFormatView,
    ReferenceData,
    SeriesGroupPage,
)
from accession.schemas.runtime import SettingsPatch, SettingsUpdateResponse
from accession.schemas.search import SearchQuery

__all__ = [
    "M2_ROUTES",
    "M3_ROUTES",
    "M4_IMAGE_ROUTES",
    "M4_ROUTES",
    "M5_ROUTES",
    "M6_AGENT_TOKEN_ROUTES",
    "M6_REVIEW_ROUTES",
    "M7_ROUTES",
    "M8_ROUTES",
    "REVIEWABLE_OPERATIONS",
    "ROUTES",
    "SERVED_ROUTES",
    "Precondition",
    "RouteContract",
    "route",
]

Precondition = Literal["required", "optional", "none", "rejected"]


@dataclass(frozen=True, slots=True)
class RouteContract:
    method: Literal["GET", "POST", "PATCH", "PUT", "DELETE"]
    path: str
    scope: str
    #: api-contract section that specifies the route.
    section: str
    response: type[BaseModel] | None
    request: type[BaseModel] | None = None
    query: type[BaseModel] | None = None
    status: int = 200
    #: ``Idempotency-Key`` accepted (mutations only).
    idempotent: bool = False
    #: ``?dry_run=true`` accepted (mutations only).
    dry_run: bool = False
    #: ``If-Match`` / ``expected_revision`` handling.
    precondition: Precondition = "none"
    #: Single-resource GET that returns ``ETag: "<revision>"``.
    etag: bool = False
    #: Non-JSON success body (``GET /agent-guide``).
    media_type: str = "application/json"
    #: New in M2 (False = an M1 route whose shapes change in M2).
    new_in_m2: bool = True

    @property
    def operation(self) -> str:
        """The idempotency operation string (api-contract §5)."""
        return f"{self.method} {self.path}"


READ = "catalog:read"
WRITE = "catalog:write"


def _write(
    method: Literal["POST", "PATCH", "PUT", "DELETE"],
    path: str,
    section: str,
    request: type[BaseModel] | None,
    response: type[BaseModel],
    *,
    status: int = 200,
    precondition: Precondition = "none",
    scope: str = WRITE,
    new_in_m2: bool = True,
) -> RouteContract:
    return RouteContract(
        method=method,
        path=path,
        scope=scope,
        section=section,
        response=response,
        request=request,
        status=status,
        idempotent=True,
        dry_run=True,
        precondition=precondition,
        new_in_m2=new_in_m2,
    )


def _read(
    path: str,
    section: str,
    response: type[BaseModel] | None,
    *,
    query: type[BaseModel] | None = None,
    etag: bool = False,
    scope: str = READ,
    media_type: str = "application/json",
    new_in_m2: bool = True,
) -> RouteContract:
    return RouteContract(
        method="GET",
        path=path,
        scope=scope,
        section=section,
        response=response,
        query=query,
        etag=etag,
        media_type=media_type,
        new_in_m2=new_in_m2,
    )


API = "/api/v1"

M2_ROUTES: Final[tuple[RouteContract, ...]] = (
    # §8.12 works
    _write("POST", f"{API}/works", "8.12", WorkCreateRequest, WorkResponse, status=201),
    _read(f"{API}/works/{{id}}", "8.12", WorkDetail, etag=True, new_in_m2=False),
    _write(
        "PATCH",
        f"{API}/works/{{id}}",
        "8.12",
        WorkPatch,
        WorkResponse,
        precondition="required",
        new_in_m2=False,
    ),
    _read(f"{API}/works/{{id}}/releases", "8.12", ReleaseSummaryPage),
    _read(f"{API}/works", "8.12", WorkPage, new_in_m2=False),
    # §8.13 releases
    _write("POST", f"{API}/releases", "8.13", ReleaseCreateRequest, ReleaseResponse, status=201),
    _read(f"{API}/releases/{{id}}", "8.13", ReleaseDetail, etag=True, new_in_m2=False),
    _write(
        "PATCH",
        f"{API}/releases/{{id}}",
        "8.13",
        ReleasePatch,
        ReleaseResponse,
        precondition="required",
        new_in_m2=False,
    ),
    _read(f"{API}/releases/{{id}}/holdings", "8.13", ReleaseHoldingPage),
    # §8.14 holdings
    _write(
        "POST",
        f"{API}/holdings",
        "8.14",
        HoldingCreateRequest,
        HoldingResponse,
        status=201,
        new_in_m2=False,
    ),
    _read(f"{API}/holdings/{{id}}", "8.14", HoldingView, etag=True, new_in_m2=False),
    _write(
        "PATCH",
        f"{API}/holdings/{{id}}",
        "8.14",
        HoldingPatch,
        HoldingResponse,
        precondition="required",
        new_in_m2=False,
    ),
    # §8.15 catalog entries
    _write(
        "POST",
        f"{API}/catalog-entries",
        "8.15",
        CatalogEntryRequest,
        CatalogEntryResponse,
        status=201,
        new_in_m2=False,
    ),
    # §8.16 identifiers
    _read(f"{API}/identifiers/lookup", "8.16", IdentifierLookupResponse),
    _write(
        "POST",
        f"{API}/releases/{{id}}/identifiers",
        "8.16",
        IdentifierAttachRequest,
        IdentifierAttachResponse,
        status=201,
        precondition="optional",
    ),
    _write(
        "POST",
        f"{API}/works/{{id}}/identifiers",
        "8.16",
        IdentifierAttachRequest,
        IdentifierAttachResponse,
        status=201,
        precondition="optional",
    ),
    _write(
        "DELETE",
        f"{API}/identifiers/{{id}}",
        "8.16",
        None,
        IdentifierDeleteResponse,
        precondition="optional",
    ),
    # §8.17 media formats
    _read(f"{API}/media-formats", "8.17", MediaFormatPage),
    _write(
        "POST", f"{API}/media-formats", "8.17", MediaFormatCreate, MediaFormatResponse, status=201
    ),
    _read(f"{API}/media-formats/{{code}}", "8.17", MediaFormatView),
    _write(
        "PATCH",
        f"{API}/media-formats/{{code}}",
        "8.17",
        MediaFormatPatch,
        MediaFormatResponse,
        precondition="rejected",
    ),
    # §8.18 locations
    _read(f"{API}/locations", "8.18", LocationPage),
    _write("POST", f"{API}/locations", "8.18", LocationCreate, LocationResponse, status=201),
    _read(f"{API}/locations/{{id}}", "8.18", LocationDetail, etag=True),
    _write(
        "PATCH",
        f"{API}/locations/{{id}}",
        "8.18",
        LocationPatch,
        LocationResponse,
        precondition="required",
    ),
    # §8.19 digital providers
    _read(f"{API}/digital-providers", "8.19", DigitalProviderPage),
    _write(
        "POST",
        f"{API}/digital-providers",
        "8.19",
        DigitalProviderCreate,
        DigitalProviderResponse,
        status=201,
    ),
    _read(f"{API}/digital-providers/{{id}}", "8.19", DigitalProviderView, etag=True),
    _write(
        "PATCH",
        f"{API}/digital-providers/{{id}}",
        "8.19",
        DigitalProviderPatch,
        DigitalProviderResponse,
        precondition="required",
    ),
    # §8.20 series groups
    _read(f"{API}/series-groups", "8.20", SeriesGroupPage),
    # §8.21 reference data, §8.22 agent guide
    _read(f"{API}/reference-data", "8.21", ReferenceData),
    _read(f"{API}/agent-guide", "8.22", None, scope="any", media_type="text/markdown"),
    # §8.23 search
    _read(f"{API}/search", "8.23", WorkPage, query=SearchQuery, new_in_m2=False),
    # §8.24 settings
    _write(
        "PATCH",
        f"{API}/settings",
        "8.24",
        SettingsPatch,
        SettingsUpdateResponse,
        scope="admin",
        new_in_m2=False,
    ),
)


M3_ROUTES: Final[tuple[RouteContract, ...]] = (
    # §9.1-§9.2 resolve (read-only POSTs), §9.3 commit
    RouteContract(
        method="POST",
        path=f"{API}/intake/resolve",
        scope=READ,
        section="9.1",
        response=ResolveResult,
        request=ResolveRequest,
        new_in_m2=False,
    ),
    RouteContract(
        method="POST",
        path=f"{API}/intake/resolve-batch",
        scope=READ,
        section="9.2",
        response=ResolveBatchResponse,
        request=ResolveBatchRequest,
        new_in_m2=False,
    ),
    _write(
        "POST",
        f"{API}/intake/commit",
        "9.3",
        IntakeCommitRequest,
        IntakeCommitResponse,
        status=201,
        new_in_m2=False,
    ),
)

M4_ROUTES: Final[tuple[RouteContract, ...]] = (
    # §11.1 candidates
    _read(f"{API}/metadata/candidates", "11.1", MetadataCandidatePage, new_in_m2=False),
    _read(f"{API}/metadata/candidates/{{id}}", "11.1", MetadataCandidateDetail, new_in_m2=False),
    # §11.2 search (a rate-limited POST read with outbound requests)
    RouteContract(
        method="POST",
        path=f"{API}/metadata/search",
        scope=READ,
        section="11.2",
        response=MetadataSearchResponse,
        request=MetadataSearchRequest,
        new_in_m2=False,
    ),
    # §11.3 accept / decline
    _write(
        "POST",
        f"{API}/metadata/candidates/{{id}}/accept",
        "11.3",
        CandidateAcceptRequest,
        CandidateAcceptResponse,
        precondition="required",
        new_in_m2=False,
    ),
    _write(
        "POST",
        f"{API}/metadata/candidates/{{id}}/decline",
        "11.3",
        None,
        CandidateDeclineResponse,
        new_in_m2=False,
    ),
    # §11.4 enrich (queues METADATA_FETCH)
    _write(
        "POST",
        f"{API}/works/{{id}}/enrich",
        "11.4",
        EnrichRequest,
        EnrichResponse,
        status=202,
        new_in_m2=False,
    ),
    # §11.5 jobs (reads; ``GET /jobs/{id}``: the initiating actor, an admin, or a would-be queuer)
    _read(f"{API}/jobs/{{id}}", "11.5", JobView, scope="initiator_or_admin", new_in_m2=False),
    _read(f"{API}/jobs", "11.5", JobPage, scope="admin", new_in_m2=False),
)

#: §11.6 images: specified and indexed now, **served from M4 wave 2** (ADR-0007). Not in the
#: OpenAPI snapshot until then.
M4_IMAGE_ROUTES: Final[tuple[RouteContract, ...]] = (
    RouteContract(
        method="POST",
        path=f"{API}/images",
        scope="images:write",
        section="11.6",
        response=ImageResponse,
        request=ImageUploadFields,
        status=201,
        idempotent=True,
        dry_run=True,
        media_type="multipart/form-data",
        new_in_m2=False,
    ),
    _read(f"{API}/images/{{id}}", "11.6", ImageView, new_in_m2=False),
    _read(
        f"{API}/images/{{id}}/variant/{{size}}",
        "11.6",
        None,
        media_type="image/webp",
        new_in_m2=False,
    ),
    _write(
        "PATCH",
        f"{API}/images/{{id}}",
        "11.6",
        ImagePatch,
        ImageResponse,
        scope="images:write",
        new_in_m2=False,
    ),
    _write(
        "DELETE",
        f"{API}/images/{{id}}",
        "11.6",
        None,
        ImageDeleteResponse,
        scope="images:write",
        new_in_m2=False,
    ),
)

ACTIVITY_READ = "activity:read"
ACTIVITY_WRITE = "activity:write"
ADMIN = "admin"

#: §12 people, users/grants, password and activity sessions (M5).
M5_ROUTES: Final[tuple[RouteContract, ...]] = (
    # §12.2 people
    _read(f"{API}/people", "12.2", PersonPage, new_in_m2=False),
    _write(
        "POST",
        f"{API}/people",
        "12.2",
        PersonCreate,
        PersonResponse,
        status=201,
        scope=ADMIN,
        new_in_m2=False,
    ),
    _write(
        "PATCH",
        f"{API}/people/{{id}}",
        "12.2",
        PersonPatch,
        PersonResponse,
        precondition="rejected",
        scope=ADMIN,
        new_in_m2=False,
    ),
    # §12.5 a person's activity page and summary
    _read(
        f"{API}/people/{{id}}/activity",
        "12.5",
        PersonActivityPage,
        query=PersonActivityQuery,
        scope=ACTIVITY_READ,
        new_in_m2=False,
    ),
    # §12.4 / §12.5 sessions
    _read(
        f"{API}/activity-sessions",
        "12.5",
        ActivitySessionPage,
        query=ActivityQuery,
        scope=ACTIVITY_READ,
        new_in_m2=False,
    ),
    _write(
        "POST",
        f"{API}/activity-sessions",
        "12.4",
        ActivitySessionCreate,
        ActivitySessionCreateResponse,
        status=201,
        scope=ACTIVITY_WRITE,
        new_in_m2=False,
    ),
    _read(
        f"{API}/activity-sessions/{{id}}",
        "12.4",
        ActivitySession,
        etag=True,
        scope=ACTIVITY_READ,
        new_in_m2=False,
    ),
    _write(
        "PATCH",
        f"{API}/activity-sessions/{{id}}",
        "12.4",
        ActivitySessionPatch,
        ActivitySessionResponse,
        precondition="required",
        scope=ACTIVITY_WRITE,
        new_in_m2=False,
    ),
    # §12.3 users, grants and password
    _read(f"{API}/users", "12.3", UserPage, scope=ADMIN, new_in_m2=False),
    RouteContract(
        method="POST",
        path=f"{API}/users",
        scope=ADMIN,
        section="12.3",
        response=UserResponse,
        request=UserCreate,
        status=201,
        idempotent=False,
        dry_run=True,
        new_in_m2=False,
    ),
    _read(f"{API}/users/{{id}}", "12.3", UserView, scope=ADMIN, new_in_m2=False),
    _write(
        "PATCH",
        f"{API}/users/{{id}}",
        "12.3",
        UserPatch,
        UserResponse,
        precondition="rejected",
        scope=ADMIN,
        new_in_m2=False,
    ),
    _write(
        "PUT",
        f"{API}/users/{{id}}/person-access",
        "12.3",
        PersonAccessPut,
        UserResponse,
        scope=ADMIN,
        new_in_m2=False,
    ),
    RouteContract(
        method="POST",
        path=f"{API}/auth/password",
        scope="session",
        section="12.3",
        response=None,
        request=PasswordChange,
        status=204,
        new_in_m2=False,
    ),
)

PROPOSALS_WRITE = "proposals:write"
PROPOSALS_APPROVE = "proposals:approve"

M6_REVIEW_ROUTES: Final[tuple[RouteContract, ...]] = (
    # §13.4 submitting
    _write(
        "POST",
        f"{API}/proposals",
        "13.4",
        ProposalCreate,
        ProposalResponse,
        status=201,
        scope=PROPOSALS_WRITE,
        new_in_m2=False,
    ),
    # §13.3 reading (own with proposals:write, all with proposals:approve; P10)
    _read(
        f"{API}/proposals",
        "13.3",
        ProposalPage,
        query=ProposalQuery,
        scope="proposals_write_own_or_approve",
        new_in_m2=False,
    ),
    _read(
        f"{API}/proposals/{{id}}",
        "13.3",
        ProposalView,
        etag=True,
        scope="submitter_or_approve",
        new_in_m2=False,
    ),
    # §13.5 deciding (optional If-Match on the proposal's revision, P19)
    _write(
        "POST",
        f"{API}/proposals/{{id}}/approve",
        "13.5",
        ProposalApprove,
        ProposalResponse,
        precondition="optional",
        scope=PROPOSALS_APPROVE,
        new_in_m2=False,
    ),
    _write(
        "POST",
        f"{API}/proposals/{{id}}/reject",
        "13.5",
        ProposalReject,
        ProposalResponse,
        precondition="optional",
        scope=PROPOSALS_APPROVE,
        new_in_m2=False,
    ),
    _write(
        "POST",
        f"{API}/proposals/{{id}}/withdraw",
        "13.5",
        ProposalWithdraw,
        ProposalResponse,
        precondition="optional",
        scope="submitter",
        new_in_m2=False,
    ),
    # §13.6 change feed
    _read(f"{API}/changes", "13.6", ChangePage, query=ChangesQuery, new_in_m2=False),
)

#: Catalog writes the M6 review policy may divert to a proposal (api-contract §13.2, §13.4):
#: they also document ``202 ProposalFiled`` for ``?review_fallback=proposal``.
REVIEWABLE_OPERATIONS: Final[frozenset[str]] = frozenset(
    {
        f"POST {API}/catalog-entries",
        f"POST {API}/works",
        f"PATCH {API}/works/{{id}}",
        f"POST {API}/releases",
        f"PATCH {API}/releases/{{id}}",
        f"POST {API}/holdings",
        f"PATCH {API}/holdings/{{id}}",
        f"POST {API}/releases/{{id}}/identifiers",
        f"POST {API}/works/{{id}}/identifiers",
        f"DELETE {API}/identifiers/{{id}}",
        f"POST {API}/intake/commit",
    }
)

#: M6-07 agent-token administration (api-contract §8.10 "M6 additions"; all admin-only).
#: ``tests/contract/test_m6_agent_tokens_contract.py`` checks them against the §7 table.
M6_AGENT_TOKEN_ROUTES: Final[tuple[RouteContract, ...]] = (
    _write(
        "PATCH",
        f"{API}/agent-tokens/{{id}}",
        "8.10",
        AgentTokenPatch,
        AgentTokenUpdateResponse,
        precondition="rejected",
        scope=ADMIN,
        new_in_m2=False,
    ),
    RouteContract(
        method="POST",
        path=f"{API}/agent-tokens/{{id}}/rotate",
        scope=ADMIN,
        section="8.10",
        response=AgentTokenRotateResponse,
        idempotent=False,
        dry_run=True,
        new_in_m2=False,
    ),
    _read(
        f"{API}/agent-tokens/{{id}}/snippets",
        "8.10",
        AgentTokenSnippets,
        scope=ADMIN,
        new_in_m2=False,
    ),
    _read(
        f"{API}/agent-tokens/{{id}}/audit-events",
        "8.10",
        AgentTokenAuditPage,
        query=AgentTokenAuditQuery,
        scope=ADMIN,
        new_in_m2=False,
    ),
)

#: §14 AI-assisted intake (M7). ``POST /ai/analyses`` needs a person (user actor) with
#: ``catalog:write``; the ``scope`` string says so.
M7_ROUTES: Final[tuple[RouteContract, ...]] = (
    _read(f"{API}/ai/status", "14.2", AiStatusView, new_in_m2=False),
    _write(
        "POST",
        f"{API}/ai/analyses",
        "14.3",
        AiAnalysisCreate,
        AiAnalysisResponse,
        status=202,
        scope="catalog:write+person",
        new_in_m2=False,
    ),
    _read(
        f"{API}/ai/analyses/{{id}}",
        "14.4",
        AiAnalysisView,
        scope="initiator_or_admin",
        new_in_m2=False,
    ),
)

#: §15 data portability (M8-01/M8-02): admin only. ``GET /export`` streams a file
#: (``application/json`` or ``application/zip``); ``POST /admin/backups`` queues
#: ``BACKUP_CREATE`` (``202``) and its dry run reports the plan without writing anything.
M8_ROUTES: Final[tuple[RouteContract, ...]] = (
    _read(
        f"{API}/export",
        "15.2",
        None,
        query=ExportQuery,
        scope="admin",
        media_type="application/json",
        new_in_m2=False,
    ),
    _read(f"{API}/admin/backups", "15.1", BackupStatus, scope="admin", new_in_m2=False),
    _write(
        "POST",
        f"{API}/admin/backups",
        "15.1",
        None,
        BackupQueued,
        status=202,
        scope="admin",
        new_in_m2=False,
    ),
)

#: Every indexed route (M2-M8, including the image routes).
ROUTES: Final[tuple[RouteContract, ...]] = (
    M2_ROUTES
    + M3_ROUTES
    + M4_ROUTES
    + M4_IMAGE_ROUTES
    + M5_ROUTES
    + M6_AGENT_TOKEN_ROUTES
    + M6_REVIEW_ROUTES
    + M7_ROUTES
    + M8_ROUTES
)
#: The indexed routes this version serves.
SERVED_ROUTES: Final[tuple[RouteContract, ...]] = ROUTES


def route(method: str, path: str) -> RouteContract:
    """The entry for ``method path`` (``KeyError`` if it is not an indexed route)."""
    for entry in ROUTES:
        if entry.method == method and entry.path == path:
            return entry
    raise KeyError(f"{method} {path}")
