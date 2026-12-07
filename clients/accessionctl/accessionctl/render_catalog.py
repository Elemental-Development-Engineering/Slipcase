"""Human output for the M2 catalog commands: concise tables. Machine output is ``--json``.

Every function takes the parsed JSON body and returns text; all server-provided strings go
through :func:`accessionctl.render.clean`.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from accessionctl.client import JsonObject
from accessionctl.render import clean, display_url, holding_place, render_work


def table(headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> str:
    """Left-aligned columns separated by two spaces; the last column is not padded."""
    cells = [[clean(c) for c in row] for row in rows]
    widths = [len(h) for h in headers]
    for row in cells:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))

    def fmt(row: Sequence[str]) -> str:
        parts = [c.ljust(widths[i]) for i, c in enumerate(row[:-1])]
        return "  ".join([*parts, row[-1]]).rstrip()

    return "\n".join([fmt(list(headers)), *(fmt(r) for r in cells)])


def _page_footer(body: JsonObject, noun: str = "results") -> str:
    shown = len(body.get("items") or [])
    return (
        f"{shown} of {clean(body.get('total'))} {noun} "
        f"(offset {clean(body.get('offset'))}, limit {clean(body.get('limit'))})"
    )


def _formats(formats: Any) -> str:
    out = []
    for f in formats or []:
        qty = f.get("quantity")
        out.append(
            f"{clean(f.get('code'))}x{clean(qty)}" if qty not in (None, 1) else clean(f.get("code"))
        )
    return ", ".join(out) or "-"


def _creators(creators: Any) -> str:
    return (
        ", ".join(f"{clean(c.get('name'))} ({clean(c.get('role'))})" for c in creators or []) or "-"
    )


_place = holding_place


def _ident_line(i: JsonObject) -> str:
    state = i.get("validation_state")
    flag = f"  [{clean(state)}]" if state and state not in ("VALID", "UNCHECKED") else ""
    scheme, value = clean(i.get("scheme")), clean(i.get("normalized_value"))
    return f"{scheme} {value}  id={clean(i.get('id'))}{flag}"


# --- resources ---------------------------------------------------------------------------


def holdings_table(holdings: Sequence[JsonObject]) -> str:
    return table(
        ["HOLDING", "KIND", "STATUS", "PLACE", "REV"],
        [
            [
                h.get("id"),
                h.get("ownership_kind"),
                h.get("status"),
                _place(h),
                h.get("revision"),
            ]
            for h in holdings
        ],
    )


def render_release(body: JsonObject, base_url: str = "") -> str:
    lines = [
        clean(body.get("label")),
        f"id:        {clean(body.get('id'))}",
        f"state:     {clean(body.get('metadata_state'))}  revision: {clean(body.get('revision'))}",
        f"formats:   {_formats(body.get('formats'))}",
    ]
    if body.get("coverage_label"):
        lines.append(f"coverage:  {clean(body['coverage_label'])}")
    for c in body.get("contents") or []:
        work = c.get("work") or {}
        lines.append(
            f"content {clean(c.get('sequence'))}: {clean(work.get('id'))}  "
            f"{clean(work.get('type'))}  {clean(work.get('title'))}"
            f"  [{clean(c.get('content_role'))}]"
        )
    for i in body.get("identifiers") or []:
        lines.append(f"identifier {_ident_line(i)}")
    lines.append(f"url:       {display_url(body.get('ui_url'), base_url)}")
    holdings = body.get("holdings") or []
    if holdings:
        lines.append("")
        lines.append(holdings_table(holdings))
    return "\n".join(lines)


def render_holding(body: JsonObject, base_url: str = "") -> str:
    release = body.get("release") or {}
    lines = [
        f"{clean(body.get('ownership_kind'))} {clean(body.get('status'))}",
        f"id:        {clean(body.get('id'))}",
        f"release:   {clean(release.get('id'))}  {clean(release.get('label'))}",
    ]
    for w in body.get("works") or []:
        lines.append(
            f"work:      {clean(w.get('id'))}  {clean(w.get('type'))}  {clean(w.get('title'))}"
        )
    lines.append(f"place:     {_place(body)}")
    if body.get("condition"):
        lines.append(f"condition: {clean(body['condition'])}")
    owner = body.get("owner_person")
    if isinstance(owner, dict):
        lines.append(f"owner:     {clean(owner.get('display_name'))}")
    lines.append(f"revision:  {clean(body.get('revision'))}")
    lines.append(f"url:       {display_url(body.get('ui_url'), base_url)}")
    return "\n".join(lines)


def render_release_page(body: JsonObject) -> str:
    rows = [
        [
            r.get("id"),
            r.get("label"),
            r.get("release_year") or "-",
            _formats(r.get("formats")),
            r.get("owned_holding_count"),
            r.get("revision"),
        ]
        for r in body.get("items") or []
    ]
    text = table(["RELEASE", "LABEL", "YEAR", "FORMATS", "OWNED", "REV"], rows)
    return f"{text}\n{_page_footer(body, 'releases')}"


def render_holding_page(body: JsonObject) -> str:
    rows = [
        [h.get("id"), h.get("ownership_kind"), h.get("status"), _place(h), h.get("revision")]
        for h in body.get("items") or []
    ]
    text = table(["HOLDING", "KIND", "STATUS", "PLACE", "REV"], rows)
    return f"{text}\n{_page_footer(body, 'holdings')}"


def render_identifier_change(body: JsonObject, base_url: str = "") -> str:
    ident = body.get("identifier") or {}
    owner = body.get("owner") or {}
    created = body.get("created")
    head = (
        "already attached (nothing written)"
        if created is False
        else ("added" if created else "removed")
    )
    return "\n".join(
        [
            f"identifier {head}: {_ident_line(ident)}",
            f"owner:     {clean(owner.get('kind'))} {clean(owner.get('id'))}"
            f"  revision: {clean(owner.get('revision'))}",
            f"url:       {display_url(owner.get('ui_url'), base_url)}",
        ]
    )


def render_lookup(body: JsonObject, base_url: str = "") -> str:
    cls = body.get("classification") or {}
    matches = body.get("matches") or []
    lines = [
        f"classified: {clean(cls.get('scheme'))} {clean(cls.get('normalized_value'))}"
        f"  ({clean(cls.get('validation_state'))})"
    ]
    if matches:
        lines.append(
            table(
                ["KIND", "ID", "LABEL", "OWNED", "STATE"],
                [
                    [
                        m.get("kind"),
                        m.get("release_id") or (m.get("work_ids") or ["-"])[0],
                        m.get("label"),
                        m.get("owned_holding_count"),
                        m.get("metadata_state"),
                    ]
                    for m in matches
                ],
            )
        )
    else:
        lines.append("no matches")
    return "\n".join(lines)


def render_format_page(body: JsonObject) -> str:
    rows = [
        [
            f.get("code"),
            f.get("display_name"),
            f.get("kind"),
            "built-in" if f.get("built_in") else "custom",
            f.get("sort_order"),
            f.get("release_count"),
        ]
        for f in body.get("items") or []
    ]
    text = table(["CODE", "NAME", "KIND", "ORIGIN", "SORT", "RELEASES"], rows)
    return f"{text}\n{_page_footer(body, 'formats')}"


def render_format(body: JsonObject, base_url: str = "") -> str:
    return "\n".join(
        [
            f"{clean(body.get('code'))}  {clean(body.get('display_name'))}",
            f"kind:     {clean(body.get('kind'))}  "
            f"{'built-in' if body.get('built_in') else 'custom'}"
            f"  sort: {clean(body.get('sort_order'))}",
            f"releases: {clean(body.get('release_count'))}",
        ]
    )


def render_location_page(body: JsonObject) -> str:
    """Tree order from the server, indented by depth."""
    items = body.get("items") or []
    base = min((int(i.get("depth") or 1) for i in items), default=1)
    lines = [
        f"{'  ' * (int(i.get('depth') or 1) - base)}{clean(i.get('name'))}  {clean(i.get('id'))}"
        f"  holdings={clean(i.get('holding_count'))}/{clean(i.get('total_holding_count'))}"
        f"  rev={clean(i.get('revision'))}"
        for i in items
    ]
    lines.append(_page_footer(body, "locations"))
    return "\n".join(lines)


def render_location(body: JsonObject, base_url: str = "") -> str:
    lines = [
        " / ".join(clean(p) for p in body.get("path") or [body.get("name")]),
        f"id:        {clean(body.get('id'))}",
        f"parent:    {clean(body.get('parent_id') or 'root')}  depth: {clean(body.get('depth'))}"
        f"  sort: {clean(body.get('sort_order'))}",
        f"holdings:  {clean(body.get('holding_count'))} here, "
        f"{clean(body.get('total_holding_count'))} including sub-locations",
        f"revision:  {clean(body.get('revision'))}",
    ]
    if body.get("notes"):
        lines.append(f"notes:     {clean(body['notes'])}")
    for c in body.get("children") or []:
        lines.append(f"  child {clean(c.get('id'))}  {clean(c.get('name'))}")
    lines.append(f"url:       {display_url(body.get('ui_url'), base_url)}")
    return "\n".join(lines)


def render_provider_page(body: JsonObject) -> str:
    rows = [
        [p.get("id"), p.get("label"), p.get("kind"), p.get("holding_count"), p.get("revision")]
        for p in body.get("items") or []
    ]
    text = table(["PROVIDER", "LABEL", "KIND", "HOLDINGS", "REV"], rows)
    return f"{text}\n{_page_footer(body, 'providers')}"


def render_provider(body: JsonObject, base_url: str = "") -> str:
    lines = [
        f"{clean(body.get('label'))}  ({clean(body.get('kind'))})",
        f"id:        {clean(body.get('id'))}",
        f"website:   {clean(body.get('website_url'))}",
        f"holdings:  {clean(body.get('holding_count'))}  revision: {clean(body.get('revision'))}",
    ]
    if body.get("notes"):
        lines.append(f"notes:     {clean(body['notes'])}")
    lines.append(f"url:       {display_url(body.get('ui_url'), base_url)}")
    return "\n".join(lines)


def render_series_page(body: JsonObject) -> str:
    rows = [
        [s.get("id"), s.get("name"), s.get("kind"), s.get("member_count")]
        for s in body.get("items") or []
    ]
    return f"{table(['SERIES', 'NAME', 'KIND', 'MEMBERS'], rows)}\n{_page_footer(body, 'series')}"


def render_reference_data(body: JsonObject, base_url: str = "") -> str:
    actor = body.get("actor") or {}
    defaults = body.get("defaults") or {}
    lines = [
        f"actor: {clean(actor.get('label'))} ({clean(actor.get('kind'))})"
        f"  default person: {clean(defaults.get('person_id'))}",
        "work types: " + ", ".join(clean(t.get("code")) for t in body.get("work_types") or []),
        "",
        "media formats:",
        *(
            f"  {clean(f.get('code')):<24} {clean(f.get('kind')):<9} {clean(f.get('display_name'))}"
            for f in body.get("media_formats") or []
        ),
        "",
        "locations:",
        *(
            f"  {clean(loc.get('id'))}  {' / '.join(clean(p) for p in loc.get('path') or [])}"
            for loc in body.get("locations") or []
        ),
        "",
        "digital providers:",
        *(
            f"  {clean(p.get('id'))}  {clean(p.get('label'))} ({clean(p.get('kind'))})"
            for p in body.get("digital_providers") or []
        ),
        "",
        "people:",
        *(
            f"  {clean(p.get('id'))}  {clean(p.get('display_name'))}"
            f"  permission={clean(p.get('permission'))}"
            for p in body.get("people") or []
        ),
        "",
        "enums:",
        *(
            f"  {clean(name)}: " + ", ".join(clean(v) for v in values)
            for name, values in (body.get("enums") or {}).items()
        ),
    ]
    return "\n".join(lines)


#: ``resource`` name (as used by cli handlers) to its detail renderer.
DETAIL: dict[str, Callable[[JsonObject, str], str]] = {
    "work": render_work,
    "release": render_release,
    "holding": render_holding,
    "format": render_format,
    "location": render_location,
    "provider": render_provider,
    "identifier": render_identifier_change,
}


def render_write_result(
    resource: str,
    verb: str,
    body: JsonObject,
    *,
    idempotency_key: str,
    replayed: bool,
    base_url: str = "",
) -> str:
    """Banner, the resource detail, warnings and the idempotency key."""
    dry = bool(body.get("dry_run"))
    head = (
        f"DRY RUN: nothing was written (would have {verb} the {resource})."
        if dry
        else f"{resource.capitalize()} {verb}."
    )
    if resource == "identifier" and body.get("created") is False and not dry:
        head = "Identifier already attached; nothing was written."
    lines = [head, DETAIL[resource](body, base_url)]
    if dry and body.get("requires_review"):
        review = body.get("review") or {}
        reasons = ", ".join(clean(r) for r in review.get("reasons", []))
        lines.append(f"requires review: {reasons or 'yes'}")
    if replayed:
        lines.append("(replayed stored result; no second write)")
    for w in body.get("warnings") or []:
        lines.append(f"warning {clean(w.get('code'))}: {clean(w.get('message'))}")
    lines.append(f"idempotency key: {idempotency_key}")
    return "\n".join(lines)
