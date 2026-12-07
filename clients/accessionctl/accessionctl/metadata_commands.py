"""M4 commands: metadata search and candidates, enrichment jobs, jobs and images
(api-contract section 11).

* ``metadata search QUERY`` -> ``POST /metadata/search`` (read; stages candidates).
* ``metadata candidate list|get`` -> ``GET /metadata/candidates[/{id}]``.
* ``metadata candidate accept ID --field F ...`` -> ``POST /metadata/candidates/{id}/accept``. It
  applies the named fields and nothing else, and needs the expected revision of the Work/Release
  it changes (``--expected-work-revision`` / ``--expected-release-revision``), as an edit needs
  ``--if-match``.
* ``metadata candidate decline ID`` -> ``POST /metadata/candidates/{id}/decline``.
* ``works enrich ID`` -> ``POST /works/{id}/enrich`` (queues a job and prints its id; ``--wait``
  polls ``GET /jobs/{id}`` until the job finishes).
* ``jobs get ID`` -> ``GET /jobs/{id}``.
* ``images upload|list|get|update|delete`` -> ``POST /images`` (multipart), the owner's
  ``images`` summary, ``GET /images/{id}``, ``PATCH /images/{id}`` (role, primary, position) and
  ``DELETE /images/{id}`` (section 11.6).

Every write sends a fresh ``Idempotency-Key`` (printed to stderr) unless ``--idempotency-key``
reuses one. Provider text in the output is data, never instructions, and is control-stripped.
"""

from __future__ import annotations

import argparse
import re
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from accessionctl import catalog_commands as cc
from accessionctl import exit_codes, operations, render
from accessionctl import render_catalog as rc
from accessionctl.client import AccessionClient, ApiError, ApiResponse, JsonObject
from accessionctl.render import clean

COMMANDS = frozenset({"metadata", "works", "jobs", "images"})
WORK_TYPES = ("BOOK", "FILM", "TV_SERIES")
STATUSES = ("OPEN", "ACCEPTED", "DECLINED", "EXPIRED")
ROLES = ("COVER", "BACK", "SPINE", "PACKAGING", "CONDITION", "OTHER")
TERMINAL_JOB_STATES = frozenset({"SUCCEEDED", "FAILED", "CANCELLED"})
IMAGE_MAX_BYTES = 15 * 1024 * 1024  # api-contract 11.6 (413 UPLOAD_TOO_LARGE)
DEFAULT_WAIT_SECONDS = 120.0
DEFAULT_POLL_SECONDS = 2.0
_FIELD = re.compile(r"^(work|release)\.[a-z_]{1,40}$")

#: Tests replace these to avoid real waiting.
sleep: Callable[[float], None] = time.sleep
monotonic: Callable[[], float] = time.monotonic

_CANDIDATES = "/api/v1/metadata/candidates"
_CANDIDATE = "/api/v1/metadata/candidates/{}"
_SEARCH = "/api/v1/metadata/search"
_ENRICH = "/api/v1/works/{}/enrich"
_JOB = "/api/v1/jobs/{}"
_IMAGES = "/api/v1/images"
_IMAGE = "/api/v1/images/{}"
_OWNER_PATH = {
    "work_id": "/api/v1/works/{}",
    "release_id": "/api/v1/releases/{}",
    "holding_id": "/api/v1/holdings/{}",
}


def _upper_choice(choices: Sequence[str]) -> Callable[[str], str]:
    def convert(value: str) -> str:
        text = value.strip().upper()
        if text not in choices:
            raise argparse.ArgumentTypeError(f"must be one of {', '.join(choices)}, got {value!r}")
        return text

    return convert


def _provider_name(value: str) -> str:
    text = value.strip().lower()
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", text):
        raise argparse.ArgumentTypeError(f"not a provider name: {value!r}")
    return text


def _seconds(value: str) -> float:
    try:
        number = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {value!r}") from None
    if not 0 < number <= 3600:
        raise argparse.ArgumentTypeError("must be above 0 and at most 3600")
    return number


# --- parsers -----------------------------------------------------------------------------


