"""Activity sessions: views, lists, summaries and the create/update commands (M5-02..M5-06).

Every read is filtered by the caller's profile grants (api-contract §12.1 A1, A5): one session
the caller cannot view is ``404``; a person's list or summary is ``403 PROFILE_FORBIDDEN``;
cross-person lists silently leave out people the caller cannot view. Writes run through the
mutation pipeline with ``activity:write`` plus an ``edit`` grant on the session's person, and
are audited with the person and Work on the audit row. Activity never touches the search index
(INV-34), so no command here calls ``touch_work``.

"Today" is the household time zone's date (the stored ``timezone`` setting unless ``TZ`` is set
in the environment), used for ``date_in_future`` and the "this year" summary (A6).
"""

# S608: statements are assembled from this module's fixed SQL fragments; every value is bound.
# ruff: noqa: S608

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, ClassVar
from zoneinfo import ZoneInfo

from sqlalchemy import bindparam, select, text
from sqlalchemy.orm import Session

from slipcase.config import Settings
from slipcase.db.models import ActivitySession, Holding, Person, Release, User, Work
from slipcase.domain import activity as rules
from slipcase.domain.clock import new_id
from slipcase.errors import AppError, ErrorCode, FieldError, validation_failed
from slipcase.images.views import work_covers
from slipcase.schemas.activity import (
    ActivityQuery,
    ActivitySessionCreate,
    ActivitySessionPatch,
    PersonActivityQuery,
)
from slipcase.security.actor import Actor, ActorKind, Scope, check_scopes
from slipcase.services.app_settings import read_setting
from slipcase.services.audit import AuditEntry
from slipcase.services.catalog import views
from slipcase.services.catalog.commands import (
    check_revision,
    expected_revision,
    not_found,
)
from slipcase.services.catalog.detail import release_labels
from slipcase.services.catalog.views import UiLinks
from slipcase.services.pipeline import Command, CommandContext, CommandResult

__all__ = [
    "SESSION_FIELDS",
    "CreateActivitySession",
    "UpdateActivitySession",
    "household_today",
    "person_activity_page",
    "profile_forbidden",
    "readable_session",
    "session_page",
    "session_view",
    "viewable_person_ids",
    "work_activity",
]

Loc = tuple[str | int, ...]

#: The editable columns of a session (A10); ``person_id``, ``work_id`` and ``activity_type``
#: never change.
SESSION_FIELDS: tuple[str, ...] = (
    "state",
    "started_on",
    "completed_on",
    "release_id",
    "holding_id",
    "external_reference_url",
)

#: INV-18: a person's current session for a Work.
_CURRENT_ORDER = rules.current_order_sql("a")
#: ``sort`` values (api-contract §12.5), each followed by ``id``.
_ACTIVITY_ON = "COALESCE(s.completed_on, s.started_on, substr(s.created_at, 1, 10))"
_SORTS: Mapping[str, str] = {
    "-activity_on": f"{_ACTIVITY_ON} DESC, s.created_at DESC, s.id DESC",
    "activity_on": f"{_ACTIVITY_ON} ASC, s.created_at ASC, s.id ASC",
    "-completed_on": "s.completed_on IS NULL, s.completed_on DESC, s.created_at DESC, s.id DESC",
    "-started_on": "s.started_on IS NULL, s.started_on DESC, s.created_at DESC, s.id DESC",
    "-created_at": "s.created_at DESC, s.id DESC",
}


# --------------------------------------------------------------------------- time zone


def household_today(session: Session, settings: Settings) -> date:
    """Today's date in the household time zone (``TZ`` env, else the stored setting)."""
    tz = settings.tz
    if not settings.is_env_set("tz"):
        stored = read_setting(session, "timezone")
        if isinstance(stored, str) and stored:
            tz = stored
    try:
        zone = ZoneInfo(tz)
    except (ValueError, KeyError):  # pragma: no cover - validated when stored
        zone = ZoneInfo("UTC")
    return datetime.now(zone).date()


