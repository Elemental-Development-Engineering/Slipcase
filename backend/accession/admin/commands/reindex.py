"""``accession-admin reindex``: rebuild ``search_index`` from canonical rows (D10)."""

from __future__ import annotations

import argparse
from typing import Any

from accession.admin.cli import CliContext, CliError
from accession.errors import AppError
from accession.services import search_index


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser("reindex", help="rebuild the search index from catalog rows")
    parser.set_defaults(handler=run)


def run(args: argparse.Namespace, ctx: CliContext) -> int:
    readiness = ctx.pipeline().readiness
    try:
        if readiness is not None:
            readiness.require_schema()
    except AppError as exc:
        raise CliError("the schema is not at head; run `accession-admin migrate` first") from exc
    with ctx.database.write() as session:
        count = search_index.rebuild(session)
    ctx.print(f"reindexed {count} work(s)")
    return 0
