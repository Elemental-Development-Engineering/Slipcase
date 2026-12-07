"""M7-05 gaps: a photo of a new item straight to the AI (api-contract §14.1 I19), keeping it on
the new entry, and accepting an AI field with the person's own value (§11.3 ``edited_values``).

Reuses the in-process fake model of :mod:`tests.integration.test_ai`.
"""

from __future__ import annotations

import io
import json
import os
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image as PILImage
from sqlalchemy import text

from slipcase.config import Settings
from slipcase.db.session import Database
from slipcase.images.staging import STAGING_DIR, StagingStore
from slipcase.images.store import ImageStore
from slipcase.schemas.images import IMAGE_MAX_BYTES
from slipcase.security.actor import Role, StaticActorResolver, set_actor_resolver
from slipcase.services.ai_staging import STAGING_TTL_SECONDS, purge_staging
from tests import image_fixtures as fx
from tests.conftest import SeededUser, SetActor
from tests.factory import agent_actor, insert_user, make_settings, user_actor
from tests.integration.test_ai import (
    ANALYSES,
    FakeModel,
    _count,
    _entry,
    _error,
    _upload,
    ai_settings,
    completion,
    ev,
    extraction,
    install_fake,
)

ENTRIES = "/api/v1/catalog-entries"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:  # AI on for this module
    return ai_settings(tmp_path)


@pytest.fixture
def model(app: FastAPI) -> FakeModel:
    fake = FakeModel()
    install_fake(app, fake)
    return fake


@pytest.fixture
def as_editor(set_actor: SetActor, editor: SeededUser) -> Iterator[SeededUser]:
    set_actor(editor.actor)
    yield editor


def _photo(
    client: TestClient,
    data: bytes | None = None,
    *,
    fields: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
    params: dict[str, str] | None = None,
    name: str = "cover.jpg",
    mime: str = "image/jpeg",
) -> Any:
    return client.post(
        ANALYSES,
        files={"file": (name, fx.jpeg_with_gps(400, 300) if data is None else data, mime)},
        data={"send_to_ai": "true", "work_type": "BOOK", **(fields or {})},
        headers=headers,
        params=params,
    )


def _staged(settings: Settings) -> list[str]:
    root = settings.data_dir / STAGING_DIR
    return (
        sorted(p.name for p in root.iterdir() if not p.name.endswith(".state.json"))
        if root.is_dir()
        else []
    )


def _no_paths(settings: Settings, body: str) -> None:
    for needle in (str(settings.data_dir), STAGING_DIR, "originals/", "storage_key"):
        assert needle not in body, needle


def _new_entry(**extra: Any) -> dict[str, Any]:
    return {
        "work": {"mode": "new", "type": "BOOK", "title": "The Glass Orchard"},
        "release": {"mode": "new", "formats": [{"code": "PAPERBACK", "quantity": 1}],
                    "metadata_state": "NEEDS_VERIFICATION"},
        "holding": {"ownership_kind": "PHYSICAL"},
        **extra,
    }  # fmt: skip


def _succeeded(app: FastAPI, client: TestClient, settings: Settings) -> dict[str, Any]:
    r = _photo(client)
    assert r.status_code == 202, r.text
    app.state.jobs.drain()
    analysis = client.get(f"{ANALYSES}/{r.json()['analysis']['id']}").json()
    assert analysis["state"] == "SUCCEEDED", analysis["error"]
    return dict(analysis)


# --------------------------------------------------------------------------- the M7 gate


