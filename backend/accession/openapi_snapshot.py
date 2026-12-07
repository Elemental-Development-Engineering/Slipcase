"""Write or check the OpenAPI snapshot: ``uv run python -m accession.openapi_snapshot [--check]``.

The snapshot ``backend/openapi.json`` is the machine-readable API contract (ADR-0003 §4). It is
generated from the FastAPI app with sorted keys and two-space indentation so diffs are stable.
``--check`` exits 1 (and writes nothing) when the committed file differs from a fresh build.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "openapi.json"


def build_spec() -> dict[str, Any]:
    from accession.config import Settings
    from accession.main import create_app

    with tempfile.TemporaryDirectory() as tmp:
        settings = Settings(data_dir=Path(tmp) / "data", backup_dir=Path(tmp) / "backups")
        app = create_app(settings)
        spec = app.openapi()
        app.state.db.dispose()
    return spec


def render(spec: dict[str, Any]) -> str:
    return json.dumps(spec, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m accession.openapi_snapshot", description=__doc__
    )
    parser.add_argument("--check", action="store_true", help="fail if the snapshot is out of date")
    parser.add_argument(
        "--out", type=Path, default=DEFAULT_PATH, help=f"snapshot path (default {DEFAULT_PATH})"
    )
    args = parser.parse_args(argv)
    text = render(build_spec())
    if args.check:
        current = args.out.read_text(encoding="utf-8") if args.out.exists() else ""
        if current != text:
            print(
                f"{args.out} is out of date; run `uv run python -m accession.openapi_snapshot`.",
                file=sys.stderr,
            )
            return 1
        print(f"{args.out} is up to date.")
        return 0
    args.out.write_text(text, encoding="utf-8")
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
