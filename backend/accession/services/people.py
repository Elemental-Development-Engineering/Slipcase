"""People, users, profile grants and password changes (api-contract §12.2-§12.3; M5-01).

Only admins write people, users and grants (§12.1 A2). A user's linked person always has an
``edit`` row (A3, INV-26). People are never deleted (A18) and neither people nor users have a
revision (A19). Every write runs through the mutation pipeline and is audited; no password or
hash ever reaches a response or an audit row.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, ClassVar

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from accession.db.models import Person, User, UserPersonAccess
from accession.domain.clock import new_id
from accession.errors import AppError, ErrorCode, FieldError, validation_failed
from accession.schemas.people import (
    PersonAccessPut,
    PersonCreate,
    PersonPatch,
    UserCreate,
    UserPatch,
)
from accession.security.actor import Actor, Scope
from accession.security.passwords import display_name_errors, hash_password, password_errors
from accession.services.accounts import validate_new_account
from accession.services.audit import AuditEntry
from accession.services.catalog.commands import not_found
from accession.services.pipeline import Command, CommandContext, CommandResult
from accession.services.sessions import delete_user_sessions

__all__ = [
    "ChangePassword",
    "CreatePerson",
    "CreateUser",
    "ReplacePersonAccess",
    "ResetPassword",
    "UpdatePerson",
    "UpdateUser",
    "person_page",
    "person_view",
    "user_page",
    "user_view",
]

Loc = tuple[str | int, ...]


def _invalid(loc: Loc, code: str, message: str) -> AppError:
    return validation_failed([FieldError(loc, code, message)], reason=code)


def _raise_if(errors: list[FieldError]) -> None:
    if errors:
        codes = {e.code for e in errors}
        raise validation_failed(errors, reason=errors[0].code if len(codes) == 1 else None)


def _no_if_match(if_match: str | None, what: str) -> None:
    if if_match is not None:
        raise _invalid(
            ("header", "If-Match"),
            "precondition_not_supported",
            f"{what} have no revision; send the change without If-Match.",
        )


def _page(items: list[dict[str, Any]], total: int, limit: int, offset: int) -> dict[str, Any]:
    return {"items": items, "total": total, "limit": limit, "offset": offset}


# --------------------------------------------------------------------------- people views


def _linked_users(session: Session, person_ids: Sequence[str]) -> dict[str, dict[str, str]]:
    if not person_ids:
        return {}
    rows = session.execute(
        select(User.person_id, User.id, User.username).where(User.person_id.in_(person_ids))
    )
    return {pid: {"id": uid, "username": name} for pid, uid, name in rows if pid is not None}


def _person_item(actor: Actor, person: Person, linked: Mapping[str, Any] | None) -> dict[str, Any]:
    is_admin = actor.has_scope(Scope.ADMIN)
    permission = actor.profile_permission(person.id)
    return {
        "id": person.id,
        "display_name": person.display_name,
        "notes": person.notes if is_admin else None,
        "is_active": bool(person.is_active),
        "linked_user": dict(linked) if (is_admin and linked is not None) else None,
        "permission": permission,
        "can_act_for": permission == "edit",
    }


def person_view(session: Session, actor: Actor, person_id: str) -> dict[str, Any] | None:
    person = session.get(Person, person_id)
    if person is None:
        return None
    return _person_item(actor, person, _linked_users(session, [person.id]).get(person.id))


def person_page(
    session: Session, actor: Actor, *, include_inactive: bool, limit: int, offset: int
) -> dict[str, Any]:
    """``GET /people``: by display name (case-insensitive), then id."""
    stmt = select(Person)
    count = select(func.count()).select_from(Person)
    if not include_inactive:
        stmt = stmt.where(Person.is_active == 1)
        count = count.where(Person.is_active == 1)
    total = int(session.execute(count).scalar_one())
    people = list(
        session.scalars(
            stmt.order_by(func.lower(Person.display_name), Person.id).limit(limit).offset(offset)
        )
    )
    linked = _linked_users(session, [p.id for p in people])
    items = [_person_item(actor, p, linked.get(p.id)) for p in people]
    return _page(items, total, limit, offset)


# --------------------------------------------------------------------------- user views


def _grants(session: Session, user_ids: Sequence[str]) -> dict[str, list[dict[str, str]]]:
    out: dict[str, list[dict[str, str]]] = {uid: [] for uid in user_ids}
    if not user_ids:
        return out
    rows = session.execute(
        select(
            UserPersonAccess.user_id,
            UserPersonAccess.person_id,
            Person.display_name,
            UserPersonAccess.permission,
        )
        .join(Person, Person.id == UserPersonAccess.person_id)
        .where(UserPersonAccess.user_id.in_(user_ids))
        .order_by(func.lower(Person.display_name), Person.id)
    )
    for uid, pid, name, permission in rows:
        out[uid].append({"person_id": pid, "display_name": name, "permission": permission})
    return out


def _user_items(session: Session, users: Sequence[User]) -> list[dict[str, Any]]:
    grants = _grants(session, [u.id for u in users])
    person_ids = [u.person_id for u in users if u.person_id is not None]
    names = (
        dict(
            session.execute(
                select(Person.id, Person.display_name).where(Person.id.in_(person_ids))
            ).all()
        )
        if person_ids
        else {}
    )
    return [
        {
            "id": u.id,
            "username": u.username,
            "display_name": u.display_name,
            "role": u.role,
            "can_review": bool(u.can_review),
            "is_active": bool(u.is_active),
            "person": (
                {"id": u.person_id, "display_name": names[u.person_id]}
                if u.person_id is not None
                else None
            ),
            "person_access": grants[u.id],
            "created_at": u.created_at,
            "last_login_at": u.last_login_at,
        }
        for u in users
    ]


def user_view(session: Session, user_id: str) -> dict[str, Any] | None:
    user = session.get(User, user_id)
    return None if user is None else _user_items(session, [user])[0]


def user_page(
    session: Session, *, include_inactive: bool, limit: int, offset: int
) -> dict[str, Any]:
    """``GET /users``: by username."""
    stmt = select(User)
    count = select(func.count()).select_from(User)
    if not include_inactive:
        stmt = stmt.where(User.is_active == 1)
        count = count.where(User.is_active == 1)
    total = int(session.execute(count).scalar_one())
    users = list(session.scalars(stmt.order_by(User.username).limit(limit).offset(offset)))
    return _page(_user_items(session, users), total, limit, offset)


# --------------------------------------------------------------------------- shared checks


def _name_taken(session: Session, display_name: str, *, except_id: str | None = None) -> bool:
    stmt = select(Person.id).where(func.lower(Person.display_name) == display_name.lower())
    if except_id is not None:
        stmt = stmt.where(Person.id != except_id)
    return session.scalar(stmt.limit(1)) is not None


def _name_taken_error(loc: Loc) -> FieldError:
    return FieldError(loc, "display_name_taken", "A person with that display name already exists.")


def _link_errors(
    session: Session, person_id: str, user_id: str | None, loc: Loc
) -> list[FieldError]:
    """Linking ``person_id`` to a user: it must exist (404), be active and be unlinked."""
    person = session.get(Person, person_id)
    if person is None:
        raise not_found("person", person_id)
    if not person.is_active:
        return [FieldError(loc, "person_inactive", f"{person.display_name} is inactive.")]
    holder = session.scalar(select(User.id).where(User.person_id == person_id))
    if holder is not None and holder != user_id:
        return [
            FieldError(
                loc, "person_already_linked", f"{person.display_name} is linked to another user."
            )
        ]
    return []


def _ensure_edit_grant(ctx: CommandContext, user_id: str, person_id: str) -> None:
    """A3: insert or upgrade the linked person's ``edit`` row."""
    row = ctx.session.get(UserPersonAccess, (user_id, person_id))
    if row is None:
        ctx.session.add(
            UserPersonAccess(
                user_id=user_id,
                person_id=person_id,
                permission="edit",
                granted_by_actor=ctx.actor.label,
                created_at=ctx.now,
            )
        )
    elif row.permission != "edit":
        row.permission = "edit"
    ctx.session.flush()


