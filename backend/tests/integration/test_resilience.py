"""M8-08 outage and restart tests (plan §14 M8; ``docs/resilience.md``).

Every fault is injected, never real: providers and the AI endpoint are ``httpx.MockTransport``
handlers that raise, the SQLite writer lock is held by a second connection, a full disk is an
``OSError(ENOSPC)`` from ``os.fsync`` or SQLite's own ``SQLITE_FULL`` (a ``max_page_count`` cap),
a killed process is a :class:`ProcessKilled` ``BaseException`` that nothing in the app catches,
and a restart is a second ``create_app`` over the same ``$DATA_DIR``.

Each test checks the same two things afterwards: nothing was half-written (row counts unchanged,
or exactly the one intended entry; ``PRAGMA integrity_check`` and ``foreign_key_check`` clean; the
search index has no drift; no orphan image or temp file) and there is never a duplicate Holding.
"""

from __future__ import annotations

import errno
import json
import os
import sqlite3
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import exc as sa_exc
from sqlalchemy import text

from slipcase.config import Settings
from slipcase.db import engine as db_engine
from slipcase.db.session import Database
from slipcase.domain.clock import format_timestamp, new_id, utc_now, utc_now_iso
from slipcase.domain.review import NeverRequireReview
from slipcase.images import codec
from slipcase.images.staging import STAGING_DIR
from slipcase.jobs import JobState
from slipcase.jobs import worker as job_worker
from slipcase.main import create_app
from slipcase.providers import ProviderRegistry, ProviderService, install_provider_service
from slipcase.providers.http import OutboundClient, OutboundError
from slipcase.providers.mock import MOCK_ADDRESS, MockProvider, MockRecord, MockServer
from slipcase.security.actor import Actor, StaticActorResolver, set_actor_resolver
from slipcase.security.tokens import generate_token
from slipcase.services import search_index
from slipcase.services.pipeline import set_review_policy
from tests import image_fixtures as fx
from tests.auth_helpers import bearer, csrf_headers, login
from tests.catalog_support import fixture_user
from tests.factory import create_test_database, load_catalog_fixture, make_settings
from tests.integration.test_ai import FakeModel, ai_settings, install_fake

EDITOR = "8c37bddd-3ab0-4816-a725-754c7045fb04"  # editor_demo
ADMIN = "54b5f983-9109-46f6-81d0-7399b176743a"  # admin_demo
PAPERBACK = "10ca850d-3581-4a2c-8a3a-2c1526195e01"  # a VERIFIED Release in the fixture
LOCAL = "http://localhost:8080"
ENTRIES = "/api/v1/catalog-entries"
COMMIT = "/api/v1/intake/commit"
RESOLVE = "/api/v1/intake/resolve"
IMAGES = "/api/v1/images"
NEW_UPC = "088000000145"  # checksum-valid, not in the fixture
ISBN = "9780441172719"


class ProcessKilled(BaseException):
    """A process death: a ``BaseException`` no handler, middleware or job runner catches."""


# --------------------------------------------------------------------------- invariants


def table_counts(db: Database) -> dict[str, int]:
    """Row counts of every table (FTS shadow tables included)."""
    with db.read() as s:
        names = s.execute(
            text("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")
        ).scalars()
        return {n: int(s.execute(text(f'SELECT count(*) FROM "{n}"')).scalar_one()) for n in names}


def assert_consistent(db: Database) -> None:
    """No silent corruption: SQLite's own checks pass and the search index matches the Works."""
    with db.read() as s:
        assert s.execute(text("PRAGMA integrity_check")).scalars().all() == ["ok"]
        assert s.execute(text("PRAGMA foreign_key_check")).all() == []
        assert search_index.find_drift(s) == []
        dupes = s.execute(
            text(
                "SELECT h.id FROM holdings h JOIN audit_events a ON a.entity_id = h.id "
                "WHERE a.action = 'holding.created' GROUP BY h.id HAVING count(*) > 1"
            )
        ).all()
        assert dupes == []


def changed(before: dict[str, int], after: dict[str, int]) -> dict[str, int]:
    """Tables whose row count moved, with the difference."""
    return {t: after[t] - before[t] for t in after if after[t] != before.get(t, 0)}


def image_files(settings: Settings) -> list[Path]:
    root = settings.images_dir
    return sorted(p for p in root.rglob("*") if p.is_file()) if root.exists() else []


def holdings_of(db: Database, release_id: str) -> int:
    with db.read() as s:
        return int(
            s.execute(
                text("SELECT count(*) FROM holdings WHERE release_id = :r"), {"r": release_id}
            ).scalar_one()
        )


def scalar(db: Database, sql: str, **params: Any) -> Any:
    with db.read() as s:
        return s.execute(text(sql), params).scalar_one_or_none()


# --------------------------------------------------------------------------- worlds


