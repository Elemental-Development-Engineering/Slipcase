"""Application factory (plan §3.1, M1-02).

``create_app(settings)`` has no side effects: it builds the engine object (SQLite opens files
lazily), middleware, routers and app state. Start-up work happens in the lifespan: create the
data directories (and fail fast when they are not writable, R1-11), auto-migrate with a
pre-migration snapshot when ``AUTO_MIGRATE=true`` (D12), check readiness, purge expired
idempotency records, then run ``app.state.startup_hooks``.

Extension points on ``app.state`` (see the report in the M1 README section of each module):

* ``actor_resolver`` — :func:`slipcase.security.actor.set_actor_resolver`;
* ``pipeline.review_policy`` / ``pipeline.proposal_filer`` —
  :func:`slipcase.services.pipeline.set_review_policy` / ``set_proposal_filer``;
* ``body_limits`` — :func:`slipcase.api.middleware.register_upload_route` for routes that take
  bodies over 1 MiB (M4 image upload); every other body is capped at 1 MiB;
* ``mcp`` — :class:`slipcase.mcp.McpService` (the ``/mcp`` mount; its session manager runs in
  the lifespan);
* ``startup_hooks`` — ``list[Callable[[FastAPI], None]]`` run (in a worker thread) at start-up,
  e.g. setup-code generation;
* ``job_registry`` / ``job_services`` / ``jobs`` / ``job_worker`` — the M4 job system
  (:mod:`slipcase.jobs`): register handlers, add services, run jobs synchronously
  (``jobs.drain()``), or wake the background worker (``job_worker.notify()``). The worker is
  started at the end of start-up when ``JOBS_ENABLED=true`` and stopped at shutdown;
* ``providers`` — :class:`slipcase.providers.ProviderService` (Open Library and TMDB are
  registered, both off until enabled);
  swap it with :func:`slipcase.providers.install_provider_service`;
* routers — append to :data:`slipcase.api.v1.ROUTERS`.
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
from joinery.db.engine import create_db_engine
from sqlalchemy.orm import Session

from slipcase import __version__
from slipcase.ai import AiConfig, AiService, install_ai_service
from slipcase.api.errors import install_error_handlers
from slipcase.api.middleware import (
    BodyLimits,
    BodySizeLimitMiddleware,
    RequestContextMiddleware,
    register_upload_route,
)
from slipcase.api.runtime import router as runtime_router
from slipcase.api.spa import install_spa
from slipcase.api.v1 import ROUTERS
from slipcase.api.v1.ai import ANALYSES_PATH
from slipcase.api.v1.images import UPLOAD_BODY_LIMIT, UPLOAD_PATH
from slipcase.catalog_layout import ensure_catalog_layout, sweep_staging
from slipcase.catalog_lock import CatalogLock
from slipcase.config import Settings, load_settings
from slipcase.db.migrations import upgrade_to_head
from slipcase.db.readiness import Readiness
from slipcase.db.session import Database
from slipcase.domain.catalog_review import CatalogReviewPolicy
from slipcase.images.limits import DECODE_SLOTS
from slipcase.jobs import JobRegistry, JobRunner, JobServices, JobWorker
from slipcase.jobs.worker import CACHE_PURGE_INTERVAL_SECONDS, RECOVERY_INTERVAL_SECONDS
from slipcase.log import log_always
from slipcase.mcp import install_mcp
from slipcase.providers import ProviderRegistry, ProviderService, install_provider_service
from slipcase.providers import cache as provider_cache
from slipcase.providers.openlibrary import OpenLibraryProvider
from slipcase.providers.tmdb import TmdbProvider
from slipcase.schemas.ai import AiAnalysisCreate
from slipcase.schemas.common import ErrorEnvelope
from slipcase.schemas.images import IMAGE_MAX_BYTES
from slipcase.security.actor import Actor, NullActorResolver, current_actor
from slipcase.security.auth import install_auth
from slipcase.security.host_origin import HostOriginMiddleware, StoredHosts
from slipcase.security.proxy import ProxyHeadersMiddleware
from slipcase.services import ai_staging, idempotency, sessions
from slipcase.services.accounts import users_exist
from slipcase.services.ai import AiCandidateHandler
from slipcase.services.app_settings import stored_allowed_hosts, stored_base_url
from slipcase.services.catalog import candidates
from slipcase.services.images import ImageVariantsHandler
from slipcase.services.metadata import MetadataFetchHandler
from slipcase.services.pipeline import Pipeline
from slipcase.services.portability.archive import sweep_work_dirs
from slipcase.services.portability.backups import BackupCreateHandler, schedule_due_backup
from slipcase.services.portability.gate import MaintenanceGate
from slipcase.services.proposals import ProposalFiler
from slipcase.storage import (
    DataDirError,
    filesystem_type,
    filesystem_warning,
    preflight_data_dir,
    require_data_root,
)

__all__ = ["check_data_dir", "create_app", "startup"]

log = logging.getLogger(__name__)

StartupHook = Callable[[FastAPI], None]


def check_data_dir(settings: Settings) -> None:
    """Start-up storage checks: fail fast on an unusable ``$DATA_DIR`` (R1-11), warn once when
    it is on a filesystem where SQLite WAL is unsafe (I-02).

    Raises :class:`slipcase.storage.DataDirError` after logging its one-line message (at any
    ``LOG_LEVEL``); ``python -m slipcase`` exits non-zero on it.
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


