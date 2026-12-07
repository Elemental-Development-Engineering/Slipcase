"""M5 commands: ``activity`` (log, list, show, update, summary) and ``people list``.

Contract: api-contract section 12. The server owns every rule; this module only builds
requests. Two rules are the CLI's own and worth stating:

* **No invented dates.** ``started_on`` / ``completed_on`` are sent only when the caller gave
  them (``--started-on`` / ``--completed-on``). "Mark as read" without a date sends none.
* **No write without a unique Work.** A ``WORK`` argument that is not an id is searched; zero or
  several matches write nothing (several: the candidates are listed and the exit code is 2).
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Callable, Sequence
from datetime import date
from typing import Any

from accessionctl import catalog_commands as cc
from accessionctl import exit_codes, operations, render
from accessionctl import render_catalog as rc
from accessionctl.client import AccessionClient, ApiError, ApiResponse, JsonObject
from accessionctl.render import clean

COMMANDS = frozenset({"activity", "people"})

READ_STATES = ("COMPLETED", "READING", "WANT_TO_READ", "PAUSED", "DID_NOT_FINISH")
WATCH_STATES = ("COMPLETED", "WATCHING", "PLAN_TO_WATCH", "STOPPED")
ALL_STATES = tuple(dict.fromkeys((*READ_STATES, *WATCH_STATES)))
TERMINAL_STATES = ("COMPLETED", "DID_NOT_FINISH", "STOPPED")
SORTS = ("-activity_on", "activity_on", "-completed_on", "-started_on", "-created_at")
_STATE_ALIASES = {"DNF": "DID_NOT_FINISH"}
_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CLEARABLE = {
    "started_on": "started_on",
    "completed_on": "completed_on",
    "release": "release_id",
    "holding": "holding_id",
}

SESSIONS = "/api/v1/activity-sessions"

Handler = Callable[[argparse.Namespace, AccessionClient], None]


# --- argument types ----------------------------------------------------------------------


def _day(value: str) -> str:
    """A full calendar date YYYY-MM-DD (the server alone decides if it is too far ahead)."""
    if not _DATE.match(value):
        raise argparse.ArgumentTypeError(f"{value!r} is not a date (use YYYY-MM-DD)")
    try:
        date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{value!r} is not a real calendar date") from None
    return value


def _state_type(allowed: Sequence[str]) -> Callable[[str], str]:
    def parse(value: str) -> str:
        state = _STATE_ALIASES.get(value.strip().upper(), value.strip().upper())
        if state not in allowed:
            raise argparse.ArgumentTypeError(
                f"{value!r} is not a state here; choose from {', '.join(allowed)} "
                "(DNF = DID_NOT_FINISH)"
            )
        return state

    return parse


def _states_csv(values: Sequence[str]) -> str:
    parse = _state_type(ALL_STATES)
    return ",".join(parse(item) for raw in values for item in raw.split(",") if item.strip())


# --- parsers -----------------------------------------------------------------------------


def _add_log_flags(p: argparse.ArgumentParser, states: Sequence[str], verb: str) -> None:
    p.add_argument(
        "work",
        metavar="WORK",
        nargs="?",
        help="Work id, or a title/ISBN that matches one Work (or give it as --work)",
    )
    p.add_argument(
        "--work",
        dest="work_option",
        metavar="ID",
        help="the Work, instead of the WORK argument (exactly one of the two)",
    )
    p.add_argument("--person", metavar="ID", help="person id (default: the token's/your person)")
    p.add_argument(
        "--state",
        type=_state_type(states),
        default="COMPLETED",
        metavar="STATE",
        help=f"one of {', '.join(states)} (default COMPLETED; DNF = DID_NOT_FINISH)",
    )
    p.add_argument(
        "--started-on",
        "--started",
        dest="started_on",
        type=_day,
        metavar="YYYY-MM-DD",
        help="start date; omitted unless given (the server never invents one)",
    )
    p.add_argument(
        "--completed-on",
        "--finished",
        dest="completed_on",
        type=_day,
        metavar="YYYY-MM-DD",
        help=f"date you {verb} it; omitted unless given. Only for COMPLETED, "
        "DID_NOT_FINISH or STOPPED",
    )
    p.add_argument("--release", metavar="ID", help="the edition (Release id) used")
    p.add_argument("--holding", metavar="ID", help="the copy (Holding id) used")
    p.add_argument(
        "--complete-open",
        action="store_true",
        help="if the person already has an open session on this Work, finish that session: "
        "move it to --state (must be COMPLETED, DID_NOT_FINISH or STOPPED) instead of failing "
        "with exit 5. One request (complete_open: true), so a retry with the same "
        "--idempotency-key replays it",
    )
    p.add_argument(
        "--alongside-open",
        action="store_true",
        help="log this as a separate (typically past) session even if the person has an open "
        "session on this Work, which stays open; needs a terminal --state",
    )
    cc._add_write_options(p)


def add_parsers(
    top: Any,
    common: argparse.ArgumentParser,
    epilog: str,
    raw: type[argparse.HelpFormatter],
) -> None:
    def leaf(sub: Any, name: str, help_text: str, mode: str) -> Any:
        p = cc._leaf(sub, name, common, epilog, raw, help_text)
        p.set_defaults(handler_key=(sub_name(sub), name), mode=mode)
        return p

    def sub_name(sub: Any) -> str:
        return "people" if sub is psub else "activity"

    act = top.add_parser("activity", help="reading and viewing history (per person)")
    asub = act.add_subparsers(dest="activity_command", required=True, metavar="SUBCOMMAND")
    people = top.add_parser("people", help="people (household profiles)")
    psub = people.add_subparsers(dest="people_command", required=True, metavar="SUBCOMMAND")

    p = leaf(asub, "log-read", "log a book as read/reading/... (POST /activity-sessions)", "log")
    _add_log_flags(p, READ_STATES, "finished")
    p.set_defaults(mutating=True, work_types="BOOK")

    p = leaf(
        asub,
        "log-watch",
        "log a film or TV series as watched/watching/... (TV is series-level: COMPLETED means "
        "the series as a whole, never seasons or episodes)",
        "log",
    )
    _add_log_flags(p, WATCH_STATES, "finished watching")
    p.set_defaults(mutating=True, work_types="FILM,TV_SERIES")

    p = leaf(asub, "list", "list activity sessions (only people you may view)", "list")
    p.add_argument("--person", action="append", default=[], metavar="ID", help="repeatable")
    p.add_argument("--work", metavar="ID", help="Work id (the Work's timeline)")
    p.add_argument(
        "--state", action="append", default=[], metavar="STATE", help="state or comma list"
    )
    p.add_argument(
        "--work-type", action="append", default=[], metavar="TYPE", help="BOOK, FILM, TV_SERIES"
    )
    p.add_argument(
        "--current", action="store_true", help="only each person's current session per Work"
    )
    p.add_argument(
        "--completed-year",
        type=int,
        metavar="YEAR",
        help="sessions completed in this year (household time zone)",
    )
    for flag in ("started-from", "started-to", "completed-from", "completed-to"):
        p.add_argument(f"--{flag}", type=_day, metavar="YYYY-MM-DD")
    p.add_argument(
        "--sort",
        choices=SORTS,
        help="use --sort=-started_on form for descending; default -activity_on",
    )
    cc._add_page(p)

    p = leaf(asub, "show", "show one session (GET /activity-sessions/ID)", "show")
    p.add_argument("id", metavar="ID", help="activity session id")

    p = leaf(asub, "update", "change a session's state, dates or context (PATCH)", "update")
    p.add_argument("id", metavar="ID", help="activity session id")
    p.add_argument(
        "--state",
        type=_state_type(ALL_STATES),
        metavar="STATE",
        help="must be one of the session's allowed_transitions",
    )
    p.add_argument("--started-on", "--started", dest="started_on", type=_day, metavar="YYYY-MM-DD")
    p.add_argument(
        "--completed-on", "--finished", dest="completed_on", type=_day, metavar="YYYY-MM-DD"
    )
    p.add_argument("--release", metavar="ID")
    p.add_argument("--holding", metavar="ID")
    p.add_argument(
        "--clear",
        action="append",
        default=[],
        choices=sorted(_CLEARABLE),
        metavar="FIELD",
        help="send an explicit null: started_on, completed_on, release, holding; repeatable",
    )
    cc._add_if_match(p, required=True)
    cc._add_write_options(p)
    p.set_defaults(mutating=True)

    p = leaf(
        asub, "set-state", "move a session to a new state (reads the revision first)", "update"
    )
    p.add_argument("id", metavar="ID", help="activity session id")
    p.add_argument("--state", type=_state_type(ALL_STATES), required=True, metavar="STATE")
    p.add_argument(
        "--completed-on",
        "--finished",
        dest="completed_on",
        type=_day,
        metavar="YYYY-MM-DD",
        help="omitted unless given",
    )
    cc._add_write_options(p)
    p.set_defaults(
        mutating=True,
        latest=True,
        if_match=None,
        started_on=None,
        release=None,
        holding=None,
        clear=[],
    )

    p = leaf(asub, "summary", "current counts and completed this year for a person", "summary")
    p.add_argument("--person", metavar="ID", help="person id (default: the token's default)")

    p = leaf(psub, "list", "list people; can_act_for says who you may log for", "people-list")
    p.add_argument("--include-inactive", action="store_true")
    cc._add_page(p)


# --- prepare (pure; before any network call) ---------------------------------------------


def prepare(args: argparse.Namespace) -> None:
    mode = args.mode
    if getattr(args, "mutating", False):
        args.key = operations.validate_idempotency_key(
            args.idempotency_key or operations.new_idempotency_key()
        )
        args.dry_run = bool(args.dry_run)
    if mode == "log":
        if args.work is not None and args.work_option is not None:
            raise cc.UsageError("give the Work once: either WORK or --work, not both")
        if args.work is None:
            if args.work_option is None:
                raise cc.UsageError("say which Work: WORK (id, title or ISBN) or --work ID")
            args.work = args.work_option
        if args.complete_open and args.alongside_open:
            raise cc.UsageError(
                "--complete-open (finish the open session) and --alongside-open (log a separate "
                "session next to it) exclude each other; choose one"
            )
        for flag, given in (
            ("--complete-open", args.complete_open),
            ("--alongside-open", args.alongside_open),
        ):
            if given and args.state not in TERMINAL_STATES:
                raise cc.UsageError(
                    f"{flag} needs a terminal --state ({', '.join(TERMINAL_STATES)}), "
                    f"not {args.state}"
                )
        if args.completed_on and args.state not in TERMINAL_STATES:
            raise cc.UsageError(f"--completed-on is only for {', '.join(TERMINAL_STATES)}")
        if args.started_on and args.completed_on and args.completed_on < args.started_on:
            raise cc.UsageError("--completed-on is before --started-on")
        body: JsonObject = {"state": args.state}
        for field, value in (
            ("person_id", args.person),
            ("started_on", args.started_on),
            ("completed_on", args.completed_on),
            ("release_id", args.release),
            ("holding_id", args.holding),
        ):
            if value is not None:
                body[field] = value
        if args.alongside_open:
            body["alongside_open"] = True
        if args.complete_open:
            body["complete_open"] = True
        args.body = body
    elif mode == "update":
        raw = args.if_match
        args.if_match_rev = operations.parse_revision(raw) if raw else None
        args.latest = bool(args.latest)
        if args.if_match_rev is None and not args.latest:
            raise cc.UsageError(
                "activity update needs --if-match REV so a concurrent change conflicts instead "
                "of being overwritten.\n"
                f"hint: get the revision with: accessionctl activity show {args.id} --json "
                "| jq .revision\n"
                "      (--latest edits against the current revision and overwrites concurrent "
                "changes)"
            )
        patch: JsonObject = {}
        for field, value in (
            ("state", args.state),
            ("started_on", args.started_on),
            ("completed_on", args.completed_on),
            ("release_id", args.release),
            ("holding_id", args.holding),
        ):
            if value is not None:
                patch[field] = value
        for name in args.clear:
            field = _CLEARABLE[name]
            if field in patch:
                raise cc.UsageError(f"--clear {name} conflicts with a value for it")
            patch[field] = None
        if not patch:
            raise cc.UsageError(
                "nothing to change: give --state, a date, --release, --holding or --clear"
            )
        args.body = patch


# --- rendering ---------------------------------------------------------------------------


def _tracking(s: JsonObject) -> str:
    return "whole series" if s.get("tracking_level") == "SERIES" else "whole work"


def render_session(s: JsonObject, base_url: str = "") -> str:
    person, work = s.get("person") or {}, s.get("work") or {}
    nxt = ", ".join(clean(t) for t in s.get("allowed_transitions") or []) or "-"
    lines = [
        f"id:       {clean(s.get('id'))}",
        f"person:   {clean(person.get('display_name'))} ({clean(person.get('id'))})",
        f"work:     {clean(work.get('title'))} [{clean(work.get('type'))}] {clean(work.get('id'))}",
        f"state:    {clean(s.get('state'))}  ({clean(s.get('activity_type'))}, "
        f"{_tracking(s)})  revision: {clean(s.get('revision'))}",
        f"started:  {clean(s.get('started_on') or 'no date')}",
        f"finished: {clean(s.get('completed_on') or 'no date')}",
    ]
    if isinstance(s.get("release"), dict):
        lines.append(
            f"release:  {clean(s['release'].get('id'))}  {clean(s['release'].get('label'))}"
        )
    if isinstance(s.get("holding"), dict):
        lines.append(f"holding:  {clean(s['holding'].get('id'))}")
    lines.append(f"current:  {'yes' if s.get('is_current') else 'no'}  next: {nxt}")
    if s.get("ui_url"):
        lines.append(f"url:      {render.display_url(s['ui_url'], base_url)}")
    return "\n".join(lines)


def render_session_page(body: JsonObject) -> str:
    rows = []
    for s in body.get("items") or []:
        work = s.get("work") or {}
        rows.append(
            (
                s.get("id"),
                (s.get("person") or {}).get("display_name"),
                s.get("state"),
                s.get("started_on") or "-",
                s.get("completed_on") or "-",
                "*" if s.get("is_current") else "",
                f"{clean(work.get('title'))} [{clean(work.get('type'))}]",
            )
        )
    footer = rc._page_footer(body, "sessions")
    if not rows:
        return footer
    table = rc.table(("ID", "PERSON", "STATE", "STARTED", "FINISHED", "CUR", "WORK"), rows)
    return table + "\n" + footer


def render_summary(body: JsonObject) -> str:
    person, summary = body.get("person") or {}, body.get("summary") or {}
    cur, done = summary.get("current") or {}, summary.get("completed_this_year") or {}
    return "\n".join(
        [
            f"{clean(person.get('display_name'))} ({clean(person.get('id'))}), "
            f"permission {clean(body.get('permission'))}",
            f"today: {clean(summary.get('today'))}  year: {clean(summary.get('year'))}",
            "current: " + ", ".join(f"{clean(k)}={clean(v)}" for k, v in cur.items()),
            "completed this year: " + ", ".join(f"{clean(k)}={clean(v)}" for k, v in done.items()),
            f"sessions: {clean(summary.get('session_count'))}",
        ]
    )


def render_people(body: JsonObject) -> str:
    rows = [
        (
            p.get("id"),
            p.get("display_name"),
            p.get("permission") or "-",
            "yes" if p.get("can_act_for") else "no",
            "" if p.get("is_active", True) else "inactive",
        )
        for p in body.get("items") or []
    ]
    footer = rc._page_footer(body, "people")
    if not rows:
        return footer
    return rc.table(("ID", "NAME", "ACCESS", "CAN_ACT_FOR", "NOTE"), rows) + "\n" + footer


# --- handlers ----------------------------------------------------------------------------


def resolve_work(args: argparse.Namespace, client: AccessionClient) -> str | None:
    """A Work id; or search ``WORK`` and return the one match. ``None`` = ambiguous (the
    candidates were printed, the exit code is set, nothing is written)."""
    text = str(args.work).strip()
    if _UUID.match(text):
        return text.lower()
    resp = operations.search_works(client, text, args.work_types.split(","), limit=10)
    items = resp.body.get("items") or []
    if not items:
        raise ApiError(
            404,
            "WORK_NOT_FOUND",
            f"no {args.work_types.replace(',', '/')} Work matches {text!r}; "
            "pass a Work id (see: accessionctl search ...)",
        )
    if len(items) > 1:
        lines = [
            f"error: {text!r} matches {clean(resp.body.get('total', len(items)))} Works; "
            "nothing was written. Pass one id:"
        ]
        lines.extend(
            f"  {clean(w.get('id'))}  {clean(w.get('type')):<9} {clean(w.get('title'))}"
            + (f" ({clean(w.get('original_year'))})" if w.get("original_year") else "")
            for w in items
        )
        sys.stderr.write("\n".join(lines) + "\n")
        args.exit_override = exit_codes.USAGE
        return None
    return str(items[0]["id"])


def _emit_session(args: argparse.Namespace, resp: ApiResponse, verb: str) -> None:
    head = (
        f"DRY RUN: nothing was written. Would have {verb}." if args.dry_run else f"Session {verb}."
    )
    if resp.replayed:
        head += " (replayed stored result)"
    cc.emit(args, resp, head + "\n" + render_session(resp.body, args.base_url))


def _cmd_log(args: argparse.Namespace, client: AccessionClient) -> None:
    work_id = resolve_work(args, client)
    if work_id is None:
        return
    body = {**args.body, "work_id": work_id}
    try:
        resp = operations.write(
            client, "POST", SESSIONS, body, idempotency_key=args.key, dry_run=args.dry_run
        )
    except ApiError as err:
        if args.complete_open and not args.json and _illegal_move(err):
            sys.stderr.write(
                "The open session cannot move to "
                f"{args.state} (domain-model section 4.5). Nothing was written. "
                "Use --alongside-open to log this as a separate past session instead.\n"
            )
        if err.code != "ACTIVE_SESSION_EXISTS" or not isinstance(err.details, dict):
            raise
        if not args.json:
            d = err.details
            sid, rev = clean(d.get("session_id")), clean(d.get("revision"))
            if args.state in TERMINAL_STATES:
                choices = (
                    f"Re-run with --complete-open to finish that session ({args.state}), "
                    "or with --alongside-open to log a separate past session and keep it "
                    "open.\n"
                )
            else:
                ending = (
                    "end it (Did not finish)" if args.work_types == "BOOK" else "end it (Stopped)"
                )
                choices = f"Only one session may be open; finish it (Completed) or {ending}.\n"
            sys.stderr.write(
                f"An open session already exists: {clean(d.get('state'))}, id {sid}, "
                f"revision {rev}. Nothing was written.\n"
                + choices
                + f"Or change it: accessionctl activity update {sid} --state ... "
                f"--if-match {rev}\n"
            )
        raise
    moved = resp.body.get("moved_open_session") is True
    _emit_session(args, resp, "moved the open session" if moved else "logged")


def _illegal_move(err: ApiError) -> bool:
    """A ``422`` whose field errors include ``invalid_state_transition``."""
    details = err.details if isinstance(err.details, dict) else {}
    issues = details.get("errors")
    return (
        err.status == 422
        and isinstance(issues, list)
        and any(isinstance(e, dict) and e.get("code") == "invalid_state_transition" for e in issues)
    )


def _list_params(args: argparse.Namespace) -> operations.Params:
    params: operations.Params = {}
    if args.person:
        params["person_id"] = ",".join(args.person)
    if args.work:
        params["work_id"] = args.work
    states = _states_csv(args.state)
    if states:
        params["state"] = states
    types = cc._csv(args.work_type, upper=True)
    if types:
        params["work_type"] = types
    if args.current:
        params["current"] = "true"
    for name in (
        "completed_year",
        "started_from",
        "started_to",
        "completed_from",
        "completed_to",
        "sort",
    ):
        value = getattr(args, name)
        if value is not None:
            params[name] = value
    return cc._page_params(args, params)


def _cmd_list(args: argparse.Namespace, client: AccessionClient) -> None:
    try:
        params = _list_params(args)
    except argparse.ArgumentTypeError as exc:
        raise cc.UsageError(str(exc)) from None
    resp = operations.read(client, SESSIONS, params)
    cc.emit(args, resp, render_session_page(resp.body))


def _cmd_show(args: argparse.Namespace, client: AccessionClient) -> None:
    resp = operations.read(client, operations.path_of(SESSIONS + "/{}", args.id))
    cc.emit(args, resp, render_session(resp.body, args.base_url))


def _cmd_update(args: argparse.Namespace, client: AccessionClient) -> None:
    resp = operations.edit(
        client,
        operations.path_of(SESSIONS + "/{}", args.id),
        args.body,
        idempotency_key=args.key,
        dry_run=args.dry_run,
        if_match=args.if_match_rev,
        latest=args.latest,
    )
    _emit_session(args, resp, "updated")


def _cmd_summary(args: argparse.Namespace, client: AccessionClient) -> None:
    person = args.person
    if not person:
        me = operations.auth_me(client).body
        person = (me.get("agent") or {}).get("default_person_id")
        profiles = me.get("profiles") or []
        if not person and len(profiles) == 1:
            person = profiles[0].get("person_id")
        if not person:
            raise cc.UsageError(
                "no default person: pass --person ID (see: accessionctl people list)"
            )
    path = operations.path_of("/api/v1/people/{}/activity", person)
    resp = operations.read(client, path, {"limit": 1})
    cc.emit(args, resp, render_summary(resp.body))


def _cmd_people_list(args: argparse.Namespace, client: AccessionClient) -> None:
    params: operations.Params = {}
    if args.include_inactive:
        params["include_inactive"] = "true"
    resp = operations.read(client, "/api/v1/people", cc._page_params(args, params))
    cc.emit(args, resp, render_people(resp.body))


HANDLERS: dict[tuple[str, ...], Handler] = {
    ("activity", "log-read"): _cmd_log,
    ("activity", "log-watch"): _cmd_log,
    ("activity", "list"): _cmd_list,
    ("activity", "show"): _cmd_show,
    ("activity", "update"): _cmd_update,
    ("activity", "set-state"): _cmd_update,
    ("activity", "summary"): _cmd_summary,
    ("people", "list"): _cmd_people_list,
}

__all__ = ["COMMANDS", "HANDLERS", "add_parsers", "prepare"]
