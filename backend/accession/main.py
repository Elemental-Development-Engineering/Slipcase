"""Application factory (plan §3.1, M1-02).

``create_app(settings)`` has no side effects: it builds the engine object (SQLite opens files
lazily), middleware, routers and app state. Start-up work happens in the lifespan: create the
data directories (and fail fast when they are not writable, R1-11), auto-migrate with a
pre-migration snapshot when ``AUTO_MIGRATE=true`` (D12), check readiness, purge expired
idempotency records, then run ``app.state.startup_hooks``.

Extension points on ``app.state`` (see the report in the M1 README section of each module):

* ``actor_resolver`` — :func:`accession.security.actor.set_actor_resolver`;
* ``pipeline.review_policy`` / ``pipeline.proposal_filer`` —
  :func:`accession.services.pipeline.set_review_policy` / ``set_proposal_filer``;
* ``body_limits`` — :func:`accession.api.middleware.register_upload_route` for routes that take
  bodies over 1 MiB (M4 image upload); every other body is capped at 1 MiB;
* ``mcp`` — :class:`accession.mcp.McpService` (the ``/mcp`` mount; its session manager runs in
  the lifespan);
* ``startup_hooks`` — ``list[Callable[[FastAPI], None]]`` run (in a worker thread) at start-up,
  e.g. setup-code generation;
* ``job_registry`` / ``job_services`` / ``jobs`` / ``job_worker`` — the M4 job system
  (:mod:`accession.jobs`): register handlers, add services, run jobs synchronously
  (``jobs.drain()``), or wake the background worker (``job_worker.notify()``). The worker is
  started at the end of start-up when ``JOBS_ENABLED=true`` and stopped at shutdown;
* ``providers`` — :class:`accession.providers.ProviderService` (Open Library and TMDB are
  registered, both off until enabled);
  swap it with :func:`accession.providers.install_provider_service`;
* routers — append to :data:`accession.api.v1.ROUTERS`.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

import anyio
import anyio.to_thread
from fastapi import Depends, FastAPI
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse

from accession import __version__
from accession.ai import AiConfig, AiService, install_ai_service
from accession.api.errors import install_error_handlers
from accession.api.middleware import (
    BodyLimits,
    BodySizeLimitMiddleware,
    RequestContextMiddleware,
    register_upload_route,
)
from accession.api.runtime import router as runtime_router
from accession.api.spa import install_spa
from accession.api.v1 import ROUTERS
from accession.api.v1.ai import ANALYSES_PATH
from accession.api.v1.images import UPLOAD_BODY_LIMIT, UPLOAD_PATH
from accession.config import Settings, load_settings
from accession.db.engine import create_db_engine
from accession.db.migrations import upgrade_to_head
from accession.db.readiness import Readiness
from accession.db.session import Database
from accession.domain.catalog_review import CatalogReviewPolicy
from accession.images.limits import DECODE_SLOTS
from accession.jobs import JobRegistry, JobRunner, JobServices, JobWorker
from accession.log import log_always
from accession.mcp import install_mcp
from accession.providers import ProviderRegistry, ProviderService, install_provider_service
from accession.providers.openlibrary import OpenLibraryProvider
from accession.providers.tmdb import TmdbProvider
from accession.schemas.ai import AiAnalysisCreate
from accession.schemas.common import ErrorEnvelope
from accession.schemas.images import IMAGE_MAX_BYTES
from accession.security.actor import Actor, NullActorResolver, current_actor
from accession.security.auth import install_auth
from accession.security.host_origin import HostOriginMiddleware, StoredHosts
from accession.security.proxy import ProxyHeadersMiddleware
from accession.services import idempotency
from accession.services.accounts import users_exist
from accession.services.ai import AiCandidateHandler
from accession.services.app_settings import stored_allowed_hosts, stored_base_url
from accession.services.images import ImageVariantsHandler
from accession.services.metadata import MetadataFetchHandler
from accession.services.pipeline import Pipeline
from accession.services.portability.archive import sweep_work_dirs
from accession.services.portability.backups import BackupCreateHandler
from accession.services.portability.gate import InstanceBusy, InstanceLock, MaintenanceGate
from accession.services.portability.restore import find_restore_leftovers, format_recovery
from accession.services.proposals import ProposalFiler
from accession.storage import (
    DataDirError,
    filesystem_type,
    filesystem_warning,
    preflight_data_dir,
)

__all__ = ["check_data_dir", "create_app", "startup"]

log = logging.getLogger(__name__)

StartupHook = Callable[[FastAPI], None]


def check_data_dir(settings: Settings) -> None:
    """Start-up storage checks: fail fast on an unusable ``$DATA_DIR`` (R1-11), warn once when
    it is on a filesystem where SQLite WAL is unsafe (I-02).

    Raises :class:`accession.storage.DataDirError` after logging its one-line message (at any
    ``LOG_LEVEL``); ``python -m accession`` exits non-zero on it.
    """
    try:
        preflight_data_dir(settings)
    except DataDirError as exc:
        log_always(
            log,
            logging.CRITICAL,
            str(exc),
            extra={"event": "startup.data_dir_unwritable", "path": str(exc.path)},
        )
        raise
    fs_type = filesystem_type(settings.data_dir)
    warning = filesystem_warning(settings.data_dir, fs_type) if fs_type else None
    if warning:
        log.warning(
            warning,
            extra={
                "event": "startup.data_dir_filesystem",
                "path": str(settings.data_dir),
                "detail": {"fs_type": fs_type},
            },
        )


def _warn_restore_leftovers(settings: Settings) -> None:
    """A restore that crashed (or could not roll back) leaves directories in ``$DATA_DIR``; the
    one holding the replaced catalog is never deleted automatically (M8 R2-06)."""
    for leftover in find_restore_leftovers(settings.data_dir):
        log.warning(
            "%s was left by an interrupted restore.\n%s",
            leftover.path,
            format_recovery(leftover, settings.data_dir),
            extra={
                "event": "startup.restore_leftover",
                "detail": {"path": str(leftover.path), "kind": leftover.kind},
            },
        )


def startup(app: FastAPI) -> None:
    """Synchronous start-up work (run in a worker thread by the lifespan)."""
    settings: Settings = app.state.settings
    db: Database = app.state.db
    readiness: Readiness = app.state.readiness
    if not app.state.data_dir_checked:
        check_data_dir(settings)  # raises: the lifespan fails and the server exits
    try:
        # M8-03: held for the process lifetime; `accession-admin restore` refuses while it is.
        app.state.instance_lock.acquire_shared()
    except InstanceBusy as exc:
        log_always(log, logging.CRITICAL, str(exc), extra={"event": "startup.restore_running"})
        raise
    try:
        sweep_work_dirs(settings.data_dir)  # a crashed backup's work files (M8 R1A-04)
    except OSError:
        log.exception("could not sweep stale backup work directories")
    _warn_restore_leftovers(settings)
    if settings.auto_migrate:
        try:
            upgrade_to_head(
                db.engine,
                db_path=settings.database_path,
                snapshot_dir=settings.backup_destination(),
            )
        except Exception:
            log.exception("automatic migration failed; /readyz will report not ready")
    report = readiness.check()
    if not report.ready:
        log.warning("not ready", extra={"detail": report.checks})
    if report.schema == "ok":
        with db.write() as session:
            purged = idempotency.purge_expired(session)
        if purged:
            log.info("purged expired idempotency records", extra={"detail": purged})
    for hook in list(app.state.startup_hooks):
        hook(app)
    if settings.jobs_enabled and report.schema == "ok":
        # The single in-process worker (plan §3.1); it reclaims expired leases first (restart
        # recovery). Not started on an old schema: the jobs table may not exist yet.
        app.state.job_worker.start()


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    # Bound the threads that run sync endpoints (default 40) so many readers cannot starve the
    # writer holding SQLite's lock (M8 benchmark); the limiter is per event loop.
    anyio.to_thread.current_default_thread_limiter().total_tokens = (
        app.state.settings.request_threads
    )
    await anyio.to_thread.run_sync(startup, app)
    worker: JobWorker = app.state.job_worker
    try:
        async with app.state.mcp.serve():  # the SDK session manager behind /mcp (ADR-0009)
            yield
    finally:
        await anyio.to_thread.run_sync(worker.stop)
        app.state.instance_lock.release()
        app.state.providers.http.close()
        app.state.ai.close()
        app.state.db.dispose()


def _rewrite_validation_refs(node: Any) -> Any:
    target = "#/components/schemas/HTTPValidationError"
    if isinstance(node, dict):
        if node.get("$ref") == target:
            return {"$ref": "#/components/schemas/ErrorEnvelope"}
        return {k: _rewrite_validation_refs(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_rewrite_validation_refs(v) for v in node]
    return node


def _openapi_factory(app: FastAPI) -> Callable[[], dict[str, Any]]:
    def openapi() -> dict[str, Any]:
        if app.openapi_schema is not None:
            return app.openapi_schema
        spec = get_openapi(
            title="Accession API",
            version=__version__,
            description=(
                "Accession REST API v1. Errors use the envelope in ErrorEnvelope "
                "(docs/api-contract.md §3)."
            ),
            routes=app.routes,
        )
        spec = _rewrite_validation_refs(spec)
        schemas = spec.setdefault("components", {}).setdefault("schemas", {})
        schemas.pop("HTTPValidationError", None)
        schemas.pop("ValidationError", None)
        for name, schema in ErrorEnvelope.model_json_schema(
            ref_template="#/components/schemas/{model}"
        )["$defs"].items():
            schemas.setdefault(name, schema)
        envelope = ErrorEnvelope.model_json_schema(ref_template="#/components/schemas/{model}")
        envelope.pop("$defs", None)
        schemas["ErrorEnvelope"] = envelope
        # Request bodies a route reads itself (JSON or multipart) and names by $ref.
        for model in (AiAnalysisCreate,):
            body = model.model_json_schema(ref_template="#/components/schemas/{model}")
            for prop in body.get("properties", {}).values():
                if "default" in prop and prop["default"] is None:
                    del prop["default"]  # as FastAPI renders an optional body field
            for name, schema in body.pop("$defs", {}).items():
                schemas.setdefault(name, schema)
            schemas.setdefault(model.__name__, body)
        app.openapi_schema = spec
        return app.openapi_schema

    return openapi


def create_app(settings: Settings | None = None, *, web_dir: Path | None = None) -> FastAPI:
    settings = settings or load_settings()
    app = FastAPI(
        title="Accession API",
        version=__version__,
        lifespan=_lifespan,
        openapi_url=None,  # served below, behind authentication (security.md §5)
        docs_url=None,  # Swagger/ReDoc pull assets from a CDN, which the CSP forbids
        redoc_url=None,
    )
    engine = create_db_engine(settings.database_path, create_dirs=False)
    db = Database(engine)
    readiness = Readiness(engine, settings.data_dir)
    app.state.settings = settings
    app.state.db = db
    app.state.readiness = readiness
    app.state.actor_resolver = NullActorResolver()
    # ADR-0006 §4, api-contract §13.2: agents' catalog writes are judged by the M6 policy; a
    # review-required write is 403 REVIEW_REQUIRED or, with ?review_fallback=proposal, a filed
    # proposal (202). Humans and system actors are never reviewed.
    # M8-02: the backup maintenance gate (ADR-0007 step 1) and the instance lock (M8-03).
    app.state.maintenance_gate = MaintenanceGate(settings.data_dir)
    app.state.instance_lock = InstanceLock(settings.data_dir)
    app.state.pipeline = Pipeline(
        db,
        readiness=readiness,
        review_policy=CatalogReviewPolicy(),
        proposal_filer=ProposalFiler(settings),
        gate=app.state.maintenance_gate,
    )
    app.state.startup_hooks = []
    app.state.job_registry = JobRegistry()
    app.state.job_services = JobServices(db=db, settings=settings, pipeline=app.state.pipeline)
    app.state.jobs = JobRunner(app.state.job_services, app.state.job_registry)
    app.state.job_worker = JobWorker(app.state.jobs)
    # Metadata providers (M4): Open Library and TMDB are registered but off until an admin
    # enables them (and, for TMDB, configures TMDB_API_KEY).
    registry = ProviderRegistry(OpenLibraryProvider(), TmdbProvider())
    install_provider_service(app, ProviderService(db, settings, registry))
    app.state.job_registry.register(MetadataFetchHandler())
    app.state.job_registry.register(ImageVariantsHandler())
    # AI-assisted intake (M7): off by default; the outbound client is built only on the first
    # real request (never while AI_ENABLED is off), ADR-0013.
    install_ai_service(app, AiService())
    app.state.job_registry.register(AiCandidateHandler())
    # M8-02: full backup archives (on demand and on BACKUP_SCHEDULE) under the maintenance gate.
    app.state.job_registry.register(BackupCreateHandler())
    app.state.job_services.extras["maintenance_gate"] = app.state.maintenance_gate
    ai_config = AiConfig.from_settings(settings)
    if ai_config.enabled and ai_config.plain_http:
        log.warning(
            "the AI endpoint uses plain HTTP",
            extra={"event": "ai.plain_http", "detail": {"host": ai_config.host}},
        )
    app.state.data_dir_checked = False  # python -m accession checks before serving
    # ADR-0014: set by python -m accession once the automatic HTTPS listener serves.
    app.state.auto_https = None
    app.state.body_limits = BodyLimits()  # upload routes register here (M4, R1-07)
    # At most IMAGE_DECODE_CONCURRENCY image decodes at once in the process (M4 R1-09); the
    # upload route also waits for a thread on this many tokens, so waiting uploads hold none.
    DECODE_SLOTS.set_limit(settings.image_decode_concurrency)
    app.state.image_decode_limiter = anyio.CapacityLimiter(settings.image_decode_concurrency)
    register_upload_route(  # M4-06: POST /images streams up to 15 MB (+ multipart framing)
        app, "POST", UPLOAD_PATH, UPLOAD_BODY_LIMIT, reported_limit=IMAGE_MAX_BYTES
    )
    register_upload_route(  # M7: a photo sent with POST /ai/analyses; a JSON body there stays ≤1 MB
        app,
        "POST",
        ANALYSES_PATH,
        UPLOAD_BODY_LIMIT,
        reported_limit=IMAGE_MAX_BYTES,
        content_type="multipart/form-data",
    )
    install_auth(app)  # session/bearer resolver + CSRF, setup code (M1-04/M1-05)

    def read_stored_hosts() -> StoredHosts:
        with db.read() as session:
            return StoredHosts(
                stored_base_url(session), stored_allowed_hosts(session), users_exist(session)
            )

    # Middleware: the last added is outermost.
    # Proxy headers → request context → body limit → host/origin → /mcp mount → FastAPI routing.
    install_mcp(app)  # innermost: /mcp sees the Host/Origin checks, body limit and request id
    app.add_middleware(HostOriginMiddleware, settings=settings, stored_hosts=read_stored_hosts)
    app.add_middleware(BodySizeLimitMiddleware, limits=app.state.body_limits)
    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(ProxyHeadersMiddleware, trusted=settings.trusted_proxies)
    install_error_handlers(app)

    app.include_router(runtime_router)
    for router in ROUTERS:
        app.include_router(router)

    @app.get("/openapi.json", include_in_schema=False)
    def openapi_json(_actor: Annotated[Actor, Depends(current_actor)]) -> JSONResponse:
        return JSONResponse(app.openapi())

    app.openapi = _openapi_factory(app)  # type: ignore[method-assign]
    install_spa(app, web_dir)  # last: the catch-all must not shadow API routes
    return app