def startup(app: FastAPI) -> None:
    """Synchronous start-up work (run in a worker thread by the lifespan)."""
    settings: Settings = app.state.settings
    db: Database = app.state.db
    readiness: Readiness = app.state.readiness
    if app.state.catalog_lock is not None:
        require_data_root(settings.data_dir)
        try:
            ensure_catalog_layout(settings.data_dir)
            app.state.catalog_lock.acquire()
        except OSError as exc:
            raise DataDirError(settings.data_dir, settings.data_dir, str(exc)) from exc
    if not app.state.data_dir_checked:
        check_data_dir(settings)
    sweep_staging(settings.data_dir)
    try:
        sweep_work_dirs(settings.data_dir)  # a crashed backup's work files (M8 R1A-04)
    except OSError:
        log.exception("could not sweep stale backup work directories")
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
    worker: JobWorker = app.state.job_worker
    try:
        await anyio.to_thread.run_sync(startup, app)
        async with app.state.mcp.serve():  # the SDK session manager behind /mcp (ADR-0009)
            yield
    finally:
        await anyio.to_thread.run_sync(worker.stop)
        app.state.providers.http.close()
        app.state.ai.close()
        app.state.db.dispose()
        if app.state.catalog_lock is not None:
            app.state.catalog_lock.release()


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
            title="Slipcase API",
            version=__version__,
            description=(
                "Slipcase REST API v1. Errors use the envelope in ErrorEnvelope "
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


def register_housekeeping(
    worker: JobWorker, settings: Settings, *, purge_interval: float = CACHE_PURGE_INTERVAL_SECONDS
) -> None:
    runner = worker.runner

    def transaction(fn: Callable[[Session], object]) -> Callable[[], object]:
        def run() -> object:
            with runner.db.write() as session:
                return fn(session)

        return run

    worker.register_periodic(
        "provider cache",
        purge_interval,
        transaction(lambda s: provider_cache.purge_expired(s, now=runner.clock())),
    )
    worker.register_periodic(
        "metadata candidates",
        purge_interval,
        transaction(lambda s: candidates.expire_and_purge(s, now=runner.clock())),
    )
    worker.register_periodic(
        "staged photos", purge_interval, lambda: ai_staging.purge_staging(runner.db, settings)
    )
    worker.register_periodic("idempotency", purge_interval, transaction(idempotency.purge_expired))
    worker.register_periodic(
        "sessions", 86400, transaction(lambda s: sessions.purge_expired_sessions(s, runner.clock()))
    )
    worker.register_periodic(
        "scheduled backups",
        RECOVERY_INTERVAL_SECONDS,
        lambda: schedule_due_backup(runner.db, settings, now=runner.clock()),
    )


def create_app(settings: Settings | None = None, *, web_dir: Path | None = None) -> FastAPI:
    settings = settings or load_settings()
    app = FastAPI(
        title="Slipcase API",
        version=__version__,
        lifespan=_lifespan,
        openapi_url=None,  # served below, behind authentication (security.md §5)
        docs_url=None,  # Swagger/ReDoc pull assets from a CDN, which the CSP forbids
        redoc_url=None,
    )
    engine = create_db_engine(
        settings.data_dir / "current" / "db" / "catalog.sqlite3", create_dirs=False
    )
    db = Database(engine)
    readiness = Readiness(engine, settings.data_dir)
    app.state.settings = settings
    app.state.db = db
    app.state.readiness = readiness
    app.state.actor_resolver = NullActorResolver()
    # ADR-0006 §4, api-contract §13.2: agents' catalog writes are judged by the M6 policy; a
    # review-required write is 403 REVIEW_REQUIRED or, with ?review_fallback=proposal, a filed
    # proposal (202). Humans and system actors are never reviewed.
    # Embedded ASGI lifespans share ownership; the server entry point already owns it exclusively.
    app.state.maintenance_gate = MaintenanceGate(settings.data_dir)
    app.state.catalog_lock = CatalogLock(settings.data_dir, shared=True)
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
    register_housekeeping(app.state.job_worker, settings)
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
    app.state.data_dir_checked = False  # python -m slipcase checks before serving
    app.state.body_limits = BodyLimits()  # upload routes register here (M4, R1-07)
    # At most IMAGE_DECODE_CONCURRENCY image decodes at once in the process (M4 R1-09); the
    # upload route also waits for a thread on this many tokens, so waiting uploads hold none.
    DECODE_SLOTS.set_limit(settings.image_decode_concurrency)
    app.state.upload_spool_limiter = anyio.CapacityLimiter(4)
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
    app.add_middleware(
        ProxyHeadersMiddleware,
        trusted=settings.trusted_proxies,
        trust_forwarded_host=settings.trust_forwarded_host,
    )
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