def _review_errors(role: str, can_review: bool, loc: Loc) -> list[FieldError]:
    if can_review and role != "editor":
        return [
            FieldError(
                loc,
                "can_review_requires_editor",
                "Only editors carry can_review (admins approve anyway).",
            )
        ]
    return []


def _other_active_admins(session: Session, user_id: str) -> int:
    return int(
        session.execute(
            select(func.count())
            .select_from(User)
            .where(User.role == "admin", User.is_active == 1, User.id != user_id)
        ).scalar_one()
    )


class _AdminCommand(Command):
    required_scopes: ClassVar[tuple[Scope | str, ...]] = (Scope.ADMIN,)


def _created(resource: str, path: str, body: dict[str, Any], rid: str) -> CommandResult:
    return CommandResult(
        body=body,
        status=201,
        resource_type=resource,
        resource_id=rid,
        headers={"Location": f"/api/v1/{path}/{rid}"},
    )


# --------------------------------------------------------------------------- people commands


class CreatePerson(_AdminCommand):
    """``POST /api/v1/people``: a person without a login."""

    name: ClassVar[str] = "CreatePerson"

    def __init__(self, body: PersonCreate) -> None:
        self.body = body

    def execute(self, ctx: CommandContext, pre_state: Any) -> CommandResult:
        body = self.body
        if _name_taken(ctx.session, body.display_name):
            _raise_if([_name_taken_error(("body", "display_name"))])
        person = Person(
            id=new_id(),
            display_name=body.display_name,
            notes=body.notes,
            is_active=1,
            created_at=ctx.now,
            updated_at=ctx.now,
        )
        ctx.session.add(person)
        ctx.session.flush()
        ctx.audit(
            AuditEntry(
                action="person.created",
                entity_type="person",
                entity_id=person.id,
                summary=f"Person created: {person.display_name}",
                after={"display_name": person.display_name, "notes": person.notes},
                person_id=person.id,
            )
        )
        view = person_view(ctx.session, ctx.actor, person.id)
        assert view is not None
        return _created("person", "people", view, person.id)


