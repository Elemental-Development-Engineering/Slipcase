"""``accession-admin create-admin [--base-url URL]`` (ADR-0010 §5, security.md §4.1 item 4).

The shell alternative to the setup wizard. The password is read from an interactive prompt
(twice) or, with ``--password-stdin``, from the first line of standard input — never from the
command line, where it would land in shell history and ``ps``. Runs ``CreateAdmin`` through the
mutation pipeline as ``system:admin-cli`` (audited ``user.created``, plus ``setup.completed`` for
the first user). The first user ends the first-run Host exemption with or without
``--base-url``: names then need the allowlist (localhost and private IP addresses always answer),
and the first admin browser login from another allowed, non-loopback address derives the base
URL.
"""

from __future__ import annotations

import argparse
import getpass
import sys
from typing import Any

from accession.admin.cli import CliContext, CliError
from accession.admin.commands.base_url import format_app_error
from accession.domain.clock import new_id
from accession.errors import AppError
from accession.security.origins import OriginError, normalize_base_url
from accession.security.passwords import hash_password
from accession.services.accounts import validate_new_account
from accession.services.pipeline import MutationOptions
from accession.services.setup import CreateAdmin


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser(
        "create-admin",
        help="create an administrator (alternative to the setup wizard)",
        description="Create an admin user and its linked person. The password is prompted for "
        "(or read from stdin with --password-stdin); it is never accepted as an argument.",
    )
    parser.add_argument("--username", help="login name (prompted if omitted)")
    parser.add_argument("--display-name", help="display name (prompted if omitted)")
    parser.add_argument(
        "--base-url",
        help="also store the base URL, e.g. https://catalog.example.lan",
    )
    parser.add_argument(
        "--password-stdin",
        action="store_true",
        help="read the password from the first line of standard input",
    )
    parser.set_defaults(handler=run)


def _interactive() -> bool:
    return sys.stdin.isatty()


def _ask(label: str, given: str | None) -> str:
    if given is not None:
        return given
    if not _interactive():
        raise CliError(f"--{label.lower().replace(' ', '-')} is required without a terminal")
    return input(f"{label}: ")


def _password(args: argparse.Namespace) -> str:
    if args.password_stdin:
        line = sys.stdin.readline()
        if not line:
            raise CliError("no password on standard input")
        return line.rstrip("\r\n")
    if not _interactive():
        raise CliError("no terminal for the password prompt; use --password-stdin")
    first = getpass.getpass("Password: ")
    second = getpass.getpass("Repeat password: ")
    if first != second:
        raise CliError("the passwords do not match")
    return first


def run(args: argparse.Namespace, ctx: CliContext) -> int:
    username = _ask("Username", args.username)
    display_name = _ask("Display name", args.display_name)
    password = _password(args)
    try:
        account = validate_new_account(username, display_name, password, loc_prefix=("args",))
    except AppError as exc:
        raise CliError(format_app_error(exc)) from exc
    base_url: str | None = None
    if args.base_url is not None:
        if ctx.settings.base_url is not None:
            ctx.print(
                f"note: BASE_URL is set in the environment ({ctx.settings.base_url}) and wins; "
                "--base-url is ignored"
            )
        else:
            try:
                base_url = normalize_base_url(args.base_url)
            except OriginError as exc:
                raise CliError(f"--base-url: {exc}") from exc
    command = CreateAdmin(
        ctx.settings,
        user_id=new_id(),
        person_id=new_id(),
        username=account.username,
        display_name=account.display_name,
        password_hash=hash_password(account.password),
        base_url=base_url,
    )
    try:
        ctx.pipeline().run(command, ctx.actor, MutationOptions(operation="CLI create-admin"))
    except AppError as exc:
        raise CliError(format_app_error(exc)) from exc
    ctx.print(f"created admin {account.username} (user id {command.user_id})")
    if base_url is not None:
        ctx.print(f"base_url = {base_url}")
    elif ctx.settings.base_url is None:
        ctx.print(
            "no base URL configured yet: it is stored at the first admin login from a "
            "non-loopback address, or run `accession-admin set-base-url URL`. Host names "
            "answer only once allowed (`accession-admin hosts add NAME`)"
        )
    return 0
