"""M4-06 image ingestion and M4-07 stored images/variants (api-contract §11.6, ADR-0007,
security.md T10). Every fixture is synthetic (:mod:`tests.image_fixtures`).
"""

from __future__ import annotations

import hashlib
import io
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import ExifTags, Image
from sqlalchemy import text

from slipcase.config import Settings
from slipcase.db.session import Database
from slipcase.domain.clock import new_id, utc_now_iso
from slipcase.images.store import ImageStore, UnsafeStorageKey
from slipcase.images.views import work_covers
from slipcase.jobs import JobState
from slipcase.main import create_app
from slipcase.providers import ProviderRegistry, ProviderService, install_provider_service
from slipcase.providers.http import OutboundClient
from slipcase.providers.mock import MOCK_COVERS_HOST, MockProvider, MockRecord, MockServer
from slipcase.schemas.images import IMAGE_MAX_BYTES, IMAGE_MAX_PER_OWNER, ImageUploadFields
from slipcase.security.actor import Role, StaticActorResolver, set_actor_resolver
from slipcase.security.throttle import SlidingWindowLimiter
from slipcase.services import images as image_service
from slipcase.services.pipeline import MutationOptions
from tests import image_fixtures as fx
from tests.catalog_support import HOLDINGS, RELEASES, SEARCH, WORKS, new_entry
from tests.conftest import SeededUser, SetActor
from tests.factory import agent_actor, insert_user, user_actor

IMAGES = "/api/v1/images"


# --------------------------------------------------------------------------- helpers


@pytest.fixture
def as_editor(set_actor: SetActor, editor: SeededUser) -> Iterator[SeededUser]:
    set_actor(editor.actor)
    yield editor


@pytest.fixture
def entry(client: TestClient, as_editor: SeededUser) -> dict[str, Any]:
    response = client.post("/api/v1/catalog-entries", json=new_entry())
    assert response.status_code == 201, response.text
    return dict(response.json())


def _upload(
    client: TestClient,
    data: bytes,
    *,
    name: str = "photo.jpg",
    content_type: str = "image/jpeg",
    headers: dict[str, str] | None = None,
    params: dict[str, str] | None = None,
    **fields: Any,
) -> httpx.Response:
    form = {k: (str(v).lower() if isinstance(v, bool) else str(v)) for k, v in fields.items()}
    return client.post(
        IMAGES,
        files={"file": (name, data, content_type)},
        data=form,
        headers=headers or {},
        params=params or {},
    )


def _ok(response: httpx.Response, status: int = 201) -> dict[str, Any]:
    assert response.status_code == status, response.text
    return dict(response.json())


def _error(response: httpx.Response, status: int, code: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    body = response.json()["error"]
    assert body["code"] == code, body
    return dict(body)


def _field_code(response: httpx.Response) -> str:
    body = _error(response, 422, "VALIDATION_FAILED")
    return str(body["details"]["errors"][0]["code"])


def _count(db: Database, table: str, where: str = "1=1", **params: Any) -> int:
    with db.read() as session:
        return int(
            session.execute(
                text(f"SELECT count(*) FROM {table} WHERE {where}"),
                params,
            ).scalar_one()
        )


def _files(settings: Settings) -> list[Path]:
    root = settings.images_dir
    return sorted(p for p in root.rglob("*") if p.is_file()) if root.exists() else []


def _row(db: Database, image_id: str) -> dict[str, Any]:
    with db.read() as session:
        row = session.execute(text("SELECT * FROM images WHERE id = :id"), {"id": image_id})
        return dict(row.one()._mapping)


def _assert_no_metadata(data: bytes) -> None:
    """No EXIF (so no GPS IFD), no XMP, no ICC, no comment or text chunk survived."""
    image = Image.open(io.BytesIO(data))
    assert "exif" not in image.info and "xmp" not in image.info
    assert "icc_profile" not in image.info and "comment" not in image.info
    exif = image.getexif()
    assert len(exif) == 0
    assert not exif.get_ifd(ExifTags.IFD.GPSInfo)
    for needle in (
        b"Exif\0\0",
        b"FixtureCam",
        b"Synthetic 1",
        b"Fixture Person",
        b"secret note",
        b"fixture text chunk",
        b"xmpmeta",
        b"acsp",
    ):
        assert needle not in data, needle


def _drain(app: FastAPI) -> list[Any]:
    return list(app.state.jobs.drain())


# --------------------------------------------------------------------------- upload: happy path


def test_upload_strips_exif_gps_and_applies_orientation(
    app: FastAPI, client: TestClient, db: Database, settings: Settings, entry: dict[str, Any]
) -> None:
    release_id = entry["release"]["id"]
    source = fx.jpeg_with_gps(64, 48, orientation=6)
    assert Image.open(io.BytesIO(source)).getexif().get_ifd(ExifTags.IFD.GPSInfo)  # the fixture
    response = _upload(client, source, release_id=release_id, role="COVER", is_primary=True)
    body = _ok(response)
    assert response.headers["Location"] == f"{IMAGES}/{body['id']}"
    assert body["owner"] == {"kind": "RELEASE", "id": release_id}
    assert body["role"] == "COVER" and body["is_primary"] is True and body["position"] == 0
    assert body["mime_type"] == "image/jpeg"
    assert (body["width"], body["height"]) == (48, 64)  # orientation 6 applied
    assert body["source"] == "USER_UPLOAD" and body["provider"] is None
    assert body["variants"] == [] and body["variants_job_id"]
    assert body["created_by"] == "user:ben" and body["warnings"] == []
    row = _row(db, body["id"])
    assert row["storage_key"].startswith(f"originals/{body['id'][:2]}/{body['id']}-")
    (stored,) = _files(settings)
    assert stored.resolve() == (settings.images_dir / row["storage_key"]).resolve()
    data = stored.read_bytes()
    assert hashlib.sha256(data).hexdigest() == body["sha256"] == row["sha256"]
    assert len(data) == body["byte_size"]
    _assert_no_metadata(data)
    assert stored.stat().st_mode & 0o777 == 0o600
    job = client.get(f"/api/v1/jobs/{body['variants_job_id']}").json()
    assert job["type"] == "IMAGE_VARIANTS" and job["state"] == "PENDING"
    assert job["dedupe_key"] == f"image:{body['id']}"
    (audit,) = _audit(db, "image.created")
    assert audit["entity_id"] == body["id"] and "gps" not in (audit["after"] or "").lower()


def _audit(db: Database, action: str) -> list[dict[str, Any]]:
    with db.read() as session:
        rows = session.execute(
            text("SELECT * FROM audit_events WHERE action = :a ORDER BY seq"), {"a": action}
        )
        return [dict(r._mapping) for r in rows]


@pytest.mark.parametrize(
    ("make", "mime", "name"),
    [
        (fx.png, "image/png", "a.png"),
        (fx.webp, "image/webp", "a.webp"),
        (fx.heic, "image/jpeg", "a.heic"),
        (lambda: fx.png(alpha=False), "image/png", "flat.png"),
    ],
)
def test_png_webp_and_heic_are_accepted_and_sanitised(
    app: FastAPI,
    client: TestClient,
    settings: Settings,
    entry: dict[str, Any],
    make: Any,
    mime: str,
    name: str,
) -> None:
    body = _ok(_upload(client, make(), name=name, work_id=entry["work"]["id"]))
    assert body["mime_type"] == mime and body["owner"]["kind"] == "WORK"
    (stored,) = _files(settings)
    _assert_no_metadata(stored.read_bytes())
    (job,) = _drain(app)
    assert job.state is JobState.SUCCEEDED, job.last_error
    for variant in client.get(f"{IMAGES}/{body['id']}").json()["variants"]:
        _assert_no_metadata(client.get(variant["url"]).content)


@pytest.mark.parametrize(
    ("make", "kind"),
    [(fx.heic, "heic"), (fx.png, "png"), (fx.webp, "webp"), (fx.jpeg_with_gps, "jpeg")],
)
def test_ingestion_logs_the_sniffed_source_format_only(
    client: TestClient,
    entry: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
    make: Any,
    kind: str,
) -> None:
    with caplog.at_level("INFO", logger="slipcase.services.images"):
        _ok(_upload(client, make(), name="secret-name.bin", work_id=entry["work"]["id"]))
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("image.ingested")]
    assert lines == [f"image.ingested kind={kind}"]