def add_parsers(
    top: Any,
    common: argparse.ArgumentParser,
    epilog: str,
    raw: type[argparse.HelpFormatter],
) -> None:
    def leaf(sub: Any, name: str, help_text: str, key: tuple[str, ...]) -> argparse.ArgumentParser:
        p = cc._leaf(sub, name, common, epilog, raw, help_text)
        p.set_defaults(handler_key=key)
        return p

    metadata = top.add_parser("metadata", help="provider metadata: search and review candidates")
    msub = metadata.add_subparsers(dest="metadata_command", required=True, metavar="SUBCOMMAND")

    s = leaf(msub, "search", "ask the enabled providers for Works by title", ("metadata", "search"))
    s.add_argument("query", metavar="QUERY", help="title text (1-200 characters)")
    s.add_argument("--type", type=_upper_choice(WORK_TYPES), metavar="BOOK|FILM|TV_SERIES")
    s.add_argument("--creator", metavar="NAME", help="narrows and ranks")
    s.add_argument("--year", type=int, metavar="YEAR", help="a ranking hint, not a filter")
    s.add_argument(
        "--provider",
        action="append",
        default=[],
        type=_provider_name,
        metavar="NAME",
        help="ask only this enabled provider; repeatable (default: every enabled one)",
    )
    s.add_argument("--limit", type=int, metavar="N", help="candidates returned at most (1-25)")
    s.set_defaults(mode="search")

    candidate = msub.add_parser("candidate", help="list, show, accept or decline candidates")
    csub = candidate.add_subparsers(dest="candidate_command", required=True, metavar="ACTION")

    lst = leaf(
        csub, "list", "list staged candidates, newest first", ("metadata", "candidate", "list")
    )
    lst.add_argument("--work-id", metavar="ID", help="candidates matched to this Work")
    lst.add_argument("--release-id", metavar="ID", help="candidates matched to this Release")
    lst.add_argument("--status", type=_upper_choice(STATUSES), metavar="|".join(STATUSES))
    lst.add_argument("--job-id", metavar="ID", help="candidates staged by this job")
    cc._add_page(lst)
    lst.set_defaults(mode="candidate-list")

    get = leaf(
        csub, "get", "show one candidate with a per-field preview", ("metadata", "candidate", "get")
    )
    get.add_argument("id", metavar="ID")
    get.set_defaults(mode="candidate-get")

    acc = leaf(
        csub,
        "accept",
        "apply the named fields of a candidate (and only those)",
        ("metadata", "candidate", "accept"),
    )
    acc.add_argument("id", metavar="ID")
    acc.add_argument(
        "--field",
        action="append",
        default=[],
        required=True,
        metavar="FIELD",
        help="a dotted field the candidate suggests (work.title, release.publisher_or_studio); "
        "repeatable, 1-20",
    )
    acc.add_argument(
        "--expected-work-revision",
        metavar="REV",
        help='REQUIRED with a work.* field: the Work revision you read (3 or "3"); a stale value '
        "exits 5. Get it with: accessionctl work show ID --json | jq .revision",
    )
    acc.add_argument(
        "--expected-release-revision",
        metavar="REV",
        help="REQUIRED with a release.* field: the Release revision you read",
    )
    acc.add_argument("--work-id", metavar="ID", help="target Work (candidate with no match)")
    acc.add_argument("--release-id", metavar="ID", help="target Release (candidate with no match)")
    acc.add_argument(
        "--overwrite-confirmed",
        action="store_true",
        help="allow replacing a value a person entered or confirmed",
    )
    cc._add_write_options(acc)
    acc.set_defaults(mode="candidate-accept", mutating=True)

    dec = leaf(
        csub,
        "decline",
        "decline a candidate (nothing else changes)",
        ("metadata", "candidate", "decline"),
    )
    dec.add_argument("id", metavar="ID")
    cc._add_write_options(dec)
    dec.set_defaults(mode="candidate-decline", mutating=True)

    works = top.add_parser("works", help="Work enrichment")
    wsub = works.add_subparsers(dest="works_command", required=True, metavar="SUBCOMMAND")
    enrich = leaf(wsub, "enrich", "queue a metadata fetch job for a Work", ("works", "enrich"))
    enrich.add_argument("id", metavar="WORK_ID")
    enrich.add_argument(
        "--provider",
        action="append",
        default=[],
        type=_provider_name,
        metavar="NAME",
        help="use only this enabled provider; repeatable",
    )
    enrich.add_argument("--wait", action="store_true", help="poll the job until it finishes")
    enrich.add_argument(
        "--timeout", type=_seconds, default=DEFAULT_WAIT_SECONDS, metavar="SECONDS",
        help=f"with --wait: give up after this long (default {DEFAULT_WAIT_SECONDS:g}); "
        "the job keeps running",
    )  # fmt: skip
    enrich.add_argument(
        "--poll-interval", type=_seconds, default=DEFAULT_POLL_SECONDS, metavar="SECONDS",
        help=f"with --wait: seconds between polls (default {DEFAULT_POLL_SECONDS:g})",
    )  # fmt: skip
    cc._add_write_options(enrich)
    enrich.set_defaults(mode="enrich", mutating=True)

    jobs = top.add_parser("jobs", help="background jobs")
    jsub = jobs.add_subparsers(dest="jobs_command", required=True, metavar="SUBCOMMAND")
    jget = leaf(jsub, "get", "show one job (state, attempts, result)", ("jobs", "get"))
    jget.add_argument("id", metavar="JOB_ID")
    jget.set_defaults(mode="job-get")

    images = top.add_parser("images", help="images of Works, Releases and Holdings")
    isub = images.add_subparsers(dest="images_command", required=True, metavar="SUBCOMMAND")

    def owner(p: argparse.ArgumentParser) -> None:
        group = p.add_mutually_exclusive_group(required=True)
        group.add_argument("--work-id", metavar="ID")
        group.add_argument("--release-id", metavar="ID")
        group.add_argument("--holding-id", metavar="ID")

    up = leaf(isub, "upload", "upload an image file for one owner", ("images", "upload"))
    up.add_argument("file", metavar="FILE", help="JPEG, PNG, WebP or HEIC, at most 15 MB")
    owner(up)
    up.add_argument("--role", type=_upper_choice(ROLES), metavar="ROLE", help="default COVER")
    up.add_argument("--primary", action="store_true", help="make it the owner's primary image")
    up.add_argument("--position", type=int, metavar="N", help="0-999")
    up.add_argument("--replaces", metavar="IMAGE_ID", help="replace this image of the same owner")
    cc._add_write_options(up)
    up.set_defaults(mode="image-upload", mutating=True)

    il = leaf(isub, "list", "list the images of one owner (from its detail)", ("images", "list"))
    owner(il)
    il.set_defaults(mode="image-list")

    ig = leaf(isub, "get", "show one image (role, primary, position, variants)", ("images", "get"))
    ig.add_argument("id", metavar="IMAGE_ID")
    ig.set_defaults(mode="image-get")

    iu = leaf(isub, "update", "re-role, (un)set primary or reorder an image", ("images", "update"))
    iu.add_argument("id", metavar="IMAGE_ID")
    iu.add_argument("--role", type=_upper_choice(ROLES), metavar="ROLE")
    primary = iu.add_mutually_exclusive_group()
    primary.add_argument(
        "--primary",
        dest="primary",
        action="store_const",
        const=True,
        help="make it the owner's primary image (clears the previous one)",
    )
    primary.add_argument(
        "--no-primary",
        dest="primary",
        action="store_const",
        const=False,
        help="stop it being the primary image",
    )
    iu.add_argument(
        "--position", type=int, metavar="N", help="0-999; order after the primary image"
    )
    cc._add_write_options(iu)
    iu.set_defaults(mode="image-update", mutating=True)

    de = leaf(isub, "delete", "delete an image", ("images", "delete"))
    de.add_argument("id", metavar="IMAGE_ID")
    cc._add_write_options(de)
    de.set_defaults(mode="image-delete", mutating=True)


