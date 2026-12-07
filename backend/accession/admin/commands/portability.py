"""``export``, ``backup`` and ``restore`` (M8-01…M8-03; plan §13.4, deployment.md §6).

* ``export --format json|csv --out PATH`` — the complete export (api-contract §15.2), written
  atomically with mode 0600. Safe while the app runs (one read snapshot).
* ``backup [--dry-run]`` — one full archive into ``$BACKUP_DIR`` (or ``$DATA_DIR/backups``) now,
  then retention pruning. Safe while the app runs: it takes the same maintenance gate as the
  server's backup job, so the app's writes pause (``503`` + ``Retry-After``) for the snapshot.
  The run is recorded as a ``BACKUP_CREATE`` job so Settings shows it. ``--keep KIND`` writes a
  kept archive (``…-kept-KIND.zip``) that retention never prunes, and prunes nothing;
  ``--mark-kept ARCHIVE --keep KIND`` keeps an existing archive of this instance instead (a
  rename); ``--list-kept`` lists the kept archives. Neither of the last two needs the database.
* ``restore ARCHIVE [--data-dir DIR] [--force] [--no-migrate] [--verify-only] [--op TOKEN]
  [--json]`` — verify the archive, then restore it into a **stopped** or clean instance (refused
  while an app process uses the data directory, and over an existing catalog without
  ``--force``). Exit status 0 completed, 75 catalog in use, 76 refused with nothing changed, 77
  started and did not finish (:func:`run_restore`). ``--verify-only`` also says when the
  archive's schema is unknown to this version (written by a newer one). ``restore --status``
  prints the restore journal (:mod:`accession.services.portability.journal`). ``backup`` refuses
  (76) while that journal says a restore is unfinished; ``backup --keep KIND --op TOKEN`` makes at
  most one kept archive per KIND and TOKEN.
"""

from __future__ import annotations

import argparse
import os
import re
import secrets
import sqlite3
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from accession import __version__
from accession.admin.cli import CliContext, CliError
from accession.admin.output import emit_json, one_line
from accession.catalog_lock import EXIT_CATALOG_IN_USE, CatalogInUse
from accession.db.engine import create_db_engine, make_private_dirs
from accession.db.migrations import head_revision, schema_status
from accession.db.session import Database
from accession.domain.clock import utc_now
from accession.services.app_settings import stored_allowed_hosts
from accession.services.portability import export
from accession.services.portability.archive import (
    ArchiveError,
    create_backup,
    file_sha256,
    find_kept,
    kept_name,
    list_kept,
    mark_kept,
    plan_backup,
    read_instance_id,
    read_manifest,
    verify_archive,
)
from accession.services.portability.backups import DISK_FULL_ERROR, record_cli_backup
from accession.services.portability.gate import GateTimeout, MaintenanceGate
from accession.services.portability.journal import (
    EXIT_RESTORE_INCOMPLETE,
    EXIT_RESTORE_REFUSED,
    journal_path,
    read_journal,
    unfinished_message,
    valid_op,
)
from accession.services.portability.restore import (
    KeptAside,
    RestoreCancelled,
    RestoreError,
    check_archive,
    defer_signals,
    kept_aside_view,
    kept_asides,
    op_mismatch_message,
    restore_archive,
    schema_known,
    signal_guard,
)
from accession.storage import is_disk_full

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
    # Runs while a restore is unfinished: it refuses by itself (code restore_unfinished), and
    # --list-kept reads no catalog.
    backup.set_defaults(handler=run_backup, unfinished_restore_ok=True)

    restore = subparsers.add_parser(
        "restore",
        help="verify a backup archive and restore it into a stopped or clean instance",
        description="Verify ARCHIVE completely, then restore its database and images into "
        "DIR (default $DATA_DIR), rebuild the search index and check every image. Stop the "
        "app first. Refuses to replace an existing catalog unless --force.",
    )
    restore.add_argument(
        "archive", type=Path, nargs="?", default=None, help="accession-backup-….zip"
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
        "restore journal: the same TOKEN and ARCHIVE again after it completed does nothing and "
        "exits 0; after it was cut off, it continues it",
    )
    restore.add_argument(
        "--status",
        action="store_true",
        help="print the restore journal (none, started or completed); takes no lock and needs "
        "no database",
    )
    # The way out of an unfinished restore; its signals are handled from the start (cli.main).
    restore.set_defaults(handler=run_restore, unfinished_restore_ok=True, cancellable=True)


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


