"""``accession-admin doctor``: operator diagnostics (plan §13.5, ADR-0010 §3, security.md §5).

M1 checks: data directory (exists, writable, mode no wider than 0700, not on a network/FUSE
filesystem or a Docker Desktop shared folder, see :mod:`accession.storage`), database (present,
``quick_check``, WAL), schema at head, SQLite FTS5 support, search index consistency, the modes
of ``secrets/`` (0700, files 0600; reported, never changed or read), base URL
(configured? HTTPS?), TLS files or the automatic HTTPS certificate (ADR-0014), and the backup
destination (mounted? on the same disk as the data?). Warnings never fail the command; any
``FAIL`` exits 1.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import stat
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, Literal
from urllib.parse import urlsplit

from sqlalchemy.exc import SQLAlchemyError

from accession.admin.cli import CliContext, cannot_use
from accession.config import Settings, effective_base_url
from accession.db.migrations import head_revision
from accession.security.auto_tls import CertificateInfo, container_hostname, read_certificate
from accession.security.host_origin import StoredHosts, build_policy
from accession.security.origins import parse_host_header
from accession.services import search_index
from accession.services.accounts import users_exist
from accession.services.app_settings import stored_allowed_hosts, stored_base_url
from accession.services.portability.archive import instance_id_problem
from accession.services.portability.journal import read_journal, unfinished_message
from accession.services.portability.restore import (
    STAGING_GRACE,
    find_restore_leftovers,
    format_recovery,
    kept_asides,
    leftover_state,
)
from accession.storage import chown_hint, filesystem_type, filesystem_warning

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
    # Runs while a restore is unfinished: it reads the journal first (run_checks).
    parser.set_defaults(handler=run, unfinished_restore_ok=True)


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
    from accession.services.provider_credentials import SECRETS_DIRNAME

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
        checks.extend(check_certificate_names(settings, stored, other_hosts, claimed=claimed))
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
    names = list(dict.fromkeys((*settings.allowed_hosts, *other_hosts, *settings.https_names)))
    extra = f"; other addresses: {', '.join(names)}" if names else ""
    allowlist = Check(
        "allowed_hosts",
        "ok",
        ("answers to the base URL host, " if effective else "answers to ")
        + "localhost and private IP addresses (LAN, Tailscale) "
        f"on any port{extra}. Add a name in Settings → Other addresses, `accession-admin "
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
        if settings.auto_https_active:
            host = urlsplit(effective).hostname or "localhost"
            host = f"[{host}]" if ":" in host else host
            secure = f"https://{host}:{settings.effective_published_https_port}"
            checks.append(
                Check(
                    "base_url_https",
                    "ok",
                    f"base URL is plain HTTP; phones scan live on the built-in secure address "
                    f"{secure} (the browser warns once, then sessions there get a Secure "
                    "cookie). A trusted certificate (Tailscale Serve, a reverse proxy) avoids "
                    "the warning.",
                )
            )
        else:
            checks.append(
                Check(
                    "base_url_https",
                    "warn",
                    "base URL is not HTTPS and automatic HTTPS is off: sessions on plain-HTTP "
                    "addresses get no Secure cookie; the scanner uses photo-capture mode",
                )
            )
    return checks


#: Docker's default container host name (the first 12 hex digits of the container id): the
#: certificate names the container that made it, which changes whenever it is recreated.
_DOCKER_HOSTNAME = re.compile(r"^[0-9a-f]{12}$")


def check_certificate_names(
    settings: Settings,
    stored: str | None,
    other_hosts: tuple[str, ...],
    *,
    claimed: bool,
) -> list[Check]:
    """Warn about a name in the built-in certificate that the Host allowlist would refuse (a
    name left in it from an earlier ``HTTPS_HOSTS``): phones would get the blocked-host page."""
    if not settings.auto_https_active:
        return []
    cert = read_certificate(settings.data_dir, settings.https_names)
    policy = build_policy(settings, StoredHosts(stored, other_hosts, claimed))
    if cert is None or not policy.configured:
        return []
    own = {container_hostname() or ""}
    refused = []
    for name in (*cert.dns_names, *cert.ip_addresses):
        if name in own or _DOCKER_HOSTNAME.match(name):
            continue
        host = parse_host_header(f"[{name}]" if ":" in name else name)
        if host is None or not policy.host_allowed(host):
            refused.append(name)
    if not refused:
        return []
    return [
        Check(
            "https_names",
            "warn",
            f"the HTTPS certificate names {', '.join(refused)}, but the app does not answer to "
            "that address: add it to HTTPS_HOSTS, Settings → Other addresses or `accession-admin "
            "hosts add`",
        )
    ]


def check_auto_https(settings: Settings, *, now: datetime | None = None) -> list[Check]:
    """Automatic HTTPS (ADR-0014): the port and the certificate the next start will serve."""
    port = settings.https_port
    published = settings.effective_published_https_port
    where = f"port {port}" + (f" (published as {published})" if published != port else "")
    cert = read_certificate(settings.data_dir, settings.https_names, now=now)
    ignored: list[Check] = []
    if settings.https_hosts_ignored:
        ignored.append(
            Check(
                "https_hosts",
                "warn",
                "HTTPS_HOSTS entries left out of the certificate: "
                + "; ".join(f"{item!r} ({why})" for item, why in settings.https_hosts_ignored),
            )
        )
    return [*_auto_https_certificate(settings, cert, where), *ignored]


def _auto_https_certificate(
    settings: Settings, cert: CertificateInfo | None, where: str
) -> list[Check]:
    if cert is None:
        return [
            Check(
                "tls",
                "ok",
                f"automatic HTTPS on {where}; no certificate yet in "
                f"{settings.data_dir / 'tls'} (the app makes one when it starts)",
            )
        ]
    names = ", ".join([*cert.dns_names, *cert.ip_addresses])
    detail = (
        f"automatic HTTPS on {where}; self-signed certificate SHA-256 {cert.fingerprint_sha256}, "
        f"valid until {cert.not_after.date().isoformat()}, names {names}"
    )
    if cert.reason is not None:
        why = {
            "expiring": "it expires soon",
            "not_yet_valid": "it is not valid yet (was the clock wrong?)",
            "names": "HTTPS_HOSTS names an address it does not cover",
            "key_mismatch": "the key file does not belong to it",
        }.get(cert.reason, cert.reason)
        return [
            Check(
                "tls",
                "warn",
                f"{detail}. The next start replaces it because {why}; phones will show the "
                "certificate warning once more.",
            )
        ]
    return [Check("tls", "ok", detail)]


def check_tls(settings: Settings, *, now: datetime | None = None) -> list[Check]:
    if not settings.tls_enabled:
        if settings.auto_https:
            return check_auto_https(settings, now=now)
        return [Check("tls", "ok", "built-in TLS off: AUTO_HTTPS=false (use a TLS front door)")]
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


def check_restore_leftovers(settings: Settings) -> list[Check]:
    """What a restore that crashed or could not roll back left in ``$DATA_DIR`` (M8 R2-06).

    ``.restore-previous-*`` holding the replaced catalog (all or part of it): FAIL (a decision is
    owed, and it is never deleted automatically). An *empty* one, stale ``.restore-*`` staging
    directories and ``.restore-done-*`` (what a restore replaced, left by a kill before it was
    deleted) only waste space: WARN. The steps are printed one per line."""
    checks: list[Check] = []
    for leftover in find_restore_leftovers(settings.data_dir, staging_grace=STAGING_GRACE):
        steps = format_recovery(leftover, settings.data_dir)
        if leftover.kind == "previous" and leftover_state(leftover) != "empty":
            checks.append(Check("restore_leftover", "fail", f"{leftover.path} exists.\n{steps}"))
        elif leftover.kind == "previous":
            checks.append(
                Check(
                    "restore_leftover",
                    "warn",
                    f"{leftover.path} is empty (nothing is left to recover).\n{steps}",
                )
            )
        elif leftover.kind == "done":
            checks.append(
                Check(
                    "restore_leftover",
                    "warn",
                    f"{leftover.path} holds what a restore replaced, left by a restore stopped "
                    f"before it deleted it.\n{steps}",
                )
            )
        else:
            checks.append(
                Check(
                    "restore_leftover",
                    "warn",
                    f"{leftover.path} is a stale restore staging directory "
                    f"({int(leftover.age.total_seconds() // 3600)} h old).\n{steps}",
                )
            )
    return checks


def check_restore_kept(settings: Settings) -> list[Check]:
    """``.restore-kept-*``: a catalog a restore that took over from an unfinished one left
    rather than delete (api-contract §15.4). WARN, one line each, with the command that deletes
    it; never FAIL, and never "put it back" (it may be another version's catalog)."""
    return [Check("restore_kept", "warn", kept.line()) for kept in kept_asides(settings.data_dir)]


def check_restore_journal(settings: Settings) -> list[Check]:
    """A restore that did not finish (the journal says ``started``, or cannot be read): FAIL,
    with the journal's way out. While it says so the catalog is not checked at all."""
    state = read_journal(settings.data_dir)
    if state.state != "started":
        return []
    return [Check("restore_journal", "fail", unfinished_message(settings.data_dir, state))]


def _guarded(name: str, settings: Settings, check: Callable[[], list[Check]]) -> list[Check]:
    """One check; a file under the data directory it cannot use (a permission error, a database
    SQLite may not open or write), a damaged database, or any other database error is one FAIL
    line saying which (:func:`~accession.admin.cli.cannot_use`: the chown only for the first),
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
    journal_state = read_journal(settings.data_dir)
    unfinished = check_restore_journal(settings)
    if any(c.name == "data_dir" and c.status == "fail" for c in checks):
        checks.extend(_guarded("base_url", settings, lambda: check_base_url(settings, None)))
    elif unfinished:
        # The catalog may be half restored (or the journal cannot be read): opening it could
        # make an empty one, and any advice about it (`migrate`, `reindex`) would be wrong. The
        # journal's message is the only advice.
        checks.extend(unfinished)
        why = (
            "the restore journal cannot be read"
            if journal_state.unreadable is not None
            else "a restore did not finish"
        )
        checks.append(Check("database", "fail", f"not checked: {why} (restore_journal, above)"))
        checks.extend(_guarded("secrets", settings, lambda: check_secrets(settings)))
    else:
        checks.extend(_guarded("database", settings, lambda: check_database(ctx)))
        checks.extend(_guarded("secrets", settings, lambda: check_secrets(settings)))
    checks.extend(_guarded("tls", settings, lambda: check_tls(settings)))
    checks.extend(_guarded("backups", settings, lambda: check_backups(settings)))
    checks.extend(_guarded("instance_id", settings, lambda: check_instance_id(settings)))
    checks.extend(_guarded("restore_leftover", settings, lambda: check_restore_leftovers(settings)))
    checks.extend(_guarded("restore_kept", settings, lambda: check_restore_kept(settings)))
    return checks


def run(args: argparse.Namespace, ctx: CliContext) -> int:
    checks = run_checks(ctx)
    if args.json:
        ctx.print(json.dumps([asdict(c) for c in checks], indent=2))
    else:
        for c in checks:
            ctx.print(f"[{c.status.upper():>4}] {c.name}: {c.message}")
    return 1 if any(c.status == "fail" for c in checks) else 0
