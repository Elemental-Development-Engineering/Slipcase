"""Operator commands for catalog backups, exports and offline restore."""

from __future__ import annotations

import argparse
import os
import secrets
import sqlite3
from pathlib import Path
from typing import Any

from slipcase.admin.cli import CliContext, CliError
from slipcase.admin.output import emit_json, one_line
from slipcase.catalog_lock import EXIT_CATALOG_IN_USE, CatalogInUse, CatalogLockError
from slipcase.db.engine import create_db_engine, make_private_dirs
from slipcase.db.migrations import schema_status
from slipcase.db.session import Database
from slipcase.domain.clock import utc_now
from slipcase.services.app_settings import stored_allowed_hosts
from slipcase.services.portability import export
from slipcase.services.portability.archive import (
    ArchiveError,
    create_backup,
    file_sha256,
    find_kept,
    kept_name,
    list_kept,
    mark_kept,
    plan_backup,
    read_instance_id,
    verify_archive,
)
from slipcase.services.portability.backups import DISK_FULL_ERROR, record_cli_backup
from slipcase.services.portability.gate import GateTimeout, MaintenanceGate
from slipcase.services.portability.journal import EXIT_RESTORE_REFUSED, read_record, valid_op
from slipcase.services.portability.restore import AlreadyCompleted, RestoreError, restore_archive
from slipcase.storage import is_disk_full

CLI_LABEL = "system:admin-cli"


def register(subparsers: Any) -> None:
    exp = subparsers.add_parser(
        "export",
        help="write the complete catalog export (JSON or CSV zip)",
        description="Export every catalog table (no password hashes, token secrets or "
        "sessions) from one consistent snapshot. Safe while the app is running.",
    )
    exp.add_argument("--format", choices=("json", "csv"), default="json")
    exp.add_argument("--out", type=Path, required=True, help="file to create")
    exp.add_argument("--force", action="store_true", help="overwrite --out if it exists")
    exp.set_defaults(handler=run_export)

    backup = subparsers.add_parser(
        "backup",
        help="write a full backup archive (database, images, manifest, export) now",
        description="Write one verified backup archive to $BACKUP_DIR (or $DATA_DIR/backups) "
        "and prune old ones to BACKUP_RETENTION. Safe while the app is running: writes pause "
        "for the few moments the snapshot takes.",
    )
    backup.add_argument(
        "--dry-run", action="store_true", help="report what would be done; write nothing"
    )
    backup.add_argument("--json", action="store_true", help="print a JSON summary")
    backup.add_argument(
        "--keep",
        metavar="KIND",
        default=None,
        help="write a kept archive (named ...-kept-KIND.zip, KIND like pre-update): retention "
        "never prunes it, it stays until you delete it, and writing it prunes nothing",
    )
    backup.add_argument(
        "--mark-kept",
        metavar="ARCHIVE",
        type=Path,
        default=None,
        help="keep an existing archive of this instance instead of writing one (renames it to "
        "its kept name; needs --keep KIND). A name is looked for in the backup directory",
    )
    backup.add_argument(
        "--list-kept", action="store_true", help="list the kept archives; write nothing"
    )
    backup.add_argument(
        "--op",
        metavar="TOKEN",
        default=None,
        help="with --keep KIND: tie the kept archive to this operation; if one of KIND was "
        "already made for TOKEN, it is returned (existing: true) and none is written",
    )
    backup.set_defaults(handler=run_backup)

    restore = subparsers.add_parser(
        "restore",
        help="verify a backup archive and restore it into a stopped or clean instance",
        description="Verify ARCHIVE completely, then restore its database and images into "
        "DIR (default $DATA_DIR), rebuild the search index and check every image. Stop the "
        "app first. Refuses to replace an existing catalog unless --force.",
    )
    restore.add_argument(
        "archive", type=Path, nargs="?", default=None, help="slipcase-backup-….zip"
    )
    restore.add_argument(
        "--data-dir", type=Path, default=None, help="target data directory (default: $DATA_DIR)"
    )
    restore.add_argument("--force", action="store_true", help="replace an existing catalog")
    restore.add_argument(
        "--no-migrate",
        action="store_true",
        help="keep the archive's schema revision (to run it with the version that made it)",
    )
    restore.add_argument(
        "--verify-only", action="store_true", help="only verify the archive; change nothing"
    )
    restore.add_argument(
        "--expect-sha256",
        metavar="HEX",
        default=None,
        help="refuse unless the whole archive file has this SHA-256 (the one `backup` printed, "
        "recorded off-host): detects a replaced or tampered archive, which the checksums inside "
        "the archive cannot",
    )
    restore.add_argument(
        "--json",
        action="store_true",
        help="print one JSON object on stdout (human text goes to stderr)",
    )
    restore.add_argument(
        "--op",
        metavar="TOKEN",
        default=None,
        help="the caller's token for this restore (letters, digits, . _ : -), recorded in the "
        "restore record: the same TOKEN and ARCHIVE again after it completed does nothing and "
        "exits 0",
    )
    restore.add_argument(
        "--status",
        action="store_true",
        help="print the restore record (none, completed or unreadable); takes no lock and needs "
        "no database",
    )
    restore.set_defaults(handler=run_restore)