def _refuse_while_unfinished(ctx: CliContext) -> None:
    """``backup`` (any form that writes) refuses while a restore is unfinished: the catalog may
    be half replaced, and a backup of it would look like a good one."""
    state = read_journal(ctx.settings.data_dir)
    if state.state == "started":
        raise CliError(
            "no backup was made: " + unfinished_message(ctx.settings.data_dir, state),
            code=EXIT_RESTORE_REFUSED,
            refusal="restore_unfinished",
        )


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
    _refuse_while_unfinished(ctx)
    if args.mark_kept is not None:
        if args.keep is None:
            raise CliError("--mark-kept needs --keep KIND (like pre-update)")
        if args.dry_run:
            raise CliError("--mark-kept takes no --dry-run")
        return run_mark_kept(args, ctx)
    if args.keep is not None:
        try:
            kept_name("accession-backup.zip", args.keep)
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
        message = DISK_FULL_ERROR if is_disk_full(exc) else f"backup failed: {exc}"
        if status.at_head:
            record_cli_backup(ctx.database, started_at=started, result=None, error=message)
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


class _Refused(Exception):
    """A restore that ends before anything is changed: its code, message and exit status."""

    def __init__(self, code: str, reason: str, status: int = EXIT_RESTORE_REFUSED) -> None:
        super().__init__(reason)
        self.code = code
        self.reason = reason
        self.status = status


def _archive_facts(archive: Path | None) -> dict[str, Any]:
    """What the archive's manifest says about its schema and version (best effort: the facts a
    refusal can still give; ``None`` when the manifest cannot be read)."""
    facts: dict[str, Any] = {
        "archive_id": None,
        "archive_created_at": None,
        "archive_app_version": None,
        "archive_schema_revision": None,
        "schema_known": None,
    }
    if archive is None:
        return facts
    try:
        manifest = read_manifest(archive)
    except (ArchiveError, OSError):
        return facts
    facts["archive_id"] = manifest.get("archive_id")
    facts["archive_created_at"] = manifest.get("created_at")
    facts["archive_app_version"] = manifest.get("app_version")
    revision = manifest.get("schema_revision")
    facts["archive_schema_revision"] = revision
    facts["schema_known"] = schema_known(revision)
    return facts


def _result(args: argparse.Namespace, data_dir: Path, result: str, **fields: Any) -> dict[str, Any]:
    """The one JSON object ``restore --json`` prints (see :func:`run_restore`)."""
    view: dict[str, Any] = {
        "result": result,
        "touched": False,
        "already_completed": False,
        "archive": str(args.archive) if args.archive is not None else None,
        "op": args.op,
        "code": None,
        "reason": None,
        "warnings": [],
        "data_dir": str(data_dir),
        "journal": str(journal_path(data_dir)),
        "app_version": __version__,
        "head_revision": head_revision(),
    }
    view.update(fields)
    return view


def _same_archive(recorded: str | None, recorded_sha256: str | None, archive: Path) -> bool:
    """Whether ``archive`` is the one the journal recorded: by content (its SHA-256) when the
    journal has one and the file can be read (the same archive at another path is the same;
    other content at the same path is not); otherwise by path."""
    if recorded_sha256 is not None:
        try:
            return file_sha256(archive) == recorded_sha256
        except OSError:
            pass  # gone or unreadable: the path is all there is to compare
    if recorded is None:
        return False
    if recorded == str(archive):
        return True
    try:
        return Path(recorded).resolve() == archive.resolve()
    except OSError:
        return False


def _restore_args(args: argparse.Namespace) -> str | None:
    """Check the arguments about the archive; the normalised --expect-sha256. :class:`_Refused`
    (``bad_argument``) otherwise."""
    if args.archive is None:
        raise _Refused("bad_argument", "restore needs ARCHIVE (or --status)")
    expect: str | None = None
    if args.expect_sha256 is not None:
        expect = args.expect_sha256.strip().lower()
        if re.fullmatch(r"[0-9a-f]{64}", expect) is None:
            raise _Refused(
                "bad_argument",
                f"--expect-sha256 {args.expect_sha256!r}: expected 64 hexadecimal characters "
                "(a SHA-256); nothing was changed",
            )
    if args.op is not None and not valid_op(args.op):
        raise _Refused(
            "bad_argument",
            f"--op {args.op!r}: use 1-128 letters, digits and . _ : - (starting with a letter or "
            "digit); nothing was changed",
        )
    return expect


def _human_err(ctx: CliContext, args: argparse.Namespace) -> Any:
    """Where human text goes: stdout, or stderr when --json keeps stdout for the JSON."""
    return ctx.err if args.json else ctx.out