def _ingested(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("image.ingested")]


def test_ingestion_is_logged_once_per_committed_upload_and_not_otherwise(
    client: TestClient, entry: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    work_id = entry["work"]["id"]
    key = {"Idempotency-Key": "ingest-log-1"}
    with caplog.at_level("INFO", logger="slipcase.services.images"):
        # A dry run decodes the file but commits nothing.
        _ok(_upload(client, fx.png(), work_id=work_id, params={"dry_run": "true"}), 200)
        # An owner that does not exist is rejected after the file was decoded.
        _error(_upload(client, fx.png(), work_id=new_id()), 404, "NOT_FOUND")
        assert _ingested(caplog) == []
        _ok(_upload(client, fx.png(), work_id=work_id, headers=key))
        assert _ingested(caplog) == ["image.ingested kind=png"]
        # The idempotent replay returns the stored response without ingesting again.
        again = _upload(client, fx.png(), work_id=work_id, headers=key)
        assert again.headers["Idempotent-Replayed"] == "true"
    assert _ingested(caplog) == ["image.ingested kind=png"]


def test_type_comes_from_the_bytes_not_the_name_or_declared_type(
    client: TestClient, settings: Settings, entry: dict[str, Any]
) -> None:
    # A JPEG with an HTML payload appended, claiming to be a PNG: stored as a clean JPEG.
    body = _ok(
        _upload(
            client,
            fx.polyglot(),
            name="cover.png",
            content_type="image/png",
            holding_id=entry["holding"]["id"],
        )
    )
    assert body["mime_type"] == "image/jpeg" and body["owner"]["kind"] == "HOLDING"
    data = _files(settings)[0].read_bytes()
    assert fx.HTML not in data and b"<script" not in data
    _assert_no_metadata(data)


# --------------------------------------------------------------------------- upload: rejections


@pytest.mark.parametrize(
    ("data", "name", "content_type"),
    [
        (fx.SVG, "cover.svg", "image/svg+xml"),
        (fx.SVG, "cover.jpg", "image/jpeg"),
        (fx.HTML, "cover.jpg", "image/jpeg"),
        (fx.HTML, "cover.html", "text/html"),
        (fx.gif(), "cover.gif", "image/gif"),
        (b"%PDF-1.7\n", "cover.webp", "image/webp"),
    ],
)
def test_other_types_are_415(
    client: TestClient,
    db: Database,
    settings: Settings,
    entry: dict[str, Any],
    data: bytes,
    name: str,
    content_type: str,
) -> None:
    response = _upload(
        client, data, name=name, content_type=content_type, release_id=entry["release"]["id"]
    )
    error = _error(response, 415, "UNSUPPORTED_MEDIA_TYPE")
    assert set(error["details"]["accepted"]) >= {"image/jpeg", "image/png", "image/webp"}
    assert _count(db, "images") == 0 and _files(settings) == []


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (fx.truncated_jpeg(), "image_decode_failed"),
        (b"\xff\xd8\xff\xe0" + b"\0" * 200, "image_decode_failed"),  # a signature, no image
        (b"\x89PNG\r\n\x1a\n" + b"garbage" * 10, "image_decode_failed"),
        (fx.bomb_png(), "image_too_many_pixels"),  # ~100 bytes declaring 10 gigapixels
        (fx.bomb_png(9_000, 9_000), "image_too_many_pixels"),  # Pillow's own bomb warning
        (fx.many_pixels_png(), "image_too_many_pixels"),  # a real, decodable 50.01 MP PNG
    ],
)
def test_corrupt_and_bomb_files_are_422(
    client: TestClient,
    db: Database,
    settings: Settings,
    entry: dict[str, Any],
    data: bytes,
    code: str,
) -> None:
    response = _upload(client, data, release_id=entry["release"]["id"])
    assert _field_code(response) == code
    assert _count(db, "images") == 0 and _count(db, "jobs") == 0 and _files(settings) == []