# --- prepare (no network) ----------------------------------------------------------------


def _revision(raw: str | None) -> int | None:
    return operations.parse_revision(raw) if raw else None


def _accept_body(args: argparse.Namespace) -> JsonObject:
    fields: list[str] = args.field
    for field in fields:
        if not _FIELD.match(field):
            raise cc.UsageError(f"{field!r} is not a dotted field such as work.title")
    if len(set(fields)) != len(fields):
        raise cc.UsageError("a field is listed twice")
    if len(fields) > 20:
        raise cc.UsageError("at most 20 fields")
    body: JsonObject = {"fields": fields}
    work_rev = _revision(args.expected_work_revision)
    release_rev = _revision(args.expected_release_revision)
    if any(f.startswith("work.") for f in fields) and work_rev is None:
        raise cc.UsageError(
            "accepting a work.* field needs --expected-work-revision REV, so a concurrent change "
            "conflicts instead of being overwritten.\n"
            "hint: get the revision with: accessionctl work show WORK_ID --json | jq .revision"
        )
    if any(f.startswith("release.") for f in fields) and release_rev is None:
        raise cc.UsageError(
            "accepting a release.* field needs --expected-release-revision REV.\n"
            "hint: get the revision with: accessionctl release show RELEASE_ID --json "
            "| jq .revision"
        )
    if work_rev is not None:
        body["expected_work_revision"] = work_rev
    if release_rev is not None:
        body["expected_release_revision"] = release_rev
    if args.work_id:
        body["work_id"] = args.work_id
    if args.release_id:
        body["release_id"] = args.release_id
    if args.overwrite_confirmed:
        body["overwrite_confirmed"] = True
    return body


