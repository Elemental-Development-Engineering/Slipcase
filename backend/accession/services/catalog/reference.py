"""Media formats, locations, digital providers and series groups (api-contract §8.17-§8.20).

Commands (run by the mutation pipeline; audited, idempotent, dry-runnable):

* :class:`AddMediaFormat` / :class:`UpdateMediaFormat` — custom formats only; built-ins are
  immutable (INV-09). Formats have no revision (D5): ``If-Match`` is
  ``422 precondition_not_supported`` and concurrent renames are last-writer-wins.
* :class:`AddLocation` / :class:`UpdateLocation` — INV-13 over the whole tree inside the write
  transaction. A move changes no Holding row: paths are computed on read (M2-06).
* :class:`AddDigitalProvider` / :class:`UpdateDigitalProvider` — label unique
  case-insensitively, ``website_url`` checked. A ``kind`` change re-checks nothing (INV-04
  depends on the Holding's own kind).

Read models return plain dicts. Series groups are read-only here: they are created through Work
writes (find-or-create).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, ClassVar

from sqlalchemy import text
from sqlalchemy.orm import Session

from accession.config import Settings
from accession.db.models import DigitalProvider, Location, MediaFormat
from accession.domain.clock import new_id
from accession.domain.formats import format_patch_errors
from accession.domain.inventory import (
    location_descendants,
    location_name_errors,
    location_parent_errors,
    provider_label_errors,
    website_url_errors,
)
from accession.errors import AppError, FieldError, validation_failed
from accession.schemas.reference import (
    DigitalProviderCreate,
    DigitalProviderPatch,
    LocationCreate,
    LocationPatch,
    MediaFormatCreate,
    MediaFormatPatch,
)
from accession.services.audit import AuditEntry
from accession.services.catalog.commands import (
    CatalogCommand,
    check_revision,
    created,
    expected_revision,
    not_found,
)
from accession.services.catalog.detail import LocationTree, load_location_tree
from accession.services.catalog.views import UiLinks
from accession.services.pipeline import CommandContext, CommandResult

__all__ = [
    "AddDigitalProvider",
    "AddLocation",
    "AddMediaFormat",
    "UpdateDigitalProvider",
    "UpdateLocation",
    "UpdateMediaFormat",
    "location_detail",
    "location_page",
    "media_format_page",
    "media_format_view",
    "provider_page",
    "provider_view",
    "series_group_page",
]

Loc = tuple[str | int, ...]


def _page(items: list[dict[str, Any]], total: int, limit: int, offset: int) -> dict[str, Any]:
    return {"items": items, "total": total, "limit": limit, "offset": offset}


def _raise(errors: list[FieldError]) -> None:
    if errors:
        raise validation_failed(errors, reason=errors[0].code)


@dataclass(frozen=True, slots=True)
class _Pre:
    """Pre-change state: the stored values (``None`` for a create) and the patch changes."""

    entity_id: str | None
    revision: int | None
    values: dict[str, Any]
    changes: dict[str, Any]
    changed: frozenset[str] = field(default_factory=frozenset)


def _changes(patch: Any) -> dict[str, Any]:
    out: dict[str, Any] = patch.model_dump(exclude_unset=True, exclude={"expected_revision"})
    return out


def _changed(values: dict[str, Any], changes: dict[str, Any]) -> frozenset[str]:
    return frozenset(k for k, v in changes.items() if values.get(k) != v)


def _nothing_to_do() -> AppError:
    return validation_failed(
        [FieldError(("body",), "nothing_to_do", "The request changes nothing.")],
        reason="nothing_to_do",
    )


class _Update(CatalogCommand):
    """Shared PATCH flow: no-op detection (R1-21), one revision bump, one audit row."""

    entity: ClassVar[str]
    fields: ClassVar[tuple[str, ...]]
    revisioned: ClassVar[bool] = True

    def __init__(self, settings: Settings, entity_id: str, patch: Any, if_match: str | None):
        super().__init__(settings)
        self.entity_id = entity_id
        self.patch = patch
        self.if_match = if_match
        self.expected: int | None = None

    def get_row(self, session: Session) -> Any:
        raise NotImplementedError

    def view(self, session: Session, links: UiLinks) -> dict[str, Any]:
        raise NotImplementedError

    def validate(self, ctx: CommandContext, pre: _Pre) -> list[FieldError]:
        return []

    def summary(self, row: Any, keys: Sequence[str]) -> str:
        return f"{self.entity.replace('_', ' ').capitalize()} updated: {', '.join(keys)}"

    def load_pre_state(self, ctx: CommandContext) -> _Pre:
        row = self.get_row(ctx.session)
        values = {f: getattr(row, f) for f in self.fields}
        changes = _changes(self.patch)
        return _Pre(
            self.entity_id,
            getattr(row, "revision", None),
            values,
            changes,
            _changed(values, changes),
        )

    def check_precondition(self, ctx: CommandContext, pre_state: _Pre) -> None:
        if not self.revisioned:
            return
        assert pre_state.revision is not None
        self.expected = expected_revision(self.if_match, self.patch.expected_revision)
        check_revision(
            self.entity.replace("_", " "),
            self.expected,
            pre_state.revision,
            lambda: self.view(ctx.session, self.links(ctx)),
        )

    def proposal_operation(self, pre_state: Any) -> dict[str, Any]:
        return {
            "command": self.name,
            "target_entity_type": self.entity,
            "target_id": self.entity_id,
            "expected_revision": self.expected,
            "payload": self.patch.model_dump(
                mode="json", exclude_unset=True, exclude={"expected_revision"}
            ),
        }

    def execute(self, ctx: CommandContext, pre_state: _Pre) -> CommandResult:
        if not pre_state.changes:
            raise _nothing_to_do()
        _raise(self.validate(ctx, pre_state))
        links = self.links(ctx)
        if not pre_state.changed:
            return CommandResult(
                body=self.view(ctx.session, links),
                resource_type=self.entity,
                resource_id=self.entity_id,
                mutated=False,
            )
        row = self.get_row(ctx.session)
        keys = sorted(pre_state.changed)
        before = {k: pre_state.values[k] for k in keys}
        for key in keys:
            setattr(row, key, pre_state.changes[key])
        if self.revisioned:
            row.revision = row.revision + 1
        row.updated_at = ctx.now
        ctx.session.flush()
        ctx.audit(
            AuditEntry(
                action=f"{self.entity}.updated",
                entity_type=self.entity,
                entity_id=self.entity_id,
                summary=self.summary(row, keys),
                before=before,
                after={k: getattr(row, k) for k in keys},
            )
        )
        return CommandResult(
            body=self.view(ctx.session, links),
            resource_type=self.entity,
            resource_id=self.entity_id,
        )


def _create_op(command: str, body: Any) -> dict[str, Any]:
    return {
        "command": command,
        "target_entity_type": None,
        "target_id": None,
        "expected_revision": None,
        "payload": body.model_dump(mode="json", exclude_unset=True),
    }


# --------------------------------------------------------------------------- media formats

_FORMAT_COLUMNS = (
    "mf.code, mf.display_name, mf.kind, mf.built_in, mf.sort_order, "
    "(SELECT count(DISTINCT rf.release_id) FROM release_formats rf "
    "WHERE rf.format_code = mf.code) AS release_count"
)


def _format_item(row: Any) -> dict[str, Any]:
    return {
        "code": row.code,
        "display_name": row.display_name,
        "kind": row.kind,
        "built_in": bool(row.built_in),
        "sort_order": row.sort_order,
        "release_count": int(row.release_count),
    }


def media_format_view(session: Session, code: str) -> dict[str, Any] | None:
    row = session.execute(
        text(f"SELECT {_FORMAT_COLUMNS} FROM media_formats mf WHERE mf.code = :c"),  # noqa: S608
        {"c": code},
    ).one_or_none()
    return _format_item(row) if row is not None else None


def media_format_page(
    session: Session,
    *,
    kind: str | None = None,
    built_in: bool | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    clauses: list[str] = []
    params: dict[str, Any] = {}
    if kind is not None:
        clauses.append("mf.kind = :kind")
        params["kind"] = kind
    if built_in is not None:
        clauses.append("mf.built_in = :built_in")
        params["built_in"] = int(built_in)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    total = session.execute(
        text(f"SELECT count(*) FROM media_formats mf {where}"),  # noqa: S608
        params,
    ).scalar_one()
    rows = session.execute(
        text(
            f"SELECT {_FORMAT_COLUMNS} FROM media_formats mf {where} "  # noqa: S608
            "ORDER BY mf.sort_order, mf.code LIMIT :limit OFFSET :offset"
        ),
        {**params, "limit": limit, "offset": offset},
    )
    return _page([_format_item(r) for r in rows], int(total), limit, offset)


class AddMediaFormat(CatalogCommand):
    """``POST /api/v1/media-formats``: a custom format (``CUSTOM_*``)."""

    name: ClassVar[str] = "AddMediaFormat"

    def __init__(self, settings: Settings, body: MediaFormatCreate) -> None:
        super().__init__(settings)
        self.body = body

    def proposal_operation(self, pre_state: Any) -> dict[str, Any]:
        return _create_op(self.name, self.body)

    def execute(self, ctx: CommandContext, pre_state: Any) -> CommandResult:
        body = self.body
        if ctx.session.get(MediaFormat, body.code) is not None:
            _raise(
                [
                    FieldError(
                        ("body", "code"), "format_code_taken", "This format code already exists."
                    )
                ]
            )
        row = MediaFormat(
            code=body.code,
            display_name=body.display_name,
            kind=body.kind,
            built_in=0,
            sort_order=body.sort_order,
            created_at=ctx.now,
            updated_at=ctx.now,
        )
        ctx.session.add(row)
        ctx.session.flush()
        ctx.audit(
            AuditEntry(
                action="media_format.created",
                entity_type="media_format",
                entity_id=body.code,
                summary=f"Media format created: {body.code} ({body.display_name})",
                after=body.model_dump(),
            )
        )
        view = media_format_view(ctx.session, body.code)
        assert view is not None
        return created("media_format", view, body.code)


class UpdateMediaFormat(_Update):
    """``PATCH /api/v1/media-formats/{code}``: a custom format's name and order."""

    name: ClassVar[str] = "UpdateMediaFormat"
    entity: ClassVar[str] = "media_format"
    fields: ClassVar[tuple[str, ...]] = ("display_name", "sort_order", "built_in")
    revisioned: ClassVar[bool] = False

    def __init__(
        self, settings: Settings, code: str, patch: MediaFormatPatch, *, if_match: str | None
    ) -> None:
        super().__init__(settings, code, patch, if_match)

    def get_row(self, session: Session) -> Any:
        row = session.get(MediaFormat, self.entity_id)
        if row is None:
            raise not_found("media_format", self.entity_id)
        return row

    def view(self, session: Session, links: UiLinks) -> dict[str, Any]:
        view = media_format_view(session, self.entity_id)
        assert view is not None
        return view

    def check_precondition(self, ctx: CommandContext, pre_state: _Pre) -> None:
        if self.if_match is not None:
            _raise(
                [
                    FieldError(
                        ("header", "If-Match"),
                        "precondition_not_supported",
                        "Media formats have no revision; send the change without If-Match.",
                    )
                ]
            )

    def validate(self, ctx: CommandContext, pre: _Pre) -> list[FieldError]:
        return format_patch_errors(self.entity_id, bool(pre.values["built_in"]))