@dataclass(slots=True)
class _Pre:
    values: dict[str, Any]
    changes: dict[str, Any]
    extra: dict[str, Any] = field(default_factory=dict)


class UpdatePerson(_AdminCommand):
    """``PATCH /api/v1/people/{id}``: rename, notes, retire/reactivate (last writer wins)."""

    name: ClassVar[str] = "UpdatePerson"

    def __init__(self, person_id: str, patch: PersonPatch, *, if_match: str | None) -> None:
        self.person_id = person_id
        self.patch = patch
        self.if_match = if_match

    def load_pre_state(self, ctx: CommandContext) -> _Pre:
        person = ctx.session.get(Person, self.person_id)
        if person is None:
            raise not_found("person", self.person_id)
        values = {
            "display_name": person.display_name,
            "notes": person.notes,
            "is_active": bool(person.is_active),
        }
        return _Pre(values, self.patch.model_dump(exclude_unset=True))

    def check_precondition(self, ctx: CommandContext, pre_state: _Pre) -> None:
        _no_if_match(self.if_match, "People")

    def execute(self, ctx: CommandContext, pre_state: _Pre) -> CommandResult:
        if not pre_state.changes:
            raise _invalid(("body",), "nothing_to_do", "The request changes nothing.")
        changed = {k: v for k, v in pre_state.changes.items() if pre_state.values[k] != v}
        if "display_name" in changed and _name_taken(
            ctx.session, changed["display_name"], except_id=self.person_id
        ):
            _raise_if([_name_taken_error(("body", "display_name"))])
        if not changed:
            view = person_view(ctx.session, ctx.actor, self.person_id)
            assert view is not None
            return CommandResult(
                view, resource_type="person", resource_id=self.person_id, mutated=False
            )
        person = ctx.session.get(Person, self.person_id)
        assert person is not None
        for key, value in changed.items():
            setattr(person, key, int(value) if key == "is_active" else value)
        person.updated_at = ctx.now
        ctx.session.flush()
        ctx.audit(
            AuditEntry(
                action="person.updated",
                entity_type="person",
                entity_id=person.id,
                summary=f"Person updated: {person.display_name} ({', '.join(sorted(changed))})",
                before={k: pre_state.values[k] for k in sorted(changed)},
                after=dict(sorted(changed.items())),
                person_id=person.id,
            )
        )
        view = person_view(ctx.session, ctx.actor, person.id)
        assert view is not None
        return CommandResult(view, resource_type="person", resource_id=person.id)