def _counts_line(counts: dict[str, int]) -> str:
    keys = ("works", "releases", "holdings", "activity_sessions", "images", "users", "people")
    return ", ".join(f"{k}={counts[k]}" for k in keys if k in counts)


def run_export(args: argparse.Namespace, ctx: CliContext) -> int:
    out: Path = args.out.resolve()
    if out.exists() and not args.force:
        raise CliError(f"{out} already exists (pass --force to overwrite)")
    if not ctx.settings.database_path.is_file():
        raise CliError(f"database {ctx.settings.database_path} does not exist")
    make_private_dirs(out.parent)
    tmp = out.with_name(f".{out.name}.partial-{secrets.token_hex(4)}")
    conn = export.open_export_connection(ctx.settings.database_path)
    try:
        meta = export.ExportMeta(exported_by=CLI_LABEL)
        counts = export.count_rows(conn)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            if args.format == "json":
                for chunk in export.iter_json(conn, meta):
                    handle.write(chunk.encode("utf-8"))
            else:
                for data in export.iter_csv_zip(conn, meta):
                    handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    finally:
        conn.close()
    ctx.print(f"export written: {out} ({args.format})")
    ctx.print(_counts_line(counts))
    return 0


def _instance_or_none(settings: Any) -> str | None:
    try:
        return read_instance_id(settings.data_dir)
    except (ArchiveError, OSError):
        return None


def run_list_kept(args: argparse.Namespace, ctx: CliContext) -> int:
    destination = ctx.settings.backup_destination()
    kept = list_kept(destination, instance=_instance_or_none(ctx.settings))
    if args.json:
        view = {"destination": str(destination), "kept": [k.view() for k in kept]}
        emit_json(ctx, view)
    else:
        ctx.print(f"kept archives in {destination}: {len(kept)}")
        for k in kept:
            whose = "" if k.ours else " (another instance's)"
            ctx.print(f"{k.name}  {k.kind}  {k.created_at}  {k.size_bytes} bytes{whose}")
    return 0


def run_mark_kept(args: argparse.Namespace, ctx: CliContext) -> int:
    given: Path = args.mark_kept
    settings = ctx.settings
    # A bare name is looked for in the backup directory; a path (with folders, relative to the
    # working directory, or absolute) must point into it.
    named_only = not given.is_absolute() and len(given.parts) == 1
    destination = settings.backup_destination() if named_only else given.parent
    # Only an archive in the backup directory ($BACKUP_DIR, or its fallback in $DATA_DIR).
    allowed = {settings.backup_dir, settings.data_dir / "backups", settings.backup_destination()}
    try:
        resolved = destination.resolve()
        inside = any(resolved == d.resolve() for d in allowed)
    except OSError:
        inside = False
    if not inside:
        raise CliError(
            f"not kept: {given} is not in the backup directory ({settings.backup_destination()})"
        )
    try:
        # The instance id must be readable: an unreadable one never turns the check off.
        instance = read_instance_id(settings.data_dir)
        info = mark_kept(destination, given.name, args.keep, instance=instance)
    except (ArchiveError, OSError) as exc:
        raise CliError(f"not kept: {exc}") from exc
    view = {
        "name": info.name,
        "previous_name": given.name,
        "destination": str(resolved),
        "kept": info.kind,
        "created_at": info.created_at,
        "size_bytes": info.size_bytes,
    }
    if args.json:
        emit_json(ctx, view)
    else:
        ctx.print(f"kept: {resolved / info.name} ({info.size_bytes} bytes, {info.kind})")
    return 0


