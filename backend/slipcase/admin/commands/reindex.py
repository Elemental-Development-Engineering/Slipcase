"""``slipcase-admin reindex``: rebuild ``search_index`` from canonical rows (D10)."""

from __future__ import annotations

import argparse
from typing import Any

from slipcase.admin.cli import CliContext, CliError
from slipcase.errors import AppError
from slipcase.services import search_index


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser("reindex", help="rebuild the search index from catalog rows")
    parser.set_defaults(handler=run)


def run(args: argparse.Namespace, ctx: CliContext) -> int:
    readiness = ctx.pipeline().readiness
    try:
        if readiness is not None:
            readiness.require_schema()
    except AppError as exc:
        raise CliError("the schema is not at head; run `slipcase-admin migrate` first") from exc
    with ctx.database.write() as session:
        count = search_index.rebuild(session)
    ctx.print(f"reindexed {count} work(s)")
    return 0
