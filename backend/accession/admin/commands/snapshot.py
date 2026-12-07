"""M1-10 early backup safety: ``snapshot`` and ``restore-snapshot`` (plan §13.4, ADR-0007).

``snapshot --out PATH`` copies the live database with the SQLite online backup API (consistent
under WAL while the app keeps writing), drops session and idempotency rows, and verifies the copy
with ``integrity_check`` / ``foreign_key_check``. ``restore-snapshot PATH`` restores it into a
**stopped or disposable** instance's data directory, refusing to replace an existing database
unless ``--force``, then rebuilds the derived search index when the schema is at head.
Images are not included (full archives, M8, have them). Exit status as for ``restore``: ``75``
while a server or a restore uses the catalog (checked first), ``76`` when it is refused with
nothing changed (an existing database without ``--force``, a snapshot that fails verification,
a catalog lock that cannot be taken).

Unlike an archive, a snapshot (this command's and the pre-migration one) **keeps the agent token
secret hashes**, so rolling back to it is seamless (api-contract §15 B9). The flip side:
``restore-snapshot`` brings the tokens back as they were when the snapshot was taken, so it prints
that time and a reminder to revoke (or rotate) again any token revoked (or rotated) since.
"""

from __future__ import annotations

import argparse
import contextlib
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from accession.admin.cli import CliContext, CliError, refuse_if_unfinished
from accession.admin.output import emit_json
from accession.catalog_lock import CatalogLockError, hold_catalog
from accession.db.engine import create_db_engine
from accession.db.migrations import head_revision
from accession.db.session import Database
from accession.db.snapshot import (
    RestoreResult,
    SnapshotError,
    restore_snapshot,
    snapshot_database,
)
from accession.domain.clock import format_timestamp
from accession.services import search_index
from accession.services.portability.journal import EXIT_RESTORE_REFUSED


def register(subparsers: Any) -> None:
    snap = subparsers.add_parser(
        "snapshot",
        help="write a consistent, verified copy of the catalog database",
        description="Snapshot $DATA_DIR/db/catalog.sqlite3 with the SQLite online backup API. "
        "Safe while the app is running.",
    )
    snap.add_argument("--out", type=Path, required=True, help="snapshot file to create")
    snap.add_argument("--force", action="store_true", help="overwrite --out if it exists")
    snap.add_argument("--json", action="store_true", help="print a JSON summary")
    snap.set_defaults(handler=run_snapshot)

    restore = subparsers.add_parser(
        "restore-snapshot",
        help="restore a snapshot into a stopped or disposable instance",
        description="Restore a snapshot made by `snapshot` to DIR/db/catalog.sqlite3. Stop the "
        "app first (refused, exit 75, while a server or a restore uses the catalog). Refuses "
        "(exit 76, nothing changed) to replace an existing database unless --force.",
    )
    restore.add_argument("path", type=Path, help="snapshot file")
    restore.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="target data directory (default: $DATA_DIR)",
    )
    restore.add_argument("--force", action="store_true", help="replace an existing database")
    restore.add_argument("--json", action="store_true", help="print a JSON summary")
    restore.set_defaults(handler=run_restore)


def run_snapshot(args: argparse.Namespace, ctx: CliContext) -> int:
    try:
        result = snapshot_database(ctx.settings.database_path, args.out, overwrite=args.force)
    except SnapshotError as exc:
        raise CliError(str(exc)) from exc
    summary = {
        "path": str(result.path),
        "size_bytes": result.size_bytes,
        "sha256": result.sha256,
        "schema_revision": result.schema_revision,
        "integrity_check": "ok",
        "counts": result.counts,
    }
    if args.json:
        emit_json(ctx, summary)
    else:
        ctx.print(f"snapshot written: {result.path} ({result.size_bytes} bytes, integrity ok)")
        ctx.print(f"sha256: {result.sha256}")
        ctx.print(
            f"schema: {result.schema_revision}; "
            + ", ".join(f"{k}={v}" for k, v in result.counts.items())
        )
    return 0


def run_restore(args: argparse.Namespace, ctx: CliContext) -> int:
    data_dir: Path = args.data_dir or ctx.settings.data_dir
    with contextlib.ExitStack() as stack:
        try:  # refused (exit 75) while a server or a restore uses it
            stack.enter_context(hold_catalog(data_dir))
        except CatalogLockError as exc:
            raise CliError(str(exc), code=EXIT_RESTORE_REFUSED) from exc
        refuse_if_unfinished(data_dir)  # its own data dir, now that no restore can start
        result, reindexed = _restore_and_reindex(args, data_dir / "db" / "catalog.sqlite3")
    taken_at = snapshot_time(args.path)
    reminder = (
        f"this snapshot was taken at {taken_at} and keeps the agent tokens as they were then "
        "(api-contract §15 B9): a token revoked since then works again, and a token rotated "
        "since then is back to its old secret. Revoke or rotate each again "
        "(`accession-admin tokens list`, Settings > Agents)."
    )
    summary = {
        "path": str(result.path),
        "schema_revision": result.schema_revision,
        "integrity_check": "ok",
        "counts": result.counts,
        "search_index_rebuilt": reindexed,
        "snapshot_taken_at": taken_at,
        "notes": [reminder],
    }
    if args.json:
        emit_json(ctx, summary)
    else:
        ctx.print(f"restored to {result.path} (integrity ok)")
        ctx.print(
            f"schema: {result.schema_revision}; "
            + ", ".join(f"{k}={v}" for k, v in result.counts.items())
        )
        if reindexed is None:
            ctx.print("schema is behind head: start the app (AUTO_MIGRATE) or run `migrate` next")
        else:
            ctx.print(f"search index rebuilt for {reindexed} work(s)")
        ctx.print(f"note: {reminder}")
    return 0


def _restore_and_reindex(
    args: argparse.Namespace, target: Path
) -> tuple[RestoreResult, int | None]:
    try:
        result = restore_snapshot(args.path, target, force=args.force)
    except SnapshotError as exc:  # raised only before anything is replaced
        raise CliError(str(exc), code=EXIT_RESTORE_REFUSED) from exc
    reindexed: int | None = None
    if result.schema_revision == head_revision():
        db = Database(create_db_engine(target))
        try:
            with db.write() as session:
                reindexed = search_index.rebuild(session)
                drift = search_index.find_drift(session)
            if drift:
                raise CliError(f"search index still inconsistent after rebuild: {drift[:5]}")
        finally:
            db.dispose()
    return result, reindexed


_STAMP = re.compile(r"(\d{8}T\d{6}Z)")


def snapshot_time(path: Path) -> str:
    """When the snapshot was taken: the stamp in its name (``pre-migration-<rev>-<stamp>``),
    else the file's modification time (UTC)."""
    match = _STAMP.search(path.name)
    if match is not None:
        moment = datetime.strptime(match[1], "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    else:
        moment = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
    return format_timestamp(moment)