# --------------------------------------------------------------------------- grants


def profile_forbidden(person_id: str, *, write: bool = False) -> AppError:
    action = "change" if write else "see"
    return AppError(
        403,
        ErrorCode.PROFILE_FORBIDDEN,
        f"You may not {action} this person's activity.",
        details={"person_id": person_id, "required_permission": "edit" if write else "view"},
        hint="Ask an administrator for a profile grant on this person.",
    )


def viewable_person_ids(session: Session, actor: Actor) -> list[str] | None:
    """The people whose history the caller may see; ``None`` means every person (admins)."""
    if not actor.has_scope(Scope.ACTIVITY_READ):
        return []
    if actor.all_profiles is not None:
        return None
    return sorted(actor.person_access)


def _person(session: Session, person_id: str) -> Person:
    person = session.get(Person, person_id)
    if person is None:
        raise not_found("person", person_id)
    return person


def require_view(session: Session, actor: Actor, person_id: str) -> Person:
    """A person's list or summary: ``404`` unknown, ``403 PROFILE_FORBIDDEN`` not viewable."""
    person = _person(session, person_id)
    if not actor.can_view_person(person_id):
        raise profile_forbidden(person_id)
    return person


def check_search_access(session: Session, actor: Actor, person_id: str | None) -> None:
    """``/search?activity_person_id=``: ``activity:read`` (403), then the person (404) and a
    ``view`` grant (``403 PROFILE_FORBIDDEN``), A17."""
    if person_id is None:
        return
    check_scopes(actor, (Scope.ACTIVITY_READ,))
    require_view(session, actor, person_id)


# --------------------------------------------------------------------------- views


_SELECT = """
WITH ranked AS (
    SELECT a.*, ROW_NUMBER() OVER (
        PARTITION BY a.person_id, a.work_id ORDER BY {current}
    ) AS rn
    FROM activity_sessions a {inner_where}
)
SELECT s.id, s.person_id, p.display_name AS person_name, p.is_active AS person_active,
       s.work_id, w.type AS work_type, w.title AS work_title,
       s.activity_type, s.state, s.started_on, s.completed_on,
       s.release_id, s.holding_id, h.ownership_kind AS holding_kind, h.status AS holding_status,
       s.external_reference_url, s.revision, s.created_at, s.updated_at, s.created_by_actor,
       s.modified_by_actor, s.rn
FROM ranked s
JOIN people p ON p.id = s.person_id
JOIN works w ON w.id = s.work_id
LEFT JOIN holdings h ON h.id = s.holding_id
"""


def _select(inner_where: str = "") -> str:
    return _SELECT.format(current=_CURRENT_ORDER, inner_where=inner_where)


def _views(
    session: Session, links: UiLinks, actor: Actor, rows: Sequence[Any]
) -> list[dict[str, Any]]:
    labels = release_labels(session, [r.release_id for r in rows if r.release_id is not None])
    covers = work_covers(session, [r.work_id for r in rows])
    can_write = actor.has_scope(Scope.ACTIVITY_WRITE)
    return [
        {
            "id": r.id,
            "person": {"id": r.person_id, "display_name": r.person_name},
            "work": {
                "id": r.work_id,
                "type": r.work_type,
                "title": r.work_title,
                "cover": covers[r.work_id],
            },
            "activity_type": r.activity_type,
            "state": r.state,
            "tracking_level": rules.tracking_level(r.work_type),
            "started_on": r.started_on,
            "completed_on": r.completed_on,
            "release": (
                {"id": r.release_id, "label": labels[r.release_id]}
                if r.release_id is not None
                else None
            ),
            "holding": (
                {"id": r.holding_id, "ownership_kind": r.holding_kind, "status": r.holding_status}
                if r.holding_id is not None
                else None
            ),
            "external_reference_url": r.external_reference_url,
            "is_current": r.rn == 1,
            "allowed_transitions": list(rules.allowed_transitions(r.activity_type, r.state)),
            "can_edit": can_write and bool(r.person_active) and actor.can_edit_person(r.person_id),
            "revision": r.revision,
            "created_at": r.created_at,
            "updated_at": r.updated_at,
            "created_by": r.created_by_actor,
            "modified_by": r.modified_by_actor,
            "ui_url": links.work(r.work_id),
        }
        for r in rows
    ]