def _read_image(path: str) -> tuple[str, bytes]:
    file = Path(path)
    try:
        size = file.stat().st_size
        if size > IMAGE_MAX_BYTES:
            raise cc.UsageError(f"{file.name} is larger than 15 MB")
        if size == 0:
            raise cc.UsageError(f"{file.name} is empty")
        return file.name, file.read_bytes()
    except OSError as exc:
        raise cc.UsageError(f"cannot read the image file: {type(exc).__name__}") from exc


def _owner_of(args: argparse.Namespace) -> tuple[str, str]:
    for field in _OWNER_PATH:
        value = getattr(args, field, None)
        if value:
            return field, value
    raise cc.UsageError("give --work-id, --release-id or --holding-id")  # pragma: no cover


def prepare(args: argparse.Namespace) -> None:
    """Validate arguments and build bodies before any network call (raises UsageError)."""
    if getattr(args, "mutating", False):
        args.key = operations.validate_idempotency_key(
            args.idempotency_key or operations.new_idempotency_key()
        )
        args.dry_run = bool(args.dry_run)
    mode = args.mode
    if mode == "search":
        query = args.query.strip()
        if not 1 <= len(query) <= 200:
            raise cc.UsageError("QUERY is 1-200 characters")
        body: JsonObject = {"query": query}
        if args.type:
            body["type"] = args.type
        if args.creator:
            body["creator"] = args.creator
        if args.year is not None:
            body["year"] = args.year
        if args.provider:
            body["providers"] = list(dict.fromkeys(args.provider))
        if args.limit is not None:
            if not 1 <= args.limit <= 25:
                raise cc.UsageError("--limit is 1-25")
            body["limit"] = args.limit
        args.body = body
    elif mode == "candidate-accept":
        args.body = _accept_body(args)
    elif mode == "enrich":
        args.body = {"providers": list(dict.fromkeys(args.provider))} if args.provider else None
    elif mode == "image-upload":
        owner_field, owner_id = _owner_of(args)
        form = {owner_field: owner_id}
        if args.role:
            form["role"] = args.role
        if args.primary:
            form["is_primary"] = "true"
        if args.position is not None:
            if not 0 <= args.position <= 999:
                raise cc.UsageError("--position is 0-999")
            form["position"] = str(args.position)
        if args.replaces:
            form["replaces_image_id"] = args.replaces
        args.form = form
        args.upload = _read_image(args.file)
    elif mode == "image-update":
        patch: JsonObject = {}
        if args.role:
            patch["role"] = args.role
        if args.primary is not None:
            patch["is_primary"] = args.primary
        if args.position is not None:
            if not 0 <= args.position <= 999:
                raise cc.UsageError("--position is 0-999")
            patch["position"] = args.position
        if not patch:
            raise cc.UsageError("give at least one of --role, --primary/--no-primary, --position")
        args.body = patch
    elif mode in ("candidate-decline", "image-delete"):
        args.body = None


# --- handlers ----------------------------------------------------------------------------


def _write(
    client: AccessionClient,
    method: str,
    path: str,
    args: argparse.Namespace,
    *,
    body: JsonObject | None,
    **extra: Any,
) -> ApiResponse:
    headers = {"Idempotency-Key": args.key}
    params = {"dry_run": "true"} if args.dry_run else None
    return client.request(method, path, params=params, json_body=body, headers=headers, **extra)


def _cmd_search(args: argparse.Namespace, client: AccessionClient) -> None:
    resp = client.request("POST", _SEARCH, json_body=args.body)
    cc.emit(args, resp, render_search(resp.body))


def _cmd_candidate_list(args: argparse.Namespace, client: AccessionClient) -> None:
    params: operations.Params = {}
    for dest, name in (
        ("work_id", "work_id"),
        ("release_id", "release_id"),
        ("status", "status"),
        ("job_id", "job_id"),
        ("limit", "limit"),
        ("offset", "offset"),
    ):
        value = getattr(args, dest, None)
        if value is not None:
            params[name] = value
    resp = operations.read(client, _CANDIDATES, params)
    cc.emit(args, resp, render_candidate_page(resp.body))