def test_cover_photo_of_a_new_item_to_a_confirmed_entry_with_the_photo(
    app: FastAPI,
    client: TestClient,
    db: Database,
    settings: Settings,
    model: FakeModel,
    as_editor: SeededUser,
) -> None:
    canonical = {t: _count(db, t) for t in ("works", "releases", "holdings", "images")}
    r = _photo(client, fields={"image_kind": "COVER"})
    assert r.status_code == 202, r.text
    assert r.headers["location"] == f"{ANALYSES}/{r.json()['analysis']['id']}"
    pending = r.json()["analysis"]
    assert pending["source"] == {
        "kind": "UPLOAD", "image_id": None, "description": None, "image_kind": "COVER",
        "attachable": False, "attached_image_id": None,
    }  # fmt: skip
    _no_paths(settings, r.text)
    # Held for the analysis only: two staged files, no Image, no canonical row.
    assert len(_staged(settings)) == 2
    assert {t: _count(db, t) for t in canonical} == canonical
    job = client.get(f"/api/v1/jobs/{pending['id']}")
    _no_paths(settings, job.text)
    assert job.json()["payload"]["source"] == "UPLOAD"

    app.state.jobs.drain()
    analysis = client.get(f"{ANALYSES}/{pending['id']}")
    _no_paths(settings, analysis.text)
    view = analysis.json()
    assert view["state"] == "SUCCEEDED", view["error"]
    assert view["source"]["attachable"] is True
    candidate = view["candidate"]
    assert candidate["matched_work_id"] is None and candidate["matched_release_id"] is None
    # What the model got: a sanitised ≤1200 px WebP, no EXIF/GPS; the send copy is gone now.
    sent = model.last_body()["messages"][1]["content"][1]["image_url"]["url"]
    assert sent.startswith("data:image/webp;base64,")
    staged = _staged(settings)
    assert len(staged) == 1 and "-send-" not in staged[0]

    # The person keeps the title, types their own edition, commits and keeps the photo.
    body = _new_entry(candidate_id=candidate["id"], confirmed_fields=["work.title"],
                      attach_analysis_image=view["id"])  # fmt: skip
    body["release"]["edition_name"] = "First edition"
    committed = client.post(ENTRIES, json=body, headers={"Idempotency-Key": "photo-1"})
    assert committed.status_code == 201, committed.text
    assert (
        client.get(f"/api/v1/jobs/{view['id']}").json()["result"].get("attached_image_id") is None
    )
    image_id = committed.json()["attached_image_id"]
    assert image_id is not None
    release_id = committed.json()["release"]["id"]
    work = client.get(f"/api/v1/works/{committed.json()['work']['id']}").json()
    assert work["metadata_state"] != "VERIFIED"
    assert work["field_provenance"]["title"]["source"] == "AI_INFERRED"
    release = client.get(f"/api/v1/releases/{release_id}").json()
    assert release["metadata_state"] != "VERIFIED"
    assert release["images"]["cover_id"] == image_id
    (image,) = release["images"]["items"]
    assert image["role"] == "COVER" and image["is_primary"] is True
    assert image["owner"] == {"kind": "RELEASE", "id": release_id}
    assert image["source"] == "USER_UPLOAD" and image["created_by"] == "user:ben"
    # The stored master carries no EXIF or GPS, and the staging copy is gone.
    with db.read() as session:
        key = session.execute(
            text("SELECT storage_key FROM images WHERE id = :id"), {"id": image_id}
        ).scalar_one()
    stored = ImageStore.for_settings(settings).read(key)
    assert b"Exif" not in stored
    assert not PILImage.open(io.BytesIO(stored)).getexif()
    assert _staged(settings) == []
    app.state.jobs.drain()  # the 320/1200 px variants of the kept photo
    assert client.get(f"/api/v1/images/{image_id}").json()["variants"]
    assert _count(db, "audit_events", "action = 'image.created'") == 1
    # The same analysis cannot be attached twice; a replay of the commit is a replay.
    again = client.post(ENTRIES, json=body, headers={"Idempotency-Key": "photo-1"})
    assert again.status_code == 201 and again.headers.get("idempotent-replayed") == "true"
    used = client.post(ENTRIES, json={**body, "candidate_id": None, "confirmed_fields": None})
    assert used.status_code == 422, used.text
    assert _error(used)["details"]["errors"][0]["code"] == "analysis_image_used"
    assert client.get(f"{ANALYSES}/{view['id']}").json()["source"] == {
        "kind": "UPLOAD", "image_id": None, "description": None, "image_kind": "COVER",
        "attachable": False, "attached_image_id": image_id,
    }  # fmt: skip

    # A restored catalog excludes ephemeral staging files and still identifies its saved photo.
    StagingStore.for_settings(settings).delete(f"{view['id']}.state.json")
    source = client.get(f"{ANALYSES}/{view['id']}").json()["source"]
    assert source["attached_image_id"] == image_id and not source["attachable"]


