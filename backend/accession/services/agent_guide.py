"""The agent guide: authored Markdown served as-is (api-contract §8.22; M2-11).

The text is ``docs/agent-guide.md`` in the repository. Wheel builds ship a copy as
``accession/_docs/agent-guide.md`` (``pyproject.toml`` force-include), so an installed package
and the image serve the same bytes as a source checkout. The body is never templated with catalog
data (security.md T3, T9): it is read once and cached for the life of the process.

The same text is ``GET /api/v1/agent-guide`` and the MCP resource ``accession://agent-guide``.
"""

from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path
from typing import Final

__all__ = ["GUIDE_MEDIA_TYPE", "guide_path", "load_agent_guide"]

GUIDE_MEDIA_TYPE: Final = "text/markdown; charset=utf-8"
_NAME: Final = "agent-guide.md"


def guide_path() -> Path:
    """The guide file: the repository's ``docs/`` copy, else the one packaged in the wheel."""
    package = Path(__file__).resolve().parent.parent
    for candidate in (package.parent.parent / "docs" / _NAME, package / "_docs" / _NAME):
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"{_NAME} is missing from the source tree and the package")


@lru_cache(maxsize=1)
def load_agent_guide() -> tuple[str, str]:
    """``(text, etag)``: the guide and its strong validator.

    ``etag`` is the first 16 hex characters of the SHA-256 of the UTF-8 body, unquoted; the
    HTTP ``ETag`` header is ``f'"{etag}"'``.
    """
    body = guide_path().read_bytes()
    return body.decode("utf-8"), hashlib.sha256(body).hexdigest()[:16]
