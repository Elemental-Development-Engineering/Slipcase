"""Compiled SPA serving with deep-link fallback (plan §3.1, M1-02).

Packaging copies ``frontend/dist`` into ``accession/web/`` (git-ignored). ``GET``/``HEAD`` of a
non-API path serves the matching file, or ``index.html`` for client-side routes. Paths under
``/api``, ``/mcp``, ``/readyz``, ``/healthz``, ``/livez``, ``/openapi.json`` and missing files
with an extension (e.g. a stale ``/assets/x.js``) get a JSON ``404`` instead of the HTML shell.
Without a build, a minimal "frontend not built" page is served.
Nothing is loaded from a CDN, and inline styles are avoided so the strict CSP holds.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, FastAPI
from fastapi import Path as PathParam
from fastapi.responses import FileResponse, HTMLResponse, Response

from accession.errors import AppError, ErrorCode

__all__ = ["DEFAULT_WEB_DIR", "NOT_BUILT_HTML", "install_spa"]

DEFAULT_WEB_DIR = Path(__file__).resolve().parent.parent / "web"
#: Backend-owned first path segments: probes, the API, MCP and the OpenAPI document. Anything under
#: them that no route answered is a JSON 404, never the HTML shell (a `HEAD /readyz` that fell
#: through to the shell once passed `curl -fsSI` while the app was not ready).
RESERVED_PREFIXES = ("api", "mcp", "readyz", "healthz", "livez", "openapi.json")

NOT_BUILT_HTML = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="accession-frontend" content="missing"><title>Accession</title></head>
<body>
<h1>Accession is running</h1>
<p>The web interface has not been built into this server. Build it with
<code>pnpm --dir frontend build</code> and copy <code>frontend/dist</code> to
<code>backend/accession/web/</code>, or use the published container image.</p>
<p>The API is available under <code>/api/v1</code>.</p>
</body>
</html>
"""

#: Third-party attribution logos (``frontend/public/attribution/``) are unmodified vendor SVGs, and
#: some style their fill with an internal ``<style>``. Opened directly, the page CSP
#: (``style-src 'self'``) would drop that style, so these files, and only these, carry their own
#: policy: no loads of any kind and inline style only. The page CSP is not loosened; as an
#: ``<img>`` the file renders in the browser's isolated image context under the page's ``img-src``.
SVG_CSP = "default-src 'none'; style-src 'unsafe-inline'"
ATTRIBUTION_DIR = "attribution"

IMMUTABLE = "public, max-age=31536000, immutable"
NO_CACHE = "no-cache"


def _not_found() -> AppError:
    return AppError(404, ErrorCode.NOT_FOUND, "Not found.")


def install_spa(app: FastAPI, web_dir: Path | None = None) -> None:
    root = (web_dir or DEFAULT_WEB_DIR).resolve()
    router = APIRouter()

    @router.api_route("/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    def spa(path: Annotated[str, PathParam()]) -> Response:
        first = path.split("/", 1)[0]
        if first in RESERVED_PREFIXES:
            raise _not_found()
        index = root / "index.html"
        if not index.is_file():
            if path and "." in path.rsplit("/", 1)[-1]:
                raise _not_found()
            return HTMLResponse(NOT_BUILT_HTML, headers={"Cache-Control": NO_CACHE})
        if path:
            parts = path.split("/")
            if any(p.startswith(".") or p == "" for p in parts):
                raise _not_found()
            candidate = (root / path).resolve()
            if candidate.is_relative_to(root) and candidate.is_file():
                cache = IMMUTABLE if parts[0] == "assets" else NO_CACHE
                headers = {"Cache-Control": cache}
                if parts[0] == ATTRIBUTION_DIR and candidate.suffix == ".svg":
                    headers["Content-Security-Policy"] = SVG_CSP
                return FileResponse(candidate, headers=headers)
            if "." in parts[-1]:
                raise _not_found()
        return FileResponse(index, media_type="text/html", headers={"Cache-Control": NO_CACHE})

    app.include_router(router)
