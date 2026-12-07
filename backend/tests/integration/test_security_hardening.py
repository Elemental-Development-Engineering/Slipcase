"""M8-05 hardening: the negative tests the M8 audit found missing (docs/security-test-matrix.md).

The bulk of the security negative tests live next to the feature they guard (auth, host/origin,
providers, images, MCP) and in ``test_permission_matrix.py``. This file holds only the gaps:

* the Host allowlist on **every** served route, not a sample, including with a valid bearer;
* cookie flags in the plain-HTTP degraded mode and on the logout cookie;
* the login throttle cannot be dodged with ``X-Forwarded-For`` from an untrusted peer or with
  username spellings;
* image bombs declared in a JPEG header, not only PNG;
* provider-controlled image paths (TMDB ``poster_path``, Open Library cover ids) never steer a
  fetch off the image allowlist.
"""

from __future__ import annotations

import io
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import text

from slipcase.db.session import Database
from slipcase.main import create_app
from slipcase.providers.openlibrary import COVERS_HOST, OpenLibraryProvider
from slipcase.providers.tmdb import IMAGE_HOST, TmdbProvider
from slipcase.security.actor import Role
from tests.auth_helpers import LOGIN, LOGOUT, cookie_attributes, login
from tests.factory import create_test_database, insert_user, make_settings
from tests.integration.test_permission_matrix import SERVED

BASE = "https://catalog.example.lan"
HEALTH = {("GET", "/healthz"), ("GET", "/readyz"), ("HEAD", "/healthz"), ("HEAD", "/readyz")}


@pytest.fixture
def configured(tmp_path: Path, migrated_template: Path) -> Iterator[tuple[TestClient, Database]]:
    """A configured instance (base URL set: the Host allowlist is enforced)."""
    settings = make_settings(tmp_path, base_url=BASE)
    db = create_test_database(settings, migrated_template)
    insert_user(db, "ada", Role.ADMIN)
    app = create_app(settings, web_dir=tmp_path / "web")
    with TestClient(app, base_url=BASE) as client:
        yield client, db
    db.dispose()


# --------------------------------------------------------------------------- Host allowlist

FOREIGN_HOST_CASES = [key for key in SERVED if key not in HEALTH] + [("POST", "/mcp")]


@pytest.mark.parametrize(
    ("method", "path"), FOREIGN_HOST_CASES, ids=[f"{m} {p}" for m, p in FOREIGN_HOST_CASES]
)
def test_a_foreign_host_is_refused_on_every_route_before_anything_else(
    configured: tuple[TestClient, Database], method: str, path: str
) -> None:
    """T12 (DNS rebinding): once a base URL is configured, every route answers a foreign Host
    with ``400 HOST_NOT_ALLOWED`` before routing, authentication or body parsing."""
    client, _db = configured
    url = path.replace("{path:path}", "index.html")
    url = url.replace("{size}", "320").replace("{code}", "DVD").replace("{name}", "tmdb")
    url = url.replace("{id}", "00000000-0000-4000-8000-000000000000")
    assert "{" not in url, url
    r = client.request(
        method,
        url,
        headers={"Host": "rebind.attacker.example", "Authorization": "Bearer slp_x"},
        content=b"{" if method in {"POST", "PUT", "PATCH", "DELETE"} else None,
    )
    assert r.status_code == 400, (method, path, r.status_code, r.text[:200])
    if method != "HEAD":
        assert r.json()["error"]["code"] == "HOST_NOT_ALLOWED"


def test_health_routes_stay_reachable_on_any_host(
    configured: tuple[TestClient, Database],
) -> None:
    client, _db = configured
    for method, path in HEALTH:
        r = client.request(method, path, headers={"Host": "rebind.attacker.example"})
        assert r.status_code == 200, (method, path)


# --------------------------------------------------------------------------- cookies