def session_view(
    session: Session, links: UiLinks, actor: Actor, session_id: str
) -> dict[str, Any] | None:
    """One ``ActivitySession`` as ``actor`` sees it (no grant check here)."""
    row = session.execute(
        text(
            _select(
                "WHERE a.person_id = (SELECT person_id FROM activity_sessions WHERE id = :id) "
                "AND a.work_id = (SELECT work_id FROM activity_sessions WHERE id = :id)"
            )
            + " WHERE s.id = :id"
        ),
        {"id": session_id},
    ).one_or_none()
    if row is None:
        return None
    return _views(session, links, actor, [row])[0]


def readable_session(
    session: Session, links: UiLinks, actor: Actor, session_id: str
) -> dict[str, Any]:
    """``GET /activity-sessions/{id}``: ``404`` when missing **or** not viewable (A5)."""
    person_id = session.scalar(
        select(ActivitySession.person_id).where(ActivitySession.id == session_id)
    )
    if (
        person_id is None
        or not actor.has_scope(Scope.ACTIVITY_READ)
        or not actor.can_view_person(person_id)
    ):
        raise not_found("activity_session", session_id)
    view = session_view(session, links, actor, session_id)
    assert view is not None
    return view


def _range_errors(query: PersonActivityQuery) -> list[FieldError]:
    errors: list[FieldError] = []
    if query.completed_year is not None and (
        query.completed_from is not None or query.completed_to is not None
    ):
        errors.append(
            FieldError(
                ("query", "completed_year"),
                "conflicting_filters",
                "Use completed_year or completed_from/completed_to, not both.",
            )
        )
    for name, lo, hi in (
        ("started", query.started_from, query.started_to),
        ("completed", query.completed_from, query.completed_to),
    ):
        if lo is not None and hi is not None and hi < lo:
            errors.append(
                FieldError(
                    ("query", f"{name}_to"),
                    "invalid_date_range",
                    f"{name}_to is before {name}_from.",
                )
            )
    return errors


def _filtered(
    query: PersonActivityQuery, *, person_ids: list[str] | None
) -> tuple[str, dict[str, Any], list[str]]:
    """The ``WHERE`` clause, parameters and expanding names for a page query."""
    errors = _range_errors(query)
    if errors:
        raise validation_failed(errors)
    clauses: list[str] = []
    params: dict[str, Any] = {}
    expanding: list[str] = []
    if person_ids is not None:
        clauses.append("s.person_id IN :pids")
        params["pids"] = person_ids
        expanding.append("pids")
    if query.work_id is not None:
        clauses.append("s.work_id = :work_id")
        params["work_id"] = query.work_id
    if query.activity_type is not None:
        clauses.append("s.activity_type = :activity_type")
        params["activity_type"] = query.activity_type
    if query.state:
        clauses.append("s.state IN :states")
        params["states"] = list(query.state)
        expanding.append("states")
    if query.work_type:
        clauses.append("w.type IN :work_types")
        params["work_types"] = list(query.work_type)
        expanding.append("work_types")
    if query.current is not None:
        clauses.append("s.rn = 1" if query.current else "s.rn > 1")
    if query.started_from is not None:
        clauses.append("s.started_on >= :started_from")
        params["started_from"] = query.started_from
    if query.started_to is not None:
        clauses.append("s.started_on <= :started_to")
        params["started_to"] = query.started_to
    completed_from, completed_to = query.completed_range()
    if completed_from is not None:
        clauses.append("s.completed_on >= :completed_from")
        params["completed_from"] = completed_from
    if completed_to is not None:
        clauses.append("s.completed_on <= :completed_to")
        params["completed_to"] = completed_to
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return where, params, expanding


