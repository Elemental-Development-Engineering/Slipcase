"""``accession-admin set-base-url URL``: recovery path for a wrong base URL (ADR-0010).

Runs the same ``UpdateSettings`` command as ``PATCH /api/v1/settings`` through the mutation
pipeline as ``system:admin-cli`` (audited ``settings.updated``). There is no browser origin, so
the ``base_url_origin_mismatch`` guard does not apply. When the ``BASE_URL`` environment
variable is set it wins; change it there instead.
"""

from __future__ import annotations

import argparse
from typing import Any

from accession.admin.cli import CliContext, CliError
from accession.errors import AppError
from accession.services.app_settings import UpdateSettings
from accession.services.pipeline import MutationOptions


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser(
        "set-base-url",
        help="store the base URL (its host is then allowed too)",
        description="Store app_settings.base_url, e.g. https://catalog.example.lan. Takes "
        "effect on the next request; no restart needed.",
    )
    parser.add_argument("url", help="http(s) origin, e.g. https://catalog.example.lan")
    parser.set_defaults(handler=run)


def format_app_error(exc: AppError) -> str:
    lines = [exc.message]
    for item in exc.details.get("errors", []):
        lines.append(f"  {'.'.join(str(p) for p in item['loc'])}: {item['message']}")
    return "\n".join(lines)


def run(args: argparse.Namespace, ctx: CliContext) -> int:
    if ctx.settings.base_url is not None:
        raise CliError(
            f"BASE_URL is set in the environment ({ctx.settings.base_url}) and wins over the "
            "stored value; change or unset it and restart instead."
        )
    command = UpdateSettings(ctx.settings, {"base_url": args.url})
    try:
        outcome = ctx.pipeline().run(
            command, ctx.actor, MutationOptions(operation="CLI set-base-url")
        )
    except AppError as exc:
        raise CliError(format_app_error(exc)) from exc
    ctx.print(f"base_url = {outcome.body['base_url']['value']}")
    return 0