def test_plain_http_degraded_mode_cookie_keeps_httponly_and_samesite(
    tmp_path: Path, migrated_template: Path
) -> None:
    """Plain-HTTP degraded mode (security.md §5, T15): no ``Secure`` (the browser would drop the
    cookie), but ``HttpOnly`` and ``SameSite=Lax`` stay, and so does the CSRF requirement."""
    base = "http://catalog.lan:8080"
    settings = make_settings(tmp_path, base_url=base)
    db = create_test_database(settings, migrated_template)
    insert_user(db, "ada", Role.ADMIN)
    app = create_app(settings, web_dir=tmp_path / "web")
    with TestClient(app, base_url=base) as client:
        r = login(client, "ada", origin=base)
        assert r.status_code == 200, r.text
        attrs = cookie_attributes(r)
        assert attrs[1:] == ["Path=/", "HttpOnly", "SameSite=Lax"]
        unsafe = client.patch(
            "/api/v1/settings", json={"timezone": "UTC"}, headers={"Origin": base}
        )
        assert unsafe.status_code == 403 and unsafe.json()["error"]["code"] == "CSRF_FAILED"
    db.dispose()


def test_logout_clears_the_cookie_with_the_same_attributes(
    configured: tuple[TestClient, Database],
) -> None:
    client, _db = configured
    r = login(client, "ada", origin=BASE)
    csrf = r.json()["csrf_token"]
    out = client.post(LOGOUT, headers={"Origin": BASE, "X-CSRF-Token": csrf})
    assert out.status_code == 204
    attrs = cookie_attributes(out)
    # Over HTTPS the session cookie is __Host-slipcase_session (ADR-0014).
    assert attrs[0] in ('__Host-slipcase_session=""', "__Host-slipcase_session=")
    assert {"Path=/", "HttpOnly", "SameSite=Lax", "Secure"} <= set(attrs)
    assert any(a.lower().startswith(("max-age=0", "expires=")) for a in attrs), attrs


# --------------------------------------------------------------------------- login throttle


def test_the_login_throttle_ignores_forwarded_for_from_an_untrusted_peer(
    tmp_path: Path, migrated_template: Path
) -> None:
    """T16: rotating ``X-Forwarded-For`` from a peer outside ``TRUSTED_PROXIES`` does not give a
    guesser fresh throttle buckets, and neither do case or whitespace spellings of the name."""
    settings = make_settings(tmp_path)
    db = create_test_database(settings, migrated_template)
    insert_user(db, "ada", Role.ADMIN)
    app = create_app(settings, web_dir=tmp_path / "web")
    with TestClient(app, base_url="http://localhost:8080", client=("192.0.2.50", 1)) as c:
        spellings = ["ada", "ADA", " ada ", "Ada", "aDa"]
        for i, name in enumerate(spellings):
            r = login(c, name, "wrong-password-123", **{"X-Forwarded-For": f"203.0.113.{i}"})
            assert r.status_code == 401, (name, r.status_code)
        r = login(c, "ada", **{"X-Forwarded-For": "203.0.113.99"})  # the right password
        assert r.status_code == 429 and int(r.headers["Retry-After"]) > 0
        assert r.json()["error"]["code"] == "RATE_LIMITED"
        assert "set-cookie" not in r.headers
    db.dispose()


def test_login_failures_are_not_audited_and_reveal_nothing(
    configured: tuple[TestClient, Database],
) -> None:
    client, db = configured
    r = client.post(LOGIN, json={"username": "ada", "password": "x" * 12}, headers={"Origin": BASE})
    assert r.status_code == 401
    assert r.json()["error"]["details"] == {"reason": "invalid_credentials"}
    with db.read() as s:
        actions = [row[0] for row in s.execute(text("SELECT action FROM audit_events"))]
    assert not [a for a in actions if "login" in a]


# --------------------------------------------------------------------------- image bombs


def _jpeg_declaring(width: int, height: int) -> bytes:
    """A small valid JPEG whose SOF0 header is rewritten to declare ``width`` x ``height``."""
    out = io.BytesIO()
    Image.new("RGB", (16, 16), (120, 30, 200)).save(out, format="JPEG")
    data = bytearray(out.getvalue())
    sof = data.index(b"\xff\xc0")
    data[sof + 5 : sof + 7] = height.to_bytes(2, "big")
    data[sof + 7 : sof + 9] = width.to_bytes(2, "big")
    return bytes(data)