# --------------------------------------------------------------------------- user commands


class CreateUser(_AdminCommand):
    """``POST /api/v1/users``. The account policy and the Argon2 hash are computed when the
    command is built, outside the write transaction; the password never leaves this object."""

    name: ClassVar[str] = "CreateUser"

    def __init__(self, body: UserCreate) -> None:
        account = validate_new_account(body.username, body.display_name, body.password)
        self.body = body
        self.username = account.username
        self.display_name = account.display_name
        self._password_hash = hash_password(account.password)

    def proposal_operation(self, pre_state: Any) -> dict[str, Any]:
        return {
            "command": self.name,
            "target_entity_type": None,
            "target_id": None,
            "expected_revision": None,
            "payload": self.body.model_dump(mode="json", exclude={"password"}),
        }

    def execute(self, ctx: CommandContext, pre_state: Any) -> CommandResult:
        session, body = ctx.session, self.body
        errors: list[FieldError] = []
        if session.scalar(select(User.id).where(User.username == self.username)) is not None:
            errors.append(
                FieldError(("body", "username"), "username_taken", "That username is taken.")
            )
        errors += _review_errors(body.role, body.can_review, ("body", "can_review"))
        if body.person_id is not None and body.create_person:
            errors.append(
                FieldError(
                    ("body", "create_person"),
                    "conflicting_person_link",
                    "Send person_id or create_person, not both.",
                )
            )
        elif body.person_id is not None:
            errors += _link_errors(session, body.person_id, None, ("body", "person_id"))
        elif body.create_person and _name_taken(session, self.display_name):
            errors.append(_name_taken_error(("body", "display_name")))
        _raise_if(errors)
        person_id = body.person_id
        if body.create_person:
            person_id = new_id()
            session.add(
                Person(
                    id=person_id,
                    display_name=self.display_name,
                    is_active=1,
                    created_at=ctx.now,
                    updated_at=ctx.now,
                )
            )
            session.flush()
            ctx.audit(
                AuditEntry(
                    action="person.created",
                    entity_type="person",
                    entity_id=person_id,
                    summary=f"Person created: {self.display_name}",
                    after={"display_name": self.display_name, "notes": None},
                    person_id=person_id,
                )
            )
        user = User(
            id=new_id(),
            username=self.username,
            display_name=self.display_name,
            password_hash=self._password_hash,
            role=body.role,
            can_review=int(body.can_review),
            person_id=person_id,
            is_active=1,
            password_changed_at=ctx.now,
            created_at=ctx.now,
            updated_at=ctx.now,
        )
        session.add(user)
        session.flush()
        if person_id is not None:
            _ensure_edit_grant(ctx, user.id, person_id)
        ctx.audit(
            AuditEntry(
                action="user.created",
                entity_type="user",
                entity_id=user.id,
                summary=f"User created: {user.username} ({user.role})",
                after={
                    "username": user.username,
                    "display_name": user.display_name,
                    "role": user.role,
                    "can_review": bool(user.can_review),
                    "person_id": person_id,
                },
                person_id=person_id,
            )
        )
        view = user_view(session, user.id)
        assert view is not None
        return _created("user", "users", view, user.id)


def _user_values(user: User) -> dict[str, Any]:
    return {
        "display_name": user.display_name,
        "role": user.role,
        "can_review": bool(user.can_review),
        "is_active": bool(user.is_active),
        "person_id": user.person_id,
    }


