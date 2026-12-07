"""``accession-admin tokens create|list|revoke|rotate|scopes|snippet`` (ADR-0011 §5,
security.md §4.4).

Runs the same ``CreateAgentToken`` / ``RevokeAgentToken`` commands as the REST routes through
the mutation pipeline as ``system:admin-cli``. ``agent_tokens.created_by_user_id`` /
``revoked_by_user_id`` must name an admin: ``--admin USERNAME``, defaulting to the only active
admin when there is exactly one; ``create --sponsor`` defaults the same way. ``create`` and
``rotate`` show the secret exactly once: printed (or as JSON with ``--json``), written to
``--out FILE`` (created ``0600``, never overwritten), or with ``--token-only`` as the only line
on stdout (the summary goes to stderr) so a pipe can carry it straight into a ``0600`` file
without it reaching the terminal (``accession agent add`` in ``install.sh`` relies on this).
``rotate`` and ``scopes`` run the REST routes' commands (``RotateAgentToken`` /
``UpdateAgentToken``), so the same rules apply: never ``admin``, never ``proposals:approve``,
nothing beyond the sponsor's capabilities. ``snippet`` prints what
``GET /agent-tokens/{id}/snippets`` returns (no secret, ``${ACCESSION_TOKEN}``); ``--agent-url``
builds it for the address the agent really uses (for example loopback for an
agent on the server host) even when a base URL is configured.

People are referred to by id or display name; the sponsor by username or id; a token by id,
public id or active name.
"""

from __future__ import annotations

import argparse
import json
import os
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from accession.admin.cli import CliContext, CliError
from accession.admin.commands.base_url import format_app_error
from accession.config import effective_base_url
from accession.db.models import AgentToken, Person, User
from accession.errors import AppError
from accession.mcp.mount import mcp_enabled_in
from accession.security.actor import Permission, Role
from accession.services.agent_snippets import snippet_document
from accession.services.agent_tokens import (
    CreateAgentToken,
    RevokeAgentToken,
    RotateAgentToken,
    TokenAlreadyRevoked,
    TokenGrant,
    TokenSpec,
    TokenStatus,
    UpdateAgentToken,
    get_token_view,
    list_token_views,
)
from accession.services.app_settings import stored_base_url
from accession.services.pipeline import MutationOptions


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser("tokens", help="issue, list and revoke agent tokens")
    sub = parser.add_subparsers(title="actions", metavar="ACTION")

    create = sub.add_parser("create", help="issue a token (the secret is printed once)")
    create.add_argument("--name", required=True, help="agent name, e.g. malcador")
    create.add_argument(
        "--sponsor", help="sponsoring user (username or id; default: the only active admin)"
    )
    create.add_argument(
        "--scope", action="append", default=[], required=True, help="scope (repeatable)"
    )
    create.add_argument(
        "--grant",
        action="append",
        default=[],
        metavar="PERSON[:view|edit]",
        help="profile grant (repeatable; default permission view)",
    )
    create.add_argument("--default-person", help="default person (must be granted)")
    expiry = create.add_mutually_exclusive_group()
    expiry.add_argument("--expires-in-days", type=int, help="expire after N days")
    expiry.add_argument("--expires-at", help="ISO 8601 expiry, e.g. 2027-11-07T00:00:00Z")
    create.add_argument("--description")
    create.add_argument("--admin", help="issuing admin username (default: the only admin)")
    create.add_argument("--dry-run", action="store_true", help="validate only")
    _secret_output(create)
    create.set_defaults(handler=run_create)

    listing = sub.add_parser("list", help="list tokens (never shows secrets)")
    listing.add_argument("--status", choices=[s.value for s in TokenStatus])
    listing.add_argument("--json", action="store_true")
    listing.set_defaults(handler=run_list)

    revoke = sub.add_parser("revoke", help="revoke a token (takes effect on the next request)")
    revoke.add_argument("token", help="token id, public id or active name")
    revoke.add_argument("--reason")
    revoke.add_argument("--admin", help="revoking admin username (default: the only admin)")
    revoke.set_defaults(handler=run_revoke)

    rotate = sub.add_parser(
        "rotate", help="issue a new secret for a token (the old one stops working at once)"
    )
    rotate.add_argument("token", help="token id, public id or active name")
    _secret_output(rotate)
    rotate.set_defaults(handler=run_rotate)

    scopes = sub.add_parser("scopes", help="show or change a token's scopes (never admin)")
    scopes.add_argument("token", help="token id, public id or active name")
    change = scopes.add_mutually_exclusive_group()
    change.add_argument("--set", metavar="A,B,C", help="replace the scopes")
    change.add_argument("--add", metavar="A,B", help="add scopes")
    change.add_argument("--remove", metavar="A,B", help="remove scopes")
    scopes.add_argument("--json", action="store_true")
    scopes.set_defaults(handler=run_scopes)

    snippet = sub.add_parser(
        "snippet", help="print the MCP client config for a token (no secret in it)"
    )
    snippet.add_argument("token", help="token id, public id or active name")
    snippet.add_argument(
        "--format",
        choices=("hermes", "hermes-http", "json"),
        default="hermes",
        help="hermes: the Hermes config.yaml entries; hermes-http: only the HTTP entry, as "
        "plain YAML; json: the whole endpoint document",
    )
    url = snippet.add_mutually_exclusive_group()
    url.add_argument(
        "--base-url", help="origin to use when no base URL is configured (no trailing slash)"
    )
    url.add_argument(
        "--agent-url",
        help="origin the agent uses, even when a base URL is configured "
        "(e.g. http://127.0.0.1:8080 for an agent on the server host)",
    )
    snippet.set_defaults(handler=run_snippet)

    parser.set_defaults(handler=lambda args, ctx: _usage(parser))