# --------------------------------------------------------------------------- locations


def _location_counts(session: Session) -> tuple[dict[str, int], dict[str, int]]:
    """``(OWNED holdings per location, direct children per location)``."""
    holdings = {
        r.location_id: int(r.n)
        for r in session.execute(
            text(
                "SELECT location_id, count(*) AS n FROM holdings WHERE status = 'OWNED' "
                "AND location_id IS NOT NULL GROUP BY location_id"
            )
        )
    }
    kids = {
        r.parent_id: int(r.n)
        for r in session.execute(
            text(
                "SELECT parent_id, count(*) AS n FROM locations WHERE parent_id IS NOT NULL "
                "GROUP BY parent_id"
            )
        )
    }
    return holdings, kids


def _ordered_children(session: Session) -> tuple[dict[str | None, list[Any]], dict[str, Any]]:
    rows = list(
        session.execute(
            text(
                "SELECT id, name, parent_id, sort_order, notes, revision, created_at, updated_at "
                "FROM locations"
            )
        )
    )
    by_parent: dict[str | None, list[Any]] = {}
    for row in rows:
        by_parent.setdefault(row.parent_id, []).append(row)
    for siblings in by_parent.values():
        siblings.sort(key=lambda r: (r.sort_order, r.name.casefold(), r.id))
    return by_parent, {r.id: r for r in rows}


