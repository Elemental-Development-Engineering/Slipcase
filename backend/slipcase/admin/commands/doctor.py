"""``slipcase-admin doctor``: operator diagnostics (plan §13.5, ADR-0010 §3, security.md §5).

M1 checks: data directory (exists, writable, mode no wider than 0700, not on a network/FUSE
filesystem or a Docker Desktop shared folder, see :mod:`slipcase.storage`), database (present,
``quick_check``, WAL), schema at head, SQLite FTS5 support, search index consistency, the modes
of ``secrets/`` (0700, files 0600; reported, never changed or read), base URL
(configured? HTTPS?), operator TLS files, and the backup
destination (mounted? on the same disk as the data?). Warnings never fail the command; any
``FAIL`` exits 1.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import stat
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any, Literal

from sqlalchemy.exc import SQLAlchemyError

from slipcase.admin.cli import CliContext, cannot_use
from slipcase.catalog_layout import sweep_staging
from slipcase.catalog_lock import CatalogInUse, CatalogLock
from slipcase.config import Settings, effective_base_url
from slipcase.db.migrations import head_revision
from slipcase.services import search_index
from slipcase.services.accounts import users_exist
from slipcase.services.app_settings import stored_allowed_hosts, stored_base_url
from slipcase.services.portability.archive import instance_id_problem
from slipcase.services.portability.journal import RestoreRecordState, read_record
from slipcase.storage import chown_hint, filesystem_type, filesystem_warning

__all__ = ["Check", "filesystem_type", "register", "run", "run_checks"]

Status = Literal["ok", "warn", "fail"]


@dataclass(frozen=True, slots=True)
class Check:
    name: str
    status: Status
    message: str


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser("doctor", help="check the installation and print warnings")
    parser.add_argument("--json", action="store_true", help="print the checks as JSON")
    parser.set_defaults(handler=run)


def check_data_dir(settings: Settings) -> list[Check]:
    path = settings.data_dir
    if not path.is_dir():
        return [Check("data_dir", "fail", f"{path} does not exist")]
    checks: list[Check] = []
    if os.access(path, os.W_OK | os.X_OK):
        checks.append(Check("data_dir", "ok", f"{path} is writable"))
    else:
        checks.append(
            Check(
                "data_dir",
                "fail",
                f"{path} is not writable by uid {os.geteuid()}; {chown_hint(path)}",
            )
        )
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & 0o077:
        checks.append(
            Check(
                "data_dir_permissions", "warn", f"{path} has mode {mode:04o}; use 0700 (chmod 700)"
            )
        )
    else:
        checks.append(Check("data_dir_permissions", "ok", f"mode {mode:04o}"))
    fs_type = filesystem_type(path)
    warning = filesystem_warning(path, fs_type) if fs_type is not None else None
    if fs_type is None:
        checks.append(Check("data_dir_filesystem", "ok", "filesystem type not detectable here"))
    elif warning is not None:
        checks.append(Check("data_dir_filesystem", "warn", warning))
    else:
        checks.append(Check("data_dir_filesystem", "ok", fs_type))
    return checks


def check_secrets(settings: Settings) -> list[Check]:
    """``$DATA_DIR/secrets/`` (a TMDB key saved in Settings) should be 0700 and its files 0600
    (security.md §6). Only reports: never changes a mode, never reads a file."""
    from slipcase.services.provider_credentials import SECRETS_DIRNAME

    path = settings.data_dir / SECRETS_DIRNAME
    name = "secrets_permissions"
    try:
        info = path.lstat()
    except FileNotFoundError:
        return [Check(name, "ok", f"{path} does not exist (no key saved in Settings)")]
    except OSError as exc:
        return [Check(name, "warn", f"{path} cannot be inspected: {exc.strerror}")]
    if not stat.S_ISDIR(info.st_mode):
        return [Check(name, "warn", f"{path} is not a directory")]
    checks: list[Check] = []
    mode = stat.S_IMODE(info.st_mode)
    if mode & 0o077:
        checks.append(Check(name, "warn", f"{path} has mode {mode:04o}; use 0700 (chmod 700)"))
    try:
        entries = sorted(path.iterdir())
    except OSError as exc:
        return [*checks, Check(name, "warn", f"{path} cannot be listed: {exc.strerror}")]
    for entry in entries:
        entry_info = entry.lstat()
        if not stat.S_ISREG(entry_info.st_mode):
            checks.append(Check(name, "warn", f"{entry} is not a regular file"))
            continue
        file_mode = stat.S_IMODE(entry_info.st_mode)
        if file_mode & 0o077:
            checks.append(
                Check(name, "warn", f"{entry} has mode {file_mode:04o}; use 0600 (chmod 600)")
            )
    if not checks:
        checks.append(Check(name, "ok", f"{path} is 0700 and its {len(entries)} file(s) 0600"))
    return checks


def _has_fts5() -> bool:
    """Functional probe: compile options are not reliable across SQLite builds."""
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("CREATE VIRTUAL TABLE probe USING fts5(x)")
    except sqlite3.OperationalError:
        return False
    finally:
        conn.close()
    return True


def check_database(ctx: CliContext) -> list[Check]:
    settings = ctx.settings
    db_path = settings.database_path
    if not db_path.is_file():
        return [
            Check("database", "fail", f"{db_path} does not exist; start the app or run `migrate`")
        ]
    checks: list[Check] = []
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        quick = [str(r[0]) for r in conn.execute("PRAGMA quick_check").fetchall()]
        journal = str(conn.execute("PRAGMA journal_mode").fetchone()[0])
        version = sqlite3.sqlite_version
    finally:
        conn.close()
    has_fts5 = _has_fts5()
    checks.append(
        Check(
            "database",
            "ok" if quick == ["ok"] else "fail",
            "quick_check ok" if quick == ["ok"] else "; ".join(quick[:3]),
        )
    )
    checks.append(
        Check("journal_mode", "ok" if journal == "wal" else "warn", f"journal_mode={journal}")
    )
    checks.append(
        Check(
            "sqlite_fts5",
            "ok" if has_fts5 else "fail",
            f"SQLite {version}" + ("" if has_fts5 else " without FTS5"),
        )
    )
    readiness = ctx.pipeline().readiness
    report = readiness.check() if readiness is not None else None
    if report is not None and report.schema == "ok":
        checks.append(Check("schema", "ok", f"at head ({report.head})"))
        with ctx.database.read() as session:
            drift = search_index.find_drift(session)
            stored = stored_base_url(session)
            other_hosts = stored_allowed_hosts(session)
            claimed = users_exist(session)
        checks.append(
            Check(
                "search_index",
                "ok" if not drift else "warn",
                "consistent" if not drift else f"{len(drift)} stale document(s); run `reindex`",
            )
        )
        checks.extend(check_base_url(settings, stored, other_hosts, claimed=claimed))
    else:
        current = report.current if report is not None else None
        checks.append(
            Check(
                "schema",
                "fail",
                f"at {current or '(empty)'}, head is {head_revision()}; run `migrate`",
            )
        )
        checks.extend(check_base_url(settings, None))
    return checks


def check_base_url(
    settings: Settings,
    stored: str | None,
    other_hosts: tuple[str, ...] = (),
    *,
    claimed: bool = True,
) -> list[Check]:
    """``claimed``: a user exists. The Host allowlist is enforced once the instance is claimed or
    a base URL is configured (security.md §5); unknown (schema not ready) counts as claimed,
    because the app then fails closed."""
    effective = effective_base_url(settings, stored)
    names = list(dict.fromkeys((*settings.allowed_hosts, *other_hosts)))
    extra = f"; other addresses: {', '.join(names)}" if names else ""
    allowlist = Check(
        "allowed_hosts",
        "ok",
        ("answers to the base URL host, " if effective else "answers to ")
        + "localhost and private IP addresses (LAN, Tailscale) "
        f"on any port{extra}. Add a name in Settings → Other addresses, `slipcase-admin "
        "hosts add`, or ALLOWED_HOSTS.",
    )
    if effective is None:
        if not claimed:
            return [
                Check(
                    "base_url",
                    "warn",
                    "not set up yet: until the first account exists the Host allowlist is not "
                    "enforced (first-run exemption). Finish setup, or run `create-admin`.",
                )
            ]
        return [
            Check(
                "base_url",
                "ok",
                "no base URL configured (set up from this computer); the first admin sign-in "
                "from another allowed address stores it, or set it in Settings, with "
                "`set-base-url`, or BASE_URL.",
            ),
            allowlist,
        ]
    source = "BASE_URL env" if settings.base_url is not None else "app_settings"
    checks = [Check("base_url", "ok", f"{effective} (from {source})"), allowlist]
    if not effective.startswith("https://"):
        checks.append(
            Check(
                "base_url_https",
                "warn",
                "Use photo capture on HTTP, or enable HTTPS via a proxy or Tailscale Serve.",
            )
        )
    return checks


def check_tls(settings: Settings) -> list[Check]:
    if not settings.tls_enabled:
        return [Check("tls", "ok", "HTTP listener (terminate HTTPS at the proxy)")]
    missing = [
        str(p)
        for p in (settings.tls_cert_file, settings.tls_key_file)
        if p is None or not p.is_file()
    ]
    if missing:
        return [Check("tls", "fail", f"missing TLS file(s): {', '.join(missing)}")]
    return [Check("tls", "ok", "built-in TLS on")]


def check_backups(settings: Settings) -> list[Check]:
    destination = settings.backup_destination()
    if destination != settings.backup_dir:
        return [
            Check(
                "backups",
                "warn",
                f"{settings.backup_dir} is not mounted or not writable; backups would go to "
                f"{destination}, on the same disk as the data",
            )
        ]
    try:
        same_disk = os.stat(destination).st_dev == os.stat(settings.data_dir).st_dev
    except OSError:
        same_disk = False
    if same_disk:
        return [
            Check("backups", "warn", f"{destination} is on the same disk as {settings.data_dir}")
        ]
    return [Check("backups", "ok", f"{destination}")]


def check_instance_id(settings: Settings) -> list[Check]:
    """A bad ``$DATA_DIR/instance-id`` never blocks a backup, but turns retention pruning off."""
    problem = instance_id_problem(settings.data_dir)
    if problem is None:
        return []
    return [
        Check(
            "instance_id",
            "warn",
            f"{problem}. Until then backups carry no instance id and old archives are never "
            "pruned.",
        )
    ]


def check_restore(settings: Settings) -> list[Check]:
    checks = []
    if read_record(settings.data_dir).state == RestoreRecordState.UNREADABLE:
        checks.append(
            Check("restore_record", "warn", "Cannot read the last completed restore record")
        )
    if (settings.data_dir / "catalogs").is_dir():
        try:
            with CatalogLock(settings.data_dir):
                for path in sweep_staging(settings.data_dir):
                    checks.append(
                        Check(
                            "restore_staging", "ok", f"Removed abandoned staging directory {path}"
                        )
                    )
        except CatalogInUse:
            pass
    return checks


def _guarded(name: str, settings: Settings, check: Callable[[], list[Check]]) -> list[Check]:
    """One check; a file under the data directory it cannot use (a permission error, a database
    SQLite may not open or write), a damaged database, or any other database error is one FAIL
    line saying which (:func:`~slipcase.admin.cli.cannot_use`: the chown only for the first),
    never a traceback."""
    try:
        return check()
    except (OSError, sqlite3.Error, SQLAlchemyError) as exc:
        if isinstance(exc, OSError) and not isinstance(exc, PermissionError):
            message = f"could not be checked: {exc.filename or settings.data_dir}: {exc.strerror}"
        else:
            message = f"could not be checked: {cannot_use(settings, exc)}"
        return [Check(name, "fail", message)]


def run_checks(ctx: CliContext) -> list[Check]:
    settings = ctx.settings
    checks = _guarded("data_dir", settings, lambda: check_data_dir(settings))
    if any(c.name == "data_dir" and c.status == "fail" for c in checks):
        checks.extend(_guarded("base_url", settings, lambda: check_base_url(settings, None)))
    else:
        checks.extend(_guarded("database", settings, lambda: check_database(ctx)))
        checks.extend(_guarded("secrets", settings, lambda: check_secrets(settings)))
    checks.extend(_guarded("tls", settings, lambda: check_tls(settings)))
    checks.extend(_guarded("backups", settings, lambda: check_backups(settings)))
    checks.extend(_guarded("instance_id", settings, lambda: check_instance_id(settings)))
    checks.extend(_guarded("restore", settings, lambda: check_restore(settings)))
    return checks


def run(args: argparse.Namespace, ctx: CliContext) -> int:
    checks = run_checks(ctx)
    if args.json:
        ctx.print(json.dumps([asdict(c) for c in checks], indent=2))
    else:
        for c in checks:
            ctx.print(f"[{c.status.upper():>4}] {c.name}: {c.message}")
    return 1 if any(c.status == "fail" for c in checks) else 0