@pytest.fixture
def world(tmp_path: Path, migrated_template: Path) -> Iterator[tuple[Settings, Database]]:
    """``$DATA_DIR`` with the whole catalog fixture; tests build their own apps over it."""
    settings = make_settings(tmp_path)
    db = create_test_database(settings, migrated_template)
    load_catalog_fixture(db)
    yield settings, db
    db.dispose()


def build_app(settings: Settings, actor: Actor | None = None) -> FastAPI:
    """A fresh process over ``settings`` (a restart is simply a second call)."""
    app = create_app(settings, web_dir=settings.data_dir.parent / "no-web-build")
    if actor is not None:
        set_actor_resolver(app, StaticActorResolver(actor))
    return app


@contextmanager
def running(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app, base_url=LOCAL) as client:
        yield client


def test_request_threads_cap_the_sync_endpoint_pool(world: tuple[Settings, Database]) -> None:
    import anyio.to_thread

    settings, _db = world

    async def total() -> float:
        return anyio.to_thread.current_default_thread_limiter().total_tokens

    with running(build_app(settings, editor())) as client:
        portal = client.portal
        assert portal is not None
        assert portal.call(total) == settings.request_threads == 16


def editor() -> Actor:
    return fixture_user(EDITOR)


def scan_body(**extra: Any) -> dict[str, Any]:
    return {
        "work": {"mode": "new", "type": "FILM", "title": "Harbor Lights"},
        "release": {"mode": "new", "display_name": "DVD", "formats": [{"code": "DVD"}]},
        "holding": {"ownership_kind": "PHYSICAL", "condition": "GOOD"},
        "scan": {"raw_code": NEW_UPC, "symbology": "UPC_A", "media_hint": "FILM"},
    } | extra


def upload(
    client: TestClient, data: bytes | None = None, *, headers: dict[str, str] | None = None
) -> httpx.Response:
    return client.post(
        IMAGES,
        files={"file": ("cover.jpg", data or fx.jpeg_with_gps(), "image/jpeg")},
        data={"release_id": PAPERBACK, "role": "COVER"},
        headers=headers or {},
    )


def error_code(r: httpx.Response) -> str:
    return str(r.json()["error"]["code"])


# --------------------------------------------------------------------------- provider / AI offline


def _offline_handler(exc: Exception) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        raise exc

    return handler


def _no_dns(host: str) -> list[str]:
    raise OutboundError(f"cannot resolve {host}")


@pytest.mark.parametrize(
    ("transport_error", "resolver"),
    [
        (httpx.ConnectError("connection refused"), lambda _h: [MOCK_ADDRESS]),
        (None, _no_dns),
        (httpx.ReadTimeout("no answer"), lambda _h: [MOCK_ADDRESS]),
    ],
    ids=["connect-refused", "dns-failure", "timeout"],
)
def test_provider_outage_keeps_manual_intake_working(
    world: tuple[Settings, Database],
    transport_error: Exception | None,
    resolver: Callable[[str], list[str]],
) -> None:
    settings, db = world
    app = build_app(settings, editor())
    server = MockServer([MockRecord("m-dune", "BOOK", "Dune", identifiers=(("ISBN_13", ISBN),))])
    handler = _offline_handler(transport_error) if transport_error else server.handler
    outbound = OutboundClient(transport=httpx.MockTransport(handler), resolver=resolver)
    enabled = settings.model_copy(update={"providers_enabled": ("mock",)})
    install_provider_service(
        app, ProviderService(db, enabled, ProviderRegistry(MockProvider()), http=outbound)
    )
    before = table_counts(db)
    with running(app) as client:
        # a scan still resolves locally; the provider failure is a warning, not an error
        resolved = client.post(
            RESOLVE, json={"raw_code": ISBN, "symbology": "EAN_13", "media_hint": "BOOK"}
        )
        assert resolved.status_code == 200, resolved.text
        assert resolved.json()["match_status"] == "NONE"
        assert resolved.json()["candidates"] == []
        # an explicit provider search says so, with the documented code
        search = client.post("/api/v1/metadata/search", json={"query": "Dune", "type": "BOOK"})
        assert search.status_code == 503 and error_code(search) == "PROVIDER_UNAVAILABLE"
        assert search.json()["error"]["details"]["reason"] == "all_failed"
        # only the negative cache moved: the outage is remembered briefly, nothing else
        assert set(changed(before, table_counts(db))) <= {"provider_cache"}
        assert {o for (o,) in _rows(db, "SELECT outcome FROM provider_cache")} <= {"ERROR"}
        # manual intake is untouched: one Work, Release, identifier and Holding
        committed = client.post(COMMIT, json=scan_body(), headers={"Idempotency-Key": "offline"})
        assert committed.status_code == 201, committed.text
        release_id = committed.json()["release"]["id"]
        # enrichment is queued and retried later; it stages nothing while providers are down
        work_id = committed.json()["work"]["id"]
        assert client.post(f"/api/v1/works/{work_id}/enrich").status_code == 202
        (job,) = app.state.jobs.drain()
        assert job.state is JobState.PENDING and job.attempts == 1, job
        assert job.last_error and "every provider call failed" in job.last_error
    assert holdings_of(db, release_id) == 1
    assert scalar(db, "SELECT count(*) FROM metadata_candidates") == 0
    delta = changed(before, table_counts(db))
    assert delta["holdings"] == delta["works"] == delta["releases"] == delta["identifiers"] == 1
    entry_tables = {
        "works", "releases", "release_contents", "release_formats", "identifiers", "holdings",
        "audit_events", "idempotency_records", "search_docs", "jobs", "provider_cache",
    }  # fmt: skip
    assert {t for t in delta if not t.startswith("search_index")} <= entry_tables, delta
    assert delta["jobs"] == 1
    assert_consistent(db)