def test_scan_commit_can_keep_the_photo_too(
    app: FastAPI, client: TestClient, settings: Settings, model: FakeModel, as_editor: SeededUser
) -> None:
    analysis = _succeeded(app, client, settings)
    scan = {"raw_code": "9780000000019", "symbology": "EAN_13", "media_hint": "BOOK"}
    r = client.post(
        "/api/v1/intake/commit",
        json={**_new_entry(attach_analysis_image=analysis["id"]), "scan": scan},
        headers={"Idempotency-Key": "scan-photo-1"},
    )
    assert r.status_code == 201, r.text
    assert r.json()["attached_image_id"] is not None
    assert _staged(settings) == []


def test_commit_without_attaching_keeps_no_image(
    app: FastAPI, client: TestClient, db: Database, settings: Settings, model: FakeModel,
    as_editor: SeededUser,
) -> None:  # fmt: skip
    analysis = _succeeded(app, client, settings)
    r = client.post(ENTRIES, json=_new_entry(candidate_id=analysis["candidate"]["id"],
                                             confirmed_fields=["work.title"]))  # fmt: skip
    assert r.status_code == 201, r.text
    assert r.json()["attached_image_id"] is None
    assert _count(db, "images") == 0


# --------------------------------------------------------------------------- validation


def test_upload_checks_are_the_image_routes(
    app: FastAPI, client: TestClient, db: Database, settings: Settings, model: FakeModel,
    as_editor: SeededUser,
) -> None:  # fmt: skip
    big = _photo(client, fx.oversized(IMAGE_MAX_BYTES + 1))
    assert big.status_code == 413 and _error(big)["code"] == "UPLOAD_TOO_LARGE"
    gif = _photo(client, fx.gif(), name="x.gif", mime="image/gif")
    assert gif.status_code == 415 and _error(gif)["code"] == "UNSUPPORTED_MEDIA_TYPE"
    bad = _photo(client, fx.truncated_jpeg())
    assert bad.status_code == 422
    assert _error(bad)["details"]["errors"][0]["code"] == "image_decode_failed"
    bomb = _photo(client, fx.many_pixels_png(), name="x.png", mime="image/png")
    assert bomb.status_code == 422
    assert _error(bomb)["details"]["errors"][0]["code"] == "image_too_many_pixels"

    def codes(r: Any) -> list[str]:
        assert r.status_code == 422, r.text
        return [e["code"] for e in _error(r)["details"]["errors"]]

    assert codes(_photo(client, fields={"send_to_ai": "false"})) == ["send_to_ai_required"]
    assert "literal_error" in codes(_photo(client, fields={"image_kind": "CONDITION"}))
    assert codes(_photo(client, fields={"image_id": "x"})) == ["extra_forbidden"]
    no_file = client.post(ANALYSES, data={"send_to_ai": "true"}, files={"x": ("", b"")})
    assert no_file.status_code == 422
    assert _count(db, "jobs") == 0 and _staged(settings) == []

    heic = _photo(client, fx.heic(), name="p.heic", mime="image/heic")
    assert heic.status_code == 202, heic.text
    # A JSON body stays capped at the JSON limit on this route.
    huge = client.post(ANALYSES, content=b'{"description": "' + b"x" * (1024 * 1024) + b'"}',
                       headers={"content-type": "application/json"})  # fmt: skip
    assert huge.status_code == 413 and _error(huge)["code"] == "REQUEST_TOO_LARGE"
    # ... at any size: the 15 MB allowance is for multipart only (§14.3).
    giant = client.post(ANALYSES, content=b'{"description": "' + b"x" * (20 * 1024 * 1024) + b'"}',
                        headers={"content-type": "application/json"})  # fmt: skip
    assert giant.status_code == 413 and _error(giant)["code"] == "REQUEST_TOO_LARGE"
    assert _error(giant)["details"]["limit_bytes"] == 1024 * 1024


