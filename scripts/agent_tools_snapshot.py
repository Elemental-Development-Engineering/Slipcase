"""Write or check ``docs/agent-tools.json``: the MCP ``tools/list`` of the live server.

Run from ``backend/`` so the project environment is used::

    uv run python ../scripts/agent_tools_snapshot.py [--check] [--out PATH]

The file holds, for each of the fifteen tools in server order, its name, description,
inputSchema, outputSchema (where present) and annotations: exactly what an MCP client receives.
It is the exact-schema reference for agents (docs/agent-guide.md). ``--check`` exits 1, writing
nothing, when the committed file differs from a fresh build (like the OpenAPI snapshot).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "docs" / "agent-tools.json"


def build_tools() -> list[dict[str, Any]]:
    from accession.config import Settings
    from accession.main import create_app
    from accession.mcp.server import build_server

    with tempfile.TemporaryDirectory() as tmp:
        app = create_app(Settings(data_dir=Path(tmp) / "data", backup_dir=Path(tmp) / "backups"))
        try:
            tools = asyncio.run(build_server(app).list_tools())
        finally:
            app.state.db.dispose()
    keep = ("name", "description", "inputSchema", "outputSchema", "annotations")
    out: list[dict[str, Any]] = []
    for tool in tools:
        full = tool.model_dump(by_alias=True, exclude_none=True, mode="json")
        out.append({key: full[key] for key in keep if key in full})
    return out


def render(tools: list[dict[str, Any]]) -> str:
    return json.dumps({"tools": tools}, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if the file is out of date")
    parser.add_argument("--out", type=Path, default=DEFAULT_PATH)
    args = parser.parse_args(argv)
    text = render(build_tools())
    if args.check:
        current = args.out.read_text(encoding="utf-8") if args.out.exists() else ""
        if current != text:
            print(f"{args.out} is out of date; run `make agent-tools`.", file=sys.stderr)
            return 1
        print(f"{args.out} is up to date.")
        return 0
    args.out.write_text(text, encoding="utf-8")
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
