"""``accession-admin mcp [status|on|off]``: the ``mcp_enabled`` setting from the host.

Runs the same ``UpdateSettings`` command as ``PATCH /api/v1/settings`` (Settings → Other
settings → "Let agents connect over MCP") through the mutation pipeline as
``system:admin-cli`` (audited ``settings.updated``). The server reads the effective value on
every ``/mcp`` request, so the change applies at once, without a restart. When ``MCP_ENABLED``
is set in the environment it wins and the setting is read-only: ``on``/``off`` then fail and say
so. ``status`` prints one line, ``mcp_enabled = true|false (<source>)``, where the source is
``environment``, ``setting`` or ``default`` (``accession agent add`` in ``install.sh`` reads it).
"""

from __future__ import annotations

import argparse
from typing import Any

from accession.admin.cli import CliContext, CliError
from accession.admin.commands.base_url import format_app_error
from accession.errors import AppError
from accession.services.app_settings import UpdateSettings, read_setting
from accession.services.pipeline import MutationOptions

__all__ = ["register", "run"]


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser(
        "mcp",
        help="show, or switch on or off, the MCP endpoint for agents (mcp_enabled)",
        description="Show or change the mcp_enabled setting (Settings: Let agents connect over "
        "MCP). Applies on the next request; no restart needed. MCP_ENABLED in the environment "
        "wins and makes it read-only.",
    )
    parser.add_argument("action", nargs="?", choices=("status", "on", "off"), default="status")
    parser.set_defaults(handler=run)


def _state(ctx: CliContext) -> tuple[bool, str]:
    if ctx.settings.is_env_set("mcp_enabled"):
        return ctx.settings.mcp_enabled, "environment"
    with ctx.database.read() as session:
        stored = read_setting(session, "mcp_enabled")
    if isinstance(stored, bool):
        return stored, "setting"
    return ctx.settings.mcp_enabled, "default"


def _line(value: bool, source: str) -> str:
    return f"mcp_enabled = {'true' if value else 'false'} ({source})"


def run(args: argparse.Namespace, ctx: CliContext) -> int:
    value, source = _state(ctx)
    if args.action == "status":
        ctx.print(_line(value, source))
        return 0
    wanted = args.action == "on"
    if source == "environment":
        if value == wanted:
            ctx.print(_line(value, source))
            return 0
        raise CliError(
            f"MCP_ENABLED={'true' if value else 'false'} is set in the environment and wins "
            "over the setting; change or remove it in .env and restart instead."
        )
    if value == wanted and source == "setting":
        ctx.print(_line(value, source))
        return 0
    try:
        ctx.pipeline().run(
            UpdateSettings(ctx.settings, {"mcp_enabled": wanted}),
            ctx.actor,
            MutationOptions(operation=f"CLI mcp {args.action}"),
        )
    except AppError as exc:
        raise CliError(format_app_error(exc)) from exc
    ctx.print(_line(wanted, "setting"))
    return 0