def _existing_kept(ctx: CliContext, kind: str, op: str) -> dict[str, Any] | None:
    """The kept archive of KIND already made for ``op``, verified, as ``backup --json`` shows a
    new one (with ``existing: true``); ``None`` if there is none."""
    destination = ctx.settings.backup_destination()
    try:
        # Strictly: with an unreadable id no kept archive can be told to be this instance's,
        # and another instance's must never be handed back as this one's safety copy.
        instance = read_instance_id(ctx.settings.data_dir)
    except (ArchiveError, OSError) as exc:
        raise CliError(f"no kept backup was made: {exc}") from exc
    info = find_kept(destination, kind, op, instance=instance)
    if info is None:
        return None
    try:
        manifest = verify_archive(info.path)
        sha256 = file_sha256(info.path)
    except (ArchiveError, OSError) as exc:
        raise CliError(
            f"the kept archive {info.path} made for --op {op} does not check out ({exc}); move "
            "it away, or use another --op"
        ) from exc
    images = manifest.get("images", {})
    return {
        "archive_id": manifest.get("archive_id"),
        "name": info.name,
        "destination": str(info.path.parent),
        "created_at": manifest.get("created_at"),
        "size_bytes": info.size_bytes,
        "sha256": sha256,
        "schema_revision": manifest.get("schema_revision"),
        "counts": manifest.get("counts", {}),
        "image_files": images.get("files") if isinstance(images, dict) else None,
        "problems": manifest.get("problems", []),
        "pruned": [],
        "warnings": [],
        "kept": kind,
        "op": op,
        "existing": True,
    }


def run_backup(args: argparse.Namespace, ctx: CliContext) -> int:
    settings = ctx.settings
    if args.list_kept:
        if args.keep is not None or args.mark_kept is not None or args.dry_run or args.op:
            raise CliError("--list-kept takes no --keep, --mark-kept, --op or --dry-run")
        return run_list_kept(args, ctx)
    if args.op is not None:
        if args.keep is None or args.mark_kept is not None:
            raise CliError("--op TOKEN is only for a new kept backup (--keep KIND --op TOKEN)")
        if not valid_op(args.op):
            raise CliError(
                f"--op {args.op!r}: use 1-128 letters, digits and . _ : - (starting with a "
                "letter or digit)"
            )
    if args.mark_kept is not None:
        if args.keep is None:
            raise CliError("--mark-kept needs --keep KIND (like pre-update)")
        if args.dry_run:
            raise CliError("--mark-kept takes no --dry-run")
        return run_mark_kept(args, ctx)
    if args.keep is not None:
        try:
            kept_name("slipcase-backup.zip", args.keep)
        except ArchiveError as exc:
            raise CliError(str(exc)) from exc
    if not settings.database_path.is_file():
        raise CliError(f"database {settings.database_path} does not exist")
    if args.dry_run:
        plan = plan_backup(
            settings, retention=settings.backup_retention, keep=args.keep is not None
        )
        view = plan.view()
        if args.json:
            emit_json(ctx, {"dry_run": True, **view, "warnings": list(plan.warnings)})
        else:
            ctx.print(f"dry run: would write to {plan.destination}")
            ctx.print(
                f"about {plan.estimated_bytes} bytes before compression "
                f"({plan.image_files} image files); {_counts_line(plan.counts)}"
            )
            ctx.print(f"would prune: {', '.join(plan.would_prune) or 'nothing'}")
            for warning in plan.warnings:
                ctx.print(f"warning: {warning}")
        return 0
    if args.keep is not None and args.op is not None:
        existing = _existing_kept(ctx, args.keep, args.op)
        if existing is not None:
            if args.json:
                emit_json(ctx, existing)
            else:
                path = Path(existing["destination"]) / existing["name"]
                ctx.print(f"already kept for --op {args.op}: {path} (verified; none written)")
                ctx.print(f"sha256: {existing['sha256']}")
            return 0
    started = utc_now()
    status = schema_status(ctx.database.engine)
    try:
        result = create_backup(
            settings,
            gate=MaintenanceGate(settings.data_dir),
            retention=settings.backup_retention,
            trigger="cli",
            created_by=CLI_LABEL,
            keep=args.keep,
            op=args.op,
        )
    except (ArchiveError, GateTimeout, OSError, sqlite3.Error) as exc:
        full = is_disk_full(exc)
        message = DISK_FULL_ERROR if full else f"backup failed: {exc}"
        if status.at_head:
            record_cli_backup(
                ctx.database,
                started_at=started,
                result=None,
                error=message,
                error_code="disk_full" if full else "error",
            )
        raise CliError(message) from exc
    view = result.view()
    if status.at_head:  # the jobs table exists and matches; an old schema keeps no record
        record_cli_backup(ctx.database, started_at=started, result=view, error=None)
    if args.json:
        shown = (
            {**view, "kept": args.keep, "op": args.op, "existing": False}
            if args.keep is not None
            else view
        )
        emit_json(ctx, shown)
    else:
        ctx.print(f"backup written: {result.path} ({result.size_bytes} bytes, verified)")
        if args.keep is not None:
            ctx.print(
                f"kept: {args.keep} (retention never prunes it; it stays until you delete it)"
                + (f"; for --op {args.op}" if args.op else "")
            )
        ctx.print(f"sha256: {result.sha256}")
        ctx.print(f"schema: {result.schema_revision}; {_counts_line(result.counts)}")
        ctx.print(f"images: {result.image_files} files; writes paused {result.gate_seconds:.2f}s")
        for warning in result.warnings:
            ctx.print(f"warning: {warning}")
        for problem in result.problems:
            ctx.print(f"warning: image {problem['storage_key']}: {problem['problem']}")
        if result.pruned:
            ctx.print(f"pruned: {', '.join(result.pruned)}")
        if result.shares_data_disk:
            ctx.print(
                "warning: the backup is on the same disk as the live data; copy it off this host"
            )
    return 0


