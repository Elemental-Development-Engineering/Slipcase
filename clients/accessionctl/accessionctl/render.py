"""Concise human-readable output. Machine output is ``json_text``."""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urljoin

from accessionctl.client import ApiError, JsonObject

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def clean(value: Any) -> str:
    """Stringify server-provided text with terminal control characters removed."""
    return _CONTROL.sub("?", "-" if value is None else str(value))


def clean_text(value: str) -> str:
    """Like :func:`clean` for multi-line text (keeps newlines and tabs)."""
    return _CONTROL.sub("?", value)


def display_url(value: Any, base_url: str) -> str:
    """Resolve a root-relative ``ui_url`` against the API URL (human output only)."""
    text = clean(value)
    if base_url and text.startswith("/") and not text.startswith("//"):
        return urljoin(base_url, text)
    return text


def json_text(body: JsonObject) -> str:
    return json.dumps(body, indent=2, sort_keys=True, ensure_ascii=False)


def _warnings(body: JsonObject) -> list[str]:
    return [
        f"warning {clean(w.get('code'))}: {clean(w.get('message'))}"
        for w in body.get("warnings") or []
    ]


def _year(body: JsonObject) -> str:
    return f" ({clean(body['original_year'])})" if body.get("original_year") else ""


def render_auth(body: JsonObject) -> str:
    actor = body.get("actor", {})
    lines = [f"actor:   {clean(actor.get('label'))} ({clean(actor.get('kind'))})"]
    agent = body.get("agent")
    if isinstance(agent, dict):
        sponsor = agent.get("sponsor") or {}
        lines.append(f"sponsor: {clean(sponsor.get('username'))}")
        lines.append(f"expires: {clean(agent.get('expires_at') or 'never')}")
    scopes = ", ".join(clean(s) for s in body.get("effective_scopes", [])) or "-"
    lines.append(f"scopes:  {scopes}")
    for p in body.get("profiles") or []:
        lines.append(f"profile: {clean(p.get('display_name'))} ({clean(p.get('permission'))})")
    return "\n".join(lines)


def _search_extras(w: JsonObject) -> str:
    """M2 additions to a search row: owned formats, creators, matched columns."""
    parts = []
    if w.get("owned_formats"):
        parts.append("formats=" + ",".join(clean(f) for f in w["owned_formats"]))
    if w.get("creators"):
        parts.append("by " + ", ".join(clean(c.get("name")) for c in w["creators"]))
    if w.get("matched_on"):
        parts.append("matched=" + ",".join(clean(m) for m in w["matched_on"]))
    return ("  " + "  ".join(parts)) if parts else ""


def render_search(body: JsonObject) -> str:
    lines = [
        f"{clean(w.get('id'))}  {clean(w.get('type')):<8} {clean(w.get('title'))}{_year(w)}"
        f"  releases={clean(w.get('release_count'))} owned={clean(w.get('owned_holding_count'))}"
        + _search_extras(w)
        for w in body.get("items", [])
    ]
    shown = len(body.get("items", []))
    total, offset = clean(body.get("total")), clean(body.get("offset"))
    lines.append(f"{shown} of {total} results (offset {offset})")
    return "\n".join(lines)


def holding_place(item: JsonObject) -> str:
    """Where a Holding is: its location path, else its digital provider, else ``-``."""
    loc = item.get("location")
    prov = item.get("digital_provider")
    if isinstance(loc, dict):
        return " / ".join(clean(p) for p in loc.get("path") or [loc.get("name")])
    if isinstance(prov, dict):
        return clean(prov.get("label"))
    return "-"


def render_work(body: JsonObject, base_url: str = "") -> str:
    lines = [
        f"{clean(body.get('title'))}{_year(body)}",
        f"id:       {clean(body.get('id'))}",
        f"type:     {clean(body.get('type'))}  state: {clean(body.get('metadata_state'))}"
        f"  revision: {clean(body.get('revision'))}",
        f"owned:    {clean(body.get('owned_holding_count'))} holding(s)",
        f"url:      {display_url(body.get('ui_url'), base_url)}",
    ]
    if body.get("creators"):
        lines.append(
            "creators: "
            + ", ".join(
                f"{clean(c.get('name'))} ({clean(c.get('role'))})" for c in body["creators"]
            )
        )
    if body.get("series"):
        lines.append(
            "series:   "
            + ", ".join(
                f"{clean(s.get('name'))} {clean(s.get('label') or '')}".strip()
                for s in body["series"]
            )
        )
    if body.get("owned_formats"):
        lines.append("formats:  " + ", ".join(clean(f) for f in body["owned_formats"]))
    lines.extend(
        f"identifier {clean(i.get('scheme'))} {clean(i.get('normalized_value'))}"
        f"  id={clean(i.get('id'))}"
        for i in body.get("identifiers") or []
    )
    lines.extend(
        f"  release {clean(r.get('id'))}  {clean(r.get('label'))}"
        f"  owned={clean(r.get('owned_holding_count'))}"
        + (
            "  formats=" + ",".join(clean(f.get("code")) for f in r["formats"])
            if r.get("formats")
            else ""
        )
        for r in body.get("releases") or []
    )
    lines.extend(
        f"  holding {clean(h.get('id'))}  {clean(h.get('ownership_kind'))} {clean(h.get('status'))}"
        f"  {holding_place(h)}"
        for h in body.get("holdings") or []
    )
    lines.extend(_activity_lines(body.get("activity")))
    return "\n".join(lines)