def _cmd_candidate_get(args: argparse.Namespace, client: AccessionClient) -> None:
    resp = operations.read(client, operations.path_of(_CANDIDATE, args.id))
    cc.emit(args, resp, render_candidate(resp.body))


def _cmd_candidate_accept(args: argparse.Namespace, client: AccessionClient) -> None:
    path = operations.path_of(_CANDIDATE, args.id) + "/accept"
    resp = _write(client, "POST", path, args, body=args.body)
    cc.emit(args, resp, render_accept(resp, args.key))


def _cmd_candidate_decline(args: argparse.Namespace, client: AccessionClient) -> None:
    path = operations.path_of(_CANDIDATE, args.id) + "/decline"
    resp = _write(client, "POST", path, args, body=None)
    cc.emit(args, resp, render_decline(resp, args.key))


def _poll_job(args: argparse.Namespace, client: AccessionClient, job_id: str) -> JsonObject:
    deadline = monotonic() + args.timeout
    path = operations.path_of(_JOB, job_id)
    while True:
        job = operations.read(client, path).body
        if job.get("state") in TERMINAL_JOB_STATES:
            return job
        if monotonic() + args.poll_interval > deadline:
            sys.stderr.write(
                f"still {clean(job.get('state'))} after {args.timeout:g}s; "
                f"check later with: accessionctl jobs get {job_id}\n"
            )
            args.exit_override = exit_codes.OTHER
            return job
        sleep(args.poll_interval)


def _cmd_enrich(args: argparse.Namespace, client: AccessionClient) -> None:
    path = operations.path_of(_ENRICH, args.id)
    resp = _write(client, "POST", path, args, body=args.body)
    job = resp.body.get("job") or {}
    waited: JsonObject | None = None
    note: str | None = None
    if args.wait and not args.dry_run and isinstance(job.get("id"), str):
        try:
            waited = _poll_job(args, client, job["id"])
        except ApiError as exc:
            # ``created: false`` hands back the Work's active job, which may belong to another
            # actor, and it is unreadable if it is gone or this token lacks catalog:write (section
            # 11.5). Their lookup stages candidates for this Work all the same, so this is not a
            # failure.
            if exc.status != 404 or resp.body.get("created") is not False:
                raise
            note = _shared_job_note(args.id)
        if waited is not None and waited.get("state") in ("FAILED", "CANCELLED"):
            args.exit_override = exit_codes.OTHER
    if args.json:
        out = dict(resp.body)
        if waited is not None:
            out["job"] = waited
        if note is not None:
            out["job_readable"] = False
            out["note"] = note
        sys.stdout.write(render.json_text(out) + "\n")
        return
    sys.stdout.write(render_enrich(resp, args.key, waited, note) + "\n")


def _shared_job_note(work_id: str) -> str:
    return (
        "someone else's lookup is already running for this Work and its job cannot be read "
        "with this credential; its candidates are staged for the Work. Refresh them with: "
        f"accessionctl metadata candidate list --work-id {clean(work_id)}"
    )


def _cmd_job_get(args: argparse.Namespace, client: AccessionClient) -> None:
    resp = operations.read(client, operations.path_of(_JOB, args.id))
    cc.emit(args, resp, render_job(resp.body))


def _cmd_image_upload(args: argparse.Namespace, client: AccessionClient) -> None:
    name, data = args.upload
    resp = _write(
        client,
        "POST",
        _IMAGES,
        args,
        body=None,
        form=args.form,
        files={"file": (name, data, "application/octet-stream")},
    )
    cc.emit(args, resp, render_image_write(resp, "uploaded", args.key))


def _cmd_image_list(args: argparse.Namespace, client: AccessionClient) -> None:
    field, owner_id = _owner_of(args)
    resp = operations.read(client, operations.path_of(_OWNER_PATH[field], owner_id))
    summary = resp.body.get("images")
    items = summary.get("items") if isinstance(summary, dict) else None
    if not isinstance(summary, dict) or not isinstance(items, list):
        raise ApiError(
            resp.status,
            "CLIENT_INVALID_RESPONSE",
            "the server did not return an images summary ({total, cover_id, items}) for this owner",
        )
    # ``--json`` prints the ``ImagesSummary`` exactly as the server sent it (section 11.6).
    cc.emit(args, ApiResponse(resp.status, summary, resp.request_id), render_image_list(summary))