def _secret_output(parser: argparse.ArgumentParser) -> None:
    where = parser.add_mutually_exclusive_group()
    where.add_argument("--json", action="store_true", help="print the response as JSON")
    where.add_argument(
        "--out",
        metavar="FILE",
        help="write the secret to FILE (a new file, mode 0600) instead of the terminal",
    )
    where.add_argument(
        "--token-only",
        action="store_true",
        help="print only the secret on stdout, for a pipe into a 0600 file (summary on stderr)",
    )


def _usage(parser: argparse.ArgumentParser) -> int:
    parser.print_help()
    return 2


# --------------------------------------------------------------------------- lookups


def _admin_id(session: Session, username: str | None) -> str:
    if username is not None:
        row = session.scalar(select(User).where(User.username == username.strip().lower()))
        if row is None or row.role != Role.ADMIN.value or not row.is_active:
            raise CliError(f"--admin {username!r} is not an active admin")
        return row.id
    admins = session.scalars(
        select(User.id).where(User.role == Role.ADMIN.value, User.is_active == 1)
    ).all()
    if len(admins) != 1:
        raise CliError("pass --admin USERNAME (there is not exactly one active admin)")
    return admins[0]


def _sponsor_id(session: Session, ref: str | None) -> str:
    if ref is not None:
        return _user_id(session, ref)
    admins = session.scalars(
        select(User.id).where(User.role == Role.ADMIN.value, User.is_active == 1)
    ).all()
    if len(admins) != 1:
        raise CliError("pass --sponsor USERNAME (there is not exactly one active admin)")
    return admins[0]


def _user_id(session: Session, ref: str) -> str:
    row = session.scalar(
        select(User.id).where(or_(User.id == ref, User.username == ref.strip().lower()))
    )
    if row is None:
        raise CliError(f"no user {ref!r}")
    return row


def _person_id(session: Session, ref: str) -> str:
    rows = session.scalars(
        select(Person.id).where(
            or_(Person.id == ref, func.lower(Person.display_name) == ref.strip().lower())
        )
    ).all()
    if len(rows) != 1:
        raise CliError(f"no person {ref!r}")
    return rows[0]


def _token_id(session: Session, ref: str) -> str:
    rows = session.scalars(
        select(AgentToken.id).where(
            or_(
                AgentToken.id == ref,
                AgentToken.public_id == ref,
                (AgentToken.name == ref) & AgentToken.revoked_at.is_(None),
            )
        )
    ).all()
    if len(rows) != 1:
        raise CliError(f"no token {ref!r}")
    return rows[0]


def _parse_grant(session: Session, value: str) -> TokenGrant:
    ref, sep, permission = value.rpartition(":")
    if not sep or permission not in ("view", "edit"):
        ref, permission = value, "view"
    return TokenGrant(_person_id(session, ref), cast(Permission, permission))