def _page_rows(
    session: Session, query: PersonActivityQuery, person_ids: list[str] | None
) -> tuple[list[Any], int]:
    where, params, expanding = _filtered(query, person_ids=person_ids)
    inner = ""
    if person_ids is not None:
        inner = "WHERE a.person_id IN :pids"
    base = _select(inner) + where
    count_sql = text(f"SELECT count(*) FROM ({base})").bindparams(
        *(bindparam(n, expanding=True) for n in expanding)
    )
    total = int(session.execute(count_sql, params).scalar_one())
    page_sql = text(f"{base} ORDER BY {_SORTS[query.sort]} LIMIT :limit OFFSET :offset").bindparams(
        *(bindparam(n, expanding=True) for n in expanding)
    )
    rows = list(session.execute(page_sql, {**params, "limit": query.limit, "offset": query.offset}))
    return rows, total


def _page(items: list[dict[str, Any]], total: int, query: PersonActivityQuery) -> dict[str, Any]:
    return {"items": items, "total": total, "limit": query.limit, "offset": query.offset}


def session_page(
    session: Session, links: UiLinks, actor: Actor, query: ActivityQuery
) -> dict[str, Any]:
    """``GET /activity-sessions``: only people the caller may view (A5)."""
    visible = viewable_person_ids(session, actor)
    if query.person_id:
        for pid in query.person_id:
            require_view(session, actor, pid)
        person_ids: list[str] | None = list(query.person_id)
    else:
        person_ids = visible
    if person_ids is not None and not person_ids:
        _filtered(query, person_ids=[])  # still validate the query
        return _page([], 0, query)
    rows, total = _page_rows(session, query, person_ids)
    return _page(_views(session, links, actor, rows), total, query)


def summary(session: Session, settings: Settings, person_id: str) -> dict[str, Any]:
    """``PersonActivityPage.summary`` (never filtered by the page query)."""
    today = household_today(session, settings)
    current = dict.fromkeys(("want_to_read", "reading", "paused", "plan_to_watch", "watching"), 0)
    rows = session.execute(
        text(
            f"SELECT state, count(*) AS n FROM ({_select('WHERE a.person_id = :pid')}) "
            "WHERE rn = 1 GROUP BY state"
        ),
        {"pid": person_id},
    )
    for row in rows:
        key = str(row.state).lower()
        if key in current:
            current[key] = int(row.n)
    completed = {"read": 0, "watch": 0}
    for row in session.execute(
        text(
            "SELECT activity_type, count(*) AS n FROM activity_sessions "
            "WHERE person_id = :pid AND state = 'COMPLETED' AND completed_on >= :lo "
            "AND completed_on <= :hi GROUP BY activity_type"
        ),
        {"pid": person_id, "lo": f"{today.year:04d}-01-01", "hi": f"{today.year:04d}-12-31"},
    ):
        completed[str(row.activity_type).lower()] = int(row.n)
    count = session.execute(
        text("SELECT count(*) FROM activity_sessions WHERE person_id = :pid"), {"pid": person_id}
    ).scalar_one()
    return {
        "year": today.year,
        "today": today.isoformat(),
        "current": current,
        "completed_this_year": completed,
        "session_count": int(count),
    }


def person_activity_page(
    session: Session,
    settings: Settings,
    links: UiLinks,
    actor: Actor,
    person_id: str,
    query: PersonActivityQuery,
) -> dict[str, Any]:
    """``GET /people/{id}/activity`` (``403`` without a ``view`` grant, ``404`` unknown)."""
    person = require_view(session, actor, person_id)
    rows, total = _page_rows(session, query, [person_id])
    permission = actor.profile_permission(person_id)
    return {
        "person": {"id": person.id, "display_name": person.display_name},
        "permission": permission,
        "summary": summary(session, settings, person_id),
        **_page(_views(session, links, actor, rows), total, query),
        "ui_url": links._url(f"/activity?person={person_id}"),
    }