def run_restore(args: argparse.Namespace, ctx: CliContext) -> int:
    """``restore``: exit 0 completed (archive-declared problems are warnings), 75 catalog in
    use, 76 refused with nothing changed, 77 started changing the catalog and did not finish;
    any other status means "unknown: ask ``restore --status``". ``--json`` prints exactly one
    object on stdout (human text goes to stderr)."""
    data_dir: Path = args.data_dir or ctx.settings.data_dir
    if args.status:
        return _restore_status(args, ctx, data_dir)
    # SIGINT, SIGTERM and SIGHUP: a refusal (76, "cancelled") until the restore's journal says
    # "started", then deferred to the end of the command (it completes: 0). Never 77.
    with signal_guard():
        try:
            try:
                expect = _restore_args(args)
                if args.verify_only:
                    return _verify_only(args, ctx, data_dir, expect)
                return _restore(args, ctx, data_dir, expect)
            except RestoreCancelled as exc:
                raise _Refused("cancelled", str(exc)) from exc
        except _Refused as refused:
            defer_signals()  # the answer is written whole
            return _refused(args, ctx, data_dir, refused)


def _refused(args: argparse.Namespace, ctx: CliContext, data_dir: Path, refused: _Refused) -> int:
    print(f"error: {one_line(refused.reason)}", file=ctx.err)
    if args.json:
        view = _result(
            args,
            data_dir,
            "refused",
            code=refused.code,
            reason=refused.reason,
            **_archive_facts(args.archive),
        )
        if args.verify_only:
            view["verified"] = False
        emit_json(ctx, view)
    return refused.status


def _restore(args: argparse.Namespace, ctx: CliContext, data_dir: Path, expect: str | None) -> int:
    archive: Path = args.archive
    if args.op is not None:
        done = read_journal(data_dir)
        # The same --op names one restore: with another archive it is refused, after it
        # completed and while it is unfinished alike (continuing it with another archive would
        # clear away what it set aside). The restore checks it again under the catalog lock.
        same_op = done.unreadable is None and done.op == args.op
        if (
            same_op
            and done.state in ("started", "completed")
            and not _same_archive(done.archive, done.archive_sha256, archive)
        ):
            raise _Refused(
                "op_mismatch",
                op_mismatch_message(
                    args.op, done.archive, archive, finished=done.state == "completed"
                ),
            )
        if same_op and done.state == "completed":
            defer_signals()  # nothing to do: the answer is written whole
            kept = kept_asides(data_dir)
            view = _result(
                args,
                data_dir,
                "completed",
                already_completed=True,
                warnings=list(done.warnings),
                started_at=done.started_at,
                finished_at=done.finished_at,
                **_archive_facts(archive),
                **kept_aside_view(kept),
            )
            if args.json:
                emit_json(ctx, view)
            print(
                one_line(
                    f"already restored: --op {args.op} completed the restore of {archive} at "
                    f"{done.finished_at}; nothing was done"
                ),
                file=_human_err(ctx, args),
            )
            _print_kept(kept, _human_err(ctx, args))
            return 0
    try:
        report = restore_archive(
            archive,
            data_dir,
            force=args.force,
            migrate=not args.no_migrate,
            expect_sha256=expect,
            op=args.op,
        )
    except CatalogInUse as exc:
        raise _Refused("catalog_in_use", str(exc), EXIT_CATALOG_IN_USE) from exc
    except RestoreError as exc:
        if exc.code == "catalog_in_use":
            raise _Refused(exc.code, str(exc), EXIT_CATALOG_IN_USE) from exc
        if not exc.touched:
            raise _Refused(exc.code, str(exc)) from exc
        print(f"error: {one_line(exc)}", file=ctx.err)
        if args.json:
            view = _result(
                args,
                data_dir,
                "incomplete",
                touched=True,
                code=exc.code,
                reason=str(exc),
                **_archive_facts(archive),
            )
            emit_json(ctx, view)
        return EXIT_RESTORE_INCOMPLETE
    done = read_journal(data_dir)
    if args.json:
        view = {
            **report.view(),
            **_result(
                args,
                data_dir,
                "completed",
                touched=True,
                warnings=list(report.warnings),
                started_at=done.started_at,
                finished_at=done.finished_at,
            ),
        }
        emit_json(ctx, view)
    out = _human_err(ctx, args)
    print(
        one_line(f"restored {archive.name} into {data_dir} (integrity and foreign keys ok)"),
        file=out,
    )
    print(
        f"sha256: {report.archive_sha256}"
        + (" (matches --expect-sha256)" if report.sha256_expected else ""),
        file=out,
    )
    print(
        f"schema: {report.archive_schema_revision}"
        + (f" -> {report.schema_revision} (migrated)" if report.migrated else ""),
        file=out,
    )
    print(_counts_line(report.counts) + " (match the manifest)", file=out)
    print(
        f"images: {report.image_files_checked} files checked, "
        f"{len(report.image_problems)} problem(s) the archive itself records",
        file=out,
    )
    for warning in report.warnings:
        print(f"warning: {one_line(warning)}", file=out)
    _print_kept(report.kept_aside, out)
    if report.search_index_rebuilt is not None:
        print(f"search index rebuilt for {report.search_index_rebuilt} work(s)", file=out)
    for note in report.notes:
        print(f"note: {one_line(note)}", file=out)
    if report.interrupted is not None:  # deferred until the restore had completed
        print(f"note: {report.interrupted} received during the restore; it completed", file=out)
    print(one_line(_other_addresses_note(ctx, data_dir)), file=out)
    return 0


