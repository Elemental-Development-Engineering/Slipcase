"""Request body limits (R1-07, api-contract §1 "Body limits", §3 ``413``).

Every request body is capped at 1 MiB whatever its ``Content-Type``; only a route registered
with :func:`accession.api.middleware.register_upload_route` (M4 image upload) gets more. The raw
ASGI tests count how much of the body the app actually pulled: a body over the limit must be
refused without reading (declared length) or after at most one chunk past the limit (chunked).
"""

from __future__ import annotations

import json
import socket
import threading
import time
from typing import Any

import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from accession.api.middleware import JSON_BODY_LIMIT, BodyLimits, register_upload_route
from accession.errors import ErrorCode

CHUNK = 64 * 1024
LOGIN = "/api/v1/auth/login"
ENTRIES = "/api/v1/catalog-entries"
MULTIPART = b"multipart/form-data; boundary=xyz"


async def _drive(
    app: FastAPI,
    path: str,
    *,
    content_type: bytes,
    content_length: int | None = None,
    max_chunks: int = 2000,
) -> tuple[int, dict[str, Any], int]:
    """POST an endless chunked body (up to ``max_chunks`` chunks of 64 KiB) straight into the app.

    Returns ``(status, json body, bytes the app pulled from receive)``.
    """
    pulled = 0
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        nonlocal pulled
        if pulled >= max_chunks * CHUNK:
            return {"type": "http.request", "body": b"", "more_body": False}
        pulled += CHUNK
        return {"type": "http.request", "body": b"a" * CHUNK, "more_body": True}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    headers = [(b"host", b"localhost"), (b"content-type", content_type)]
    if content_length is not None:
        headers.append((b"content-length", str(content_length).encode()))
    else:
        headers.append((b"transfer-encoding", b"chunked"))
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
        "headers": headers,
        "client": ("127.0.0.1", 50000),
        "server": ("localhost", 80),
    }
    await app(scope, receive, send)  # type: ignore[arg-type]
    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    if start["status"] == 413:  # M8-05 (R2-02): every 413 asks the server to drop the connection
        assert (b"connection", b"close") in list(start["headers"]), start["headers"]
    return int(start["status"]), json.loads(body), pulled


def _assert_413(
    body: dict[str, Any], code: str = "REQUEST_TOO_LARGE", limit: int = JSON_BODY_LIMIT
) -> None:
    assert body["error"]["code"] == code
    assert body["error"]["details"] == {"limit_bytes": limit}


@pytest.mark.parametrize("content_type", [MULTIPART, b"application/json", b"text/plain", b""])
async def test_declared_length_over_limit_is_refused_unread(
    app: FastAPI, content_type: bytes
) -> None:
    status, body, pulled = await _drive(
        app, LOGIN, content_type=content_type, content_length=100 * 1024 * 1024
    )
    assert status == 413
    _assert_413(body)
    assert pulled == 0


@pytest.mark.parametrize("path", [LOGIN, ENTRIES])
@pytest.mark.parametrize("content_type", [MULTIPART, b"application/json", b"text/plain"])
async def test_chunked_body_stops_at_the_limit(
    app: FastAPI, path: str, content_type: bytes
) -> None:
    """The reviewer's case: a chunked multipart body to an unauthenticated route was buffered."""
    status, body, pulled = await _drive(app, path, content_type=content_type)
    assert status == 413
    _assert_413(body)
    assert pulled <= JSON_BODY_LIMIT + CHUNK  # nothing read past the chunk that crossed it


def test_multipart_login_over_limit_via_http(client: TestClient) -> None:
    r = client.post(LOGIN, files={"f": ("big.bin", b"x" * (JSON_BODY_LIMIT + 1))})
    assert r.status_code == 413
    _assert_413(r.json())
    assert r.headers["x-request-id"]
    assert r.headers["connection"] == "close"


def test_small_responses_keep_the_connection(client: TestClient) -> None:
    assert "connection" not in client.post(LOGIN, json={"username": "x", "password": "y"}).headers


def test_server_closes_the_connection_after_a_413(app: FastAPI) -> None:
    """M8-05 (R2-02): under the real server, a 413 ends the keep-alive connection instead of
    draining the rest of an oversized body; the unsent remainder is never read."""
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(200):
            if server.started:
                break
            time.sleep(0.025)
        assert server.started
        # Only the headers are sent (a declared 100 MiB body that never comes), so the server's
        # close is a clean FIN; the streamed case is checked on the ASGI app above (an RST from
        # unread client bytes would make a socket-level check flaky).
        with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
            sock.sendall(
                (
                    f"POST {LOGIN} HTTP/1.1\r\nHost: localhost\r\n"
                    f"Content-Type: application/json\r\nContent-Length: {100 * 1024 * 1024}\r\n"
                    "\r\n"
                ).encode()
            )
            received = b""
            while True:  # the server must close: recv returns b"" before the timeout
                data = sock.recv(65536)
                if not data:
                    break
                received += data
        status_line, _, rest = received.partition(b"\r\n")
        assert status_line == b"HTTP/1.1 413 Request Entity Too Large", received[:200]
        assert b"\r\nconnection: close\r\n" in rest.lower()
        assert received.count(b"HTTP/1.1") == 1
    finally:
        server.should_exit = True
        thread.join(10)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


def test_small_bodies_still_reach_the_route(client: TestClient) -> None:
    r = client.post(LOGIN, json={"username": "nobody", "password": "x" * 20})
    assert r.status_code == 401


# --------------------------------------------------------------------------- upload seam (M4)


def _upload_app(app: FastAPI, limit: int) -> FastAPI:
    @app.post("/api/v1/test-upload")
    async def upload(request: Request) -> dict[str, int]:
        return {"size": len(await request.body())}

    app.router.routes.insert(0, app.router.routes.pop())  # ahead of the SPA catch-all
    register_upload_route(app, "POST", r"/api/v1/test-upload", limit)
    return app


async def test_registered_upload_route_gets_its_own_limit(app: FastAPI) -> None:
    limit = 3 * 1024 * 1024
    _upload_app(app, limit)
    with TestClient(app, base_url="http://localhost") as c:
        ok = c.post("/api/v1/test-upload", content=b"x" * (2 * 1024 * 1024))
        assert ok.status_code == 200 and ok.json() == {"size": 2 * 1024 * 1024}
        big = c.post("/api/v1/test-upload", content=b"x" * (limit + 1))
        assert big.status_code == 413
        _assert_413(big.json(), "UPLOAD_TOO_LARGE", limit)
    status, body, pulled = await _drive(app, "/api/v1/test-upload", content_type=MULTIPART)
    assert status == 413
    _assert_413(body, "UPLOAD_TOO_LARGE", limit)
    assert pulled <= limit + CHUNK
    # Other routes keep the 1 MiB limit.
    status, body, _ = await _drive(app, LOGIN, content_type=MULTIPART)
    assert status == 413
    _assert_413(body)


def test_body_limits_matching() -> None:
    limits = BodyLimits()
    assert limits.for_request("POST", "/api/v1/images") == (JSON_BODY_LIMIT, "REQUEST_TOO_LARGE")
    limits.allow_upload("post", r"/api/v1/images", 15_000_000)
    assert limits.for_request("POST", "/api/v1/images") == (15_000_000, ErrorCode.UPLOAD_TOO_LARGE)
    assert limits.for_request("PUT", "/api/v1/images")[0] == JSON_BODY_LIMIT
    assert limits.for_request("POST", "/api/v1/images/x")[0] == JSON_BODY_LIMIT  # full match
    with pytest.raises(ValueError):
        limits.allow_upload("POST", "/x", 0)
