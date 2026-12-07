"""Command-line entry point: argparse wiring, input loading, output and exit codes.

Future commands (``scan``, ``holding``, ``proposals`` ...) add a ``_add_*`` parser function and
a handler to ``_HANDLERS``. ``accessionctl mcp`` (the stdio MCP bridge, M6-02) is the exception:
it does not use :class:`~accessionctl.client.AccessionClient` but proxies MCP to ``/mcp``
(:mod:`accessionctl.mcp_bridge`), so :func:`main` hands it the resolved settings directly.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Mapping, Sequence

import httpx

from accessionctl import (
    __version__,
    activity_commands,
    catalog_commands,
    exit_codes,
    metadata_commands,
    operations,
    proposal_commands,
    render,
    scan_commands,
)
from accessionctl.client import AccessionClient, ApiError, JsonObject
from accessionctl.config import ConfigError, resolve_settings

_MAX_INPUT_BYTES = (
    2 * 1024 * 1024
)  # the server rejects bodies over 1 MiB; fail early on absurd input


_UsageError = catalog_commands.UsageError


def _common_options() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("--json", action="store_true", help="print the API's JSON (machine output)")
    p.add_argument(
        "--api-url",
        "--url",
        dest="api_url",
        metavar="URL",
        help="server base URL (default: $ACCESSION_URL); --url is an alias",
    )
    p.add_argument(
        "--token-file",
        metavar="PATH",
        help="read the agent token from PATH (default: $ACCESSION_TOKEN). "
        "The token is never accepted as a flag value.",
    )
    p.add_argument(
        "--verbose",
        action="store_true",
        help="log requests and responses to stderr (Authorization is redacted)",
    )
    return p


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="accessionctl",
        description="Command-line client for the Accession catalog (REST API; stdio MCP bridge).",
        epilog=exit_codes.EXIT_CODE_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"accessionctl {__version__}")
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    common = _common_options()
    epilog = exit_codes.EXIT_CODE_HELP
    raw = argparse.RawDescriptionHelpFormatter

    auth = sub.add_parser("auth", help="authentication commands")
    auth_sub = auth.add_subparsers(dest="auth_command", required=True, metavar="SUBCOMMAND")
    auth_sub.add_parser(
        "check",
        parents=[common],
        help="show the actor, sponsor and effective scopes of the configured token",
        epilog=epilog,
        formatter_class=raw,
    )

    sub.add_parser(
        "mcp",
        parents=[common],
        help="serve the server's MCP tools over stdio (for MCP clients that launch a command)",
        description=(
            "Run a stdio MCP server that proxies every request to <URL>/mcp with the agent "
            "token, so a local MCP client gets exactly the server's tools, resources and "
            "rules. Needs only network access to the server. Logs go to stderr (--verbose "
            "logs each request); stdout carries the MCP protocol."
        ),
        epilog=epilog,
        formatter_class=raw,
    )

    catalog_commands.add_parsers(sub, common, epilog, raw)
    scan_commands.add_parsers(sub, common, epilog, raw)
    metadata_commands.add_parsers(sub, common, epilog, raw)
    activity_commands.add_parsers(sub, common, epilog, raw)
    proposal_commands.add_parsers(sub, common, epilog, raw)

    catalog = sub.add_parser("catalog", help="catalog commands")
    catalog_sub = catalog.add_subparsers(
        dest="catalog_command", required=True, metavar="SUBCOMMAND"
    )
    add = catalog_sub.add_parser(
        "add",
        parents=[common],
        help="create a Work/Release/Holding from a JSON file (POST /catalog-entries)",
        epilog=epilog,
        formatter_class=raw,
    )
    add.add_argument(
        "--file", required=True, metavar="PATH|-", help="entry JSON file, or - for stdin"
    )
    add.add_argument(
        "--dry-run",
        action="store_true",
        help="validate and show the would-be result; nothing is written",
    )
    add.add_argument(
        "--idempotency-key",
        metavar="KEY",
        help="reuse a key to make a retry safe (default: a fresh UUID, printed to stderr)",
    )
    catalog_commands.add_review_fallback(add)
    return parser


def _load_entry(path: str) -> JsonObject:
    return catalog_commands.load_json_object(path, "entry file")


_emit = catalog_commands.emit


def _cmd_auth_check(args: argparse.Namespace, client: AccessionClient) -> None:
    resp = operations.auth_me(client)
    _emit(args, resp, render.render_auth(resp.body))


def _cmd_catalog_add(args: argparse.Namespace, client: AccessionClient) -> None:
    resp = operations.create_catalog_entry(
        client,
        args.entry,
        idempotency_key=args.key,
        dry_run=args.dry_run,
        review_fallback=catalog_commands.review_fallback(args),
    )
    human = (
        ""
        if resp.status == 202
        else render.render_catalog_add(
            resp.body, args.key, replayed=resp.replayed, base_url=args.base_url
        )
    )
    _emit(args, resp, human)


_HANDLERS: dict[tuple[str, ...], Callable[[argparse.Namespace, AccessionClient], None]] = {
    ("auth", "check"): _cmd_auth_check,
    ("catalog", "add"): _cmd_catalog_add,
    **catalog_commands.HANDLERS,
    **scan_commands.HANDLERS,
    **metadata_commands.HANDLERS,
    **activity_commands.HANDLERS,
    **proposal_commands.HANDLERS,
}


def _handler_key(args: argparse.Namespace) -> tuple[str, ...]:
    explicit: tuple[str, ...] | None = getattr(args, "handler_key", None)
    if explicit is not None:  # nested commands (metadata candidate accept) name their handler
        return explicit
    sub = getattr(args, f"{args.command}_command", None)
    return (args.command, sub) if sub else (args.command,)


def _log_stderr(line: str) -> None:
    sys.stderr.write(line + "\n")


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    transport: httpx.BaseTransport | None = None,
) -> int:
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:  # argparse: 0 for --help/--version, 2 for usage errors
        return exc.code if isinstance(exc.code, int) else exit_codes.USAGE

    try:
        settings = resolve_settings(args.api_url, args.token_file, env)
        if args.command == "mcp":
            for warning in settings.warnings:
                sys.stderr.write(f"warning: {warning}\n")
            from accessionctl import mcp_bridge  # the SDK import is only paid by this command

            return mcp_bridge.run(settings, verbose=args.verbose)
        if args.command == "catalog":
            args.entry = _load_entry(args.file)
            args.key = operations.validate_idempotency_key(
                args.idempotency_key or operations.new_idempotency_key()
            )
        elif args.command == "scan":
            scan_commands.prepare(args)
        elif args.command in metadata_commands.COMMANDS:
            metadata_commands.prepare(args)
        elif args.command in activity_commands.COMMANDS:
            activity_commands.prepare(args)
        elif args.command in proposal_commands.COMMANDS:
            proposal_commands.prepare(args)
        else:
            catalog_commands.prepare(args)
    except ConfigError as exc:
        sys.stderr.write(f"error: {exc}\n")
        return exc.exit_code
    except (_UsageError, ValueError) as exc:
        sys.stderr.write(f"error: {exc}\n")
        return exit_codes.USAGE

    args.base_url = settings.base_url
    for warning in settings.warnings:
        sys.stderr.write(f"warning: {warning}\n")
    if getattr(args, "key", None):
        sys.stderr.write(f"idempotency-key: {args.key}\n")

    log = _log_stderr if args.verbose else None
    try:
        with AccessionClient(
            settings.base_url, settings.token, transport=transport, log=log
        ) as client:
            _HANDLERS[_handler_key(args)](args, client)
    except ApiError as err:
        sys.stderr.write(render.render_error(err, as_json=args.json) + "\n")
        return err.exit_code
    except _UsageError as exc:  # a usage problem only found while running (no default person)
        sys.stderr.write(f"error: {exc}\n")
        return exit_codes.USAGE
    return int(getattr(args, "exit_override", exit_codes.OK))


def run() -> None:
    sys.exit(main())