def test_idempotency_dedupe_and_dry_run(
    app: FastAPI, client: TestClient, db: Database, settings: Settings, model: FakeModel,
    as_editor: SeededUser,
) -> None:  # fmt: skip
    dry = _photo(client, params={"dry_run": "true"})
    assert dry.status_code == 200 and dry.json()["dry_run"] is True
    assert _count(db, "jobs") == 0 and _staged(settings) == []
    photo = fx.jpeg_with_gps(320, 200)
    key = {"Idempotency-Key": "ai-photo-1"}
    one = _photo(client, photo, headers=key)
    two = _photo(client, photo, headers=key)
    assert one.status_code == two.status_code == 202
    assert two.headers.get("idempotent-replayed") == "true"
    assert one.json()["analysis"]["id"] == two.json()["analysis"]["id"]
    other = _photo(client, fx.jpeg_with_gps(321, 200), headers=key)
    assert other.status_code == 409 and _error(other)["code"] == "IDEMPOTENCY_MISMATCH"
    same = _photo(client, photo)  # still active: the same analysis (dedupe)
    assert same.json()["created"] is False
    assert same.json()["analysis"]["id"] == one.json()["analysis"]["id"]
    assert _count(db, "jobs", "type = 'AI_CANDIDATE'") == 1 and len(_staged(settings)) == 2


# --------------------------------------------------------------------------- purge


def test_failed_analysis_purges_its_photo(
    app: FastAPI, client: TestClient, settings: Settings, model: FakeModel, as_editor: SeededUser
) -> None:
    model.status = 500
    r = _photo(client)
    assert r.status_code == 202
    app.state.jobs.drain()
    view = client.get(f"{ANALYSES}/{r.json()['analysis']['id']}").json()
    assert view["state"] == "FAILED" and view["source"]["attachable"] is False
    assert _staged(settings) == []
    attach = client.post(ENTRIES, json=_new_entry(attach_analysis_image=view["id"]))
    assert attach.status_code == 422
    assert _error(attach)["details"]["errors"][0]["code"] == "analysis_image_unavailable"


def test_unusable_model_answer_purges_its_photo(
    app: FastAPI, client: TestClient, settings: Settings, model: FakeModel, as_editor: SeededUser
) -> None:
    model.raw = b"{not json"
    assert _photo(client).status_code == 202
    app.state.jobs.drain()
    assert _staged(settings) == []


def test_ttl_sweep_and_orphans(
    app: FastAPI, client: TestClient, settings: Settings, model: FakeModel, as_editor: SeededUser
) -> None:
    analysis = _succeeded(app, client, settings)
    (kept,) = _staged(settings)
    root = settings.data_dir / STAGING_DIR
    # An orphan (no analysis row) and anything unrecognised: the orphan goes after its grace.
    orphan = StagingStore.master_key("0e000000-0000-4000-8000-000000000001", "ab" * 32, "jpg")
    (root / orphan).write_bytes(b"x")
    (root / "notes.txt").write_bytes(b"left alone")
    assert purge_staging(app.state.db, settings) == 0  # within the TTL and the grace period
    old = time.time() - STAGING_TTL_SECONDS - 60
    os.utime(root / kept, (old, old))
    os.utime(root / orphan, (old, old))
    assert purge_staging(app.state.db, settings) == 1  # touching media does not expire the photo
    assert purge_staging(app.state.db, settings, now=time.time() + STAGING_TTL_SECONDS + 1) == 1
    assert _staged(settings) == ["notes.txt"]
    attach = client.post(ENTRIES, json=_new_entry(attach_analysis_image=analysis["id"]))
    assert attach.status_code == 422
    assert _error(attach)["details"]["errors"][0]["code"] == "analysis_image_unavailable"


# --------------------------------------------------------------------------- who may attach


