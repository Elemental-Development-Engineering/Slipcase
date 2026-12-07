"""``accession-admin hosts list|add|remove``: Settings → Other addresses from the shell.

The same list, validation, storage and audit as ``PATCH /api/v1/settings`` with
``allowed_hosts`` (it runs the same ``UpdateSettings`` command through the mutation pipeline as
``system:admin-cli``, audited ``settings.updated``), and like it applied from the next request
with no restart. ``ALLOWED_HOSTS`` from the environment is merged at runtime and shown, never
changed here. ``add`` and ``remove`` are idempotent, so the installer can call them whenever it
creates or removes a Tailscale route (security.md §5: once the instance is claimed, a name
answers only when allowed).
"""

from __future__ import annotations

import argparse
from typing import Any

from accession.admin.cli import CliContext, CliError
from accession.admin.commands.base_url import format_app_error
from accession.errors import AppError
from accession.security.origins import OriginError, normalize_allowed_host
from accession.services.app_settings import UpdateSettings, stored_allowed_hosts
from accession.services.pipeline import MutationOptions


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser(
        "hosts",
        help="list, add or remove other addresses (Settings → Other addresses)",
        description="Host names and IP addresses the app also answers to, besides the base "
        "URL host, localhost and private IP addresses. Applies from the next request.",
    )
    sub = parser.add_subparsers(dest="hosts_command", required=True)
    sub.add_parser("list", help="show the stored addresses and ALLOWED_HOSTS").set_defaults(
        handler=run_list
    )
    for name, handler, verb in (("add", run_add, "allow"), ("remove", run_remove, "stop")):
        p = sub.add_parser(name, help=f"{verb} answering to these addresses")
        p.add_argument("hosts", nargs="+", metavar="HOST", help="e.g. nas.lan or box.ts.net")
        p.set_defaults(handler=handler)


def _stored(ctx: CliContext) -> list[str]:
    with ctx.database.read() as session:
        return list(stored_allowed_hosts(session))


def _normalized(raw: list[str]) -> list[str]:
    out: list[str] = []
    for item in raw:
        try:
            out.append(normalize_allowed_host(item))
        except OriginError as exc:
            raise CliError(f"{item!r}: {exc}") from exc
    return out


def _save(ctx: CliContext, hosts: list[str], operation: str) -> None:
    command = UpdateSettings(ctx.settings, {"allowed_hosts": hosts})
    try:
        ctx.pipeline().run(command, ctx.actor, MutationOptions(operation=operation))
    except AppError as exc:
        raise CliError(format_app_error(exc)) from exc


def _show(ctx: CliContext, hosts: list[str]) -> None:
    for host in hosts:
        ctx.print(host)
    if ctx.settings.allowed_hosts:
        ctx.print(f"(also from ALLOWED_HOSTS: {', '.join(ctx.settings.allowed_hosts)})")


def run_list(args: argparse.Namespace, ctx: CliContext) -> int:
    _show(ctx, _stored(ctx))
    return 0


def run_add(args: argparse.Namespace, ctx: CliContext) -> int:
    current = _stored(ctx)
    new = [h for h in dict.fromkeys(_normalized(args.hosts)) if h not in current]
    if new:
        _save(ctx, [*current, *new], "CLI hosts add")
        current = [*current, *new]
    _show(ctx, current)
    return 0


def run_remove(args: argparse.Namespace, ctx: CliContext) -> int:
    current = _stored(ctx)
    gone = set(_normalized(args.hosts))
    kept = [h for h in current if h not in gone]
    if kept != current:
        _save(ctx, kept, "CLI hosts remove")
    _show(ctx, kept)
    return 0