def _expiry(args: argparse.Namespace) -> datetime | None:
    if args.expires_in_days is not None:
        if args.expires_in_days < 1:
            raise CliError("--expires-in-days must be at least 1")
        return datetime.now(UTC) + timedelta(days=args.expires_in_days)
    if args.expires_at is not None:
        try:
            value = datetime.fromisoformat(args.expires_at.replace("Z", "+00:00"))
        except ValueError as exc:
            raise CliError(f"--expires-at: {exc}") from exc
        if value.tzinfo is None:
            raise CliError("--expires-at needs a time zone, e.g. 2027-11-07T00:00:00Z")
        return value
    return None


# --------------------------------------------------------------------------- actions


def run_create(args: argparse.Namespace, ctx: CliContext) -> int:
    with ctx.database.read() as session:
        admin_id = _admin_id(session, args.admin)
        spec = TokenSpec(
            name=args.name,
            description=args.description,
            sponsor_user_id=_sponsor_id(session, args.sponsor),
            scopes=list(dict.fromkeys(args.scope)),
            person_grants=[_parse_grant(session, g) for g in args.grant],
            default_person_id=(
                _person_id(session, args.default_person) if args.default_person else None
            ),
            expires_at=_expiry(args),
        )
    try:
        outcome = ctx.pipeline().run(
            CreateAgentToken(spec, created_by_user_id=admin_id),
            ctx.actor,
            MutationOptions(operation="CLI tokens create", dry_run=args.dry_run),
        )
    except AppError as exc:
        raise CliError(format_app_error(exc)) from exc
    return _show_secret(args, ctx, outcome.body, dry_run=args.dry_run)


