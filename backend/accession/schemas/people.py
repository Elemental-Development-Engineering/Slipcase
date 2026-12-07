"""People, users, grants and password shapes (api-contract §12.2-§12.3; M5-01).

People are profiles whose history is tracked (some have no login); users are logins. Only admins
write either (§12.1 A2). Neither is revisioned (A19).
"""

from __future__ import annotations

from typing import Annotated, ClassVar, Literal

from pydantic import BaseModel, BeforeValidator, Field, StringConstraints

from accession.schemas.common import DryRunFields, Page, WarningModel, WriteModel
from accession.schemas.fields import MergePatch, OptUuid, StrictBool, Uuid, blank_to_none
from accession.schemas.refs import PersonRef

__all__ = [
    "LinkedUser",
    "PasswordChange",
    "PersonAccessPut",
    "PersonCreate",
    "PersonGrantInput",
    "PersonPage",
    "PersonPatch",
    "PersonResponse",
    "PersonView",
    "UserCreate",
    "UserPage",
    "UserPatch",
    "UserPersonGrant",
    "UserResponse",
    "UserView",
]

Permission = Literal["view", "edit"]
Role = Literal["admin", "editor", "viewer"]

PersonName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
PersonNotes = Annotated[
    Annotated[str, StringConstraints(max_length=1000)] | None, BeforeValidator(blank_to_none)
]
#: The account policy itself (12-256 characters, username rules) is checked by the service,
#: which reports the setup field codes (security.md §4.1).
Password = Annotated[str, Field(max_length=1024)]
Username = Annotated[str, Field(max_length=64, description="^[a-z0-9][a-z0-9._-]{2,31}$")]
UserDisplayName = Annotated[str, Field(max_length=200)]


# --------------------------------------------------------------------------- people


class LinkedUser(BaseModel):
    id: str
    username: str


class PersonView(BaseModel):
    id: str
    display_name: str
    #: Admin-only; ``null`` for everyone else.
    notes: str | None
    is_active: bool
    #: Admin-only; ``null`` for everyone else.
    linked_user: LinkedUser | None
    #: The caller's effective grant on this person.
    permission: Permission | None
    can_act_for: bool


class PersonPage(Page):
    items: list[PersonView]


class PersonResponse(PersonView, DryRunFields):
    warnings: list[WarningModel]


class PersonCreate(WriteModel):
    display_name: PersonName
    notes: PersonNotes = None


class PersonPatch(MergePatch):
    non_nullable: ClassVar[frozenset[str]] = frozenset({"display_name", "is_active"})

    display_name: PersonName | None = None
    notes: PersonNotes = None
    is_active: StrictBool | None = None


# --------------------------------------------------------------------------- users


class UserPersonGrant(BaseModel):
    person_id: str
    display_name: str
    permission: Permission


class UserView(BaseModel):
    id: str
    username: str
    display_name: str
    role: Role
    can_review: bool
    is_active: bool
    person: PersonRef | None
    person_access: list[UserPersonGrant]
    created_at: str
    last_login_at: str | None


class UserPage(Page):
    items: list[UserView]


class UserResponse(UserView, DryRunFields):
    warnings: list[WarningModel]


class UserCreate(WriteModel):
    username: Username
    display_name: UserDisplayName
    password: Password
    role: Role
    can_review: StrictBool = False
    #: Link an existing, unlinked, active person.
    person_id: OptUuid = None
    #: Create a person named after ``display_name`` and link it.
    create_person: StrictBool = False


class UserPatch(MergePatch):
    non_nullable: ClassVar[frozenset[str]] = frozenset(
        {"display_name", "role", "can_review", "is_active"}
    )

    display_name: UserDisplayName | None = None
    role: Role | None = None
    can_review: StrictBool | None = None
    is_active: StrictBool | None = None
    #: ``null`` unlinks; a person id links (§12.1 A3).
    person_id: OptUuid = None


class PersonGrantInput(WriteModel):
    person_id: Uuid
    permission: Permission


class PersonAccessPut(WriteModel):
    grants: list[PersonGrantInput] = Field(max_length=200)


class PasswordChange(WriteModel):
    current_password: Password
    new_password: Password