def work_activity(
    session: Session, links: UiLinks, actor: Actor | None, work_id: str
) -> list[dict[str, Any]] | None:
    """``WorkDetail.activity`` (A15): one entry per viewable person with sessions on the Work,
    by display name; ``None`` without ``activity:read``."""
    if actor is None or not actor.has_scope(Scope.ACTIVITY_READ):
        return None
    visible = viewable_person_ids(session, actor)
    if visible is not None and not visible:
        return []
    inner = "WHERE a.work_id = :work_id"
    params: dict[str, Any] = {"work_id": work_id}
    sql = _select(inner)
    if visible is not None:
        inner += " AND a.person_id IN :pids"
        params["pids"] = visible
        sql = _select(inner)
    stmt = text(sql + " ORDER BY p.display_name COLLATE NOCASE, p.id, s.rn")
    if visible is not None:
        stmt = stmt.bindparams(bindparam("pids", expanding=True))
    rows = list(session.execute(stmt, params))
    by_person: dict[str, list[Any]] = {}
    for row in rows:
        by_person.setdefault(row.person_id, []).append(row)
    current_rows = [group[0] for group in by_person.values()]
    current_views = {v["person"]["id"]: v for v in _views(session, links, actor, current_rows)}
    out: list[dict[str, Any]] = []
    for pid, group in by_person.items():
        completed = [r.completed_on for r in group if r.state == "COMPLETED"]
        dated = [d for d in completed if d is not None]
        out.append(
            {
                "person": {"id": pid, "display_name": group[0].person_name},
                "is_active": bool(group[0].person_active),
                "permission": actor.profile_permission(pid),
                "activity_type": group[0].activity_type,
                "current_session": current_views[pid],
                "session_count": len(group),
                "completed_count": len(completed),
                "last_completed_on": max(dated) if dated else None,
            }
        )
    return out


# --------------------------------------------------------------------------- commands


def _invalid(loc: Loc, code: str, message: str) -> AppError:
    return validation_failed([FieldError(loc, code, message)], reason=code)


def _raise_if(errors: list[FieldError]) -> None:
    if errors:
        codes = {e.code for e in errors}
        raise validation_failed(errors, reason=errors[0].code if len(codes) == 1 else None)


def _active_person(session: Session, person_id: str) -> Person:
    person = _person(session, person_id)
    if not person.is_active:
        raise _invalid(
            ("body", "person_id"),
            "person_inactive",
            f"{person.display_name} is inactive; reactivate the person to record activity.",
        )
    return person


def _release_contains(session: Session, release_id: str, work_id: str) -> bool:
    return (
        session.execute(
            text("SELECT 1 FROM release_contents WHERE release_id = :r AND work_id = :w LIMIT 1"),
            {"r": release_id, "w": work_id},
        ).first()
        is not None
    )


def _context_errors(
    session: Session,
    work_id: str,
    release_id: str | None,
    holding_id: str | None,
    *,
    release_sent: bool,
) -> tuple[str | None, list[FieldError]]:
    """INV-17: the Release follows the Holding and must contain the Work. Returns the
    resulting ``release_id``."""
    errors: list[FieldError] = []
    if holding_id is not None:
        holding = session.get(Holding, holding_id)
        if holding is None:
            raise not_found("holding", holding_id)
        if release_sent and release_id is not None and release_id != holding.release_id:
            errors.append(
                FieldError(
                    ("body", "release_id"),
                    "release_does_not_match_holding",
                    "The Holding belongs to a different Release; omit release_id.",
                )
            )
            return release_id, errors
        release_id = holding.release_id
    if release_id is not None:
        if session.get(Release, release_id) is None:
            raise not_found("release", release_id)
        if not _release_contains(session, release_id, work_id):
            errors.append(
                FieldError(
                    ("body", "holding_id" if holding_id is not None else "release_id"),
                    "release_does_not_contain_work",
                    "That Release does not contain this Work.",
                )
            )
    return release_id, errors