class UpdateUser(_AdminCommand):
    """``PATCH /api/v1/users/{id}``: role, review flag, active flag, display name, linked
    person (A3, A22)."""

    name: ClassVar[str] = "UpdateUser"

    def __init__(self, user_id: str, patch: UserPatch, *, if_match: str | None) -> None:
        self.user_id = user_id
        self.patch = patch
        self.if_match = if_match

    def load_pre_state(self, ctx: CommandContext) -> _Pre:
        user = ctx.session.get(User, self.user_id)
        if user is None:
            raise not_found("user", self.user_id)
        return _Pre(_user_values(user), self.patch.model_dump(exclude_unset=True))

    def check_precondition(self, ctx: CommandContext, pre_state: _Pre) -> None:
        _no_if_match(self.if_match, "Users")

    def execute(self, ctx: CommandContext, pre_state: _Pre) -> CommandResult:
        session = ctx.session
        values, changes = pre_state.values, pre_state.changes
        if not changes:
            raise _invalid(("body",), "nothing_to_do", "The request changes nothing.")
        result = {**values, **changes}
        errors: list[FieldError] = []
        if "display_name" in changes:
            result["display_name"] = str(result["display_name"]).strip()
            errors += display_name_errors(result["display_name"], ("body", "display_name"))
        errors += _review_errors(result["role"], result["can_review"], ("body", "can_review"))
        was_admin = values["role"] == "admin" and values["is_active"]
        stays_admin = result["role"] == "admin" and result["is_active"]
        if was_admin and not stays_admin and _other_active_admins(session, self.user_id) == 0:
            loc: Loc = ("body", "role" if result["role"] != "admin" else "is_active")
            errors.append(
                FieldError(
                    loc,
                    "last_active_admin",
                    "This is the last active admin; promote another admin first.",
                )
            )
        if result["person_id"] is not None and result["person_id"] != values["person_id"]:
            errors += _link_errors(
                session, result["person_id"], self.user_id, ("body", "person_id")
            )
        _raise_if(errors)
        changed = {k: result[k] for k in values if result[k] != values[k]}
        if not changed:
            view = user_view(session, self.user_id)
            assert view is not None
            return CommandResult(
                view, resource_type="user", resource_id=self.user_id, mutated=False
            )
        user = session.get(User, self.user_id)
        assert user is not None
        for key, value in changed.items():
            setattr(user, key, int(value) if key in ("can_review", "is_active") else value)
        user.updated_at = ctx.now
        session.flush()
        if changed.get("person_id") is not None:
            _ensure_edit_grant(ctx, user.id, changed["person_id"])
        if changed.get("is_active") is False:
            delete_user_sessions(session, user.id)
        ctx.audit(
            AuditEntry(
                action="user.updated",
                entity_type="user",
                entity_id=user.id,
                summary=f"User updated: {user.username} ({', '.join(sorted(changed))})",
                before={k: values[k] for k in sorted(changed)},
                after=dict(sorted(changed.items())),
            )
        )
        view = user_view(session, user.id)
        assert view is not None
        return CommandResult(view, resource_type="user", resource_id=user.id)


class ReplacePersonAccess(_AdminCommand):
    """``PUT /api/v1/users/{id}/person-access``: the user's whole grant set."""

    name: ClassVar[str] = "ReplacePersonAccess"

    def __init__(self, user_id: str, body: PersonAccessPut) -> None:
        self.user_id = user_id
        self.body = body

    def load_pre_state(self, ctx: CommandContext) -> _Pre:
        user = ctx.session.get(User, self.user_id)
        if user is None:
            raise not_found("user", self.user_id)
        current = {
            pid: perm
            for pid, perm in ctx.session.execute(
                select(UserPersonAccess.person_id, UserPersonAccess.permission).where(
                    UserPersonAccess.user_id == self.user_id
                )
            )
        }
        return _Pre(current, {}, {"linked": user.person_id, "username": user.username})

    def execute(self, ctx: CommandContext, pre_state: _Pre) -> CommandResult:
        session = ctx.session
        errors: list[FieldError] = []
        wanted: dict[str, str] = {}
        for i, grant in enumerate(self.body.grants):
            if grant.person_id in wanted:
                errors.append(
                    FieldError(
                        ("body", "grants", i, "person_id"),
                        "duplicate_person_grant",
                        "Each person may appear once.",
                    )
                )
                continue
            if session.get(Person, grant.person_id) is None:
                raise not_found("person", grant.person_id)
            wanted[grant.person_id] = grant.permission
        linked = pre_state.extra["linked"]
        if linked is not None and wanted.get(linked) != "edit":
            errors.append(
                FieldError(
                    ("body", "grants"),
                    "linked_person_requires_edit",
                    "The user's own linked person must keep an edit grant.",
                )
            )
        _raise_if(errors)
        current = pre_state.values
        if wanted == current:
            view = user_view(session, self.user_id)
            assert view is not None
            return CommandResult(
                view, resource_type="user", resource_id=self.user_id, mutated=False
            )
        session.execute(delete(UserPersonAccess).where(UserPersonAccess.user_id == self.user_id))
        for pid, permission in sorted(wanted.items()):
            session.add(
                UserPersonAccess(
                    user_id=self.user_id,
                    person_id=pid,
                    permission=permission,
                    granted_by_actor=ctx.actor.label,
                    created_at=ctx.now,
                )
            )
        session.flush()

        def listed(grants: Mapping[str, str]) -> list[dict[str, str]]:
            return [{"person_id": p, "permission": grants[p]} for p in sorted(grants)]

        ctx.audit(
            AuditEntry(
                action="user.person_access_replaced",
                entity_type="user",
                entity_id=self.user_id,
                summary=(
                    f"Profile grants replaced for {pre_state.extra['username']}: "
                    f"{len(current)} → {len(wanted)}"
                ),
                before={"grants": listed(current)},
                after={"grants": listed(wanted)},
            )
        )
        view = user_view(session, self.user_id)
        assert view is not None
        return CommandResult(view, resource_type="user", resource_id=self.user_id)