def test_ai_outage_on_a_photo_leaves_nothing_staged_and_manual_intake_works(
    tmp_path: Path, migrated_template: Path
) -> None:
    settings = ai_settings(tmp_path)
    db = create_test_database(settings, migrated_template)
    load_catalog_fixture(db)
    try:
        app = build_app(settings, editor())
        model = FakeModel(error=httpx.ConnectError("model host down"))
        install_fake(app, model)
        before = table_counts(db)
        with running(app) as client:
            r = client.post(
                "/api/v1/ai/analyses",
                files={"file": ("cover.jpg", fx.jpeg_with_gps(400, 300), "image/jpeg")},
                data={"send_to_ai": "true", "work_type": "BOOK"},
            )
            assert r.status_code == 202, r.text
            analysis_id = r.json()["analysis"]["id"]
            (job,) = app.state.jobs.drain()
            assert job.state is JobState.FAILED and job.attempts == 1  # never re-sent
            view = client.get(f"/api/v1/ai/analyses/{analysis_id}").json()
            assert view["error"]["code"] == "ai_unreachable"
            assert view["candidate"] is None
            staging = settings.data_dir / STAGING_DIR
            if staging.exists():
                entries = list(staging.iterdir())
                assert [e for e in entries if not e.name.endswith(".state.json")] == []
                assert [e.name for e in entries] == [f"{analysis_id}.state.json"]
                state = json.loads((staging / f"{analysis_id}.state.json").read_text())
                assert state["state"] == "DISCARDED" and state["attached_image_id"] is None
            assert image_files(settings) == []
            committed = client.post(
                COMMIT, json=scan_body(), headers={"Idempotency-Key": "typed-by-hand"}
            )
            assert committed.status_code == 201, committed.text
        assert len(model.requests) == 1
        delta = changed(before, table_counts(db))
        assert delta.get("images", 0) == 0 and delta.get("metadata_candidates", 0) == 0
        assert delta["holdings"] == 1
        assert_consistent(db)
    finally:
        db.dispose()


# --------------------------------------------------------------------------- SQLite busy


@contextmanager
def short_busy_timeout(monkeypatch: pytest.MonkeyPatch, ms: int) -> Iterator[None]:
    """Engines created inside the block wait at most ``ms`` for the writer lock."""
    pragmas = tuple(
        f"PRAGMA busy_timeout={ms}" if p.startswith("PRAGMA busy_timeout") else p
        for p in db_engine.PRAGMAS
    )
    monkeypatch.setattr(db_engine, "PRAGMAS", pragmas)
    monkeypatch.setattr(db_engine, "BUSY_TIMEOUT_MS", ms)
    yield


@contextmanager
def writer_lock(settings: Settings) -> Iterator[sqlite3.Connection]:
    """Another process (e.g. the admin CLI) holding SQLite's writer lock."""
    conn = sqlite3.connect(
        settings.database_path, isolation_level=None, timeout=5, check_same_thread=False
    )
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


