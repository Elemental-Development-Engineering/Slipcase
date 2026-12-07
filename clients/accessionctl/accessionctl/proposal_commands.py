"""M6 commands: ``proposal`` (create, list, show, withdraw) and ``changes`` (the change feed).

Contract: api-contract sections 13.3-13.7. The server owns every rule; this module only builds
requests. ``proposal create --file`` takes exactly the ``details.proposal`` object of a
``REVIEW_REQUIRED`` error, so an agent can resubmit it unchanged. ``changes --follow`` polls with
the returned cursor until Ctrl-C (exit 0); in ``--json`` mode it prints one event per line.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from collections.abc import Callable
from typing import Any

from accessionctl import catalog_commands as cc
from accessionctl import operations, render
from accessionctl.client import AccessionClient, ApiError, JsonObject
from accessionctl.render import clean

COMMANDS = frozenset({"proposal", "changes"})
STATUSES = ("PENDING", "APPROVED", "REJECTED", "WITHDRAWN")
PROPOSALS = "/api/v1/proposals"
CHANGES = "/api/v1/changes"
DEFAULT_INTERVAL = 5.0
PAGE_DELAY = 0.2  # minimum pause between catch-up pages
RETRY_BASE = 1.0
BACKOFF_CAP = 60.0
RETRY_AFTER_CAP = 300.0

Handler = Callable[[argparse.Namespace, AccessionClient], None]


def _sleep(seconds: float) -> None:  # a seam for tests
    time.sleep(seconds)


# --- parsers -----------------------------------------------------------------------------


def add_parsers(
    top: Any,
    common: argparse.ArgumentParser,
    epilog: str,
    raw: type[argparse.HelpFormatter],
) -> None:
    def leaf(sub: Any, name: str, help_text: str) -> argparse.ArgumentParser:
        return cc._leaf(sub, name, common, epilog, raw, help_text)

    prop = top.add_parser("proposal", help="change proposals (file, list, show, withdraw)")
    psub = prop.add_subparsers(dest="proposal_command", required=True, metavar="SUBCOMMAND")

    p = leaf(
        psub,
        "create",
        "file a proposal from a JSON file (POST /proposals); accepts the details.proposal "
        "object of a REVIEW_REQUIRED error unchanged",
    )
    p.add_argument("--file", required=True, metavar="PATH|-", help="ProposalCreate JSON, or -")
    cc._add_write_options(p)
    p.set_defaults(mutating=True, mode="create")

    p = leaf(psub, "list", "list proposals (GET /proposals)")
    p.add_argument(
        "--status",
        action="append",
        default=[],
        metavar="STATUS",
        help=f"{', '.join(STATUSES)}; repeatable or comma list",
    )
    p.add_argument("--mine", action="store_true", help="only proposals you submitted")
    cc._add_page(p)
    p.set_defaults(mode="list")

    p = leaf(psub, "show", "show one proposal with its per-operation diff")
    p.add_argument("id", metavar="ID", help="proposal id (UUID)")
    p.set_defaults(mode="show")

    p = leaf(psub, "withdraw", "withdraw your own pending proposal")
    p.add_argument("id", metavar="ID", help="proposal id (UUID)")
    p.add_argument(
        "--expected-revision",
        type=int,
        metavar="N",
        help="the proposal revision you read; a stale value exits 5 (default: no precondition)",
    )
    p.add_argument("--note", metavar="TEXT", help="reason, kept as the review note")
    cc._add_write_options(p)
    p.set_defaults(mutating=True, mode="withdraw")

    p = leaf(
        top,
        "changes",
        "read the change feed (GET /changes); prints next_cursor so you can resume",
    )
    p.add_argument("--cursor", metavar="C", help="resume after this cursor (opaque)")
    p.add_argument("--limit", type=int, metavar="N", help="page size (1-200, default 50)")
    p.add_argument(
        "--entity-type", action="append", default=[], metavar="T", help="e.g. holding,release"
    )
    p.add_argument("--work-id", metavar="ID", help="only changes under this Work")
    p.add_argument(
        "--follow",
        action="store_true",
        help="keep polling with the returned cursor until Ctrl-C "
        "(with --json: one JSON event per line)",
    )
    p.add_argument(
        "--interval",
        type=float,
        metavar="SECONDS",
        help=f"poll interval for --follow (default {DEFAULT_INTERVAL:g})",
    )
    p.set_defaults(mode="changes")


def prepare(args: argparse.Namespace) -> None:
    if getattr(args, "mutating", False):
        args.key = operations.validate_idempotency_key(
            args.idempotency_key or operations.new_idempotency_key()
        )
        args.dry_run = bool(args.dry_run)
    mode = args.mode
    if mode == "create":
        args.proposal = cc.load_json_object(args.file, "proposal file")
    elif mode == "list":
        statuses = [s.strip().upper() for raw in args.status for s in raw.split(",") if s.strip()]
        bad = [s for s in statuses if s not in STATUSES]
        if bad:
            raise cc.UsageError(f"unknown status {bad[0]!r}; choose from {', '.join(STATUSES)}")
        args.statuses = statuses
    elif mode == "withdraw":
        if args.expected_revision is not None and args.expected_revision < 0:
            raise cc.UsageError("--expected-revision must be a revision number")
    elif mode == "changes":
        if args.interval is not None and not args.follow:
            raise cc.UsageError("--interval only applies with --follow")
        if args.interval is not None and args.interval <= 0:
            raise cc.UsageError("--interval must be greater than 0")
        if args.limit is not None and not 1 <= args.limit <= 200:
            raise cc.UsageError("--limit must be between 1 and 200")


# --- rendering ---------------------------------------------------------------------------


def _actor(value: Any) -> str:
    if isinstance(value, dict):
        return clean(value.get("label") or value.get("id"))
    return clean(value)


def _short(value: Any, width: int = 60) -> str:
    text = (
        value if isinstance(value, str) else json.dumps(value, sort_keys=True, ensure_ascii=False)
    )
    text = clean(text)
    return text if len(text) <= width else text[: width - 1] + "..."


def render_proposal(body: JsonObject, base_url: str = "") -> str:
    """Status, reasons and the per-operation diff (field / original / current / proposed)."""
    lines = [
        f"proposal {clean(body.get('id'))}  {clean(body.get('status'))}"
        + ("  STALE" if body.get("stale") else ""),
        f"  origin: {clean(body.get('origin'))}   submitter: {_actor(body.get('submitter'))}"
        + (f"   sponsor: {_actor(body['sponsor'])}" if body.get("sponsor") else ""),
    ]
    if body.get("rationale"):
        lines.append(f"  rationale: {clean(body['rationale'])}")
    reasons = ", ".join(clean(r) for r in body.get("review_reasons") or [])
    lines.append(f"  review reasons: {reasons or '-'}")
    if body.get("stale"):
        lines.append("  stale: a target changed since this was filed; approval as-is would 409")
    for op in body.get("operations") or []:
        if not isinstance(op, dict):
            continue
        target = (
            f" {clean(op.get('target_entity_type'))} {clean(op.get('target_id'))}"
            if op.get("target_id")
            else ""
        )
        stale = "  STALE" if op.get("stale") else ""
        lines.append(f"  [{clean(op.get('seq'))}] {clean(op.get('command'))}{target}{stale}")
        if op.get("expected_revision") is not None:
            lines.append(
                f"      revision: expected {clean(op['expected_revision'])}, "
                f"now {clean(op.get('current_revision'))}"
            )
        for d in op.get("diff") or []:
            if isinstance(d, dict):
                lines.append(
                    f"      {clean(d.get('field'))}: original {_short(d.get('original'))}"
                    f" | current {_short(d.get('current'))}"
                    f" | proposed {_short(d.get('proposed'))}"
                )
        if op.get("result"):
            lines.append(f"      result: {_short(op['result'], 100)}")
    if body.get("review_note"):
        lines.append(f"  review note: {clean(body['review_note'])}")
    if body.get("reviewer"):
        lines.append(f"  reviewer: {_actor(body['reviewer'])}  at {clean(body.get('reviewed_at'))}")
    lines.append(f"  revision: {clean(body.get('revision'))}")
    if body.get("ui_url"):
        lines.append(f"  review at: {render.display_url(body['ui_url'], base_url)}")
    lines.extend(render._warnings(body))
    return "\n".join(lines)


def render_proposal_page(body: JsonObject) -> str:
    items = [i for i in body.get("items") or [] if isinstance(i, dict)]
    lines = [
        f"{len(items)} of {clean(body.get('total'))} proposals "
        f"(offset {clean(body.get('offset', 0))})"
    ]
    for i in items:
        cmds = ",".join(clean(c) for c in i.get("commands") or [])
        lines.append(
            f"{clean(i.get('id'))}  {clean(i.get('status')):<9} "
            f"{cmds or '-'} x{clean(i.get('operation_count'))}"
            f"{'  STALE' if i.get('stale') else ''}  by {_actor(i.get('submitter'))}"
        )
        if i.get("rationale"):
            lines.append(f"    {_short(i['rationale'], 100)}")
    return "\n".join(lines)


def render_event(e: JsonObject) -> str:
    who = _actor(e.get("actor"))
    return (
        f"{clean(e.get('occurred_at'))}  {clean(e.get('action'))}  "
        f"{clean(e.get('entity_type'))} {clean(e.get('entity_id'))}  {who}"
        + (f"  proposal {clean(e['proposal_id'])}" if e.get("proposal_id") else "")
        + (f"  - {clean(e['summary'])}" if e.get("summary") else "")
    )


def render_changes(body: JsonObject) -> str:
    items = [i for i in body.get("items") or [] if isinstance(i, dict)]
    lines = [render_event(e) for e in items] or ["no changes"]
    lines.append(f"next cursor: {clean(body.get('next_cursor'))}")
    if body.get("has_more"):
        lines.append("more available: rerun with --cursor to continue")
    return "\n".join(lines)


# --- handlers ----------------------------------------------------------------------------


def _cmd_create(args: argparse.Namespace, client: AccessionClient) -> None:
    resp = operations.create_proposal(
        client, args.proposal, idempotency_key=args.key, dry_run=args.dry_run
    )
    human = render_proposal(resp.body, args.base_url)
    if args.dry_run:
        human = "DRY RUN: nothing was filed.\n" + human
    if resp.replayed:
        human += "\n(replayed stored result; no second write)"
    cc.emit(args, resp, human + f"\nidempotency key: {args.key}")


def _cmd_list(args: argparse.Namespace, client: AccessionClient) -> None:
    params: operations.Params = {}
    if args.statuses:
        params["status"] = ",".join(args.statuses)
    if args.mine:
        params["mine"] = "true"
    resp = operations.read(client, PROPOSALS, cc._page_params(args, params))
    cc.emit(args, resp, render_proposal_page(resp.body))


def _cmd_show(args: argparse.Namespace, client: AccessionClient) -> None:
    resp = operations.read(client, operations.path_of(PROPOSALS + "/{}", args.id))
    cc.emit(args, resp, render_proposal(resp.body, args.base_url))


def _cmd_withdraw(args: argparse.Namespace, client: AccessionClient) -> None:
    resp = operations.withdraw_proposal(
        client,
        args.id,
        args.note,
        idempotency_key=args.key,
        dry_run=args.dry_run,
        if_match=args.expected_revision,
    )
    head = "DRY RUN: nothing was withdrawn.\n" if args.dry_run else "Proposal withdrawn.\n"
    cc.emit(
        args,
        resp,
        head + render_proposal(resp.body, args.base_url) + f"\nidempotency key: {args.key}",
    )


def _changes_params(args: argparse.Namespace, cursor: str | None) -> operations.Params:
    params: operations.Params = {}
    if cursor:
        params["cursor"] = cursor
    if args.limit is not None:
        params["limit"] = args.limit
    types = cc._csv(args.entity_type)
    if types:
        params["entity_type"] = types
    if args.work_id:
        params["work_id"] = args.work_id
    return params


def _cmd_changes(args: argparse.Namespace, client: AccessionClient) -> None:
    if not args.follow:
        resp = operations.read(client, CHANGES, _changes_params(args, args.cursor))
        cc.emit(args, resp, render_changes(resp.body))
        return
    interval = args.interval if args.interval is not None else DEFAULT_INTERVAL
    cursor: str | None = args.cursor
    failures = 0
    try:
        while True:
            try:
                body = operations.read(client, CHANGES, _changes_params(args, cursor)).body
            except ApiError as exc:
                if not _retryable(exc):
                    raise
                failures += 1
                delay = _retry_delay(exc, failures)
                sys.stderr.write(
                    f"retrying in {delay:g}s after {exc.code} (HTTP {exc.status or 'network'})\n"
                )
                _sleep(delay)
                continue
            failures = 0
            for event in body.get("items") or []:
                if args.json:
                    line = json.dumps(event, sort_keys=True, ensure_ascii=False)
                else:
                    line = render_event(event) if isinstance(event, dict) else clean(event)
                sys.stdout.write(line + "\n")
            sys.stdout.flush()
            if isinstance(body.get("next_cursor"), str):
                cursor = body["next_cursor"]
            _sleep(interval if not body.get("has_more") else PAGE_DELAY)
    except KeyboardInterrupt:
        # Ctrl-C is the normal way out: exit 0 (stderr keeps NDJSON clean).
        pass
    finally:
        sys.stderr.write(f"stopped; resume with: --cursor {cursor}\n" if cursor else "stopped\n")


def _retryable(exc: ApiError) -> bool:
    """A network failure while sending, a 429 or a 5xx. A request that could not be built
    (``sent`` is false) fails identically every time, so it is not retried (R2-03)."""
    if exc.status == 0:
        return exc.sent
    return exc.status == 429 or exc.status >= 500


def _retry_delay(exc: ApiError, failures: int) -> float:
    """Capped exponential backoff; a numeric ``Retry-After`` wins, kept between the base delay
    and its cap so ``0`` or a negative value cannot spin. A non-finite one (``nan``, ``inf``)
    is ignored in favour of the backoff (R2-03)."""
    if exc.retry_after:
        try:
            seconds = float(exc.retry_after)
        except ValueError:
            seconds = math.nan
        if math.isfinite(seconds):
            return min(max(seconds, RETRY_BASE), RETRY_AFTER_CAP)
    return float(min(RETRY_BASE * 2 ** (failures - 1), BACKOFF_CAP))


HANDLERS: dict[tuple[str, ...], Handler] = {
    ("proposal", "create"): _cmd_create,
    ("proposal", "list"): _cmd_list,
    ("proposal", "show"): _cmd_show,
    ("proposal", "withdraw"): _cmd_withdraw,
    ("changes",): _cmd_changes,
}