def test_attach_is_refused_for_foreign_pending_or_unsuitable_analyses(
    app: FastAPI, client: TestClient, db: Database, settings: Settings, model: FakeModel,
    set_actor: SetActor, editor: SeededUser,
) -> None:  # fmt: skip
    set_actor(editor.actor)
    pending = _photo(client).json()["analysis"]["id"]
    early = client.post(ENTRIES, json=_new_entry(attach_analysis_image=pending))
    assert early.status_code == 422
    assert _error(early)["details"]["errors"][0]["code"] == "analysis_image_unavailable"
    app.state.jobs.drain()
    text_id = client.post(ANALYSES, json={"description": "a book", "send_to_ai": True}).json()[
        "analysis"
    ]["id"]
    not_photo = client.post(ENTRIES, json=_new_entry(attach_analysis_image=text_id))
    assert not_photo.status_code == 404
    existing = _entry(client)["release"]["id"]
    copy_only = client.post(
        ENTRIES,
        json={"release": {"mode": "existing", "release_id": existing},
              "holding": {"ownership_kind": "PHYSICAL"}, "attach_analysis_image": pending},
    )  # fmt: skip
    assert copy_only.status_code == 422
    assert _error(copy_only)["details"]["errors"][0]["code"] == "attach_needs_new_release"

    other_id = insert_user(db, "cyd", Role.EDITOR)
    set_actor(user_actor(other_id, "cyd", Role.EDITOR))
    foreign = client.post(ENTRIES, json=_new_entry(attach_analysis_image=pending))
    assert foreign.status_code == 404
    assert _error(foreign)["details"]["resource_type"] == "ai_analysis"
    set_actor(agent_actor(editor.id, "ben", scopes=("catalog:read", "catalog:write",
                                                     "images:write")))  # fmt: skip
    agent = client.post(ENTRIES, json=_new_entry(attach_analysis_image=pending))
    assert agent.status_code == 403 and _error(agent)["code"] == "HUMAN_REQUIRED"
    assert _count(db, "images") == 0
    assert len(_staged(settings)) == 1  # still the editor's, untouched


def test_agents_cannot_upload_a_photo(
    app: FastAPI, client: TestClient, db: Database, settings: Settings, set_actor: SetActor,
    editor: SeededUser,
) -> None:  # fmt: skip
    set_actor(agent_actor(editor.id, "ben", scopes=("catalog:read", "catalog:write")))
    r = _photo(client)
    assert r.status_code == 403 and _error(r)["code"] == "HUMAN_REQUIRED"
    assert _count(db, "jobs") == 0 and _staged(settings) == []


def test_photo_transfer_off_and_ai_off(tmp_path: Path, db: Database, editor: SeededUser) -> None:
    from slipcase.main import create_app

    for settings, status, code in (
        (ai_settings(tmp_path, ai_image_transfer="none"), 422, "image_transfer_disabled"),
        (make_settings(tmp_path), 503, "AI_UNAVAILABLE"),
    ):
        app = create_app(settings, web_dir=tmp_path / "web")
        model = FakeModel()
        install_fake(app, model)
        set_actor_resolver(app, StaticActorResolver(editor.actor))
        with TestClient(app, base_url="http://localhost:8080") as client:
            r = _photo(client)
            assert r.status_code == status, r.text
            got = _error(r)
            assert (got["details"]["errors"][0]["code"] if status == 422 else got["code"]) == code
            app.state.jobs.drain()
        assert model.requests == [] and _staged(settings) == []
    assert _count(db, "jobs") == 0


# --------------------------------------------------------------------------- edited_values


@pytest.fixture
def ai_release_candidate(
    app: FastAPI, client: TestClient, model: FakeModel, as_editor: SeededUser
) -> dict[str, Any]:
    """An AI candidate matched to an existing Work and Release ("Unknown book", typed by a
    person), suggesting a title, creators and an edition year."""
    model.answer = completion(
        extraction(year={"value": 2004, "evidence": ev("© 2004", "BACK_COVER"),
                         "certainty": "PARTLY_VISIBLE"})
    )  # fmt: skip
    created = _entry(client)
    image_id = _upload(client, app, created["release"]["id"])
    r = client.post(ANALYSES, json={"image_id": image_id, "send_to_ai": True})
    app.state.jobs.drain()
    analysis = client.get(f"{ANALYSES}/{r.json()['analysis']['id']}").json()
    return {"candidate": analysis["candidate"], "work_id": created["work"]["id"],
            "release_id": created["release"]["id"]}  # fmt: skip


def _accept(client: TestClient, ctx: dict[str, Any], **body: Any) -> Any:
    work = client.get(f"/api/v1/works/{ctx['work_id']}").json()
    release = client.get(f"/api/v1/releases/{ctx['release_id']}").json()
    return client.post(
        f"/api/v1/metadata/candidates/{ctx['candidate']['id']}/accept",
        json={"expected_work_revision": work["revision"],
              "expected_release_revision": release["revision"], **body},
    )  # fmt: skip