def test_a_brief_lock_is_waited_out_and_the_entry_commits_once(
    world: tuple[Settings, Database], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, db = world
    with short_busy_timeout(monkeypatch, 3000):
        app = build_app(settings, editor())
    before = table_counts(db)
    with running(app) as client, writer_lock(settings) as lock:
        releaser = threading.Timer(0.3, lock.rollback)
        releaser.start()
        started = time.monotonic()
        r = client.post(COMMIT, json=scan_body(), headers={"Idempotency-Key": "busy-1"})
        releaser.join()
        assert r.status_code == 201, r.text
        assert time.monotonic() - started >= 0.25  # it really waited for the lock
    assert holdings_of(db, r.json()["release"]["id"]) == 1
    assert changed(before, table_counts(db))["holdings"] == 1
    assert_consistent(db)


def test_a_lock_held_past_the_timeout_is_503_database_busy_and_the_retry_adds_one_holding(
    world: tuple[Settings, Database], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, db = world
    with short_busy_timeout(monkeypatch, 200):
        app = build_app(settings, editor())
    before = table_counts(db)
    with running(app) as client:
        with writer_lock(settings):
            r = client.post(COMMIT, json=scan_body(), headers={"Idempotency-Key": "busy-2"})
            assert r.status_code == 503, r.text
            assert error_code(r) == "STORAGE_UNAVAILABLE"
            assert r.json()["error"]["details"] == {"reason": "database_busy"}
            assert r.headers["Retry-After"] == "1"
            assert "locked" not in r.text  # no driver text leaks into the envelope
            upload_r = upload(client)
            assert upload_r.status_code == 503 and error_code(upload_r) == "STORAGE_UNAVAILABLE"
            assert upload_r.headers["Retry-After"] == "1"
        assert changed(before, table_counts(db)) == {}  # no partial commit, no key stored
        assert image_files(settings) == []  # the staged master file was never kept
        retry = client.post(COMMIT, json=scan_body(), headers={"Idempotency-Key": "busy-2"})
        assert retry.status_code == 201, retry.text
        assert retry.headers.get("Idempotent-Replayed") is None  # nothing was stored before
        again = client.post(COMMIT, json=scan_body(), headers={"Idempotency-Key": "busy-2"})
        assert again.headers.get("Idempotent-Replayed") == "true"
    assert holdings_of(db, retry.json()["release"]["id"]) == 1
    assert changed(before, table_counts(db))["holdings"] == 1
    assert_consistent(db)


# --------------------------------------------------------------------------- disk full


def _enospc(*_args: Any, **_kwargs: Any) -> None:
    raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))