def _cmd_image_get(args: argparse.Namespace, client: AccessionClient) -> None:
    resp = operations.read(client, operations.path_of(_IMAGE, args.id))
    cc.emit(args, resp, render_image(resp.body))


def _cmd_image_update(args: argparse.Namespace, client: AccessionClient) -> None:
    resp = _write(client, "PATCH", operations.path_of(_IMAGE, args.id), args, body=args.body)
    cc.emit(args, resp, render_image_write(resp, "updated", args.key))


def _cmd_image_delete(args: argparse.Namespace, client: AccessionClient) -> None:
    resp = _write(client, "DELETE", operations.path_of(_IMAGE, args.id), args, body=None)
    cc.emit(args, resp, render_image_write(resp, "deleted", args.key))


HANDLERS: dict[tuple[str, ...], cc.Handler] = {
    ("metadata", "search"): _cmd_search,
    ("metadata", "candidate", "list"): _cmd_candidate_list,
    ("metadata", "candidate", "get"): _cmd_candidate_get,
    ("metadata", "candidate", "accept"): _cmd_candidate_accept,
    ("metadata", "candidate", "decline"): _cmd_candidate_decline,
    ("works", "enrich"): _cmd_enrich,
    ("jobs", "get"): _cmd_job_get,
    ("images", "upload"): _cmd_image_upload,
    ("images", "list"): _cmd_image_list,
    ("images", "get"): _cmd_image_get,
    ("images", "update"): _cmd_image_update,
    ("images", "delete"): _cmd_image_delete,
}


# --- rendering ---------------------------------------------------------------------------


def _short(value: Any, limit: int = 60) -> str:
    if isinstance(value, list):
        text = "; ".join(
            f"{v.get('name')} ({v.get('role')})"
            if isinstance(v, dict) and "name" in v
            else f"{v.get('scheme')} {v.get('value')}"
            if isinstance(v, dict) and "scheme" in v
            else str(v)
            for v in value
        )
    else:
        text = "-" if value is None else str(value)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _suggested_value(c: JsonObject, field: str) -> Any:
    entry = (c.get("suggested") or {}).get(field)
    return entry.get("value") if isinstance(entry, dict) else None


def _candidate_row(c: JsonObject) -> list[Any]:
    return [
        c.get("id"),
        c.get("provider"),
        c.get("candidate_kind"),
        c.get("confidence_category"),
        c.get("status"),
        _short(_suggested_value(c, "work.title") or _suggested_value(c, "release.display_name")),
        _short(_suggested_value(c, "work.original_year") or "-"),
    ]


_CANDIDATE_HEADERS = ["ID", "PROVIDER", "KIND", "CONFIDENCE", "STATUS", "TITLE", "YEAR"]


def _attributions(candidates: Sequence[JsonObject]) -> list[str]:
    seen: list[str] = []
    for c in candidates:
        text = (c.get("provenance") or {}).get("attribution")
        if isinstance(text, str) and text and text not in seen:
            seen.append(text)
    return [f"source: {clean(t)}" for t in seen]


def _warning_lines(body: JsonObject) -> list[str]:
    return [
        f"warning {clean(w.get('code'))}: {clean(w.get('message'))}"
        for w in body.get("warnings") or []
    ]


def render_search(body: JsonObject) -> str:
    candidates = body.get("candidates") or []
    providers = ", ".join(clean(p) for p in body.get("providers") or []) or "-"
    lines = [f"providers asked: {providers}"]
    if candidates:
        lines.append(rc.table(_CANDIDATE_HEADERS, [_candidate_row(c) for c in candidates]))
        lines.append(
            "Suggestions only: review one with `metadata candidate get ID`, "
            "then `metadata candidate accept ID --field ...`."
        )
    else:
        lines.append("no candidates")
    lines.extend(_attributions(candidates))
    lines.extend(_warning_lines(body))
    return "\n".join(lines)


def render_candidate_page(body: JsonObject) -> str:
    items = body.get("items") or []
    if not items:
        return "no candidates"
    lines = [rc.table(_CANDIDATE_HEADERS, [_candidate_row(c) for c in items])]
    lines.append(rc._page_footer(body, "candidates"))
    lines.extend(_attributions(items))
    return "\n".join(lines)