def _write_secret(path: str, secret: str) -> None:
    """A new file, mode 0600 from the first byte; an existing path is never overwritten."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError as exc:
        raise CliError(f"--out {path!r} already exists; choose a new file") from exc
    except OSError as exc:
        raise CliError(f"cannot write --out: {exc.strerror or exc.__class__.__name__}") from exc
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(secret + "\n")


def _show_secret(
    args: argparse.Namespace, ctx: CliContext, body: dict[str, Any], *, dry_run: bool = False
) -> int:
    """``create``/``rotate`` output: the secret printed once, as ``--json``, or in ``--out``."""
    view = body["agent_token"]
    summary = f"agent:{view['name']}  id={view['id']}  scopes={','.join(view['scopes'])}"
    if args.token_only:
        # The secret alone on stdout (one line) for a pipe; everything else on stderr.
        print(summary, file=ctx.err)
        if dry_run:
            print("dry run: nothing was created", file=ctx.err)
            return 0
        ctx.print(body["token"])
        return 0
    if args.out is not None and not dry_run:
        _write_secret(args.out, body["token"])
        ctx.print(summary)
        ctx.print(f"token written to {args.out} (mode 0600); it cannot be displayed again")
        return 0
    if args.json:
        ctx.print(json.dumps(body, indent=2, sort_keys=True))
        return 0
    ctx.print(summary)
    if dry_run:
        ctx.print("dry run: nothing was created")
        return 0
    ctx.print("token (shown once; store it now, it cannot be displayed again):")
    ctx.print(body["token"])
    return 0


def run_list(args: argparse.Namespace, ctx: CliContext) -> int:
    with ctx.database.read() as session:
        items, total = list_token_views(
            session,
            status=TokenStatus(args.status) if args.status else None,
            limit=1000,
            offset=0,
        )
    if args.json:
        ctx.print(json.dumps({"items": items, "total": total}, indent=2, sort_keys=True))
        return 0
    if not items:
        ctx.print("no agent tokens")
        return 0
    for t in items:
        ctx.print(
            f"{t['id']}  {t['public_id']}  agent:{t['name']}  {t['status']}  "
            f"sponsor={t['sponsor']['username']}  scopes={','.join(t['scopes'])}  "
            f"expires={t['expires_at'] or 'never'}  last_used={t['last_used_at'] or 'never'}"
        )
    return 0


def run_revoke(args: argparse.Namespace, ctx: CliContext) -> int:
    with ctx.database.read() as session:
        admin_id = _admin_id(session, args.admin)
        token_id = _token_id(session, args.token)
    try:
        outcome = ctx.pipeline().run(
            RevokeAgentToken(token_id, revoked_by_user_id=admin_id, reason=args.reason),
            ctx.actor,
            MutationOptions(operation="CLI tokens revoke"),
        )
        view = outcome.body
    except TokenAlreadyRevoked as repeat:
        view = repeat.view
    except AppError as exc:
        raise CliError(format_app_error(exc)) from exc
    ctx.print(f"agent:{view['name']} ({view['id']}) {view['status']} at {view['revoked_at']}")
    return 0


def run_rotate(args: argparse.Namespace, ctx: CliContext) -> int:
    with ctx.database.read() as session:
        token_id = _token_id(session, args.token)
    try:
        outcome = ctx.pipeline().run(
            RotateAgentToken(token_id), ctx.actor, MutationOptions(operation="CLI tokens rotate")
        )
    except AppError as exc:
        raise CliError(format_app_error(exc)) from exc
    return _show_secret(args, ctx, outcome.body)


def _scope_list(value: str) -> list[str]:
    return [part.strip() for part in value.split(",") if part.strip()]


def run_scopes(args: argparse.Namespace, ctx: CliContext) -> int:
    with ctx.database.read() as session:
        token_id = _token_id(session, args.token)
        view = get_token_view(session, token_id)
    assert view is not None
    current: list[str] = list(view["scopes"])
    wanted: list[str] | None = None
    if args.set is not None:
        wanted = _scope_list(args.set)
    elif args.add is not None:
        wanted = list(dict.fromkeys([*current, *_scope_list(args.add)]))
    elif args.remove is not None:
        drop = set(_scope_list(args.remove))
        wanted = [scope for scope in current if scope not in drop]
    if wanted is not None:
        try:
            outcome = ctx.pipeline().run(
                UpdateAgentToken(token_id, {"scopes": wanted}, if_match=None),
                ctx.actor,
                MutationOptions(operation="CLI tokens scopes"),
            )
        except AppError as exc:
            raise CliError(format_app_error(exc)) from exc
        view = outcome.body
    if args.json:
        ctx.print(json.dumps(view, indent=2, sort_keys=True))
        return 0
    ctx.print(f"agent:{view['name']}  id={view['id']}  scopes={','.join(view['scopes'])}")
    if view["effective_scopes"] != view["scopes"]:
        ctx.print(f"effective (limited by the sponsor): {','.join(view['effective_scopes'])}")
    return 0


def _origin(value: str) -> str:
    """``--agent-url``: an http(s) origin (scheme, host, optional port), no path."""
    url = value.strip().rstrip("/")
    scheme, sep, rest = url.partition("://")
    if not sep or scheme not in ("http", "https") or not rest or any(c in rest for c in "/?#@ "):
        raise CliError(
            f"--agent-url must be an http(s) origin such as http://127.0.0.1:8080: {value!r}"
        )
    return url


def run_snippet(args: argparse.Namespace, ctx: CliContext) -> int:
    with ctx.database.read() as session:
        token_id = _token_id(session, args.token)
        view = get_token_view(session, token_id)
        assert view is not None
        configured = effective_base_url(ctx.settings, stored_base_url(session))
        mcp_enabled = mcp_enabled_in(ctx.settings, session)
    if args.agent_url:
        base_url: str | None = _origin(args.agent_url)
    else:
        base_url = configured or (args.base_url.rstrip("/") if args.base_url else None)
    if base_url is None:
        raise CliError(
            "no base URL is configured; pass --base-url https://catalog.example.lan "
            "or run `accession-admin set-base-url URL`"
        )
    document = snippet_document(
        view, base_url, configured=configured is not None, mcp_enabled=mcp_enabled
    )
    if args.format == "json":
        ctx.print(json.dumps(document, indent=2, sort_keys=True))
        return 0
    by_kind = {item["kind"]: item for item in document["snippets"]}
    if args.format == "hermes-http":
        ctx.print(by_kind["hermes_http"]["text"].rstrip("\n"))
        return 0
    if not document["mcp_enabled"]:
        ctx.print("# note: MCP is switched off (MCP_ENABLED or Settings); turn it on to connect")
    for kind in ("hermes_http", "hermes_stdio"):
        item = by_kind[kind]
        ctx.print(f"# {item['title']} -> {item['target']}")
        ctx.print(item["text"].rstrip("\n"))
        ctx.print()
    ctx.print(f"# {document['token_env_var']} holds the token secret; it is not shown here")
    return 0