def _active_session_exists(open_row: ActivitySession, person: Person) -> AppError:
    return AppError(
        409,
        ErrorCode.ACTIVE_SESSION_EXISTS,
        f"{person.display_name} already has an open session for this Work.",
        details={
            "session_id": open_row.id,
            "state": open_row.state,
            "revision": open_row.revision,
            "person_id": open_row.person_id,
            "work_id": open_row.work_id,
        },
        hint=(
            'To finish or end it, resend with "complete_open": true and a terminal state (or '
            f"PATCH /api/v1/activity-sessions/{open_row.id}); or, to record a separate past "
            'session, send "alongside_open": true with a terminal state.'
        ),
    )


class _ActivityCommand(Command):
    required_scopes: ClassVar[tuple[Scope | str, ...]] = (Scope.ACTIVITY_WRITE,)

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._links: UiLinks | None = None

    def links(self, ctx: CommandContext) -> UiLinks:
        if self._links is None:
            self._links = views.links_for(ctx.session, self.settings)
        return self._links

    def view(self, ctx: CommandContext, session_id: str) -> dict[str, Any]:
        body = session_view(ctx.session, self.links(ctx), ctx.actor, session_id)
        assert body is not None
        return body


def _default_person(session: Session, actor: Actor) -> str | None:
    """A13: the token's default person, else the human's linked person."""
    if actor.kind is ActorKind.AGENT:
        return actor.default_person_id
    if actor.kind is ActorKind.USER and actor.user_id is not None:
        return session.scalar(select(User.person_id).where(User.id == actor.user_id))
    return None


@dataclass(slots=True)
class _CreatePre:
    person_id: str