def test_edited_value_is_the_persons_own(
    client: TestClient, ai_release_candidate: dict[str, Any]
) -> None:
    ctx = ai_release_candidate
    r = _accept(
        client,
        ctx,
        fields=["work.title", "work.creators", "release.release_year"],
        edited_values={"work.title": "The Glass Orchard: A Novel", "release.release_year": 2005},
        overwrite_confirmed=True,
    )
    assert r.status_code == 200, r.text
    assert set(r.json()["applied"]) == {"work.title", "work.creators", "release.release_year"}
    work = client.get(f"/api/v1/works/{ctx['work_id']}").json()
    assert work["title"] == "The Glass Orchard: A Novel"
    assert work["metadata_state"] != "VERIFIED"
    title = work["field_provenance"]["title"]
    assert title == {
        "source": "MANUAL_ENTRY", "evidence": None, "confidence": None, "at": title["at"],
        "accepted_by": "user:ben", "user_confirmed": True,
        "candidate_id": ctx["candidate"]["id"], "provider": None, "ai": None,
    }  # fmt: skip
    # The field taken as suggested stays the AI's.
    assert work["field_provenance"]["creators"]["source"] == "AI_INFERRED"
    assert work["field_provenance"]["creators"]["ai"]["analysis_id"]
    release = client.get(f"/api/v1/releases/{ctx['release_id']}").json()
    assert release["release_year"] == 2005
    assert release["field_provenance"]["release_year"]["source"] == "MANUAL_ENTRY"


def test_an_edit_equal_to_the_suggestion_is_the_suggestion(
    client: TestClient, ai_release_candidate: dict[str, Any]
) -> None:
    r = _accept(client, ai_release_candidate, fields=["release.release_year"],
                edited_values={"release.release_year": 2004})  # fmt: skip
    assert r.status_code == 200, r.text
    release = client.get(f"/api/v1/releases/{ai_release_candidate['release_id']}").json()
    assert release["field_provenance"]["release_year"]["source"] == "AI_INFERRED"


def test_edited_values_are_validated_like_a_patch(
    client: TestClient, db: Database, ai_release_candidate: dict[str, Any]
) -> None:
    ctx = ai_release_candidate

    def error(**body: Any) -> dict[str, Any]:
        r = _accept(client, ctx, **body)
        assert r.status_code == 422, r.text
        return dict(_error(r)["details"]["errors"][0])

    not_listed = error(fields=["work.creators"], edited_values={"work.title": "X"})
    assert not_listed["code"] == "edited_field_not_accepted"
    assert not_listed["loc"] == ["body", "edited_values", "work.title"]
    bad_year = error(fields=["release.release_year"],
                     edited_values={"release.release_year": "two thousand"})  # fmt: skip
    assert bad_year["loc"][:3] == ["body", "edited_values", "release.release_year"]
    blank = error(fields=["work.title"], edited_values={"work.title": ""},
                  overwrite_confirmed=True)  # fmt: skip
    assert blank["loc"][:3] == ["body", "edited_values", "work.title"]
    # The person typed "Unknown book": replacing it still needs overwrite_confirmed.
    protected = error(fields=["work.title"], edited_values={"work.title": "Mine"})
    assert protected["code"] == "user_confirmed_field"
    unknown = _accept(client, ctx, fields=["work.title"], edited_values={"work.nonsense": 1})
    assert unknown.status_code == 422
    assert _count(db, "metadata_candidates", "status = 'ACCEPTED'") == 0
    work = client.get(f"/api/v1/works/{ctx['work_id']}").json()
    assert work["title"] == "Unknown book"


def test_accept_without_edited_values_is_unchanged(
    client: TestClient, db: Database, ai_release_candidate: dict[str, Any]
) -> None:
    r = _accept(client, ai_release_candidate, fields=["release.release_year"])
    assert r.status_code == 200, r.text
    with db.read() as session:
        after = session.execute(
            text("SELECT after FROM audit_events WHERE action = 'metadata_candidate.accepted'")
        ).scalar_one()
    assert json.loads(after)["edited"] == []
