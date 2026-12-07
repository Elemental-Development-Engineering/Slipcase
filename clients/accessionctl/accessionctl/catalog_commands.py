"""M2 catalog commands: argparse wiring, request-body building and handlers.

``add_parsers`` registers ``search``, ``work``, ``release``, ``holding``, ``identifier``,
``format``, ``location``, ``provider``, ``series``, ``reference-data`` and ``agent-guide`` on the
top-level subparsers, ``prepare`` builds a mutating command's body before any network call, and
``HANDLERS`` maps ``(command, subcommand)`` to its handler. ``accessionctl.cli`` owns the
process-level concerns (settings, exit codes).

Body rules for every create/edit command (api-contract section 1, PATCH):

1. ``--file`` (a JSON object) is the base; ``-`` reads stdin.
2. Per-field flags (``--title``, ``--location``...) overlay the file.
3. ``--set field=value`` overlays those. The value is parsed as JSON (``true``, ``12``,
   ``[...]``, ``"1984"``) and used as a plain string when it is not valid JSON.
4. ``--clear field`` (edits only) sends an explicit ``null``. No other path sends a null: a
   ``null`` anywhere at the top level of ``--file``/``--set`` is a usage error.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from accessionctl import operations, render
from accessionctl import render_catalog as rc
from accessionctl.client import AccessionClient, ApiResponse, JsonObject

MAX_INPUT_BYTES = 2 * 1024 * 1024  # the server rejects bodies over 1 MiB; fail early

# Resources whose create/edit routes are in REVIEWABLE_OPERATIONS (backend schemas/registry.py).
_REVIEWABLE = frozenset({"work", "release", "holding"})

Handler = Callable[[argparse.Namespace, AccessionClient], None]


class UsageError(Exception):
    """A problem with the command line or an input file (exit code 2)."""


def read_text(path: str, label: str) -> str:
    """Read a UTF-8 text input (``-`` is stdin) with the size cap; UsageError on failure."""
    try:
        if path == "-":
            text = sys.stdin.read(MAX_INPUT_BYTES + 1)
        else:
            with Path(path).open(encoding="utf-8") as fh:
                text = fh.read(MAX_INPUT_BYTES + 1)
    except (OSError, UnicodeDecodeError) as exc:
        raise UsageError(f"cannot read {label}: {type(exc).__name__}") from exc
    if len(text) > MAX_INPUT_BYTES:
        raise UsageError(f"{label} is too large")
    return text


def load_json_object(path: str, label: str) -> JsonObject:
    text = read_text(path, label)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise UsageError(f"{label} is not valid JSON: {exc.msg} (line {exc.lineno})") from exc
    if not isinstance(data, dict):
        raise UsageError(f"{label} must contain a JSON object")
    return data


def emit(args: argparse.Namespace, resp: ApiResponse, human: str) -> None:
    if resp.status == 202 and "proposal_id" in resp.body:  # ProposalFiled (review fallback)
        human = render.render_proposal_filed(resp.body, args.base_url)
    sys.stdout.write((render.json_text(resp.body) if args.json else human) + "\n")


def review_fallback(args: argparse.Namespace) -> bool:
    return getattr(args, "review_fallback", None) == "proposal"


# --- resources ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Resource:
    name: str
    collection: str
    item: str  # "{}" is the percent-encoded id (or code)
    revisioned: bool = True  # PATCH needs If-Match (formats have no revision)


RESOURCES: dict[str, Resource] = {
    "work": Resource("work", "/api/v1/works", "/api/v1/works/{}"),
    "release": Resource("release", "/api/v1/releases", "/api/v1/releases/{}"),
    "holding": Resource("holding", "/api/v1/holdings", "/api/v1/holdings/{}"),
    "format": Resource(
        "format", "/api/v1/media-formats", "/api/v1/media-formats/{}", revisioned=False
    ),
    "location": Resource("location", "/api/v1/locations", "/api/v1/locations/{}"),
    "provider": Resource("provider", "/api/v1/digital-providers", "/api/v1/digital-providers/{}"),
}

# Per-field flags: (flag, body field, kind). kind: str | int | upper (upper-cased before sending).
FieldSpec = tuple[str, str, str]

_WORK = [
    ("type", "type", "upper"),
    ("title", "title", "str"),
    ("sort-title", "sort_title", "str"),
    ("description", "description", "str"),
    ("year", "original_year", "int"),
    ("language", "primary_language", "str"),
    ("metadata-state", "metadata_state", "upper"),
]
_RELEASE = [
    ("display-name", "display_name", "str"),
    ("edition-name", "edition_name", "str"),
    ("publisher", "publisher_or_studio", "str"),
    ("year", "release_year", "int"),
    ("release-date", "release_date", "str"),
    ("region", "region_code", "str"),
    ("language", "language", "str"),
    ("packaging", "packaging", "str"),
    ("cut", "cut", "upper"),
    ("metadata-state", "metadata_state", "upper"),
    ("notes", "notes", "str"),
]
_HOLDING = [
    ("kind", "ownership_kind", "upper"),
    ("status", "status", "upper"),
    ("location", "location_id", "str"),
    ("provider", "digital_provider_id", "str"),
    ("condition", "condition", "upper"),
    ("owner-person", "owner_person_id", "str"),
    ("acquired-on", "acquired_on", "str"),
    ("notes", "notes", "str"),
]
_FORMAT_EDIT = [("display-name", "display_name", "str"), ("sort-order", "sort_order", "int")]
_FORMAT_CREATE = [
    ("code", "code", "upper"),
    ("kind", "kind", "upper"),
    *_FORMAT_EDIT,
]
_LOCATION = [
    ("name", "name", "str"),
    ("parent", "parent_id", "str"),
    ("sort-order", "sort_order", "int"),
    ("notes", "notes", "str"),
]
_PROVIDER = [
    ("label", "label", "str"),
    ("kind", "kind", "upper"),
    ("website-url", "website_url", "str"),
    ("notes", "notes", "str"),
]
_IDENTIFIER = [
    ("scheme", "scheme", "upper"),
    ("value", "value", "str"),
    ("symbology", "symbology", "upper"),
    ("source", "source", "upper"),
    ("source-detail", "source_detail", "str"),
    ("custom-label", "custom_label", "str"),
    ("addon", "addon", "str"),
]


def _field_dest(field: str) -> str:
    return f"f_{field}"


def _add_field_flags(
    p: argparse.ArgumentParser,
    specs: Sequence[FieldSpec],
    *,
    prefix: str = "",
    dest_prefix: str = "f_",
) -> None:
    """One ``--FLAG`` per spec. ``prefix`` namespaces the flag (``--work-title``) and
    ``dest_prefix`` the attribute, so several resources can share one command (``scan add``)."""
    for flag, field, kind in specs:
        p.add_argument(
            f"--{prefix}{flag}",
            dest=f"{dest_prefix}{field}",
            type=int if kind == "int" else str,
            metavar="N" if kind == "int" else "TEXT",
            help=f"sets {field}",
        )


def add_review_fallback(p: argparse.ArgumentParser) -> None:
    """``--review-fallback proposal`` for a write that hits a reviewable route (api-contract
    section 6.2): a review-required write is filed as a proposal (202) instead of exit 7."""
    p.add_argument(
        "--review-fallback",
        choices=["proposal"],
        metavar="proposal",
        help="if the write needs human review, file it as a proposal (exit 0, prints the "
        "proposal id and review URL) instead of failing with exit 7",
    )


def _add_write_options(
    p: argparse.ArgumentParser, *, dry_run: bool = True, review: bool = False
) -> None:
    if review:
        add_review_fallback(p)
    if dry_run:
        p.add_argument(
            "--dry-run",
            action="store_true",
            help="validate and show the would-be result; nothing is written",
        )
    p.add_argument(
        "--idempotency-key",
        metavar="KEY",
        help="reuse a key to make a retry safe (default: a fresh UUID, printed to stderr)",
    )


def _add_body_options(p: argparse.ArgumentParser, *, clear: bool) -> None:
    p.add_argument("--file", metavar="PATH|-", help="JSON object used as the base body, or -")
    p.add_argument(
        "--set",
        action="append",
        default=[],
        metavar="FIELD=VALUE",
        help='set a field; VALUE is parsed as JSON when valid (true, 12, [..], "1984"), '
        "else used as text; repeatable. Never sends null.",
    )
    if clear:
        p.add_argument(
            "--clear",
            action="append",
            default=[],
            metavar="FIELD",
            help="send an explicit null for FIELD (clears a nullable field); repeatable",
        )


def _add_if_match(p: argparse.ArgumentParser, *, required: bool) -> None:
    """``required``: an edit must say which revision it edits (``--if-match REV``) or opt into
    last-writer-wins with ``--latest``. Attach/delete take an optional precondition."""
    if required:
        group = p.add_mutually_exclusive_group()
        group.add_argument(
            "--if-match",
            metavar="REV",
            help='REQUIRED unless --latest: the revision you read (3 or "3"); a stale value '
            "exits 5. Get it with: ... show ID --json | jq .revision",
        )
        group.add_argument(
            "--latest",
            action="store_true",
            help="fetch the current revision, then PATCH: overwrites concurrent changes; "
            "prefer --if-match",
        )
        return
    p.add_argument(
        "--if-match",
        metavar="REV",
        help='expected revision (3 or "3"); a stale value exits 5. default: no precondition',
    )


def _add_page(p: argparse.ArgumentParser) -> None:
    p.add_argument("--limit", type=int, metavar="N", help="page size (server max 200)")
    p.add_argument("--offset", type=int, metavar="N", help="page offset")


def _csv(values: Sequence[str], *, upper: bool = False) -> str:
    items = [t.strip() for raw in values for t in raw.split(",") if t.strip()]
    return ",".join(t.upper() for t in items) if upper else ",".join(items)


# --- body building -----------------------------------------------------------------------


def parse_set(items: Sequence[str]) -> JsonObject:
    out: JsonObject = {}
    for item in items:
        field, sep, raw = item.partition("=")
        field = field.strip()
        if not sep or not field:
            raise UsageError(f"--set expects FIELD=VALUE, got {item!r}")
        try:
            value: Any = json.loads(raw)
        except json.JSONDecodeError:
            value = raw
        out[field] = value
    return out


def _reject_nulls(body: JsonObject, origin: str) -> None:
    for field, value in body.items():
        if value is None:
            raise UsageError(
                f"{origin}: {field} is null; use --clear {field} to clear a field explicitly"
            )


def _split_flag(value: str, what: str) -> tuple[str, str | None]:
    head, sep, tail = value.rpartition(":")
    if not sep:
        return value, None
    if not head or not tail:
        raise UsageError(f"{what} expects VALUE or VALUE:SUFFIX, got {value!r}")
    return head, tail


def _work_sugar(args: argparse.Namespace, body: JsonObject) -> None:
    if args.creator:
        creators = []
        for raw in args.creator:
            name, role = _split_flag(raw, "--creator")
            if role is None:
                raise UsageError(
                    f"--creator expects NAME:ROLE (for example Ada:AUTHOR), got {raw!r}"
                )
            creators.append({"name": name, "role": role.upper()})
        body["creators"] = creators


def _release_sugar(args: argparse.Namespace, body: JsonObject) -> None:
    if args.format_flag:
        formats: list[JsonObject] = []
        for raw in args.format_flag:
            code, qty = _split_flag(raw, "--format")
            item: JsonObject = {"code": code.upper()}
            if qty is not None:
                if not qty.isdigit():
                    raise UsageError(f"--format quantity must be a number, got {raw!r}")
                item["quantity"] = int(qty)
            formats.append(item)
        body["formats"] = formats
    if getattr(args, "work_flag", None):
        contents: list[JsonObject] = []
        for raw in args.work_flag:
            work_id, role = _split_flag(raw, "--work")
            contents.append({"work_id": work_id, "content_role": (role or "MAIN").upper()})
        body["contents"] = contents


def _build_body(args: argparse.Namespace) -> JsonObject:
    body: JsonObject = {}
    if args.file:
        file_body = load_json_object(args.file, "body file")
        _reject_nulls(file_body, "body file")
        body.update(file_body)
    for _flag, field, kind in args.field_specs:
        value = getattr(args, _field_dest(field), None)
        if value is not None:
            body[field] = value.upper() if kind == "upper" else value
    if getattr(args, "sugar", None):
        args.sugar(args, body)
    if getattr(args, "accept_invalid", False):
        body["accept_invalid"] = True
    set_body = parse_set(args.set)
    _reject_nulls(set_body, "--set")
    body.update(set_body)
    for field in getattr(args, "clear", None) or []:
        if field in set_body or field in body:
            raise UsageError(f"{field} is both set and --clear'ed")
        body[field] = None
    return body


def prepare(args: argparse.Namespace) -> None:
    """Resolve key, revision and body of a mutating M2 command (pure; no network)."""
    if not getattr(args, "mutating", False):
        return
    args.key = operations.validate_idempotency_key(
        args.idempotency_key or operations.new_idempotency_key()
    )
    args.dry_run = bool(getattr(args, "dry_run", False))
    raw = getattr(args, "if_match", None)
    args.if_match_rev = operations.parse_revision(raw) if raw else None
    args.latest = bool(getattr(args, "latest", False))
    if (
        args.mutation == "edit"
        and RESOURCES[args.resource].revisioned
        and args.if_match_rev is None
        and not args.latest
    ):
        show = f"{args.resource} show {args.id} --json | jq .revision"
        raise UsageError(
            f"{args.resource} edit needs --if-match REV so a concurrent change conflicts "
            f"instead of being overwritten.\n"
            f"hint: get the revision with: accessionctl {show}\n"
            f"      (--latest edits against the current revision and overwrites concurrent "
            f"changes)"
        )
    if args.mutation == "delete":
        args.body = None
        return
    body = _build_body(args)
    if args.mutation == "edit" and not body:
        raise UsageError("nothing to change: give field flags, --set, --clear or --file")
    args.body = body


# --- parsers -----------------------------------------------------------------------------


def _leaf(
    sub: Any,
    name: str,
    common: argparse.ArgumentParser,
    epilog: str,
    raw: type[argparse.HelpFormatter],
    help_text: str,
) -> argparse.ArgumentParser:
    p: argparse.ArgumentParser = sub.add_parser(
        name, parents=[common], help=help_text, epilog=epilog, formatter_class=raw
    )
    return p


def _group(top: Any, name: str, help_text: str) -> Any:
    g = top.add_parser(name, help=help_text)
    return g.add_subparsers(dest=f"{name}_command", required=True, metavar="SUBCOMMAND")


def add_parsers(
    top: Any,
    common: argparse.ArgumentParser,
    epilog: str,
    raw: type[argparse.HelpFormatter],
) -> None:
    def leaf(sub: Any, name: str, help_text: str) -> argparse.ArgumentParser:
        return _leaf(sub, name, common, epilog, raw, help_text)

    def create(
        sub: Any,
        resource: str,
        specs: Sequence[FieldSpec],
        help_text: str,
        sugar: Callable[[argparse.Namespace, JsonObject], None] | None = None,
    ) -> argparse.ArgumentParser:
        p = leaf(sub, "create", help_text)
        _add_field_flags(p, specs)
        _add_body_options(p, clear=False)
        _add_write_options(p, review=resource in _REVIEWABLE)
        p.set_defaults(
            mutating=True,
            mutation="create",
            resource=resource,
            field_specs=list(specs),
            sugar=sugar,
        )
        return p

    def edit(
        sub: Any,
        resource: str,
        specs: Sequence[FieldSpec],
        help_text: str,
        sugar: Callable[[argparse.Namespace, JsonObject], None] | None = None,
        *,
        id_help: str = "id (UUID)",
    ) -> argparse.ArgumentParser:
        p = leaf(sub, "edit", help_text)
        p.add_argument("id", metavar="ID", help=id_help)
        _add_field_flags(p, specs)
        _add_body_options(p, clear=True)
        if RESOURCES[resource].revisioned:
            _add_if_match(p, required=True)
        _add_write_options(p, review=resource in _REVIEWABLE)
        p.set_defaults(
            mutating=True,
            mutation="edit",
            resource=resource,
            field_specs=list(specs),
            sugar=sugar,
        )
        return p

    def show(sub: Any, resource: str, help_text: str, id_name: str = "ID") -> None:
        p = leaf(sub, "show", help_text)
        p.add_argument("id", metavar=id_name, help=f"{resource} {id_name.lower()}")
        p.set_defaults(resource=resource)

    # search ---------------------------------------------------------------------------
    s = leaf(top, "search", "search Works (every filter of api-contract 8.23)")
    s.add_argument("query", nargs="?", metavar="QUERY", help="search text (up to 200 characters)")
    for flag, helptext in (
        ("type", "work type: BOOK, FILM, TV_SERIES"),
        ("metadata-state", "VERIFIED, PROVISIONAL, NEEDS_VERIFICATION"),
        ("format", "Work has a Release in these format codes (with --owned: an owned copy)"),
        ("ownership-kind", "an OWNED copy of kind PHYSICAL, OWNED_FILE, STOREFRONT_ENTITLEMENT"),
        ("missing", "identifiers or formats (images arrives in M4)"),
    ):
        s.add_argument(
            f"--{flag}",
            action="append",
            default=[],
            metavar=flag.upper().replace("-", "_"),
            help=f"{helptext}; repeat or comma-separate (upper-cased before sending)"
            if flag != "missing"
            else f"{helptext}; repeat or comma-separate",
        )
    s.add_argument(
        "--owned-formats-only",
        action="append",
        default=[],
        metavar="FORMAT",
        help="owned, and every owned Release has a format in this list (for example films "
        "owned only on DVD: --type film --owned-formats-only DVD); repeatable; not with "
        "--format or --owned false",
    )
    s.add_argument("--location", metavar="ID", help="OWNED physical copy at this location or below")
    s.add_argument("--provider", metavar="ID", help="OWNED copy with this digital provider")
    s.add_argument(
        "--owned", choices=("true", "false"), help="true: at least one owned copy; false: none"
    )
    s.add_argument("--year-from", type=int, metavar="YEAR", help="original year, inclusive")
    s.add_argument("--year-to", type=int, metavar="YEAR", help="original year, inclusive")
    s.add_argument("--creator", metavar="NAME", help="creator name tokens (prefix match)")
    s.add_argument("--series", metavar="ID", help="series group id (see 'series list')")
    s.add_argument("--identifier", metavar="CODE", help="exact identifier (barcode, ISBN, ...)")
    s.add_argument(
        "--sort",
        metavar="SORT",
        help="relevance, title, -title, year, -year, -created_at, -updated_at; write a "
        "descending sort with an equals sign: --sort=-year",
    )
    _add_page(s)

    # work -----------------------------------------------------------------------------
    work = _group(top, "work", "work commands")
    show(work, "work", "show one Work")
    wc = create(work, "work", _WORK, "create a Work (no Releases yet)", _work_sugar)
    wc.add_argument(
        "--creator",
        action="append",
        default=[],
        metavar="NAME:ROLE",
        help="add a creator (for example 'Mira Example:AUTHOR'); repeatable",
    )
    we = edit(work, "work", _WORK, "edit a Work (merge-patch)", _work_sugar)
    we.add_argument(
        "--creator",
        action="append",
        default=[],
        metavar="NAME:ROLE",
        help="REPLACE the creators with these; repeatable",
    )
    wr = leaf(work, "releases", "list the Releases of a Work")
    wr.add_argument("id", metavar="ID", help="Work id (UUID)")
    wr.add_argument(
        "--sort",
        metavar="SORT",
        help="release_year, -release_year, -created_at (use --sort=-release_year)",
    )
    _add_page(wr)

    # release --------------------------------------------------------------------------
    release = _group(top, "release", "release commands")
    show(release, "release", "show one Release")
    rcr = create(
        release,
        "release",
        _RELEASE,
        "create a Release of existing Works",
        _release_sugar,
    )
    rcr.add_argument(
        "--work",
        dest="work_flag",
        action="append",
        default=[],
        metavar="WORK_ID[:ROLE]",
        help="a Work on this Release (ROLE: MAIN, BONUS, OTHER; default MAIN); repeatable",
    )
    rcr.add_argument(
        "--format",
        dest="format_flag",
        action="append",
        default=[],
        metavar="CODE[:QTY]",
        help="a media format (for example BLU_RAY or DVD:2); repeatable",
    )
    rcr.add_argument(
        "--acknowledge-duplicates",
        dest="f_acknowledge_duplicates",
        action="store_const",
        const=True,
        default=None,
        help="create even if an identifier matches an existing Release",
    )
    rcr_specs = [*_RELEASE, ("acknowledge-duplicates", "acknowledge_duplicates", "bool")]
    rcr.set_defaults(field_specs=rcr_specs)
    re_ = edit(release, "release", _RELEASE, "edit a Release (merge-patch)", _release_sugar)
    re_.add_argument(
        "--format",
        dest="format_flag",
        action="append",
        default=[],
        metavar="CODE[:QTY]",
        help="REPLACE the formats with these; repeatable",
    )
    rh = leaf(release, "holdings", "list the Holdings of a Release")
    rh.add_argument("id", metavar="ID", help="Release id (UUID)")
    rh.add_argument(
        "--status",
        action="append",
        default=[],
        metavar="STATUS",
        help="OWNED, NO_LONGER_OWNED, LOST; repeat or comma-separate",
    )
    rh.add_argument(
        "--ownership-kind",
        action="append",
        default=[],
        metavar="KIND",
        help="repeat or comma-separate",
    )
    _add_page(rh)

    # holding --------------------------------------------------------------------------
    holding = _group(top, "holding", "holding (owned copy) commands")
    show(holding, "holding", "show one Holding")
    hc = create(holding, "holding", [("release", "release_id", "str"), *_HOLDING], "add a copy")
    hc.set_defaults(field_specs=[("release", "release_id", "str"), *_HOLDING])
    edit(
        holding,
        "holding",
        [("release", "release_id", "str"), *_HOLDING],
        "edit a Holding (move it with --location/--provider)",
    )

    # identifier -----------------------------------------------------------------------
    ident = _group(top, "identifier", "identifier commands")
    lk = leaf(ident, "lookup", "find Works/Releases carrying an identifier")
    lk.add_argument("--value", required=True, metavar="CODE", help="the code as read or typed")
    lk.add_argument("--scheme", metavar="SCHEME", help="declared scheme (default: classify)")
    lk.add_argument("--symbology", metavar="SYMBOLOGY", help="barcode symbology hint")
    at = leaf(ident, "attach", "attach an identifier to a Release or Work")
    target = at.add_mutually_exclusive_group(required=True)
    target.add_argument("--release", metavar="ID", help="Release id")
    target.add_argument("--work", metavar="ID", help="Work id")
    at.add_argument(
        "--accept-invalid",
        dest="accept_invalid",
        action="store_true",
        help="store a wrong-check-digit barcode as CUSTOM/INVALID_CHECKSUM",
    )
    for flag, field, _kind in _IDENTIFIER:
        at.add_argument(
            f"--{flag}",
            dest=_field_dest(field),
            required=flag in ("scheme", "value"),
            metavar="TEXT",
            help=f"sets {field}",
        )
    _add_body_options(at, clear=False)
    _add_if_match(at, required=False)
    _add_write_options(at, review=True)
    at.set_defaults(
        mutating=True, mutation="attach", resource="identifier", field_specs=list(_IDENTIFIER)
    )
    dl = leaf(ident, "delete", "remove an identifier (a correction is delete plus attach)")
    dl.add_argument("id", metavar="ID", help="identifier id (UUID)")
    _add_if_match(dl, required=False)
    _add_write_options(dl, review=True)
    dl.set_defaults(mutating=True, mutation="delete", resource="identifier", field_specs=[])

    # format ---------------------------------------------------------------------------
    fmt = _group(top, "format", "media format registry")
    fl = leaf(fmt, "list", "list media formats")
    fl.add_argument("--kind", metavar="KIND", help="PHYSICAL or DIGITAL")
    fl.add_argument("--built-in", choices=("true", "false"), help="only built-in or custom")
    _add_page(fl)
    show(fmt, "format", "show one format", "CODE")
    create(fmt, "format", _FORMAT_CREATE, "create a custom format (CUSTOM_ prefix)")
    edit(fmt, "format", _FORMAT_EDIT, "rename or re-sort a custom format", id_help="format code")

    # location -------------------------------------------------------------------------
    loc = _group(top, "location", "storage locations (a tree)")
    ll = leaf(loc, "list", "list locations in tree order")
    ll.add_argument("--parent", metavar="ID|root", help="direct children of this location or root")
    _add_page(ll)
    show(loc, "location", "show one location with ancestors and children")
    create(loc, "location", _LOCATION, "create a location")
    edit(
        loc,
        "location",
        _LOCATION,
        "rename or move a location (--parent ID; --clear parent_id moves to the root)",
    )

    # provider -------------------------------------------------------------------------
    prov = _group(top, "provider", "digital providers")
    pl = leaf(prov, "list", "list digital providers")
    pl.add_argument("--kind", metavar="KIND", help="STOREFRONT, LOCAL_STORAGE or OTHER")
    _add_page(pl)
    show(prov, "provider", "show one digital provider")
    create(prov, "provider", _PROVIDER, "create a digital provider")
    edit(prov, "provider", _PROVIDER, "edit a digital provider")

    # series ---------------------------------------------------------------------------
    series = _group(top, "series", "series groups")
    sl = leaf(series, "list", "list series groups (ids for 'search --series')")
    sl.add_argument("--q", metavar="TEXT", help="substring of the name")
    sl.add_argument("--kind", metavar="KIND", help="BOOK_SERIES, FILM_FRANCHISE or OTHER")
    _add_page(sl)

    # reference-data / agent-guide -----------------------------------------------------
    leaf(top, "reference-data", "formats, locations, providers, people and enums as ids")
    leaf(top, "agent-guide", "print the agent guide (Markdown)")


# --- handlers ----------------------------------------------------------------------------


def _page_params(args: argparse.Namespace, params: operations.Params) -> operations.Params:
    if getattr(args, "limit", None) is not None:
        params["limit"] = args.limit
    if getattr(args, "offset", None) is not None:
        params["offset"] = args.offset
    return params


def _cmd_search(args: argparse.Namespace, client: AccessionClient) -> None:
    params: operations.Params = {}
    if args.query is not None:
        params["q"] = args.query
    for name, values, upper in (
        ("type", args.type, True),
        ("metadata_state", args.metadata_state, True),
        ("format", args.format, True),
        ("owned_formats_only", args.owned_formats_only, True),
        ("ownership_kind", args.ownership_kind, True),
        ("missing", args.missing, False),
    ):
        text = _csv(values, upper=upper)
        if text:
            params[name] = text
    for name, value in (
        ("location_id", args.location),
        ("digital_provider_id", args.provider),
        ("owned", args.owned),
        ("year_from", args.year_from),
        ("year_to", args.year_to),
        ("creator", args.creator),
        ("series_id", args.series),
        ("identifier", args.identifier),
        ("sort", args.sort),
    ):
        if value is not None:
            params[name] = value
    resp = operations.read(client, "/api/v1/search", _page_params(args, params))
    emit(args, resp, render.render_search(resp.body))


def _cmd_show(args: argparse.Namespace, client: AccessionClient) -> None:
    res = RESOURCES[args.resource]
    resp = operations.read(client, operations.path_of(res.item, args.id))
    emit(args, resp, rc.DETAIL[args.resource](resp.body, args.base_url))


def _cmd_create(args: argparse.Namespace, client: AccessionClient) -> None:
    res = RESOURCES[args.resource]
    resp = operations.write(
        client,
        "POST",
        res.collection,
        args.body,
        idempotency_key=args.key,
        dry_run=args.dry_run,
        review_fallback=review_fallback(args),
    )
    _emit_write(args, resp, "created")


def _cmd_edit(args: argparse.Namespace, client: AccessionClient) -> None:
    res = RESOURCES[args.resource]
    path = operations.path_of(res.item, args.id)
    if res.revisioned:
        resp = operations.edit(
            client,
            path,
            args.body,
            idempotency_key=args.key,
            dry_run=args.dry_run,
            if_match=args.if_match_rev,
            latest=args.latest,
            review_fallback=review_fallback(args),
        )
    else:  # formats have no revision (contract 8.17): no precondition at all
        resp = operations.write(
            client, "PATCH", path, args.body, idempotency_key=args.key, dry_run=args.dry_run
        )
    _emit_write(args, resp, "updated")


def _emit_write(args: argparse.Namespace, resp: ApiResponse, verb: str) -> None:
    if resp.status == 202 and "proposal_id" in resp.body:
        emit(args, resp, "")
        return
    emit(
        args,
        resp,
        rc.render_write_result(
            args.resource,
            verb,
            resp.body,
            idempotency_key=args.key,
            replayed=resp.replayed,
            base_url=args.base_url,
        ),
    )


def _cmd_work_releases(args: argparse.Namespace, client: AccessionClient) -> None:
    params: operations.Params = {}
    if args.sort:
        params["sort"] = args.sort
    resp = operations.read(
        client, operations.path_of("/api/v1/works/{}/releases", args.id), _page_params(args, params)
    )
    emit(args, resp, rc.render_release_page(resp.body))


def _cmd_release_holdings(args: argparse.Namespace, client: AccessionClient) -> None:
    params: operations.Params = {}
    for name, values in (("status", args.status), ("ownership_kind", args.ownership_kind)):
        text = _csv(values, upper=True)
        if text:
            params[name] = text
    resp = operations.read(
        client,
        operations.path_of("/api/v1/releases/{}/holdings", args.id),
        _page_params(args, params),
    )
    emit(args, resp, rc.render_holding_page(resp.body))


def _cmd_identifier_lookup(args: argparse.Namespace, client: AccessionClient) -> None:
    params: operations.Params = {"value": args.value}
    if args.scheme:
        params["scheme"] = args.scheme.upper()
    if args.symbology:
        params["symbology"] = args.symbology.upper()
    resp = operations.read(client, "/api/v1/identifiers/lookup", params)
    emit(args, resp, rc.render_lookup(resp.body, args.base_url))


def _cmd_identifier_attach(args: argparse.Namespace, client: AccessionClient) -> None:
    path = (
        operations.path_of("/api/v1/releases/{}/identifiers", args.release)
        if args.release
        else operations.path_of("/api/v1/works/{}/identifiers", args.work)
    )
    resp = operations.write(
        client,
        "POST",
        path,
        args.body,
        idempotency_key=args.key,
        dry_run=args.dry_run,
        if_match=args.if_match_rev,
        review_fallback=review_fallback(args),
    )
    _emit_write(args, resp, "attached")


def _cmd_identifier_delete(args: argparse.Namespace, client: AccessionClient) -> None:
    resp = operations.write(
        client,
        "DELETE",
        operations.path_of("/api/v1/identifiers/{}", args.id),
        None,
        idempotency_key=args.key,
        dry_run=args.dry_run,
        if_match=args.if_match_rev,
        review_fallback=review_fallback(args),
    )
    _emit_write(args, resp, "deleted")


def _list_handler(
    path: str,
    render_fn: Callable[[JsonObject], str],
    filters: Sequence[tuple[str, str, bool]] = (),
) -> Handler:
    """``filters``: (argparse dest, query name, upper-case) for the optional filters."""

    def handler(args: argparse.Namespace, client: AccessionClient) -> None:
        params: operations.Params = {}
        for dest, name, upper in filters:
            value = getattr(args, dest, None)
            if value is not None:
                params[name] = value.upper() if upper else value
        resp = operations.read(client, path, _page_params(args, params))
        emit(args, resp, render_fn(resp.body))

    return handler


def _cmd_reference_data(args: argparse.Namespace, client: AccessionClient) -> None:
    resp = operations.read(client, "/api/v1/reference-data")
    emit(args, resp, rc.render_reference_data(resp.body, args.base_url))


def _cmd_agent_guide(args: argparse.Namespace, client: AccessionClient) -> None:
    resp = operations.read_text(client, "/api/v1/agent-guide")
    text = render.clean_text(str(resp.body.get("text", "")))
    sys.stdout.write(text if text.endswith("\n") else text + "\n")


HANDLERS: dict[tuple[str, ...], Handler] = {
    ("search",): _cmd_search,
    ("work", "show"): _cmd_show,
    ("work", "create"): _cmd_create,
    ("work", "edit"): _cmd_edit,
    ("work", "releases"): _cmd_work_releases,
    ("release", "show"): _cmd_show,
    ("release", "create"): _cmd_create,
    ("release", "edit"): _cmd_edit,
    ("release", "holdings"): _cmd_release_holdings,
    ("holding", "show"): _cmd_show,
    ("holding", "create"): _cmd_create,
    ("holding", "edit"): _cmd_edit,
    ("identifier", "lookup"): _cmd_identifier_lookup,
    ("identifier", "attach"): _cmd_identifier_attach,
    ("identifier", "delete"): _cmd_identifier_delete,
    ("format", "list"): _list_handler(
        "/api/v1/media-formats",
        rc.render_format_page,
        [("kind", "kind", True), ("built_in", "built_in", False)],
    ),
    ("format", "show"): _cmd_show,
    ("format", "create"): _cmd_create,
    ("format", "edit"): _cmd_edit,
    ("location", "list"): _list_handler(
        "/api/v1/locations", rc.render_location_page, [("parent", "parent_id", False)]
    ),
    ("location", "show"): _cmd_show,
    ("location", "create"): _cmd_create,
    ("location", "edit"): _cmd_edit,
    ("provider", "list"): _list_handler(
        "/api/v1/digital-providers", rc.render_provider_page, [("kind", "kind", True)]
    ),
    ("provider", "show"): _cmd_show,
    ("provider", "create"): _cmd_create,
    ("provider", "edit"): _cmd_edit,
    ("series", "list"): _list_handler(
        "/api/v1/series-groups",
        rc.render_series_page,
        [("q", "q", False), ("kind", "kind", True)],
    ),
    ("reference-data",): _cmd_reference_data,
    ("agent-guide",): _cmd_agent_guide,
}