@pytest.mark.parametrize(("width", "height"), [(65_000, 65_000), (60_000, 1_000)])
def test_a_jpeg_header_bomb_is_refused_before_decoding(
    client: TestClient, set_actor: Any, editor: Any, db: Database, width: int, height: int
) -> None:
    """T10: the pixel cap is read from the header of every format, not only PNG."""
    set_actor(editor.actor)
    entry = client.post(
        "/api/v1/catalog-entries",
        json={
            "work": {"mode": "new", "type": "BOOK", "title": "Bomb"},
            "release": {"mode": "new", "display_name": "Paperback"},
        },
    )
    assert entry.status_code == 201, entry.text
    r = client.post(
        "/api/v1/images",
        files={"file": ("cover.jpg", _jpeg_declaring(width, height), "image/jpeg")},
        data={"release_id": entry.json()["release"]["id"], "role": "COVER"},
    )
    assert r.status_code == 422, r.text
    assert r.json()["error"]["details"]["errors"][0]["code"] == "image_too_many_pixels"
    with db.read() as s:
        assert s.execute(text("SELECT count(*) FROM images")).scalar_one() == 0
        assert s.execute(text("SELECT count(*) FROM jobs")).scalar_one() == 0


# --------------------------------------------------------------------------- provider image URLs


@pytest.mark.parametrize(
    "poster",
    [
        "//evil.example/x.jpg",
        "/../../../evil.jpg",
        "@evil.example/x.jpg",
        "/x.jpg?u=https://evil.example",
        "/x.jpg#https://evil.example",
        "https://evil.example/x.jpg",
        "/x.svg",
        "/" + "a" * 101 + ".jpg",
        "/x%2F..%2Fy.jpg",
    ],
)
def test_a_tmdb_poster_path_cannot_steer_the_image_fetch(
    monkeypatch: pytest.MonkeyPatch, poster: str
) -> None:
    """T11: ``poster_path`` comes from TMDB's answer; anything but a plain file name is
    ignored, so the fetch URL is always on ``image.tmdb.org``."""
    provider = TmdbProvider()
    monkeypatch.setattr(
        TmdbProvider, "_details", lambda self, ctx, kind, value: ({"poster_path": poster}, None)
    )
    assert provider.resolve_image(object(), "movie:9001") is None  # type: ignore[arg-type]


def test_a_well_formed_tmdb_poster_stays_on_the_image_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        TmdbProvider,
        "_details",
        lambda self, ctx, kind, value: ({"poster_path": "/abc_DEF-1.jpg"}, None),
    )
    ref = TmdbProvider().resolve_image(object(), "movie:9001")  # type: ignore[arg-type]
    assert ref is not None and ref.url == f"https://{IMAGE_HOST}/t/p/w780/abc_DEF-1.jpg"


class _Fetched:
    def __init__(self, payload: Any) -> None:
        self.found = True
        self.payload = payload


@pytest.mark.parametrize(
    "covers",
    [["https://evil.example/x.jpg"], [True], [-1], [0], ["123"], [1.5], {"0": 1}, None],
)
def test_open_library_cover_ids_are_integers_only(
    monkeypatch: pytest.MonkeyPatch, covers: Any
) -> None:
    monkeypatch.setattr(
        OpenLibraryProvider, "_get", lambda self, ctx, path, key: _Fetched({"covers": covers})
    )
    assert OpenLibraryProvider().resolve_image(object(), "OL1W") is None  # type: ignore[arg-type]
    monkeypatch.setattr(
        OpenLibraryProvider, "_get", lambda self, ctx, path, key: _Fetched({"covers": [42]})
    )
    ref = OpenLibraryProvider().resolve_image(object(), "OL1W")  # type: ignore[arg-type]
    assert ref is not None and ref.url == f"https://{COVERS_HOST}/b/id/42-L.jpg"
    assert json.dumps(ref.url).count("evil") == 0