def _verify_only(
    args: argparse.Namespace, ctx: CliContext, data_dir: Path, expect: str | None
) -> int:
    """``--verify-only``: 0 when the archive verifies (``schema_known`` says whether this version
    could restore it), 76 when it does not or the arguments are bad."""
    archive: Path = args.archive
    try:
        manifest, sha256 = check_archive(archive, data_dir, expect_sha256=expect)
    except RestoreError as exc:
        raise _Refused(exc.code, str(exc)) from exc
    defer_signals()  # verified: the answer is written whole
    summary = {
        "archive": str(archive),
        "verified": True,
        "sha256": sha256,
        "sha256_expected": expect is not None,
        "archive_id": manifest.get("archive_id"),
        "created_at": manifest.get("created_at"),
        "app_version": manifest.get("app_version"),
        "schema_revision": manifest.get("schema_revision"),
        "head_revision": head_revision(),
        "schema_known": schema_known(manifest.get("schema_revision")),
        "counts": manifest.get("counts", {}),
        "files": len(manifest.get("files", [])),
        "problems": manifest.get("problems", []),
    }
    if args.json:
        emit_json(ctx, summary)
    else:
        ctx.print(f"archive ok: {archive} ({summary['files']} files, checksums match)")
        ctx.print(
            f"sha256: {sha256}"
            + (
                " (matches --expect-sha256)"
                if expect
                else " (compare it with the one recorded when the backup was made)"
            )
        )
        ctx.print(
            f"made {summary['created_at']} by Accession {summary['app_version']}, "
            f"schema {summary['schema_revision']}"
        )
        ctx.print(_counts_line(dict(summary["counts"])))
        if not summary["schema_known"]:
            ctx.print(
                f"note: schema {summary['schema_revision']} is unknown to this version "
                f"(head {summary['head_revision']}): it was written by a newer Accession, "
                "which this version cannot open or restore"
            )
    return 0


def _print_kept(kept: Sequence[KeptAside], out: Any) -> None:
    """One line each: a catalog a takeover left rather than delete (``kept: …``)."""
    for item in kept:
        print(f"kept: {one_line(item.line())}", file=out)


def _restore_status(args: argparse.Namespace, ctx: CliContext, data_dir: Path) -> int:
    """``restore --status``: the restore journal, read without a lock or the database, and the
    catalogs kept aside by a takeover (``.restore-kept-*``)."""
    state = read_journal(data_dir)
    kept = kept_asides(data_dir)
    if args.json:
        emit_json(ctx, {**state.view(), **kept_aside_view(kept)})
        return 0
    if state.state == "none":
        ctx.print(f"restore journal: none (no restore recorded in {data_dir})")
    elif state.unreadable is not None:
        ctx.print(f"restore journal: cannot be read ({state.unreadable_kind}): {state.unreadable}")
        ctx.print(unfinished_message(data_dir, state))
    else:
        ctx.print(
            f"restore journal: {state.state} (archive {state.archive}, op {state.op or '-'}, "
            f"started {state.started_at}, finished {state.finished_at or '-'})"
        )
        for warning in state.warnings:
            ctx.print(f"warning: {warning}")
        if state.state == "started":
            ctx.print(unfinished_message(data_dir, state))
    _print_kept(kept, ctx.out)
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
        listed = "see accession-admin hosts list"
    finally:
        db.dispose()
    return (
        f"note: other addresses from the backup: {listed}. On a new host, add this host's "
        "names (a Tailscale name, for example) with: accession-admin hosts add NAME"
    )
