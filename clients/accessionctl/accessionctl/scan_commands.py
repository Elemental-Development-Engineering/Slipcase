"""M3 scan commands: ``scan resolve`` (single and ``--file`` batch) and ``scan add``.

* ``scan resolve CODE`` -> ``POST /intake/resolve`` (read-only).
* ``scan resolve --file PATH|-`` -> ``POST /intake/resolve-batch`` in chunks of at most 50
  (read-only; no other route is called).
* ``scan add CODE`` -> ``POST /intake/commit`` (one atomic Work/Release/Holding plus the scanned
  identifier; ``Idempotency-Key`` always sent).

Code file format (``--file``): one code per line. Blank lines and lines starting with ``#`` are
skipped. A line is ``CODE`` or ``CODE,HINT`` (HINT is BOOK, FILM or TV_SERIES, any case; an empty
HINT uses ``--hint``). Codes never contain commas, so there is no quoting.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from accessionctl import catalog_commands as cc
from accessionctl import exit_codes, operations, render
from accessionctl import render_catalog as rc
from accessionctl.client import AccessionClient, ApiError, ApiResponse, JsonObject
from accessionctl.render import clean, display_url

BATCH_SIZE = 50  # api-contract 9.2: 1-50 codes per request
MAX_CODES = 5000
MAX_RAW_CODE = 64  # one over-long code would make the server reject the whole batch
HINTS = ("BOOK", "FILM", "TV_SERIES")

_RESOLVE = "/api/v1/intake/resolve"
_RESOLVE_BATCH = "/api/v1/intake/resolve-batch"
_COMMIT = "/api/v1/intake/commit"

_EPILOG_FILE = """\
code file (--file): one code per line; blank lines and #-comments are skipped; a line is
CODE or CODE,HINT (HINT: BOOK, FILM or TV_SERIES; empty uses --hint).
"""


def _dest(section: str, field: str) -> str:
    return f"{section}__{field}"


# --- parsers -----------------------------------------------------------------------------


def _hint(value: str) -> str:
    hint = value.strip().upper()
    if hint not in HINTS:
        raise argparse.ArgumentTypeError(f"hint must be one of {', '.join(HINTS)}, got {value!r}")
    return hint


def _scan_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument("--symbology", metavar="S", help="decoder symbology, free text (EAN_13, UPC-E)")
    p.add_argument(
        "--hint",
        type=_hint,
        metavar="BOOK|FILM|TV_SERIES",
        help="media hint (adds warnings only; never changes the scheme)",
    )
    p.add_argument("--addon", metavar="DIGITS", help="EAN-2/EAN-5 add-on (2 or 5 digits)")


def add_parsers(
    top: Any,
    common: argparse.ArgumentParser,
    epilog: str,
    raw: type[argparse.HelpFormatter],
) -> None:
    scan = top.add_parser("scan", help="scan intake: resolve codes, add scanned items")
    sub = scan.add_subparsers(dest="scan_command", required=True, metavar="SUBCOMMAND")

    r = cc._leaf(
        sub,
        "resolve",
        common,
        _EPILOG_FILE + "\n" + epilog,
        raw,
        "classify a code and list local matches (read-only; one code or --file)",
    )
    r.add_argument("code", nargs="?", metavar="CODE", help="the code as read or typed")
    r.add_argument(
        "--file",
        metavar="PATH|-",
        help="resolve many codes at once (50 per request, read-only); - reads stdin",
    )
    _scan_flags(r)
    r.add_argument(
        "--scheme", metavar="SCHEME", help="provider or CUSTOM ID scheme (default: digits decide)"
    )
    r.set_defaults(scan_mode="resolve")

    a = cc._leaf(
        sub,
        "add",
        common,
        epilog,
        raw,
        "add a scanned item: Work/Release/Holding plus the scanned identifier",
    )
    a.add_argument("code", metavar="CODE", help="the code as read or typed")
    _scan_flags(a)
    a.add_argument(
        "--source",
        metavar="SOURCE",
        help="identifier source (default OPTICAL_SCAN with a symbology, else MANUAL_ENTRY)",
    )
    a.add_argument(
        "--accept-invalid",
        action="store_true",
        help="store a wrong-check-digit code as CUSTOM/INVALID_CHECKSUM",
    )
    a.add_argument(
        "--acknowledge-duplicates",
        action="store_true",
        help="create even if the code is already stored on another Release",
    )
    a.add_argument("--work-id", metavar="ID", help="link an existing Work (work.mode existing)")
    a.add_argument(
        "--release-id", metavar="ID", help="add to an existing Release (release.mode existing)"
    )
    cc._add_field_flags(a, cc._WORK, prefix="work-", dest_prefix=_dest("work", ""))
    cc._add_field_flags(a, cc._RELEASE, prefix="release-", dest_prefix=_dest("release", ""))
    cc._add_field_flags(a, cc._HOLDING, dest_prefix=_dest("holding", ""))
    a.add_argument(
        "--creator",
        action="append",
        default=[],
        metavar="NAME:ROLE",
        help="a creator of a new Work (for example Ada:AUTHOR); repeatable",
    )
    a.add_argument(
        "--format",
        dest="format_flag",
        action="append",
        default=[],
        metavar="CODE[:QTY]",
        help="a media format of a new Release (BLU_RAY, DVD:2); repeatable",
    )
    a.add_argument(
        "--no-holding",
        action="store_true",
        help="add no Holding (default: one PHYSICAL copy unless a holding flag or --file says "
        "otherwise)",
    )
    cc._add_body_options(a, clear=False)
    cc._add_write_options(a, review=True)
    a.set_defaults(scan_mode="add", mutating=True)


# --- request building --------------------------------------------------------------------


@dataclass(frozen=True)
class CodeLine:
    line: int  # 1-based line number in the input
    code: str
    hint: str | None


def parse_code_file(text: str, default_hint: str | None) -> list[CodeLine]:
    out: list[CodeLine] = []
    for no, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        code, _sep, hint_text = line.partition(",")
        code, hint_text = code.strip(), hint_text.strip()
        if "," in hint_text:
            raise cc.UsageError(f"line {no}: expected CODE or CODE,HINT")
        if not code or len(code) > MAX_RAW_CODE:
            raise cc.UsageError(f"line {no}: a code is 1-{MAX_RAW_CODE} characters")
        hint = default_hint
        if hint_text:
            try:
                hint = _hint(hint_text)
            except argparse.ArgumentTypeError as exc:
                raise cc.UsageError(f"line {no}: {exc}") from None
        out.append(CodeLine(no, code, hint))
        if len(out) > MAX_CODES:
            raise cc.UsageError(f"too many codes (limit {MAX_CODES})")
    if not out:
        raise cc.UsageError("the code file has no codes")
    return out


def _resolve_item(args: argparse.Namespace, code: str, hint: str | None) -> JsonObject:
    item: JsonObject = {"raw_code": code}
    if args.symbology:
        item["symbology"] = args.symbology
    if args.scheme:
        item["scheme"] = args.scheme.upper()
    if args.addon:
        item["addon"] = args.addon
    if hint:
        item["media_hint"] = hint
    return item


def _build_commit(args: argparse.Namespace) -> JsonObject:
    body: JsonObject = {}
    if args.file:
        file_body = cc.load_json_object(args.file, "entry file")
        cc._reject_nulls(file_body, "entry file")
        if "scan" in file_body:
            raise cc.UsageError("entry file must not contain scan; use CODE and the scan flags")
        body.update(file_body)

    def fields(section: str, specs: Sequence[cc.FieldSpec]) -> JsonObject:
        out: JsonObject = {}
        for _flag, field, kind in specs:
            value = getattr(args, _dest(section, field), None)
            if value is not None:
                out[field] = value.upper() if kind == "upper" else value
        return out

    work = fields("work", cc._WORK)
    if args.creator:
        cc._work_sugar(args, work)
    if args.work_id:
        if work:
            raise cc.UsageError("--work-id (existing Work) cannot be combined with --work-* flags")
        body["work"] = {"mode": "existing", "work_id": args.work_id}
    elif work:
        body["work"] = {**(body.get("work") or {}), "mode": "new", **work}

    release = fields("release", cc._RELEASE)
    cc._release_sugar(args, release)
    if args.release_id:
        if release:
            raise cc.UsageError(
                "--release-id (existing Release) cannot be combined with --release-* or --format"
            )
        body["release"] = {"mode": "existing", "release_id": args.release_id}
    elif release:
        body["release"] = {**(body.get("release") or {}), "mode": "new", **release}
    elif "release" not in body:
        body["release"] = {"mode": "new"}

    holding = fields("holding", cc._HOLDING)
    if args.no_holding and holding:
        raise cc.UsageError("--no-holding cannot be combined with holding flags")
    if holding:
        body["holding"] = {**(body.get("holding") or {}), **holding}
    elif not args.no_holding and "holding" not in body:
        body["holding"] = {"ownership_kind": "PHYSICAL"}
    if args.acknowledge_duplicates:
        body["acknowledge_duplicates"] = True

    set_body = cc.parse_set(args.set)
    cc._reject_nulls(set_body, "--set")
    body.update(set_body)

    scan: JsonObject = {"raw_code": args.code}
    if args.symbology:
        scan["symbology"] = args.symbology
    if args.addon:
        scan["addon"] = args.addon
    if args.hint:
        scan["media_hint"] = args.hint
    if args.source:
        scan["source"] = args.source.upper()
    if args.accept_invalid:
        scan["accept_invalid"] = True
    body["scan"] = scan
    return body


def prepare(args: argparse.Namespace) -> None:
    """Validate arguments and build bodies before any network call (raises UsageError)."""
    if args.scan_mode == "resolve":
        if bool(args.code) == bool(args.file):
            raise cc.UsageError("give either CODE or --file")
        if args.file:
            if args.addon:
                raise cc.UsageError("--addon applies to one code; it cannot be used with --file")
            args.code_lines = parse_code_file(cc.read_text(args.file, "code file"), args.hint)
        return
    args.key = operations.validate_idempotency_key(
        args.idempotency_key or operations.new_idempotency_key()
    )
    args.dry_run = bool(args.dry_run)
    args.body = _build_commit(args)


# --- handlers ----------------------------------------------------------------------------


def resolve_batch(client: AccessionClient, items: Sequence[JsonObject]) -> list[JsonObject]:
    """Resolve ``items`` in chunks of BATCH_SIZE; results come back in input order."""
    results: list[JsonObject] = []
    for start in range(0, len(items), BATCH_SIZE):
        chunk = list(items[start : start + BATCH_SIZE])
        resp = client.request("POST", _RESOLVE_BATCH, json_body={"codes": chunk})
        got = resp.body.get("results")
        if not isinstance(got, list) or len(got) != len(chunk):
            raise ApiError(
                resp.status,
                "CLIENT_INVALID_RESPONSE",
                "resolve-batch returned the wrong number of results",
            )
        results.extend(got)
    return results


def _cmd_resolve(args: argparse.Namespace, client: AccessionClient) -> None:
    if args.file:
        lines: list[CodeLine] = args.code_lines
        results = resolve_batch(client, [_resolve_item(args, cl.code, cl.hint) for cl in lines])
        if args.json:
            sys.stdout.write(render.json_text({"results": results}) + "\n")
        else:
            sys.stdout.write(render_batch(lines, results) + "\n")
        failed = sum(1 for r in results if "error" in r)
        if failed:
            sys.stderr.write(f"{failed} of {len(results)} codes could not be resolved\n")
            args.exit_override = exit_codes.VALIDATION
        return
    resp = client.request("POST", _RESOLVE, json_body=_resolve_item(args, args.code, args.hint))
    cc.emit(args, resp, render_resolve(resp.body, args.base_url))


def _cmd_add(args: argparse.Namespace, client: AccessionClient) -> None:
    try:
        resp = operations.write(
            client,
            "POST",
            _COMMIT,
            args.body,
            idempotency_key=args.key,
            dry_run=args.dry_run,
            review_fallback=cc.review_fallback(args),
        )
    except ApiError as err:
        if err.code == "POSSIBLE_DUPLICATE":
            err.hint = (
                "this code is already on another Release. To add a copy of that Release, rerun "
                "with --release-id ID (and no --work-*/--release-* flags); for a genuinely "
                "different edition, rerun with --acknowledge-duplicates"
            )
        raise
    cc.emit(args, resp, "" if resp.status == 202 else render_add(resp, args.key, args.base_url))


HANDLERS: dict[tuple[str, ...], cc.Handler] = {
    ("scan", "resolve"): _cmd_resolve,
    ("scan", "add"): _cmd_add,
}


# --- rendering ---------------------------------------------------------------------------


def render_resolve(body: JsonObject, base_url: str = "") -> str:
    cls = body.get("classification") or {}
    review = "  (needs review)" if body.get("needs_review") else ""
    classified = (
        f"classified: {clean(cls.get('scheme'))} {clean(cls.get('normalized_value'))}"
        f"  ({clean(cls.get('validation_state'))})"
    )
    if cls.get("input_scheme") != cls.get("scheme"):
        classified += f"  read as {clean(cls.get('input_scheme'))}"
    lines = [classified, f"match status: {clean(body.get('match_status'))}{review}"]
    matches = body.get("matches") or []
    if matches:
        lines.append(
            rc.table(
                ["KIND", "LABEL", "WORKS", "OWNED", "CONFIDENCE", "URL"],
                [
                    [
                        m.get("kind"),
                        m.get("label"),
                        ",".join(clean(w) for w in m.get("work_ids") or []) or "-",
                        m.get("owned_holding_count"),
                        m.get("confidence"),
                        display_url(m.get("ui_url"), base_url),
                    ]
                    for m in matches
                ],
            )
        )
    else:
        lines.append("no matches")
    lines.extend(
        f"warning {clean(w.get('code'))}: {clean(w.get('message'))}"
        for w in body.get("warnings") or []
    )
    return "\n".join(lines)


def _top_match(matches: Sequence[JsonObject]) -> str:
    if not matches:
        return "-"
    m = matches[0]
    ident = m.get("release_id") or (m.get("work_ids") or ["-"])[0]
    text = f"{clean(m.get('label'))} owned={clean(m.get('owned_holding_count'))} {clean(ident)}"
    return text + (f" (+{len(matches) - 1} more)" if len(matches) > 1 else "")


def render_batch(lines: Sequence[CodeLine], results: Sequence[JsonObject]) -> str:
    rows: list[list[Any]] = []
    for cl, res in zip(lines, results, strict=True):
        if "error" in res:
            err = res["error"] or {}
            status = clean(err.get("code"))
            details = err.get("details")
            if isinstance(details, dict) and details.get("expected_check_digit"):
                status += f" (expected check digit {clean(details['expected_check_digit'])})"
            top = clean(err.get("message"))
        else:
            status = clean(res.get("match_status")) + (
                " (review)" if res.get("needs_review") else ""
            )
            top = _top_match(res.get("matches") or [])
        rows.append([cl.line, cl.code, status, top])
    errors = sum(1 for r in results if "error" in r)
    return (
        rc.table(["LINE", "INPUT", "STATUS", "TOP MATCH"], rows)
        + f"\n{len(results)} codes, {errors} with errors"
    )


def render_add(resp: ApiResponse, key: str, base_url: str) -> str:
    body = resp.body
    text = render.render_catalog_add(body, key, replayed=resp.replayed, base_url=base_url)
    ident = body.get("identifier")
    if not isinstance(ident, dict):
        return text
    stored = (body.get("created") or {}).get("identifier")
    dry = bool(body.get("dry_run"))
    state = ("would store" if dry else "stored") if stored else "already on the release"
    line = (
        f"identifier {clean(ident.get('scheme'))} {clean(ident.get('normalized_value'))}"
        f"  {state}  [{clean(ident.get('validation_state'))}]"
    )
    rows = text.split("\n")
    tail = ("warning ", "(replayed", "idempotency key")
    idx = next((i for i, r in enumerate(rows) if r.startswith(tail)), len(rows))
    rows.insert(idx, line)
    return "\n".join(rows)
