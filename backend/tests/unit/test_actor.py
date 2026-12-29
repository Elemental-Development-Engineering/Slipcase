from __future__ import annotations

import pytest

from slipcase.errors import AppError
from slipcase.security.actor import (
    ALL_SCOPES,
    ROLE_CAPABILITIES,
    Actor,
    ActorKind,
    Role,
    agent_effective_access,
    agent_effective_scopes,
    check_scopes,
    role_capabilities,
)


def test_role_capabilities_match_d21() -> None:
    assert ROLE_CAPABILITIES[Role.VIEWER] == {"catalog:read", "activity:read", "activity:write"}
    assert ROLE_CAPABILITIES[Role.EDITOR] == {
        "catalog:read",
        "activity:read",
        "activity:write",
        "catalog:write",
        "images:write",
        "proposals:write",
    }
    assert ROLE_CAPABILITIES[Role.ADMIN] == ALL_SCOPES
    assert "proposals:approve" in role_capabilities("editor", can_review=True)
    assert "proposals:approve" not in role_capabilities("viewer", can_review=True)


def test_agent_scopes_are_token_intersect_sponsor_minus_ungrantable() -> None:
    scopes = agent_effective_scopes(
        ["catalog:read", "catalog:write", "admin", "proposals:approve"],
        "viewer",
        token_id="token",
        sponsor_id="sponsor",
    )
    assert scopes == {"catalog:read"}
    assert (
        agent_effective_scopes(
            ["admin", "proposals:approve"], "admin", token_id="token", sponsor_id="sponsor"
        )
        == frozenset()
    )
    assert agent_effective_scopes(
        ["catalog:write"], "editor", token_id="token", sponsor_id="sponsor"
    ) == {"catalog:write"}


def test_agent_profile_access_is_intersection() -> None:
    access = agent_effective_access(
        {"p1": "edit", "p2": "edit", "p3": "view"},
        {"p1": "view", "p2": "edit"},
        sponsor_is_admin=False,
    )
    assert access == {"p1": "view", "p2": "edit"}
    assert agent_effective_access({"p9": "edit"}, {}, sponsor_is_admin=True) == {"p9": "edit"}


def test_actor_constructors_and_checks() -> None:
    admin = Actor.for_user(user_id="u1", username="ada", role="admin")
    assert admin.label == "user:ada" and admin.kind is ActorKind.USER
    assert admin.can_edit_person("anyone")
    viewer = Actor.for_user(user_id="u2", username="vi", role="viewer", person_access={"p": "view"})
    assert viewer.can_view_person("p") and not viewer.can_edit_person("p")
    assert not viewer.can_view_person("other")
    agent = Actor.for_agent(
        token_id="t1",
        name="malcador",
        token_scopes=["catalog:read"],
        sponsor_user_id="u1",
        sponsor_username="ada",
        sponsor_role="admin",
    )
    assert agent.label == "agent:malcador"
    assert agent.sponsor_user_id == "u1"
    assert agent.ref() == {"kind": "agent", "id": "t1", "label": "agent:malcador"}
    system = Actor.system("admin-cli")
    assert system.label == "system:admin-cli" and system.has_scope("admin")


def test_check_scopes_raises_insufficient_scope_with_details() -> None:
    viewer = Actor.for_user(user_id="u", username="vi", role="viewer")
    with pytest.raises(AppError) as exc:
        check_scopes(viewer, ["catalog:write"])
    assert exc.value.status == 403
    assert exc.value.code == "INSUFFICIENT_SCOPE"
    assert exc.value.details["required_scope"] == "catalog:write"
    assert exc.value.details["effective_scopes"] == sorted(viewer.scopes)