def _location_item(
    row: Any,
    tree: LocationTree,
    holdings: dict[str, int],
    kids: dict[str, int],
    links: UiLinks,
) -> dict[str, Any]:
    path = tree.path(row.id)
    subtree = location_descendants(tree.parents, row.id)
    return {
        "id": row.id,
        "name": row.name,
        "parent_id": row.parent_id,
        "path": path,
        "depth": len(path),
        "sort_order": row.sort_order,
        "notes": row.notes,
        "revision": row.revision,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "holding_count": holdings.get(row.id, 0),
        "total_holding_count": sum(holdings.get(i, 0) for i in subtree),
        "child_count": kids.get(row.id, 0),
        "ui_url": links.location(row.id),
    }


def location_page(
    session: Session,
    links: UiLinks,
    *,
    parent_id: str | None = None,
    roots_only: bool = False,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """Tree order (depth-first; siblings by ``sort_order``, name, id), or one level."""
    by_parent, _ = _ordered_children(session)
    if roots_only:
        ordered = list(by_parent.get(None, []))
    elif parent_id is not None:
        ordered = list(by_parent.get(parent_id, []))
    else:
        ordered = []
        stack = list(reversed(by_parent.get(None, [])))
        while stack:
            row = stack.pop()
            ordered.append(row)
            stack.extend(reversed(by_parent.get(row.id, [])))
    tree = load_location_tree(session)
    holdings, kids = _location_counts(session)
    window = ordered[offset : offset + limit]
    items = [_location_item(r, tree, holdings, kids, links) for r in window]
    return _page(items, len(ordered), limit, offset)


def location_detail(session: Session, links: UiLinks, location_id: str) -> dict[str, Any] | None:
    by_parent, rows = _ordered_children(session)
    row = rows.get(location_id)
    if row is None:
        return None
    tree = load_location_tree(session)
    holdings, kids = _location_counts(session)
    return {
        **_location_item(row, tree, holdings, kids, links),
        "ancestors": [{"id": i, "name": tree.names[i]} for i in tree.ancestors(location_id)],
        "children": [{"id": c.id, "name": c.name} for c in by_parent.get(location_id, [])],
    }


def _require_location(session: Session, location_id: str | None) -> None:
    if location_id is not None and session.get(Location, location_id) is None:
        raise not_found("location", location_id)


def _sibling_names(
    session: Session, parent_id: str | None, exclude: str | None = None
) -> list[str]:
    rows = session.execute(
        text("SELECT id, name FROM locations WHERE parent_id IS :p"),
        {"p": parent_id},
    )
    return [r.name for r in rows if r.id != exclude]


class AddLocation(CatalogCommand):
    """``POST /api/v1/locations``."""

    name: ClassVar[str] = "AddLocation"

    def __init__(self, settings: Settings, body: LocationCreate) -> None:
        super().__init__(settings)
        self.body = body

    def load_pre_state(self, ctx: CommandContext) -> Any:
        _require_location(ctx.session, self.body.parent_id)
        return None

    def proposal_operation(self, pre_state: Any) -> dict[str, Any]:
        return _create_op(self.name, self.body)

    def execute(self, ctx: CommandContext, pre_state: Any) -> CommandResult:
        body, session = self.body, ctx.session
        tree = load_location_tree(session)
        _raise(
            location_parent_errors(tree.parents, None, body.parent_id)
            + location_name_errors(body.name, _sibling_names(session, body.parent_id))
        )
        row = Location(
            id=new_id(),
            name=body.name,
            parent_id=body.parent_id,
            sort_order=body.sort_order,
            notes=body.notes,
            revision=1,
            created_at=ctx.now,
            updated_at=ctx.now,
        )
        session.add(row)
        session.flush()
        ctx.audit(
            AuditEntry(
                action="location.created",
                entity_type="location",
                entity_id=row.id,
                summary=f"Location created: {body.name}",
                after=body.model_dump(),
            )
        )
        view = location_detail(session, self.links(ctx), row.id)
        assert view is not None
        return created("location", view, row.id)


class UpdateLocation(_Update):
    """``PATCH /api/v1/locations/{id}``: rename, move (``parent_id``; ``null`` = root),
    ``sort_order``, ``notes``. INV-13 is checked over the whole tree."""

    name: ClassVar[str] = "UpdateLocation"
    entity: ClassVar[str] = "location"
    fields: ClassVar[tuple[str, ...]] = ("name", "parent_id", "sort_order", "notes")

    def __init__(
        self, settings: Settings, location_id: str, patch: LocationPatch, *, if_match: str | None
    ) -> None:
        super().__init__(settings, location_id, patch, if_match)

    def get_row(self, session: Session) -> Any:
        row = session.get(Location, self.entity_id)
        if row is None:
            raise not_found("location", self.entity_id)
        return row

    def view(self, session: Session, links: UiLinks) -> dict[str, Any]:
        view = location_detail(session, links, self.entity_id)
        assert view is not None
        return view

    def load_pre_state(self, ctx: CommandContext) -> _Pre:
        pre = super().load_pre_state(ctx)
        _require_location(ctx.session, pre.changes.get("parent_id"))
        return pre

    def validate(self, ctx: CommandContext, pre: _Pre) -> list[FieldError]:
        result = {**pre.values, **pre.changes}
        errors: list[FieldError] = []
        if "parent_id" in pre.changed:
            tree = load_location_tree(ctx.session)
            errors += location_parent_errors(tree.parents, self.entity_id, result["parent_id"])
        if {"name", "parent_id"} & pre.changed and not errors:
            siblings = _sibling_names(ctx.session, result["parent_id"], exclude=self.entity_id)
            errors += location_name_errors(result["name"], siblings)
        return errors

    def summary(self, row: Any, keys: Sequence[str]) -> str:
        if "parent_id" in keys:
            return f"Location moved: {row.name}"
        return f"Location updated: {', '.join(keys)}"


# --------------------------------------------------------------------------- digital providers

_PROVIDER_COLUMNS = (
    "dp.id, dp.label, dp.kind, dp.website_url, dp.notes, dp.revision, dp.created_at, "
    "dp.updated_at, (SELECT count(*) FROM holdings h WHERE h.digital_provider_id = dp.id "
    "AND h.status = 'OWNED') AS holding_count"
)


def _provider_item(row: Any, links: UiLinks) -> dict[str, Any]:
    return {
        "id": row.id,
        "label": row.label,
        "kind": row.kind,
        "website_url": row.website_url,
        "notes": row.notes,
        "revision": row.revision,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "holding_count": int(row.holding_count),
        "ui_url": links.provider(row.id),
    }


def provider_view(session: Session, links: UiLinks, provider_id: str) -> dict[str, Any] | None:
    row = session.execute(
        text(f"SELECT {_PROVIDER_COLUMNS} FROM digital_providers dp WHERE dp.id = :id"),  # noqa: S608
        {"id": provider_id},
    ).one_or_none()
    return _provider_item(row, links) if row is not None else None


def provider_page(
    session: Session, links: UiLinks, *, kind: str | None = None, limit: int = 50, offset: int = 0
) -> dict[str, Any]:
    where = "WHERE dp.kind = :kind" if kind is not None else ""
    params = {"kind": kind}
    total = session.execute(
        text(f"SELECT count(*) FROM digital_providers dp {where}"),  # noqa: S608
        params,
    ).scalar_one()
    rows = session.execute(
        text(
            f"SELECT {_PROVIDER_COLUMNS} FROM digital_providers dp {where} "  # noqa: S608
            "ORDER BY dp.label COLLATE NOCASE, dp.id LIMIT :limit OFFSET :offset"
        ),
        {**params, "limit": limit, "offset": offset},
    )
    return _page([_provider_item(r, links) for r in rows], int(total), limit, offset)


def _other_labels(session: Session, exclude: str | None = None) -> list[str]:
    return [
        r.label
        for r in session.execute(text("SELECT id, label FROM digital_providers"))
        if r.id != exclude
    ]


class AddDigitalProvider(CatalogCommand):
    """``POST /api/v1/digital-providers``."""

    name: ClassVar[str] = "AddDigitalProvider"

    def __init__(self, settings: Settings, body: DigitalProviderCreate) -> None:
        super().__init__(settings)
        self.body = body

    def proposal_operation(self, pre_state: Any) -> dict[str, Any]:
        return _create_op(self.name, self.body)

    def execute(self, ctx: CommandContext, pre_state: Any) -> CommandResult:
        body, session = self.body, ctx.session
        _raise(
            provider_label_errors(body.label, _other_labels(session))
            + website_url_errors(body.website_url)
        )
        row = DigitalProvider(
            id=new_id(),
            label=body.label,
            kind=body.kind,
            website_url=body.website_url,
            notes=body.notes,
            revision=1,
            created_at=ctx.now,
            updated_at=ctx.now,
        )
        session.add(row)
        session.flush()
        ctx.audit(
            AuditEntry(
                action="digital_provider.created",
                entity_type="digital_provider",
                entity_id=row.id,
                summary=f"Digital provider created: {body.label}",
                after=body.model_dump(),
            )
        )
        view = provider_view(session, self.links(ctx), row.id)
        assert view is not None
        return created("digital_provider", view, row.id)


class UpdateDigitalProvider(_Update):
    """``PATCH /api/v1/digital-providers/{id}``."""

    name: ClassVar[str] = "UpdateDigitalProvider"
    entity: ClassVar[str] = "digital_provider"
    fields: ClassVar[tuple[str, ...]] = ("label", "kind", "website_url", "notes")

    def __init__(
        self,
        settings: Settings,
        provider_id: str,
        patch: DigitalProviderPatch,
        *,
        if_match: str | None,
    ) -> None:
        super().__init__(settings, provider_id, patch, if_match)

    def get_row(self, session: Session) -> Any:
        row = session.get(DigitalProvider, self.entity_id)
        if row is None:
            raise not_found("digital_provider", self.entity_id)
        return row

    def view(self, session: Session, links: UiLinks) -> dict[str, Any]:
        view = provider_view(session, links, self.entity_id)
        assert view is not None
        return view

    def validate(self, ctx: CommandContext, pre: _Pre) -> list[FieldError]:
        errors: list[FieldError] = []
        if "label" in pre.changed:
            errors += provider_label_errors(
                pre.changes["label"], _other_labels(ctx.session, exclude=self.entity_id)
            )
        if "website_url" in pre.changed:
            errors += website_url_errors(pre.changes["website_url"])
        return errors


# --------------------------------------------------------------------------- series groups


def series_group_page(
    session: Session,
    *,
    q: str | None = None,
    kind: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """``GET /series-groups``: name substring (case-insensitive) and kind filters."""
    clauses: list[str] = []
    params: dict[str, Any] = {}
    if q:
        clauses.append("instr(lower(g.name), lower(:q)) > 0")
        params["q"] = q
    if kind is not None:
        clauses.append("g.kind = :kind")
        params["kind"] = kind
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    total = session.execute(
        text(f"SELECT count(*) FROM series_groups g {where}"),  # noqa: S608
        params,
    ).scalar_one()
    rows = session.execute(
        text(
            "SELECT g.id, g.name, g.kind, g.description, (SELECT count(*) FROM series_members m "  # noqa: S608
            f"WHERE m.series_group_id = g.id) AS member_count FROM series_groups g {where} "
            "ORDER BY g.name COLLATE NOCASE, g.kind, g.id LIMIT :limit OFFSET :offset"
        ),
        {**params, "limit": limit, "offset": offset},
    )
    items = [
        {
            "id": r.id,
            "name": r.name,
            "kind": r.kind,
            "description": r.description,
            "member_count": int(r.member_count),
        }
        for r in rows
    ]
    return _page(items, int(total), limit, offset)