class ChangePassword(Command):
    """``POST /api/v1/auth/password``: the caller's own password (session only).

    The route verifies ``current_password`` (throttled like login) and hashes the new one
    before the pipeline runs, so the write transaction holds no password. Every **other**
    session of the user is deleted.
    """

    name: ClassVar[str] = "ChangePassword"

    def __init__(self, user_id: str, username: str, new_hash: str, keep_session: str) -> None:
        self.user_id = user_id
        self.username = username
        self._new_hash = new_hash
        self.keep_session = keep_session

    def execute(self, ctx: CommandContext, pre_state: Any) -> CommandResult:
        session = ctx.session
        session.execute(
            update(User)
            .where(User.id == self.user_id)
            .values(password_hash=self._new_hash, password_changed_at=ctx.now, updated_at=ctx.now)
        )
        delete_user_sessions(session, self.user_id, keep=self.keep_session)
        ctx.audit(
            AuditEntry(
                action="user.password_changed",
                entity_type="user",
                entity_id=self.user_id,
                summary=f"Password changed: {self.username}",
            )
        )
        return CommandResult({}, status=204, resource_type="user", resource_id=self.user_id)


class ResetPassword(Command):
    """``accession-admin reset-password``: set any user's password from the host.

    Run as ``system:admin-cli`` (host access is already trusted, security.md §4.1). The CLI
    validates and hashes the password before the pipeline runs. Every session of the user is
    deleted, and the audit entry records the reset without the password.
    """

    name: ClassVar[str] = "ResetPassword"

    def __init__(self, user_id: str, new_hash: str) -> None:
        self.user_id = user_id
        self._new_hash = new_hash

    def execute(self, ctx: CommandContext, pre_state: Any) -> CommandResult:
        session = ctx.session
        user = session.get(User, self.user_id)
        if user is None:
            raise not_found("user", self.user_id)
        user.password_hash = self._new_hash
        user.password_changed_at = ctx.now
        user.updated_at = ctx.now
        revoked = delete_user_sessions(session, self.user_id)
        ctx.audit(
            AuditEntry(
                action="user.password_reset",
                entity_type="user",
                entity_id=self.user_id,
                summary=f"Password reset from the host CLI: {user.username} "
                f"({revoked} sessions revoked)",
            )
        )
        return CommandResult(
            {"user_id": self.user_id, "username": user.username, "sessions_revoked": revoked},
            resource_type="user",
            resource_id=self.user_id,
        )


def new_password_errors(password: str, username: str) -> list[FieldError]:
    return password_errors(password, username, ("body", "new_password"))


def password_change_forbidden() -> AppError:
    return AppError(
        403,
        ErrorCode.INSUFFICIENT_SCOPE,
        "Only a signed-in person can change their password.",
        details={"required_scope": "session", "effective_scopes": []},
        hint="Sign in with a browser session; agent tokens cannot change passwords.",
    )
