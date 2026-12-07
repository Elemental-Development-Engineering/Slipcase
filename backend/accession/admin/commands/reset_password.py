"""``accession-admin reset-password USERNAME [--password-file FILE | --password-stdin]``
(security.md §4.1).

Sets a new password for an existing user of any role: how a sole admin who lost theirs gets
back in. Host access is already trusted (anyone who can ``docker exec`` owns the data), so no
current password is asked for. The password is read from ``--password-file`` (first line),
``--password-stdin`` (first line of standard input, for ``docker compose exec -T … < file``,
since the container's filesystem is read-only), or an interactive no-echo prompt with
confirmation, never from argv, and is never printed or logged.
It must pass the same policy as the app. Every session of the user is revoked and the reset is
audited (``user.password_reset``) as ``system:admin-cli``.

There is no ``--unlock``: the login throttle lives in the app process's memory (D11), so the
CLI cannot clear it. A throttled user waits out the 15-minute window or the app restarts.
"""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path
from typing import Any

from accession.admin.cli import CliContext, CliError
from accession.admin.commands.base_url import format_app_error
from accession.errors import AppError, FieldError, validation_failed
from accession.security.passwords import hash_password, normalize_username, password_errors
from accession.services.accounts import find_account
from accession.services.people import ResetPassword
from accession.services.pipeline import MutationOptions


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser(
        "reset-password",
        allow_abbrev=False,  # `--password X` must fail, not mean --password-file X
        help="set a new password for a user and revoke their sessions",
        description="Set a new password for an existing user (any role). The password is read "
        "from --password-file, from standard input with --password-stdin, or prompted for (no "
        "echo, twice); it is never an argument. All the user's sessions are revoked.",
    )
    parser.add_argument("username", help="the user's login name")
    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        "--password-file",
        metavar="FILE",
        help="read the new password from the first line of FILE (keep it mode 0600)",
    )
    source.add_argument(
        "--password-stdin",
        action="store_true",
        help="read the new password from the first line of standard input, e.g. "
        "`docker compose exec -T accession accession-admin reset-password ada --password-stdin "
        "< newpw`",
    )
    parser.set_defaults(handler=run)


def _password(args: argparse.Namespace) -> str:
    if args.password_stdin:
        line = sys.stdin.readline()
        if not line:
            raise CliError("no password on standard input")
        password = line.rstrip("\r\n")
        if not password:
            raise CliError("the password on standard input is empty")
        return password
    if args.password_file is not None:
        try:
            text = Path(args.password_file).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise CliError(f"cannot read --password-file: {exc.__class__.__name__}") from exc
        line = text.split("\n", 1)[0].rstrip("\r")
        if not line:
            raise CliError("the password file is empty")
        return line
    if not sys.stdin.isatty():
        raise CliError(
            "no terminal for the password prompt; use --password-stdin or --password-file"
        )
    first = getpass.getpass("New password: ")
    second = getpass.getpass("Repeat new password: ")
    if first != second:
        raise CliError("the passwords do not match")
    return first


def run(args: argparse.Namespace, ctx: CliContext) -> int:
    username = normalize_username(args.username)
    with ctx.database.read() as session:
        account = find_account(session, username)
    if account is None:
        raise CliError(f"no user {args.username!r}")
    password = _password(args)
    errors: list[FieldError] = password_errors(password, account.username, ("password",))
    if errors:
        raise CliError(format_app_error(_invalid(errors)))
    command = ResetPassword(account.id, hash_password(password))
    try:
        outcome = ctx.pipeline().run(
            command, ctx.actor, MutationOptions(operation="CLI reset-password")
        )
    except AppError as exc:
        raise CliError(format_app_error(exc)) from exc
    revoked = outcome.body["sessions_revoked"]
    ctx.print(f"password reset for {account.username}; {revoked} session(s) revoked")
    return 0


def _invalid(errors: list[FieldError]) -> AppError:
    return validation_failed(errors, hint="Choose a password that meets the policy.")
