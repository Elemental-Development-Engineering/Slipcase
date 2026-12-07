"""``slipcase-admin migrate``: upgrade the schema to head after a pre-migration snapshot (D12).

Holds the catalog lock (:mod:`slipcase.catalog_lock`) while it runs: it refuses (exit ``75``)
while a server or a restore uses the catalog, so stop the app first.
"""

from __future__ import annotations

import argparse
from typing import Any

from slipcase.admin.cli import CliContext, CliError
from slipcase.catalog_layout import bootstrap_catalog
from slipcase.catalog_lock import hold_catalog
from slipcase.db.migrations import upgrade_to_head
from slipcase.db.snapshot import SnapshotError


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser(
        "migrate",
        help="apply database migrations (takes a pre-migration snapshot first)",
        description="Upgrade $DATA_DIR/current/db/catalog.sqlite3 to the current schema. When the "
        "database already has data and is behind, a verified snapshot is written to "
        "$BACKUP_DIR (or $DATA_DIR/backups) first. Stop the app first: refused (exit 75) while "
        "a server or a restore uses the catalog.",
    )
    parser.set_defaults(handler=run)


def run(args: argparse.Namespace, ctx: CliContext) -> int:
    settings = ctx.settings
    try:
        with hold_catalog(settings.data_dir):
            bootstrap_catalog(settings.data_dir)
            result = upgrade_to_head(
                ctx.database.engine,
                db_path=settings.database_path,
                snapshot_dir=settings.backup_destination(),
            )
    except SnapshotError as exc:
        raise CliError(f"pre-migration snapshot failed, nothing migrated: {exc}") from exc
    if result.snapshot is not None:
        ctx.print(f"snapshot: {result.snapshot.path}")
    if result.changed:
        ctx.print(f"migrated: {result.from_revision or '(empty)'} -> {result.to_revision}")
    else:
        ctx.print(f"already at head: {result.to_revision}")
    return 0