def _activity_lines(entries: Any) -> list[str]:
    """The grant-filtered ``activity`` block of Work detail (api-contract A15). ``None`` means
    the token lacks ``activity:read``; ``[]`` means nobody viewable has a session."""
    if entries is None:
        return []
    if not entries:
        return ["activity: none recorded for the people you may view"]
    out = ["activity:"]
    for e in entries:
        cur = e.get("current_session") or {}
        who = clean((e.get("person") or {}).get("display_name"))
        scope = " (whole series)" if cur.get("tracking_level") == "SERIES" else ""
        out.append(
            f"  {who}: {clean(cur.get('state'))}{scope}"
            f"  started {clean(cur.get('started_on') or 'no date')}"
            f"  finished {clean(cur.get('completed_on') or 'no date')}"
            f"  sessions={clean(e.get('session_count'))}"
            f" completed={clean(e.get('completed_count'))}"
            f" last_completed={clean(e.get('last_completed_on') or '-')}"
        )
    return out


def render_catalog_add(
    body: JsonObject, idempotency_key: str, *, replayed: bool, base_url: str = ""
) -> str:
    dry = bool(body.get("dry_run"))
    created = body.get("created") or {}
    lines = ["DRY RUN: nothing was written." if dry else "Catalog entry added."]
    for name in ("work", "release", "holding"):
        item = body.get(name)
        if not isinstance(item, dict):
            continue
        verb = "would create" if dry else "created"
        state = (verb if created.get(name) else "existing") if created else "-"
        url = display_url(item.get("ui_url"), base_url)
        lines.append(f"{name:<8} {clean(item.get('id'))}  {state}  {url}")
    flags = created.get("additional_works") or []
    for i, extra in enumerate(body.get("additional_works") or []):
        verb = "would create" if dry else "created"
        state = (verb if flags[i] else "existing") if i < len(flags) else "-"
        url = display_url(extra.get("ui_url"), base_url)
        lines.append(f"{'work+':<8} {clean(extra.get('id'))}  {state}  {url}")
    if dry and body.get("requires_review"):
        review = body.get("review") or {}
        reasons = ", ".join(clean(r) for r in review.get("reasons", []))
        lines.append(f"requires review: {reasons or 'yes'}")
    if replayed:
        lines.append("(replayed stored result; no second write)")
    lines.extend(_warnings(body))
    lines.append(f"idempotency key: {idempotency_key}")
    return "\n".join(lines)


def _detail_lines(details: Any) -> list[str]:
    """Contract section 3 ``details`` keys the CLI knows: reason, required_scope, errors[]."""
    if not isinstance(details, dict):
        return []
    lines: list[str] = []
    if details.get("reason"):
        lines.append(f"  reason: {clean(details['reason'])}")
    if details.get("expected_check_digit"):
        lines.append(f"  expected check digit: {clean(details['expected_check_digit'])}")
    if details.get("scheme_guess"):
        lines.append(f"  looks like: {clean(details['scheme_guess'])}")
    if details.get("required_scope"):
        lines.append(f"  required scope: {clean(details['required_scope'])}")
    for m in details.get("matches") or []:
        if isinstance(m, dict) and m.get("release_id"):
            lines.append(
                f"  existing release {clean(m.get('release_id'))}"
                f"  {clean(m.get('scheme'))} {clean(m.get('normalized_value'))}"
                f"  owned={clean(m.get('owned_count'))}"
            )
    errors = details.get("errors")
    for item in errors if isinstance(errors, list) else []:
        if not isinstance(item, dict):
            continue
        loc = ".".join(clean(part) for part in item.get("loc") or [])
        lines.append(f"  {loc or '-'}: {clean(item.get('message'))} ({clean(item.get('code'))})")
    return lines


def render_error(err: ApiError, *, as_json: bool) -> str:
    if as_json and err.body is not None:
        return json.dumps(err.body, sort_keys=True, ensure_ascii=False)
    parts = [f"error {clean(err.code)}: {clean(err.message)}"]
    if err.request_id:
        parts.append(f"  request id: {clean(err.request_id)}")
    if err.hint:
        parts.append(f"  hint: {clean(err.hint)}")
    elif err.code == "PROFILE_FORBIDDEN":
        parts.append(
            "  hint: this token may not view/act for that person; "
            "see who it may act for with: accessionctl people list"
        )
    if err.retry_after:
        parts.append(f"  retry after: {clean(err.retry_after)}s")
    parts.extend(_detail_lines(err.details))
    if err.code == "REVIEW_REQUIRED" and isinstance(err.details, dict):
        reasons = ", ".join(clean(r) for r in err.details.get("reasons", []))
        parts.append(f"  review reasons: {reasons or '-'}")
        parts.append(
            "  next: rerun with --review-fallback proposal to file it for review, or save "
            "details.proposal (--json) and run: accessionctl proposal create --file FILE"
        )
    return "\n".join(parts)


def render_proposal_filed(body: JsonObject, base_url: str = "") -> str:
    """``ProposalFiled`` (202): the write was filed for review instead of applied."""
    lines = [
        "Filed for review; nothing was applied yet.",
        f"proposal id: {clean(body.get('proposal_id'))}",
        f"status: {clean(body.get('status'))}",
    ]
    reasons = ", ".join(clean(r) for r in body.get("reasons") or [])
    if reasons:
        lines.append(f"reasons: {reasons}")
    if body.get("ui_url"):
        lines.append(f"review at: {display_url(body['ui_url'], base_url)}")
    lines.extend(_warnings(body))
    return "\n".join(lines)