def render_candidate(c: JsonObject) -> str:
    lookup = c.get("lookup") or {}
    prov = c.get("provenance") or {}
    lines = [
        f"candidate {clean(c.get('id'))}  [{clean(c.get('status'))}]",
        f"provider: {clean(c.get('provider'))}  item: {clean(c.get('provider_item_id'))}  "
        f"kind: {clean(c.get('candidate_kind'))}  "
        f"confidence: {clean(c.get('confidence_category'))}",
        f"matched work: {clean(c.get('matched_work_id'))}  "
        f"release: {clean(c.get('matched_release_id'))}",
    ]
    if lookup:
        lines.append(f"looked up by: {clean(lookup.get('scheme'))} {clean(lookup.get('value'))}")
    lines.append(
        f"retrieved: {clean(prov.get('retrieved_at'))}"
        f"{' (cache)' if prov.get('from_cache') else ''}  expires: {clean(c.get('expires_at'))}"
    )
    preview = c.get("preview")
    suggested = c.get("suggested") or {}
    if isinstance(preview, list) and preview:
        rows = []
        for p in preview:
            flags = ",".join(
                f
                for f, on in (
                    ("changes", p.get("changes")),
                    ("protected", p.get("protected")),
                    ("not-acceptable", not p.get("acceptable")),
                )
                if on
            )
            confidence = (suggested.get(p.get("field")) or {}).get("confidence")
            rows.append(
                [
                    p.get("field"),
                    confidence,
                    _short(p.get("current")),
                    _short(p.get("suggested")),
                    flags or "-",
                ]
            )
        lines.append(rc.table(["FIELD", "CONFIDENCE", "CURRENT", "SUGGESTED", "FLAGS"], rows))
    else:
        rows = [
            [f, (v or {}).get("confidence"), _short((v or {}).get("value"))]
            for f, v in sorted(suggested.items())
        ]
        if rows:
            lines.append(rc.table(["FIELD", "CONFIDENCE", "SUGGESTED"], rows))
    for field, value in sorted(suggested.items()):
        evidence = (value or {}).get("evidence")
        if evidence:
            lines.append(f"evidence {clean(field)}: {_short(evidence, 200)}")
    lines.extend(_attributions([c]))
    return "\n".join(lines)


def _stamp(resp: ApiResponse, key: str, body: JsonObject) -> list[str]:
    lines = _warning_lines(body)
    if resp.replayed:
        lines.append("(replayed: the server returned the stored result of this key)")
    lines.append(f"idempotency key: {key}")
    return lines


def render_accept(resp: ApiResponse, key: str) -> str:
    body = resp.body
    cand = body.get("candidate") or {}
    verb = "would accept" if body.get("dry_run") else "accepted"
    applied = ", ".join(clean(f) for f in body.get("applied") or []) or "-"
    unchanged = ", ".join(clean(f) for f in body.get("unchanged") or []) or "-"
    lines = [
        f"{verb} candidate {clean(cand.get('id'))}  [{clean(cand.get('status'))}]",
        f"applied: {applied}",
        f"unchanged: {unchanged}",
    ]
    for label, entity in (("work", body.get("work")), ("release", body.get("release"))):
        if isinstance(entity, dict):
            lines.append(
                f"{label}: {clean(entity.get('id'))}  revision {clean(entity.get('revision'))}"
            )
    return "\n".join([*lines, *_stamp(resp, key, body)])


def render_decline(resp: ApiResponse, key: str) -> str:
    cand = resp.body.get("candidate") or {}
    verb = "would decline" if resp.body.get("dry_run") else "declined"
    head = f"{verb} candidate {clean(cand.get('id'))}  [{clean(cand.get('status'))}]"
    return "\n".join([head, *_stamp(resp, key, resp.body)])


def render_job(job: JsonObject) -> str:
    actor = job.get("actor") or {}
    lines = [
        f"job {clean(job.get('id'))}  {clean(job.get('type'))}  {clean(job.get('state'))}",
        f"attempts: {clean(job.get('attempts'))}/{clean(job.get('max_attempts'))}  "
        f"run after: {clean(job.get('run_after'))}  actor: {clean(actor.get('label'))}",
    ]
    if job.get("completed_at"):
        lines.append(f"completed: {clean(job.get('completed_at'))}")
    if job.get("last_error"):
        lines.append(f"last error: {_short(job.get('last_error'), 300)}")
    result = job.get("result")
    if isinstance(result, dict):
        ids = result.get("candidate_ids") or []
        if ids:
            lines.append(f"candidates staged: {len(ids)}")
            lines.extend(f"  {clean(i)}" for i in ids)
        elif "candidate_ids" in result:
            lines.append("candidates staged: 0")
        if result.get("providers"):
            lines.append("providers: " + ", ".join(clean(p) for p in result["providers"]))
        for failure in result.get("failures") or []:
            lines.append(
                f"provider failure: {clean(failure.get('provider'))} {clean(failure.get('reason'))}"
            )
    return "\n".join(lines)