class CreateActivitySession(_ActivityCommand):
    """``POST /api/v1/activity-sessions`` (api-contract §12.4)."""

    name: ClassVar[str] = "CreateActivitySession"

    def __init__(self, settings: Settings, body: ActivitySessionCreate) -> None:
        super().__init__(settings)
        self.body = body
        self.person_id: str | None = None

    def authorize(self, ctx: CommandContext) -> None:
        person_id = self.body.person_id or _default_person(ctx.session, ctx.actor)
        if person_id is None:
            raise _invalid(
                ("body", "person_id"),
                "person_required",
                "Say whose activity this is: send person_id.",
            )
        _person(ctx.session, person_id)
        if not ctx.actor.can_edit_person(person_id):
            raise profile_forbidden(person_id, write=True)
        self.person_id = person_id

    def load_pre_state(self, ctx: CommandContext) -> _CreatePre:
        assert self.person_id is not None
        return _CreatePre(self.person_id)

    def proposal_operation(self, pre_state: Any) -> dict[str, Any]:
        return {
            "command": self.name,
            "target_entity_type": None,
            "target_id": None,
            "expected_revision": None,
            "payload": self.body.model_dump(mode="json", exclude_unset=True),
        }

    def execute(self, ctx: CommandContext, pre_state: _CreatePre) -> CommandResult:
        body = self.body
        session = ctx.session
        person = _active_person(session, pre_state.person_id)
        work = session.get(Work, body.work_id)
        if work is None:
            raise not_found("work", body.work_id)
        activity_type = rules.ACTIVITY_TYPE_OF_WORK[work.type]
        today = household_today(session, self.settings)
        errors = rules.session_rule_errors(
            activity_type, body.state, body.started_on, body.completed_on, today=today
        )
        release_id, context = _context_errors(
            session,
            work.id,
            body.release_id,
            body.holding_id,
            release_sent="release_id" in body.model_fields_set,
        )
        if body.alongside_open and body.state not in rules.TERMINAL_STATES:
            errors.append(
                FieldError(
                    ("body", "alongside_open"),
                    "alongside_open_requires_terminal_state",
                    "alongside_open records a separate finished session; only one open session "
                    "may exist, so use COMPLETED, DID_NOT_FINISH or STOPPED.",
                )
            )
        if body.complete_open and body.alongside_open:
            errors.append(
                FieldError(
                    ("body", "complete_open"),
                    "complete_open_excludes_alongside_open",
                    "complete_open finishes the open session and alongside_open logs a separate "
                    "one next to it; send one of them.",
                )
            )
        if body.complete_open and body.state not in rules.TERMINAL_STATES:
            errors.append(
                FieldError(
                    ("body", "complete_open"),
                    "complete_open_requires_terminal_state",
                    "complete_open finishes or ends the open session, so use COMPLETED, "
                    "DID_NOT_FINISH or STOPPED.",
                )
            )
        _raise_if(errors + context)
        # A7: any create while an open session exists is a 409, terminal states included, so a
        # "mark as read" never hides the open session; alongside_open records a separate one.
        # A25: complete_open moves the open session instead, in this same command (one
        # transaction, one idempotency record), so a retry with the same key replays the move.
        if not body.alongside_open:
            open_row = session.scalar(
                select(ActivitySession).where(
                    ActivitySession.person_id == person.id,
                    ActivitySession.work_id == work.id,
                    ActivitySession.state.not_in(rules.TERMINAL_STATES),
                )
            )
            if open_row is not None:
                if not body.complete_open:
                    raise _active_session_exists(open_row, person)
                return self._complete_open(ctx, open_row)
        row = ActivitySession(
            id=new_id(),
            person_id=person.id,
            work_id=work.id,
            activity_type=activity_type,
            state=body.state,
            started_on=body.started_on,
            completed_on=body.completed_on,
            release_id=release_id,
            holding_id=body.holding_id,
            external_reference_url=body.external_reference_url,
            revision=1,
            created_by_actor=ctx.actor.label,
            modified_by_actor=ctx.actor.label,
            created_at=ctx.now,
            updated_at=ctx.now,
        )
        session.add(row)
        session.flush()
        after = {
            k: getattr(row, k) for k in ("person_id", "work_id", "activity_type", *SESSION_FIELDS)
        }
        ctx.audit(
            AuditEntry(
                action="activity_session.created",
                entity_type="activity_session",
                entity_id=row.id,
                summary=f"{person.display_name}: {work.title} — {body.state}",
                after=after,
                work_id=work.id,
                person_id=person.id,
            )
        )
        return CommandResult(
            body={**self.view(ctx, row.id), "moved_open_session": False},
            status=201,
            resource_type="activity_session",
            resource_id=row.id,
            headers={"Location": f"/api/v1/activity-sessions/{row.id}"},
        )

    def _complete_open(self, ctx: CommandContext, open_row: ActivitySession) -> CommandResult:
        """A25: move ``open_row`` to the requested terminal state, setting only the fields the
        caller gave a value (on a create, ``null`` means "not given", never "clear")."""
        body = self.body
        changes: dict[str, Any] = {"state": body.state}
        for key in SESSION_FIELDS:
            value = getattr(body, key)
            if key != "state" and value is not None:
                changes[key] = value
        values = {k: getattr(open_row, k) for k in SESSION_FIELDS}
        result = _apply_session_changes(self, ctx, open_row, values, changes)
        return CommandResult(
            body={**result.body, "moved_open_session": True},
            resource_type=result.resource_type,
            resource_id=result.resource_id,
            mutated=result.mutated,
        )


@dataclass(slots=True)
class _UpdatePre:
    row: ActivitySession
    values: dict[str, Any]
    changes: dict[str, Any]