def test_empty_file_is_422(client: TestClient, entry: dict[str, Any]) -> None:
    assert _field_code(_upload(client, b"", release_id=entry["release"]["id"])) == (
        "image_decode_failed"
    )


def test_oversized_uploads_are_413_without_reading_the_body(
    client: TestClient, db: Database, entry: dict[str, Any]
) -> None:
    release_id = entry["release"]["id"]
    # The file part alone is one byte over 15 MB: refused by the per-file check.
    error = _error(
        _upload(client, fx.oversized(IMAGE_MAX_BYTES + 1), release_id=release_id),
        413,
        "UPLOAD_TOO_LARGE",
    )
    assert error["details"]["limit_bytes"] == IMAGE_MAX_BYTES
    # A body well over the cap: the middleware answers from Content-Length.
    error = _error(
        _upload(client, fx.oversized(IMAGE_MAX_BYTES + 200_000), release_id=release_id),
        413,
        "UPLOAD_TOO_LARGE",
    )
    assert error["details"]["limit_bytes"] == IMAGE_MAX_BYTES
    # Chunked (no Content-Length): stopped while streaming.
    boundary = "xbound"
    head = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="release_id"\r\n\r\n{release_id}'
        f'\r\n--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="a.jpg"\r\n'
        "Content-Type: image/jpeg\r\n\r\n"
    ).encode()

    def chunks() -> Iterator[bytes]:
        yield head
        for _ in range(17):
            yield b"\0" * (1024 * 1024)

    response = client.post(
        IMAGES,
        content=chunks(),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    assert _error(response, 413, "UPLOAD_TOO_LARGE")["details"]["limit_bytes"] == IMAGE_MAX_BYTES
    assert _count(db, "images") == 0
    # JSON routes keep their 1 MiB limit.
    big = client.post("/api/v1/works", json={"type": "BOOK", "title": "x" * (2 * 1024 * 1024)})
    _error(big, 413, "REQUEST_TOO_LARGE")


def test_form_validation(client: TestClient, entry: dict[str, Any]) -> None:
    jpeg = fx.jpeg_with_gps()
    work_id, release_id = entry["work"]["id"], entry["release"]["id"]
    assert _field_code(_upload(client, jpeg)) == "image_owner_required"
    assert _field_code(_upload(client, jpeg, work_id=work_id, release_id=release_id)) == (
        "image_owner_required"
    )
    assert _field_code(_upload(client, jpeg, release_id=release_id, is_primary="yes")) == (
        "bool_type"
    )
    assert _field_code(_upload(client, jpeg, release_id=release_id, position=1000)) == (
        "less_than_equal"
    )
    assert (
        _field_code(_upload(client, jpeg, release_id=release_id, role="FRONT")) == "literal_error"
    )
    assert _field_code(_upload(client, jpeg, release_id=release_id, owner="me")) == (
        "extra_forbidden"
    )
    assert _field_code(_upload(client, jpeg, release_id="not-a-uuid")) == "string_pattern_mismatch"
    no_file = client.post(IMAGES, data={"release_id": release_id}, files={"x": ("a", b"", "a/b")})
    assert _field_code(no_file) == "unexpected_file"
    missing = client.post(
        IMAGES,
        content=b'--b\r\nContent-Disposition: form-data; name="release_id"\r\n\r\n'
        + release_id.encode()
        + b"\r\n--b--\r\n",
        headers={"Content-Type": "multipart/form-data; boundary=b"},
    )
    assert _field_code(missing) == "missing"
    json_body = client.post(IMAGES, json={"release_id": release_id})
    assert _error(json_body, 415, "UNSUPPORTED_MEDIA_TYPE")["details"]["accepted"] == [
        "multipart/form-data"
    ]
    unknown = _upload(client, jpeg, release_id=new_id())
    assert _error(unknown, 404, "NOT_FOUND")["details"]["resource_type"] == "release"
    assert _field_code(_upload(client, jpeg, release_id=release_id, params={"dryrun": "true"})) == (
        "unknown_query_parameter"
    )


def test_per_owner_limit(client: TestClient, db: Database, entry: dict[str, Any]) -> None:
    release_id = entry["release"]["id"]
    now = utc_now_iso()
    with db.write() as session:
        for _ in range(IMAGE_MAX_PER_OWNER):
            image_id = new_id()
            session.execute(
                text(
                    "INSERT INTO images (id, release_id, role, storage_key, mime_type, width, "
                    "height, byte_size, sha256, source, created_by_actor, created_at, updated_at)"
                    " VALUES (:id, :r, 'OTHER', :k, 'image/jpeg', 1, 1, 1, :s, 'USER_UPLOAD', "
                    "'user:ben', :now, :now)"
                ),
                {
                    "id": image_id,
                    "r": release_id,
                    "k": f"originals/{image_id[:2]}/{image_id}-{'0' * 16}.jpg",
                    "s": "0" * 64,
                    "now": now,
                },
            )
    response = _upload(client, fx.jpeg_with_gps(), release_id=release_id)
    assert _field_code(response) == "image_limit_reached"
    # Another owner is unaffected.
    _ok(_upload(client, fx.jpeg_with_gps(), work_id=entry["work"]["id"]))


def test_scopes(
    app: FastAPI, client: TestClient, db: Database, set_actor: SetActor, entry: dict[str, Any]
) -> None:
    release_id = entry["release"]["id"]
    viewer_id = insert_user(db, "cyd", Role.VIEWER)
    set_actor(user_actor(viewer_id, "cyd", Role.VIEWER))
    error = _error(
        _upload(client, fx.jpeg_with_gps(), release_id=release_id), 403, "INSUFFICIENT_SCOPE"
    )
    assert error["details"]["required_scope"] == "images:write"
    sponsor = insert_user(db, "dee", Role.EDITOR)
    set_actor(agent_actor(sponsor, "dee", scopes=("images:write",)))
    error = _error(
        _upload(client, fx.jpeg_with_gps(), release_id=release_id), 403, "INSUFFICIENT_SCOPE"
    )
    assert error["details"]["required_scope"] == "catalog:read"
    set_actor(agent_actor(sponsor, "dee", scopes=("images:write", "catalog:read")))
    body = _ok(_upload(client, fx.jpeg_with_gps(), release_id=release_id))
    assert body["created_by"].startswith("agent:")
    set_actor(None)
    _error(client.get(f"{IMAGES}/{body['id']}"), 401, "UNAUTHENTICATED")
    _error(client.get(f"{IMAGES}/{body['id']}/variant/320"), 401, "UNAUTHENTICATED")
    set_actor(user_actor(viewer_id, "cyd", Role.VIEWER))
    assert client.get(f"{IMAGES}/{body['id']}").status_code == 200
    _error(client.patch(f"{IMAGES}/{body['id']}", json={"position": 1}), 403, "INSUFFICIENT_SCOPE")
    _error(client.delete(f"{IMAGES}/{body['id']}"), 403, "INSUFFICIENT_SCOPE")


def test_an_agent_cannot_delete_or_replace_an_image_without_review(
    client: TestClient, db: Database, set_actor: SetActor, entry: dict[str, Any]
) -> None:
    """security.md: destructive changes need a human. Images are not proposable (§13.1 P3), so
    the fallback cannot file one: ``403 REVIEW_REQUIRED`` with ``details.proposal: null``."""
    release_id = entry["release"]["id"]
    sponsor = insert_user(db, "dee", Role.EDITOR)
    scopes = ("images:write", "catalog:read", "proposals:write")
    set_actor(agent_actor(sponsor, "dee", scopes=scopes))
    image = _ok(_upload(client, fx.jpeg_with_gps(), release_id=release_id))  # adding is direct
    for params in ({}, {"review_fallback": "proposal"}):
        deleted = client.delete(f"{IMAGES}/{image['id']}", params=params)
        err = _error(deleted, 403, "REVIEW_REQUIRED")
        assert err["details"] == {"reasons": ["DESTRUCTIVE_OPERATION"], "proposal": None}
        replaced = _upload(
            client, fx.png(), params=params, release_id=release_id, replaces_image_id=image["id"]
        )
        err = _error(replaced, 403, "REVIEW_REQUIRED")
        assert err["details"] == {"reasons": ["DESTRUCTIVE_OPERATION"], "proposal": None}
    assert _count(db, "images") == 1 and _row(db, image["id"])["id"] == image["id"]
    assert _count(db, "proposals") == 0 and _audit(db, "image.deleted") == []


def test_uploads_are_rate_limited(
    app: FastAPI, client: TestClient, db: Database, entry: dict[str, Any]
) -> None:
    app.state.image_upload_limiter = SlidingWindowLimiter(1, 60)
    _ok(_upload(client, fx.jpeg_with_gps(), release_id=entry["release"]["id"]))
    error = _error(
        _upload(client, fx.jpeg_with_gps(), release_id=entry["release"]["id"]), 429, "RATE_LIMITED"
    )
    assert error["details"]["retry_after_seconds"] >= 1


# --------------------------------------------------------------------------- dry run, idempotency


def test_dry_run_writes_nothing(
    client: TestClient, db: Database, settings: Settings, entry: dict[str, Any]
) -> None:
    before_jobs = _count(db, "jobs")
    response = _upload(
        client, fx.jpeg_with_gps(), release_id=entry["release"]["id"], params={"dry_run": "true"}
    )
    body = _ok(response, 200)
    assert body["dry_run"] is True and body["requires_review"] is False
    assert body["mime_type"] == "image/jpeg" and body["width"] == 48
    assert _count(db, "images") == 0 and _count(db, "jobs") == before_jobs
    assert _files(settings) == [] and not _audit(db, "image.created")
    # Validation still runs in a dry run.
    assert (
        _field_code(
            _upload(
                client, fx.bomb_png(), release_id=entry["release"]["id"], params={"dry_run": "true"}
            )
        )
        == "image_too_many_pixels"
    )


def test_idempotency_covers_fields_and_file(
    client: TestClient, db: Database, settings: Settings, entry: dict[str, Any]
) -> None:
    release_id = entry["release"]["id"]
    key = {"Idempotency-Key": "img-1"}
    first = _upload(client, fx.jpeg_with_gps(), release_id=release_id, headers=key)
    body = _ok(first)
    again = _upload(client, fx.jpeg_with_gps(), release_id=release_id, headers=key)
    assert again.status_code == 201 and again.json() == body
    assert again.headers["Idempotent-Replayed"] == "true"
    assert again.headers["Location"] == f"{IMAGES}/{body['id']}"
    assert _count(db, "images") == 1 and len(_files(settings)) == 1
    other_file = _upload(client, fx.png(), release_id=release_id, headers=key)
    _error(other_file, 409, "IDEMPOTENCY_MISMATCH")
    other_field = _upload(
        client, fx.jpeg_with_gps(), release_id=release_id, role="BACK", headers=key
    )
    _error(other_field, 409, "IDEMPOTENCY_MISMATCH")
    assert _count(db, "images") == 1 and len(_files(settings)) == 1


# --------------------------------------------------------------------------- variants


def test_work_cover_priority(client: TestClient, db: Database, entry: dict[str, Any]) -> None:
    work_id = entry["work"]["id"]
    release_id = entry["release"]["id"]
    with db.read() as session:
        assert work_covers(session, []) == {}
        assert work_covers(session, [work_id]) == {work_id: None}

    other_release = _ok(
        client.post(
            RELEASES,
            json={"display_name": "Hardcover", "contents": [{"work_id": work_id}]},
        )
    )
    photo = fx.jpeg_with_gps()
    _ok(_upload(client, photo, work_id=work_id, role="OTHER"))
    _ok(_upload(client, photo, release_id=release_id, position=7))
    release_cover = _ok(_upload(client, photo, release_id=release_id, position=1))

    def assert_cover(image: dict[str, Any]) -> None:
        with db.read() as session:
            assert work_covers(session, [work_id, work_id]) == {
                work_id: {
                    "image_id": image["id"],
                    "url_320": None,
                    "width": image["width"],
                    "height": image["height"],
                }
            }

    assert_cover(release_cover)
    release_primary = _ok(
        _upload(
            client, photo, release_id=other_release["id"], role="BACK", is_primary=True, position=9
        )
    )
    assert_cover(release_primary)
    work_cover = _ok(_upload(client, photo, work_id=work_id, position=4))
    assert_cover(work_cover)
    work_primary = _ok(
        _upload(client, photo, work_id=work_id, role="BACK", is_primary=True, position=9)
    )
    assert_cover(work_primary)


def test_work_cover_payload_before_and_after_thumbnail_generation(
    app: FastAPI,
    client: TestClient,
    entry: dict[str, Any],
    set_actor: SetActor,
    admin: SeededUser,
) -> None:
    set_actor(admin.actor)
    work_id = entry["work"]["id"]
    release_id = entry["release"]["id"]
    holding_id = entry["holding"]["id"]
    empty_work_id = _ok(client.post(WORKS, json={"type": "BOOK", "title": "The Lantern Atlas"}))[
        "id"
    ]
    person_id = _ok(client.post("/api/v1/people", json={"display_name": "Avery"}))["id"]
    for logged_work_id in (work_id, empty_work_id):
        _ok(
            client.post(
                "/api/v1/activity-sessions",
                json={"person_id": person_id, "work_id": logged_work_id, "state": "READING"},
            )
        )
    image = _ok(_upload(client, fx.large_jpeg(640, 480), release_id=release_id))

    def assert_cover_payloads(expected: dict[str, Any]) -> None:
        search = _ok(client.get(SEARCH, params={"q": "Lantern"}), 200)
        activity = _ok(client.get(f"/api/v1/people/{person_id}/activity"), 200)
        release = _ok(client.get(f"{RELEASES}/{release_id}"), 200)
        holding = _ok(client.get(f"{HOLDINGS}/{holding_id}"), 200)
        assert {w["id"]: w["cover"] for w in search["items"]} == {
            work_id: expected,
            empty_work_id: None,
        }
        assert {a["work"]["id"]: a["work"]["cover"] for a in activity["items"]} == {
            work_id: expected,
            empty_work_id: None,
        }
        assert release["contents"][0]["work"]["cover"] == expected
        assert holding["works"][0]["cover"] == expected

    assert_cover_payloads({"image_id": image["id"], "url_320": None, "width": 640, "height": 480})
    (job,) = _drain(app)
    assert job.state is JobState.SUCCEEDED, job.last_error
    assert_cover_payloads(
        {
            "image_id": image["id"],
            "url_320": f"{IMAGES}/{image['id']}/variant/320",
            "width": 320,
            "height": 240,
        }
    )


def test_variants_job_and_variant_route(
    app: FastAPI, client: TestClient, db: Database, settings: Settings, entry: dict[str, Any]
) -> None:
    body = _ok(_upload(client, fx.large_jpeg(2400, 1600), work_id=entry["work"]["id"]))
    url = f"{IMAGES}/{body['id']}/variant/320"
    _error(client.get(url), 404, "NOT_FOUND")  # pending
    (job,) = _drain(app)
    assert job.state is JobState.SUCCEEDED, job.last_error
    assert job.result == {"image_id": body["id"], "variants": [320, 1200]}
    view = client.get(f"{IMAGES}/{body['id']}").json()
    assert view["variants_job_id"] is None
    sizes = {v["size"]: v for v in view["variants"]}
    assert (sizes[320]["width"], sizes[320]["height"]) == (320, 213)
    assert (sizes[1200]["width"], sizes[1200]["height"]) == (1200, 800)
    assert sizes[320]["url"] == url
    response = client.get(url)
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/webp"
    assert response.headers["cache-control"] == "private, max-age=31536000, immutable"
    assert response.headers["x-content-type-options"] == "nosniff"
    digest = hashlib.sha256(response.content).hexdigest()
    assert response.headers["etag"] == f'"{digest}"'
    assert len(response.content) == sizes[320]["byte_size"]
    assert Image.open(io.BytesIO(response.content)).format == "WEBP"
    _assert_no_metadata(response.content)
    not_modified = client.get(url, headers={"If-None-Match": f'"{digest}"'})
    assert not_modified.status_code == 304 and not_modified.content == b""
    assert not_modified.headers["etag"] == f'"{digest}"'
    for bad in ("640", "abc", "320.0"):
        _error(client.get(f"{IMAGES}/{body['id']}/variant/{bad}"), 404, "NOT_FOUND")
    _error(client.get(f"{IMAGES}/{new_id()}/variant/320"), 404, "NOT_FOUND")
    assert client.get(f"{IMAGES}/{body['id']}").headers["cache-control"] == "no-store"
    variant_files = [p for p in _files(settings) if "/variants/" in str(p)]
    assert len(variant_files) == 2
    # A second run (retry, reclaimed lease) does nothing new.
    assert _count(db, "jobs", "type = 'IMAGE_VARIANTS'") == 1


def test_anyone_who_can_read_the_image_can_poll_its_variants_job(
    client: TestClient, db: Database, set_actor: SetActor, entry: dict[str, Any]
) -> None:
    body = _ok(_upload(client, fx.png(), work_id=entry["work"]["id"]))
    viewer_id = insert_user(db, "vic", Role.VIEWER)
    set_actor(user_actor(viewer_id, "vic", Role.VIEWER))
    assert client.get(f"{IMAGES}/{body['id']}").json()["variants_job_id"] == body["variants_job_id"]
    job = client.get(f"/api/v1/jobs/{body['variants_job_id']}")
    assert job.status_code == 200 and job.json()["type"] == "IMAGE_VARIANTS"


def test_variants_are_made_even_when_the_uploader_was_disabled_before_the_job_ran(
    app: FastAPI, client: TestClient, db: Database, settings: Settings, entry: dict[str, Any]
) -> None:
    body = _ok(_upload(client, fx.large_jpeg(2400, 1600), work_id=entry["work"]["id"]))
    with db.write() as session:
        session.execute(text("UPDATE users SET is_active = 0"))
    (job,) = _drain(app)
    assert job.state is JobState.SUCCEEDED, job.last_error
    assert job.result == {"image_id": body["id"], "variants": [320, 1200]}
    assert len([p for p in _files(settings) if "/variants/" in str(p)]) == 2


def test_small_images_are_not_upscaled(
    app: FastAPI, client: TestClient, entry: dict[str, Any]
) -> None:
    body = _ok(_upload(client, fx.png(40, 30), work_id=entry["work"]["id"]))
    _drain(app)
    variants = client.get(f"{IMAGES}/{body['id']}").json()["variants"]
    assert {(v["width"], v["height"]) for v in variants} == {(40, 30)}


def test_variants_job_for_a_deleted_image_or_bad_master(
    app: FastAPI, client: TestClient, db: Database, settings: Settings, entry: dict[str, Any]
) -> None:
    first = _ok(_upload(client, fx.jpeg_with_gps(), work_id=entry["work"]["id"]))
    second = _ok(_upload(client, fx.png(), work_id=entry["work"]["id"]))
    # Tamper with the second master on disk: its checksum no longer matches.
    master = settings.images_dir / _row(db, second["id"])["storage_key"]
    master.write_bytes(master.read_bytes() + b"x")
    with db.write() as session:  # the first image vanishes behind the job's back
        session.execute(text("DELETE FROM images WHERE id = :id"), {"id": first["id"]})
    records = {r.payload["image_id"]: r for r in _drain(app)}
    assert records[first["id"]].state is JobState.SUCCEEDED
    assert records[first["id"]].result["skipped"] == "image_deleted"
    assert records[second["id"]].state is JobState.FAILED
    assert "checksum" in (records[second["id"]].last_error or "")
    assert [p for p in _files(settings) if "/variants/" in str(p)] == []


# --------------------------------------------------------------------------- patch, order, cover


def test_primary_order_and_detail_summaries(
    app: FastAPI, client: TestClient, db: Database, entry: dict[str, Any]
) -> None:
    work_id = entry["work"]["id"]
    back = _ok(_upload(client, fx.png(), work_id=work_id, role="BACK", position=2))
    cover = _ok(_upload(client, fx.jpeg_with_gps(), work_id=work_id, role="COVER", position=5))
    spine = _ok(_upload(client, fx.webp(), work_id=work_id, role="SPINE", position=1))
    summary = client.get(f"/api/v1/works/{work_id}").json()["images"]
    assert summary["total"] == 3 and summary["cover_id"] == cover["id"]  # first COVER
    assert [i["id"] for i in summary["items"]] == [spine["id"], back["id"], cover["id"]]
    # Make the spine the primary (default cover), then the back: one primary at a time.
    _ok(client.patch(f"{IMAGES}/{spine['id']}", json={"is_primary": True}), 200)
    moved = _ok(
        client.patch(f"{IMAGES}/{back['id']}", json={"is_primary": True, "position": 0}), 200
    )
    assert moved["is_primary"] is True and moved["position"] == 0
    assert _count(db, "images", "work_id = :w AND is_primary = 1", w=work_id) == 1
    summary = client.get(f"/api/v1/works/{work_id}").json()["images"]
    assert summary["cover_id"] == back["id"]
    assert [i["id"] for i in summary["items"]] == [back["id"], spine["id"], cover["id"]]
    assert [i["is_primary"] for i in summary["items"]] == [True, False, False]
    # Re-role; a no-op PATCH is 200 with no audit row; validation.
    _ok(client.patch(f"{IMAGES}/{cover['id']}", json={"role": "PACKAGING"}), 200)
    audits = len(_audit(db, "image.updated"))
    same = _ok(client.patch(f"{IMAGES}/{cover['id']}", json={"role": "PACKAGING"}), 200)
    assert same["role"] == "PACKAGING" and len(_audit(db, "image.updated")) == audits
    assert _field_code(client.patch(f"{IMAGES}/{cover['id']}", json={})) == "empty_patch"
    assert _field_code(client.patch(f"{IMAGES}/{cover['id']}", json={"role": None})) == (
        "null_not_allowed"
    )
    assert _field_code(client.patch(f"{IMAGES}/{cover['id']}", json={"is_primary": "true"})) == (
        "bool_type"
    )
    _error(client.patch(f"{IMAGES}/{new_id()}", json={"position": 1}), 404, "NOT_FOUND")
    dry = _ok(client.patch(f"{IMAGES}/{cover['id']}?dry_run=true", json={"position": 9}), 200)
    assert dry["dry_run"] is True and _row(db, cover["id"])["position"] == 5
    # Release and Holding details carry their own (empty) summaries.
    release = client.get(f"/api/v1/releases/{entry['release']['id']}").json()
    assert release["images"] == {"total": 0, "cover_id": None, "items": []}
    holding = client.get(f"/api/v1/holdings/{entry['holding']['id']}").json()
    assert holding["images"] == {"total": 0, "cover_id": None, "items": []}


def test_holding_images_appear_on_holding_views(
    app: FastAPI, client: TestClient, entry: dict[str, Any]
) -> None:
    holding_id = entry["holding"]["id"]
    photo = _ok(_upload(client, fx.jpeg_with_gps(), holding_id=holding_id, role="CONDITION"))
    _drain(app)
    view = client.get(f"/api/v1/holdings/{holding_id}").json()["images"]
    assert view["total"] == 1 and view["cover_id"] is None  # a condition photo is no cover
    assert view["items"][0]["id"] == photo["id"] and len(view["items"][0]["variants"]) == 2
    page = client.get(f"/api/v1/releases/{entry['release']['id']}/holdings").json()
    assert page["items"][0]["images"]["total"] == 1


# ------------------------------------------------------------------- replace, delete, reload


def test_replacement(
    app: FastAPI, client: TestClient, db: Database, settings: Settings, entry: dict[str, Any]
) -> None:
    release_id = entry["release"]["id"]
    old = _ok(
        _upload(client, fx.jpeg_with_gps(), release_id=release_id, is_primary=True, position=3)
    )
    _drain(app)
    old_files = _files(settings)
    assert len(old_files) == 3  # master + two variants
    new = _ok(_upload(client, fx.png(), release_id=release_id, replaces_image_id=old["id"]))
    assert new["is_primary"] is True and new["position"] == 3  # takes the old one's place
    _error(client.get(f"{IMAGES}/{old['id']}"), 404, "NOT_FOUND")
    assert all(not p.exists() for p in old_files)
    assert len(_files(settings)) == 1  # the new master (variants pending)
    assert [a["entity_id"] for a in _audit(db, "image.deleted")] == [old["id"]]
    # The replacement must be an image of the same owner.
    other = _ok(_upload(client, fx.webp(), work_id=entry["work"]["id"]))
    response = _upload(client, fx.png(), release_id=release_id, replaces_image_id=other["id"])
    assert _field_code(response) == "image_owner_mismatch"
    response = _upload(client, fx.png(), release_id=release_id, replaces_image_id=new_id())
    assert _field_code(response) == "image_owner_mismatch"
    # An explicit is_primary=false on a replacement is honoured.
    newer = _ok(
        _upload(
            client, fx.png(), release_id=release_id, replaces_image_id=new["id"], is_primary=False
        )
    )
    assert newer["is_primary"] is False


def test_delete_retires_files_after_commit(
    app: FastAPI, client: TestClient, db: Database, settings: Settings, entry: dict[str, Any]
) -> None:
    body = _ok(_upload(client, fx.jpeg_with_gps(), work_id=entry["work"]["id"]))
    _drain(app)
    files = _files(settings)
    assert len(files) == 3
    dry = _ok(client.delete(f"{IMAGES}/{body['id']}?dry_run=true"), 200)
    assert dry == {
        "id": body["id"],
        "deleted": True,
        "warnings": [],
        "dry_run": True,
        "requires_review": False,
        "review": None,
    }
    assert all(p.exists() for p in files) and _count(db, "images") == 1
    gone = _ok(client.delete(f"{IMAGES}/{body['id']}"), 200)
    assert gone == {"id": body["id"], "deleted": True, "warnings": []}
    assert _files(settings) == [] and _count(db, "images") == 0
    (audit,) = _audit(db, "image.deleted")
    assert json.loads(audit["before"])["sha256"] == body["sha256"]
    _error(client.delete(f"{IMAGES}/{body['id']}"), 404, "NOT_FOUND")
    # Deleting before the variants job ran cancels it.
    pending = _ok(_upload(client, fx.png(), work_id=entry["work"]["id"]))
    _ok(client.delete(f"{IMAGES}/{pending['id']}"), 200)
    job = client.get(f"/api/v1/jobs/{pending['variants_job_id']}").json()
    assert job["state"] == "CANCELLED" and _drain(app) == []


def test_images_survive_a_restart(
    app: FastAPI, client: TestClient, settings: Settings, editor: SeededUser, entry: dict[str, Any]
) -> None:
    body = _ok(_upload(client, fx.large_jpeg(), release_id=entry["release"]["id"]))
    _drain(app)
    before = client.get(f"{IMAGES}/{body['id']}/variant/1200").content
    fresh = create_app(settings, web_dir=settings.data_dir / "no-web")
    set_actor_resolver(fresh, StaticActorResolver(editor.actor))
    with TestClient(fresh, base_url="http://localhost:8080") as again:
        view = again.get(f"{IMAGES}/{body['id']}").json()
        assert view["sha256"] == body["sha256"] and len(view["variants"]) == 2
        assert again.get(f"{IMAGES}/{body['id']}/variant/1200").content == before


def test_staged_master_is_removed_when_the_commit_fails(
    app: FastAPI,
    settings: Settings,
    db: Database,
    editor: SeededUser,
    entry: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sqlalchemy.orm import Session

    master = image_service.prepare_image(io.BytesIO(fx.png()), len(fx.png()))
    fields = ImageUploadFields(release_id=entry["release"]["id"])
    command = image_service.UploadImage(ImageStore.for_settings(settings), fields, master)

    def broken_commit(self: Session) -> None:
        raise RuntimeError("disk full")

    monkeypatch.setattr(Session, "commit", broken_commit)
    with pytest.raises(RuntimeError, match="disk full"):
        app.state.pipeline.run(command, editor.actor, MutationOptions(operation="POST /x"))
    monkeypatch.undo()
    assert _files(settings) == [] and _count(db, "images") == 0


def test_a_replacement_filed_as_a_proposal_writes_and_retires_no_files(
    app: FastAPI,
    client: TestClient,
    settings: Settings,
    db: Database,
    editor: SeededUser,
    entry: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review required + ``review_fallback=proposal``: the savepoint is rolled back, so the staged
    master write and the after-commit callbacks (retiring the old image's files) are dropped."""
    from tests.integration.test_pipeline import AlwaysReview, FakeFiler

    release_id = entry["release"]["id"]
    old = _ok(_upload(client, fx.jpeg_with_gps(), release_id=release_id))
    _drain(app)
    old_files = _files(settings)
    assert len(old_files) == 3
    pipeline = app.state.pipeline
    monkeypatch.setattr(pipeline, "review_policy", AlwaysReview())
    monkeypatch.setattr(pipeline, "proposal_filer", FakeFiler())
    master = image_service.prepare_image(io.BytesIO(fx.png()), len(fx.png()))
    fields = ImageUploadFields(release_id=release_id, replaces_image_id=old["id"])
    notified: list[bool] = []
    command = image_service.UploadImage(
        ImageStore.for_settings(settings), fields, master, notify=lambda: notified.append(True)
    )
    outcome = pipeline.run(
        command,
        editor.actor,
        MutationOptions(operation="POST /api/v1/images", review_fallback="proposal"),
    )
    assert outcome.status == 202 and outcome.body["proposal_id"] == "prop-1"
    assert _files(settings) == old_files and all(p.exists() for p in old_files)
    assert _count(db, "images") == 1 and _row(db, old["id"])["id"] == old["id"]
    assert notified == []


# --------------------------------------------------------------------------- storage safety


def test_store_refuses_anything_but_generated_keys(tmp_path: Path) -> None:
    root = tmp_path / "images"
    store = ImageStore(root)
    image_id = new_id()
    key = store.original_key(image_id, "a" * 64, "jpg")
    store.write(key, b"data")
    assert store.read(key) == b"data"
    outside = tmp_path / "secret.txt"
    outside.write_text("keep me")
    for bad in (
        "../secret.txt",
        "/etc/passwd",
        f"originals/{image_id[:2]}/../../../secret.txt",
        "originals/ab/x.jpg",
        f"originals/{image_id[:2]}/{image_id}-{'a' * 16}.svg",
        f"variants/{image_id[:2]}/{image_id}-640-{'a' * 16}.webp",
        "originals\\..\\secret.txt",
    ):
        with pytest.raises(UnsafeStorageKey):
            store.path(bad)
        with pytest.raises(UnsafeStorageKey):
            store.delete(bad)
    with pytest.raises(UnsafeStorageKey):
        store.original_key("../../x", "a" * 64, "jpg")
    with pytest.raises(UnsafeStorageKey):
        store.original_key(image_id, "a" * 64, "html")
    # A planted symlink cannot lead a delete outside the images directory.
    other = new_id()
    (root / "originals" / other[:2]).symlink_to(tmp_path, target_is_directory=True)
    (tmp_path / f"{other}-{'b' * 16}.jpg").write_text("outside")
    with pytest.raises(UnsafeStorageKey):
        store.delete(f"originals/{other[:2]}/{other}-{'b' * 16}.jpg")
    assert (tmp_path / f"{other}-{'b' * 16}.jpg").exists() and outside.exists()


# --------------------------------------------------------------------------- provider artwork


class _CoverServer(MockServer):
    """The mock provider, with a real JPEG (with GPS EXIF) behind its cover URL."""

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == MOCK_COVERS_HOST and request.url.path == "/m-good.jpg":
            return httpx.Response(
                200, content=fx.jpeg_with_gps(), headers={"content-type": "image/jpeg"}
            )
        return super().handler(request)


def _provider_service(app: FastAPI, db: Database) -> ProviderService:
    records = [
        MockRecord("m-good", "BOOK", "Good Cover", cover=True),
        MockRecord("m-stub", "BOOK", "Stub Cover", cover=True),  # mock answers 3 bytes
        MockRecord("m-none", "BOOK", "No Cover"),
    ]
    server = _CoverServer(records)
    settings = app.state.settings.model_copy(update={"providers_enabled": ("mock",)})
    http = OutboundClient(transport=server.transport(), resolver=lambda _h: ["93.184.216.34"])
    service = ProviderService(db, settings, ProviderRegistry(MockProvider()), http=http)
    install_provider_service(app, service)
    return service


def test_provider_cover_goes_through_the_same_checks(
    app: FastAPI,
    client: TestClient,
    db: Database,
    settings: Settings,
    editor: SeededUser,
    entry: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("INFO", logger="slipcase.services.images")
    service = _provider_service(app, db)
    fields = ImageUploadFields(release_id=entry["release"]["id"], is_primary=True)

    def run(item: str) -> Any:
        return image_service.import_provider_image(
            pipeline=app.state.pipeline,
            settings=settings,
            service=service,
            actor=editor.actor,
            options=MutationOptions(operation="POST /api/v1/images"),
            provider="mock",
            provider_item_id=item,
            fields=fields,
        )

    outcome = run("m-good")
    assert outcome.status == 201
    assert _ingested(caplog) == ["image.ingested kind=jpeg source=provider"]  # once, after commit
    body = outcome.body
    assert body["source"] == "PROVIDER" and body["provider"] == "mock"
    assert body["attribution"] and body["source_url"] == f"https://{MOCK_COVERS_HOST}/m-good.jpg"
    _assert_no_metadata(_files(settings)[0].read_bytes())
    view = client.get(f"{IMAGES}/{body['id']}").json()
    assert view["source"] == "PROVIDER" and view["attribution"] == body["attribution"]
    assert run("m-none") is None
    with pytest.raises(image_service.AppError) as exc:  # the mock's 3-byte "JPEG"
        run("m-stub")
    assert len(_ingested(caplog)) == 1  # a rejected cover logs nothing
    assert exc.value.status == 422 and exc.value.details["reason"] == "image_decode_failed"
    service.settings = service.settings.model_copy(update={"providers_enabled": ()})
    with pytest.raises(image_service.AppError) as exc:
        run("m-good")
    assert exc.value.code == "PROVIDER_UNAVAILABLE"


@pytest.mark.parametrize("size", [(16384, 1), (1, 16384)])
def test_decode_caps_each_dimension_before_pixel_load(
    size: tuple[int, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    from PIL import PngImagePlugin

    from slipcase.images import codec

    data = io.BytesIO()
    Image.new("L", size).save(data, format="PNG")
    monkeypatch.setattr(
        PngImagePlugin.PngImageFile, "load", lambda *args: pytest.fail("decoded oversized axis")
    )
    with pytest.raises(codec.ImageTooManyPixels):
        codec.decode(data, "PNG")
    assert Image.MAX_IMAGE_PIXELS == codec.IMAGE_MAX_PIXELS


def test_oversized_icc_profile_is_dropped_before_colour_management(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from slipcase.images import codec

    image = Image.new("RGB", (4, 4))
    image.info["icc_profile"] = b"x" * (codec.MAX_ICC_PROFILE_BYTES + 1)
    monkeypatch.setattr(
        codec.ImageCms, "ImageCmsProfile", lambda *args: pytest.fail("parsed oversized profile")
    )
    result = codec.sanitize(image, "PNG")
    with Image.open(io.BytesIO(result.data)) as master:
        assert "icc_profile" not in master.info


def test_variant_job_retries_while_backup_holds_gate(
    app: FastAPI,
    client: TestClient,
    db: Database,
    settings: Settings,
    entry: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from slipcase.domain.clock import parse_timestamp

    image = _ok(_upload(client, fx.png(), work_id=entry["work"]["id"]))
    with app.state.maintenance_gate.hold():
        pending = app.state.jobs.run_once()
        assert pending.state is JobState.PENDING
        assert json.loads(_row(db, image["id"])["variants"]) == []
        assert not (settings.images_dir / "variants").exists()
    monkeypatch.setattr(app.state.jobs, "clock", lambda: parse_timestamp(pending.run_after))
    done = app.state.jobs.run_once()
    assert done.state is JobState.SUCCEEDED and done.result["variants"] == [320, 1200]