# --------------------------------------------------------------------------- restore


def run_restore(args: argparse.Namespace, ctx: CliContext) -> int:
    data_dir: Path = args.data_dir or ctx.settings.data_dir
    try:
        if args.status:
            if any(
                (
                    args.archive,
                    args.force,
                    args.no_migrate,
                    args.verify_only,
                    args.expect_sha256,
                    args.op,
                )
            ):
                raise RestoreError(
                    "--status takes no archive or restore options", code="bad_argument"
                )
            record = read_record(data_dir)
            if args.json:
                emit_json(ctx, {**record.metadata, "state": record.state})
            else:
                ctx.print(f"restore record: {record.state}")
                for key, value in record.metadata.items():
                    if key != "state":
                        ctx.print(f"{key}: {value}")
            return 0
        if args.archive is None:
            raise RestoreError("restore needs ARCHIVE (or --status)", code="bad_argument")
        report = restore_archive(
            args.archive,
            data_dir,
            force=args.force,
            migrate=not args.no_migrate,
            verify_only=args.verify_only,
            expect_sha256=args.expect_sha256,
            op=args.op,
        )
    except AlreadyCompleted as done:
        if args.json:
            emit_json(
                ctx,
                {
                    **done.record.metadata,
                    "result": "completed",
                    "already_completed": True,
                    "touched": False,
                },
            )
        else:
            ctx.print(f"already restored {args.archive}")
        return 0
    except (RestoreError, CatalogInUse, CatalogLockError) as exc:
        touched = isinstance(exc, RestoreError) and exc.touched
        code = (
            exc.code
            if isinstance(exc, RestoreError)
            else "catalog_in_use"
            if isinstance(exc, CatalogInUse)
            else "cannot_prepare"
        )
        print(f"error: {one_line(exc)}", file=ctx.err)
        if args.json:
            emit_json(
                ctx,
                {
                    "result": "incomplete" if touched else "refused",
                    "touched": touched,
                    "code": code,
                    "reason": str(exc),
                    "verified": False,
                    "op": args.op,
                },
            )
        if isinstance(exc, CatalogInUse):
            return EXIT_CATALOG_IN_USE
        return 77 if touched else EXIT_RESTORE_REFUSED
    if args.json:
        emit_json(
            ctx,
            {
                **report.view(),
                "result": "verified" if args.verify_only else "completed",
                "verified": True,
                "touched": not args.verify_only,
                "already_completed": False,
                "schema_known": True,
            },
        )
    else:
        ctx.print(f"{'verified' if args.verify_only else 'restored'} {args.archive}")
        ctx.print(
            f"sha256: {report.archive_sha256}"
            + (" (matches --expect-sha256)" if report.sha256_expected else "")
        )
        ctx.print(_counts_line(report.counts))
        for warning in report.warnings:
            ctx.print(f"warning: {one_line(warning)}")
        if not args.verify_only:
            for note in report.notes:
                ctx.print(f"note: {one_line(note)}")
            ctx.print(one_line(_other_addresses_note(ctx, data_dir)))
    return 0


def _other_addresses_note(ctx: CliContext, data_dir: Path) -> str:
    """One line after a restore: the stored other addresses came from the backup, so on another
    host they name the old one (its tailnet name, say), and this host's names must be added."""
    path = ctx.settings.model_copy(update={"data_dir": data_dir}).database_path
    db = Database(create_db_engine(path))
    try:
        with db.read() as session:
            listed = ", ".join(stored_allowed_hosts(session)) or "none"
    except Exception:  # the restore succeeded; an unreadable list must not turn it into a failure
        listed = "see slipcase-admin hosts list"
    finally:
        db.dispose()
    return (
        f"note: other addresses from the backup: {listed}. On a new host, add this host's "
        "names (a Tailscale name, for example) with: slipcase-admin hosts add NAME"
    )
