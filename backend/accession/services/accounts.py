"""User accounts: lookup, the public user shape and admin creation (domain-model §4.1, INV-26).

Creating a user with a linked person also inserts an ``edit`` row in ``user_person_access`` for
that person (domain-model §4.1). Used by first-run setup and ``accession-admin create-admin``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from accession.db.models import Person, User, UserPersonAccess
from accession.errors import FieldError, validation_failed
from accession.security.actor import Permission
from accession.security.passwords import (
    display_name_errors,
    normalize_username,
    password_errors,
    username_errors,
)

__all__ = [
    "Account",
    "NewAccount",
    "find_account",
    "get_account",
    "insert_admin",
    "person_access",
    "users_exist",
    "validate_new_account",
]


@dataclass(frozen=True, slots=True)
class Account:
    id: str
    username: str
    display_name: str
    password_hash: str
    role: str
    can_review: bool
    person_id: str | None
    is_active: bool

    @classmethod
    def from_row(cls, u: User) -> Account:
        return cls(
            id=u.id,
            username=u.username,
            display_name=u.display_name,
            password_hash=u.password_hash,
            role=u.role,
            can_review=bool(u.can_review),
            person_id=u.person_id,
            is_active=bool(u.is_active),
        )

    def body(self) -> dict[str, Any]:
        """The ``user`` object of the login/setup/me responses (api-contract §8.4)."""
        return {
            "id": self.id,
            "username": self.username,
            "display_name": self.display_name,
            "role": self.role,
            "can_review": self.can_review,
            "person_id": self.person_id,
        }


def users_exist(session: Session) -> bool:
    return session.scalar(select(User.id).limit(1)) is not None


def find_account(session: Session, username: str) -> Account | None:
    row = session.scalar(select(User).where(User.username == normalize_username(username)))
    return Account.from_row(row) if row is not None else None


def get_account(session: Session, user_id: str) -> Account | None:
    row = session.get(User, user_id)
    return Account.from_row(row) if row is not None else None


def person_access(session: Session, user_id: str) -> Mapping[str, Permission]:
    rows = session.execute(
        select(UserPersonAccess.person_id, UserPersonAccess.permission).where(
            UserPersonAccess.user_id == user_id
        )
    ).all()
    return {person_id: "edit" if perm == "edit" else "view" for person_id, perm in rows}


@dataclass(frozen=True, slots=True)
class NewAccount:
    username: str
    display_name: str
    password: str


def validate_new_account(
    username: str,
    display_name: str,
    password: str,
    *,
    loc_prefix: tuple[str | int, ...] = ("body",),
) -> NewAccount:
    """Apply the account policy (security.md §4.1 item 5); raises ``422`` with field codes."""
    name = normalize_username(username)
    display = display_name.strip()
    errors: list[FieldError] = []
    errors += username_errors(name, (*loc_prefix, "username"))
    errors += display_name_errors(display, (*loc_prefix, "display_name"))
    errors += password_errors(password, name, (*loc_prefix, "password"))
    if errors:
        raise validation_failed(errors, hint="Fix the fields listed in details.errors and retry.")
    return NewAccount(name, display, password)


def insert_admin(
    session: Session,
    *,
    user_id: str,
    person_id: str,
    username: str,
    display_name: str,
    password_hash: str,
    actor_label: str,
    now: str,
    loc_prefix: tuple[str | int, ...] = ("body",),
) -> None:
    """Insert an admin user, its linked person and the person's ``edit`` grant."""
    errors: list[FieldError] = []
    if session.scalar(select(User.id).where(User.username == username)) is not None:
        errors.append(
            FieldError((*loc_prefix, "username"), "username_taken", "That username is taken.")
        )
    taken = session.scalar(
        select(Person.id).where(func.lower(Person.display_name) == display_name.lower())
    )
    if taken is not None:
        errors.append(
            FieldError(
                (*loc_prefix, "display_name"),
                "display_name_taken",
                "A person with that display name already exists.",
            )
        )
    if errors:
        raise validation_failed(errors)
    session.add(Person(id=person_id, display_name=display_name, created_at=now, updated_at=now))
    session.flush()
    session.add(
        User(
            id=user_id,
            username=username,
            display_name=display_name,
            password_hash=password_hash,
            role="admin",
            can_review=0,
            person_id=person_id,
            is_active=1,
            password_changed_at=now,
            created_at=now,
            updated_at=now,
        )
    )
    session.flush()
    session.add(
        UserPersonAccess(
            user_id=user_id,
            person_id=person_id,
            permission="edit",
            granted_by_actor=actor_label,
            created_at=now,
        )
    )
    session.flush()