class UpdateActivitySession(_ActivityCommand):
    """``PATCH /api/v1/activity-sessions/{id}`` (api-contract §12.4): the state machine and
    corrections (A9, A10)."""

    name: ClassVar[str] = "UpdateActivitySession"

    def __init__(
        self,
        settings: Settings,
        session_id: str,
        patch: ActivitySessionPatch,
        *,
        if_match: str | None,
    ) -> None:
        super().__init__(settings)
        self.session_id = session_id
        self.patch = patch
        self.if_match = if_match
        self.expected: int | None = None

    def _row(self, ctx: CommandContext) -> ActivitySession:
        row = ctx.session.get(ActivitySession, self.session_id)
        if row is None or not ctx.actor.can_view_person(row.person_id):
            raise not_found("activity_session", self.session_id)
        return row

    def authorize(self, ctx: CommandContext) -> None:
        row = self._row(ctx)
        if not ctx.actor.can_edit_person(row.person_id):
            raise profile_forbidden(row.person_id, write=True)

    def load_pre_state(self, ctx: CommandContext) -> _UpdatePre:
        row = self._row(ctx)
        values = {k: getattr(row, k) for k in SESSION_FIELDS}
        changes = self.patch.model_dump(exclude_unset=True, exclude={"expected_revision"})
        return _UpdatePre(row, values, changes)

    def check_precondition(self, ctx: CommandContext, pre_state: _UpdatePre) -> None:
        self.expected = expected_revision(self.if_match, self.patch.expected_revision)
        check_revision(
            "activity session",
            self.expected,
            pre_state.row.revision,
            lambda: self.view(ctx, self.session_id),
        )

    def proposal_operation(self, pre_state: Any) -> dict[str, Any]:
        return {
            "command": self.name,
            "target_entity_type": "activity_session",
            "target_id": self.session_id,
            "expected_revision": self.expected,
            "payload": self.patch.model_dump(
                mode="json", exclude_unset=True, exclude={"expected_revision"}
            ),
        }

    def execute(self, ctx: CommandContext, pre_state: _UpdatePre) -> CommandResult:
        if not pre_state.changes:
            raise _invalid(("body",), "nothing_to_do", "The request changes nothing.")
        return _apply_session_changes(self, ctx, pre_state.row, pre_state.values, pre_state.changes)


def _apply_session_changes(
    command: _ActivityCommand,
    ctx: CommandContext,
    row: ActivitySession,
    values: dict[str, Any],
    changes: dict[str, Any],
) -> CommandResult:
    """Apply a merge of ``changes`` onto ``row`` (whose stored fields are ``values``): the
    state machine, the date and context rules against the resulting row, and the audit. Shared
    by ``PATCH`` and ``complete_open`` (A9, A10, A25)."""
    session = ctx.session
    person = _active_person(session, row.person_id)
    result = {**values, **changes}
    errors: list[FieldError] = []
    if "state" in changes:
        error = rules.transition_error(row.activity_type, row.state, changes["state"])
        if error is not None:
            errors.append(error)
    if not errors:
        errors += rules.session_rule_errors(
            row.activity_type,
            result["state"],
            result["started_on"],
            result["completed_on"],
            today=household_today(session, command.settings),
        )
    if "holding_id" in changes or "release_id" in changes:
        release_id, context = _context_errors(
            session,
            row.work_id,
            result["release_id"],
            result["holding_id"],
            release_sent="release_id" in changes,
        )
        errors += context
        result["release_id"] = release_id
    _raise_if(errors)
    changed = [k for k in SESSION_FIELDS if result[k] != values[k]]
    if not changed:
        return CommandResult(
            body=command.view(ctx, row.id),
            resource_type="activity_session",
            resource_id=row.id,
            mutated=False,
        )
    for key in changed:
        setattr(row, key, result[key])
    row.revision = row.revision + 1
    row.modified_by_actor = ctx.actor.label
    row.updated_at = ctx.now
    session.flush()
    work_title = session.scalar(select(Work.title).where(Work.id == row.work_id))
    what = (
        f"{values['state']} → {result['state']}"
        if "state" in changed
        else "corrected " + ", ".join(changed)
    )
    ctx.audit(
        AuditEntry(
            action="activity_session.updated",
            entity_type="activity_session",
            entity_id=row.id,
            summary=f"{person.display_name}: {work_title} — {what}",
            before={k: values[k] for k in changed},
            after={k: result[k] for k in changed},
            work_id=row.work_id,
            person_id=row.person_id,
        )
    )
    return CommandResult(
        body=command.view(ctx, row.id), resource_type="activity_session", resource_id=row.id
    )