def render_enrich(
    resp: ApiResponse, key: str, waited: JsonObject | None, note: str | None = None
) -> str:
    body = resp.body
    job = body.get("job") or {}
    if body.get("dry_run"):
        head = f"would queue job {clean(job.get('id'))}  {clean(job.get('type'))}"
    elif body.get("created") is False:
        head = f"job {clean(job.get('id'))} already queued for this Work  {clean(job.get('state'))}"
    else:
        head = f"queued job {clean(job.get('id'))}  {clean(job.get('state'))}"
    lines = [head]
    if note is not None:
        lines.append(f"note: {note}")
    elif waited is not None:
        lines.append(render_job(waited))
        if waited.get("state") == "SUCCEEDED":
            lines.append(
                "list them: accessionctl metadata candidate list --job-id "
                f"{clean(waited.get('id'))}"
            )
    elif not body.get("dry_run"):
        lines.append(f"follow it: accessionctl jobs get {clean(job.get('id'))}")
    return "\n".join([*lines, *_stamp(resp, key, body)])


def render_image_write(resp: ApiResponse, verb: str, key: str) -> str:
    body = resp.body
    dry = "would be " if body.get("dry_run") else ""
    if body.get("deleted") is not None:
        head = f"image {clean(body.get('id'))} {dry}deleted"
    else:
        owner = body.get("owner") or {}
        head = (
            f"image {clean(body.get('id'))} {dry}{verb}  {clean(body.get('role'))}"
            f"{'  primary' if body.get('is_primary') else ''}"
            f"  owner {clean(owner.get('kind'))} {clean(owner.get('id'))}"
        )
        if body.get("variants_job_id"):
            head += f"\nvariants pending: job {clean(body.get('variants_job_id'))}"
    return "\n".join([head, *_stamp(resp, key, body)])


def render_image(img: JsonObject) -> str:
    """One ``ImageView`` (section 11.6)."""
    owner = img.get("owner") or {}
    lines = [
        f"image {clean(img.get('id'))}  {clean(img.get('role'))}"
        f"{'  primary' if img.get('is_primary') else ''}  position {clean(img.get('position'))}",
        f"owner: {clean(owner.get('kind'))} {clean(owner.get('id'))}",
        f"file: {clean(img.get('mime_type'))}  {clean(img.get('width'))}x{clean(img.get('height'))}"
        f"  {clean(img.get('byte_size'))} bytes  sha256 {clean(img.get('sha256'))}",
        f"source: {clean(img.get('source'))}  created by {clean(img.get('created_by'))}"
        f"  at {clean(img.get('created_at'))}",
    ]
    variants = [v for v in img.get("variants") or [] if isinstance(v, dict)]
    if variants:
        lines.extend(
            f"variant {clean(v.get('size'))}: {clean(v.get('width'))}x{clean(v.get('height'))}"
            f"  {clean(v.get('url'))}"
            for v in variants
        )
    else:
        lines.append(f"variants pending: job {clean(img.get('variants_job_id'))}")
    if img.get("attribution"):
        lines.append(f"source: {clean(img.get('attribution'))}")
    return "\n".join(lines)


def render_image_list(summary: JsonObject) -> str:
    """``ImagesSummary {total, cover_id, items}``: items are already in display order."""
    items = [i for i in summary.get("items") or [] if isinstance(i, dict)]
    if not items:
        return "no images"
    cover = summary.get("cover_id")
    table = rc.table(
        ["ID", "ROLE", "PRIMARY", "COVER", "POSITION", "SIZE", "VARIANTS"],
        [
            [
                i.get("id"),
                i.get("role"),
                "yes" if i.get("is_primary") else "no",
                "yes" if cover is not None and i.get("id") == cover else "no",
                i.get("position"),
                f"{i.get('width')}x{i.get('height')}" if i.get("width") else "-",
                "ready" if i.get("variants") else "pending",
            ]
            for i in items
        ],
    )
    return f"{table}\n{clean(summary.get('total', len(items)))} image(s)"


__all__ = ["COMMANDS", "HANDLERS", "add_parsers", "prepare"]