def test_disk_full_on_the_image_write_leaves_no_file_and_no_row(
    world: tuple[Settings, Database], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, db = world
    app = build_app(settings, editor())
    before = table_counts(db)
    with running(app) as client:
        monkeypatch.setattr(os, "fsync", _enospc)  # the data never reaches the disk
        r = upload(client, headers={"Idempotency-Key": "full-1"})
        monkeypatch.undo()
        assert r.status_code == 503, r.text
        error = r.json()["error"]
        assert error["code"] == "STORAGE_UNAVAILABLE"
        assert error["details"] == {"reason": "disk_full"}
        assert str(settings.data_dir) not in r.text
        assert changed(before, table_counts(db)) == {}  # no image, job, audit or key row
        assert image_files(settings) == []  # not even the private temp file
        retry = upload(client, headers={"Idempotency-Key": "full-1"})
        assert retry.status_code == 201, retry.text  # space is back: the same key works
    assert len(image_files(settings)) == 1
    assert changed(before, table_counts(db))["images"] == 1
    assert_consistent(db)


@contextmanager
def capped_database(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> Iterator[None]:
    """Engines created inside the block cannot grow the database file (SQLite ``SQLITE_FULL``,
    exactly what a full disk gives): ``max_page_count`` is pinned to the current size."""
    with sqlite3.connect(settings.database_path) as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("VACUUM")  # no free pages left to reuse
        pages = int(conn.execute("PRAGMA page_count").fetchone()[0])
    monkeypatch.setattr(
        db_engine, "PRAGMAS", (*db_engine.PRAGMAS, f"PRAGMA max_page_count={pages}")
    )
    yield


def test_disk_full_on_the_database_write_rolls_the_entry_back(
    world: tuple[Settings, Database], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, db = world
    with capped_database(monkeypatch, settings):
        app = build_app(settings, editor())
    before = table_counts(db)
    with running(app) as client:
        body = {
            "work": {"mode": "new", "type": "BOOK", "title": "Too big to store"},
            "release": {"mode": "new", "notes": "r" * 4000},
            "holding": {"ownership_kind": "PHYSICAL", "notes": "h" * 2000},
        }
        for _ in range(2):  # and again: the failed write left nothing that blocks a retry
            r = client.post(ENTRIES, json=body, headers={"Idempotency-Key": "full-db"})
            assert r.status_code == 503, r.text
            assert r.json()["error"]["code"] == "STORAGE_UNAVAILABLE"
            assert r.json()["error"]["details"] == {"reason": "disk_full"}
            assert r.headers["Retry-After"] == "60"
        assert client.get(f"/api/v1/releases/{PAPERBACK}").status_code == 200  # reads still work
    assert changed(before, table_counts(db)) == {}
    assert_consistent(db)


def _real_sqlite_full() -> sqlite3.OperationalError:
    """A genuine ``SQLITE_FULL`` from SQLite itself (a 2-page in-memory database)."""
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("PRAGMA max_page_count=2")
        conn.execute("CREATE TABLE t (b BLOB)")
        conn.execute("INSERT INTO t VALUES (?)", (b"x" * 100_000,))
    except sqlite3.OperationalError as exc:
        assert exc.sqlite_errorcode == sqlite3.SQLITE_FULL
        return exc
    finally:
        conn.close()
    raise AssertionError("SQLite accepted the oversized row")


def test_disk_full_at_the_commit_of_an_upload_removes_the_staged_file(
    world: tuple[Settings, Database], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The master file is written just before the commit (ADR-0007 rule 5); when the commit then
    finds the database volume full, the file is removed again."""
    settings, db = world
    app = build_app(settings, editor())
    make_session = app.state.pipeline.db.write_session
    full = sa_exc.OperationalError("COMMIT", None, _real_sqlite_full())
    written: list[list[Path]] = []

    def full_at_commit() -> Any:
        session = make_session()

        def commit() -> None:
            written.append(image_files(settings))  # the staged master is on disk by now
            raise full

        session.commit = commit  # type: ignore[method-assign]
        return session

    before = table_counts(db)
    with running(app) as client:
        monkeypatch.setattr(app.state.pipeline.db, "write_session", full_at_commit)
        r = upload(client, headers={"Idempotency-Key": "full-commit"})
        monkeypatch.undo()
        assert r.status_code == 503, r.text
        assert r.json()["error"]["details"] == {"reason": "disk_full"}
        assert len(written) == 1 and len(written[0]) == 1  # it was written, then undone
        assert image_files(settings) == []
        assert changed(before, table_counts(db)) == {}
        retry = upload(client, headers={"Idempotency-Key": "full-commit"})
        assert retry.status_code == 201, retry.text
    assert len(image_files(settings)) == 1
    assert_consistent(db)


def test_disk_full_while_writing_variants_retries_the_job_cleanly(
    world: tuple[Settings, Database], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, db = world
    app = build_app(settings, editor())
    with running(app) as client:
        image = upload(client)
        assert image.status_code == 201, image.text
        image_id = image.json()["id"]
        master_files = image_files(settings)
        monkeypatch.setattr(os, "fsync", _enospc)
        (job,) = app.state.jobs.drain()
        monkeypatch.undo()
        assert job.state is JobState.PENDING and job.attempts == 1  # retried later
        assert job.last_error and "data volume is full" in job.last_error
        assert image_files(settings) == master_files  # no variant or temp file left behind
        assert client.get(f"{IMAGES}/{image_id}").json()["variants"] == []
        with db.write() as s:  # the backoff has passed
            s.execute(text("UPDATE jobs SET run_after = :t"), {"t": utc_now_iso()})
        (job,) = app.state.jobs.drain()
        assert job.state is JobState.SUCCEEDED and job.attempts == 2
        sizes = [v["size"] for v in client.get(f"{IMAGES}/{image_id}").json()["variants"]]
        assert sizes == [320, 1200]
    assert len(image_files(settings)) == 3
    assert_consistent(db)


# --------------------------------------------------------------------------- interrupted upload


async def _post_then_disconnect(
    app: FastAPI, path: str, content_type: bytes, body: bytes, declared: int
) -> list[dict[str, Any]]:
    """Send ``body`` (part of a ``declared``-byte request) in 64 KiB chunks, then disconnect."""
    chunks = [body[i : i + 65536] for i in range(0, len(body), 65536)]
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        if chunks:
            return {"type": "http.request", "body": chunks.pop(0), "more_body": True}
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"localhost:8080"),
            (b"content-type", content_type),
            (b"content-length", str(declared).encode()),
            (b"idempotency-key", b"cut-off"),
        ],
        "client": ("127.0.0.1", 50000),
        "server": ("localhost", 8080),
    }
    await app(scope, receive, send)  # type: ignore[arg-type]
    return sent


@pytest.mark.parametrize("kind", ["multipart-image", "json-entry"])
async def test_an_interrupted_upload_leaves_nothing_behind(
    world: tuple[Settings, Database],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    kind: str,
) -> None:
    settings, db = world
    spool = tmp_path / "spool"
    spool.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(spool))  # where the multipart parser spools
    app = build_app(settings, editor())
    before = table_counts(db)
    if kind == "multipart-image":
        image = fx.jpeg_with_gps() + os.urandom(3 * 1024 * 1024)  # cut off long before the end
        boundary = b"cutoffboundary"
        body = (
            b"--" + boundary + b'\r\nContent-Disposition: form-data; name="release_id"\r\n\r\n'
            + PAPERBACK.encode() + b"\r\n--" + boundary
            + b'\r\nContent-Disposition: form-data; name="file"; filename="c.jpg"\r\n'
            + b"Content-Type: image/jpeg\r\n\r\n" + image + b"\r\n--" + boundary + b"--\r\n"
        )  # fmt: skip
        assert len(body) > 2 * 1024 * 1024  # spills past the parser's in-memory buffer
        sent = await _post_then_disconnect(
            app, IMAGES, b"multipart/form-data; boundary=" + boundary, body[: len(body) // 2],
            len(body),
        )  # fmt: skip
    else:
        body = json.dumps(scan_body()).encode()
        sent = await _post_then_disconnect(
            app, COMMIT, b"application/json", body[: len(body) // 2], len(body)
        )
    # The client never sees it, but the answer is the same plain 400 for both kinds of body
    # (not an unhandled 500 logged with a traceback for every dropped phone upload).
    statuses = [m["status"] for m in sent if m["type"] == "http.response.start"]
    assert statuses == [400], statuses
    assert changed(before, table_counts(db)) == {}
    assert image_files(settings) == []
    assert list(spool.iterdir()) == []
    assert_consistent(db)


# --------------------------------------------------------------------------- killed jobs, restart


def _expire_leases(db: Database) -> None:
    """The time a restart takes: every lease the dead process held is now past."""
    past = format_timestamp(utc_now().replace(year=utc_now().year - 1))
    with db.write() as s:
        s.execute(
            text("UPDATE jobs SET lease_expires_at = :t WHERE state = 'RUNNING'"), {"t": past}
        )


def _job(db: Database, job_id: str) -> dict[str, Any]:
    with db.read() as s:
        return dict(
            s.execute(text("SELECT * FROM jobs WHERE id = :id"), {"id": job_id}).one()._mapping
        )


def test_a_variants_job_killed_mid_run_is_reclaimed_after_restart_without_duplicates(
    world: tuple[Settings, Database], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, db = world
    first = build_app(settings, editor())
    real_make_variant = codec.make_variant

    def die_on_the_second_size(master: Any, size: int) -> Any:
        if size == 1200:
            raise ProcessKilled
        return real_make_variant(master, size)

    with running(first) as client:
        image = upload(client)
        assert image.status_code == 201, image.text
        image_id, job_id = image.json()["id"], image.json()["variants_job_id"]
        monkeypatch.setattr(codec, "make_variant", die_on_the_second_size)
        with pytest.raises(ProcessKilled):
            first.state.jobs.run_once()  # the 320 px file is on disk, the row not yet updated
        monkeypatch.undo()
    assert _job(db, job_id)["state"] == "RUNNING"

    second = build_app(settings, editor())  # restart
    with running(second) as client:
        runner = second.state.jobs
        assert runner.recover().reclaimed == ()  # the lease is still valid: hands off
        assert runner.run_once() is None  # and it is not claimable twice
        _expire_leases(db)
        assert runner.recover().reclaimed == (job_id,)
        (record,) = runner.drain()
        assert record.state is JobState.SUCCEEDED and record.attempts == 2
        view = client.get(f"{IMAGES}/{image_id}").json()
    assert [v["size"] for v in view["variants"]] == [320, 1200]
    keys = {str(p.relative_to(settings.images_dir)) for p in image_files(settings)}
    with db.read() as s:
        row = s.execute(text("SELECT storage_key, variants FROM images")).one()
    expected = {row.storage_key, *(v["storage_key"] for v in json.loads(row.variants))}
    assert keys == expected  # the 320 px file of the killed attempt was replaced, not orphaned
    assert scalar(db, "SELECT count(*) FROM jobs") == 1
    assert_consistent(db)


def test_a_metadata_fetch_killed_after_staging_reuses_its_candidates_after_restart(
    world: tuple[Settings, Database], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, db = world
    enabled = settings.model_copy(update={"providers_enabled": ("mock",)})
    server = MockServer([MockRecord("m-dune", "BOOK", "Dune", creators=("Frank Herbert",))])

    def with_providers(app: FastAPI) -> FastAPI:
        service = ProviderService(
            db, enabled, ProviderRegistry(MockProvider()), http=server.client()
        )
        install_provider_service(app, service)
        app.state.job_services.providers = service
        return app

    first = with_providers(build_app(settings, editor()))
    with running(first) as client:
        work = client.post("/api/v1/works", json={"type": "BOOK", "title": "Dune"}).json()
        enrich = client.post(f"/api/v1/works/{work['id']}/enrich")
        assert enrich.status_code == 202, enrich.text
        job_id = enrich.json()["job"]["id"]

        def killed_before_recording(*_a: Any, **_k: Any) -> bool:
            raise ProcessKilled

        monkeypatch.setattr(job_worker.queue, "complete", killed_before_recording)
        with pytest.raises(ProcessKilled):
            first.state.jobs.run_once()  # candidates committed, the job still RUNNING
        monkeypatch.undo()
    staged = scalar(db, "SELECT count(*) FROM metadata_candidates")
    assert staged and _job(db, job_id)["state"] == "RUNNING"
    before = table_counts(db)

    second = with_providers(build_app(settings, editor()))
    with running(second):
        _expire_leases(db)
        assert second.state.jobs.recover().reclaimed == (job_id,)
        (record,) = second.state.jobs.drain()
    assert record.state is JobState.SUCCEEDED and record.attempts == 2
    assert scalar(db, "SELECT count(*) FROM metadata_candidates") == staged  # reused, not doubled
    assert changed(before, table_counts(db)) == {}
    assert {r for (r,) in _rows(db, "SELECT job_id FROM metadata_candidates")} == {job_id}
    assert_consistent(db)


def _rows(db: Database, sql: str) -> list[tuple[Any, ...]]:
    with db.read() as s:
        return [tuple(r) for r in s.execute(text(sql))]


def test_an_ai_job_killed_mid_request_is_failed_and_never_resent_after_restart(
    tmp_path: Path, migrated_template: Path
) -> None:
    settings = ai_settings(tmp_path)
    db = create_test_database(settings, migrated_template)
    load_catalog_fixture(db)
    try:
        model = FakeModel()
        killed = {"once": False}

        def die_while_waiting(request: httpx.Request) -> httpx.Response:
            model.requests.append(request)
            if not killed["once"]:
                killed["once"] = True
                raise ProcessKilled
            return httpx.Response(500)

        first = build_app(settings, editor())
        install_fake(first, model)
        model.handler = die_while_waiting  # type: ignore[method-assign]
        with running(first) as client:
            r = client.post(
                "/api/v1/ai/analyses", json={"send_to_ai": True, "description": "a red book"}
            )
            assert r.status_code == 202, r.text
            job_id = r.json()["analysis"]["id"]
            with pytest.raises(ProcessKilled):
                first.state.jobs.run_once()
        assert _job(db, job_id)["state"] == "RUNNING"

        second = build_app(settings, editor())
        install_fake(second, model)
        with running(second) as client:
            _expire_leases(db)
            report = second.state.jobs.recover()
            assert report.failed == (job_id,) and report.reclaimed == ()
            assert second.state.jobs.drain() == []
            view = client.get(f"/api/v1/ai/analyses/{job_id}").json()
        assert view["state"] == "FAILED"
        assert len(model.requests) == 1  # one attempt, never re-sent after the crash (I8)
        assert scalar(db, "SELECT count(*) FROM metadata_candidates") == 0
        assert_consistent(db)
    finally:
        db.dispose()


def test_a_lost_response_retried_after_restart_replays_and_adds_one_holding(
    world: tuple[Settings, Database],
) -> None:
    settings, db = world
    before = table_counts(db)
    with running(build_app(settings, editor())) as client:
        first = client.post(COMMIT, json=scan_body(), headers={"Idempotency-Key": "phone-7"})
        assert first.status_code == 201, first.text
    # the phone never saw the answer; the server restarts; the phone retries with its key
    with running(build_app(settings, editor())) as client:
        retry = client.post(COMMIT, json=scan_body(), headers={"Idempotency-Key": "phone-7"})
    assert retry.status_code == 201
    assert retry.headers["Idempotent-Replayed"] == "true"
    assert retry.json() == first.json()
    assert holdings_of(db, first.json()["release"]["id"]) == 1
    delta = changed(before, table_counts(db))
    assert delta["holdings"] == delta["works"] == delta["idempotency_records"] == 1
    assert_consistent(db)


def test_a_crash_before_the_commit_then_restart_and_retry_adds_one_holding(
    world: tuple[Settings, Database], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, db = world
    before = table_counts(db)
    app = build_app(settings, editor())
    pipeline_session = app.state.pipeline.db.write_session

    def dying_session() -> Any:
        session = pipeline_session()

        def die() -> None:
            raise ProcessKilled

        session.commit = die  # type: ignore[method-assign]
        return session

    client = TestClient(app, base_url=LOCAL)  # no lifespan: the process never shuts down
    monkeypatch.setattr(app.state.pipeline.db, "write_session", dying_session)
    with pytest.raises(ProcessKilled):
        client.post(COMMIT, json=scan_body(), headers={"Idempotency-Key": "phone-8"})
    monkeypatch.undo()
    app.state.db.dispose()
    assert changed(before, table_counts(db)) == {}  # the open transaction died with the process
    with running(build_app(settings, editor())) as client:
        retry = client.post(COMMIT, json=scan_body(), headers={"Idempotency-Key": "phone-8"})
        replay = client.post(COMMIT, json=scan_body(), headers={"Idempotency-Key": "phone-8"})
    assert retry.status_code == 201, retry.text
    assert retry.headers.get("Idempotent-Replayed") is None
    assert replay.headers["Idempotent-Replayed"] == "true"
    assert holdings_of(db, retry.json()["release"]["id"]) == 1
    assert changed(before, table_counts(db))["holdings"] == 1
    assert_consistent(db)


# --------------------------------------------------------------------------- token revocation


def _insert_token(db: Database, scopes: list[str], sponsor: str = EDITOR) -> tuple[str, str]:
    issued, token_id, now = generate_token(), new_id(), utc_now_iso()
    with db.write() as s:
        s.execute(
            text(
                "INSERT INTO agent_tokens (id, public_id, secret_sha256, name, sponsor_user_id, "
                "scopes, created_by_user_id, created_at, updated_at) "
                "VALUES (:id, :p, :h, :n, :sp, :sc, :by, :t, :t)"
            ),
            {
                "id": token_id,
                "p": issued.public_id,
                "h": issued.secret_sha256,
                "n": "scanner-agent",
                "sp": sponsor,
                "sc": json.dumps(scopes),
                "by": ADMIN,
                "t": now,
            },
        )
    return issued.token, token_id


def test_a_token_revoked_between_two_steps_of_an_agent_flow_writes_nothing(
    world: tuple[Settings, Database],
) -> None:
    settings, db = world
    token, token_id = _insert_token(db, ["catalog:read", "catalog:write"])
    app = build_app(settings)  # real session and bearer authentication
    set_review_policy(app, NeverRequireReview())  # the flow, not the review policy, is under test
    with running(app) as admin, TestClient(app, base_url=LOCAL) as agent:
        csrf = login(admin, "admin_demo").json()["csrf_token"]
        before = table_counts(db)
        # step 1-2: resolve, then a dry run of the commit, both fine
        scan = scan_body()["scan"]
        assert agent.post(RESOLVE, json=scan, headers=bearer(token)).status_code == 200
        dry = agent.post(
            COMMIT, json=scan_body(), params={"dry_run": "true"}, headers=bearer(token)
        )
        assert dry.status_code == 200 and dry.json()["dry_run"] is True, dry.text
        # an administrator revokes the token while the agent is mid-flow
        r = admin.post(f"/api/v1/agent-tokens/{token_id}/revoke", headers=csrf_headers(csrf))
        assert r.status_code == 200, r.text
        after_revoke = table_counts(db)
        # step 3: the real commit, and the agent's retry with the same key
        for _ in range(2):
            r = agent.post(
                COMMIT, json=scan_body(), headers=bearer(token, **{"Idempotency-Key": "agent-1"})
            )
            assert r.status_code == 401, r.text
            assert r.json()["error"]["details"] == {"reason": "revoked"}
    assert changed(after_revoke, table_counts(db)) == {}
    delta = changed(before, table_counts(db))
    assert set(delta) <= {"audit_events"}  # only the revocation itself was recorded
    assert scalar(db, "SELECT count(*) FROM works WHERE title = 'Harbor Lights'") == 0
    assert_consistent(db)


def test_only_a_full_volume_counts_as_disk_full() -> None:
    from slipcase.storage import is_disk_full

    locked = sqlite3.OperationalError("database is locked")
    locked.sqlite_errorcode = sqlite3.SQLITE_BUSY
    assert is_disk_full(OSError(errno.ENOSPC, "full"))
    assert is_disk_full(OSError(errno.EDQUOT, "quota"))
    assert is_disk_full(sa_exc.OperationalError("COMMIT", None, _real_sqlite_full()))
    assert not is_disk_full(OSError(errno.EACCES, "denied"))
    assert not is_disk_full(sa_exc.OperationalError("BEGIN", None, locked))
    assert not is_disk_full(ValueError("x"))


def test_only_a_held_lock_counts_as_database_busy() -> None:
    from slipcase.storage import is_database_busy, storage_error

    locked = sqlite3.OperationalError("database is locked")
    locked.sqlite_errorcode = sqlite3.SQLITE_BUSY
    table_locked = sqlite3.OperationalError("database table is locked")
    table_locked.sqlite_errorcode = sqlite3.SQLITE_LOCKED
    textual = sqlite3.OperationalError("database is locked")
    assert is_database_busy(sa_exc.OperationalError("BEGIN", None, locked))
    assert is_database_busy(sa_exc.OperationalError("BEGIN", None, table_locked))
    assert is_database_busy(sa_exc.OperationalError("BEGIN", None, textual))
    assert not is_database_busy(sa_exc.OperationalError("COMMIT", None, _real_sqlite_full()))
    assert not is_database_busy(OSError(errno.ENOSPC, "full"))
    full = storage_error(OSError(errno.ENOSPC, "full"))
    assert full is not None and full.details == {"reason": "disk_full"}
    busy = storage_error(sa_exc.OperationalError("BEGIN", None, locked))
    assert busy is not None and busy.details == {"reason": "database_busy"}
    assert busy.headers == {"Retry-After": "1"}
    assert storage_error(ValueError("x")) is None
