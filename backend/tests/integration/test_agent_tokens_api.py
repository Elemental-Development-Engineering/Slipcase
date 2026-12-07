"""Agent tokens (M1-05; D24, ADR-0011, ADR-0006, security.md §4.4 + §10, api-contract §8.10)."""

from __future__ import annotations

import hashlib
import logging
import re
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from slipcase.db.session import Database
from slipcase.schemas.registry import ROUTES
from slipcase.security.actor import Role
from tests.auth_helpers import (
    LOCAL,
    LOGOUT,
    ME,
    SETTINGS,
    TOKENS,
    all_text,
    audit_rows,
    bearer,
    csrf_headers,
    execute,
    login,
    scalar,
)
from tests.conftest import SeededUser
from tests.factory import count, insert_person, insert_user

TOKEN_RE = re.compile(r"slp_[a-z0-9]{12}_[A-Za-z0-9_-]{43}")


def grant(db: Database, user_id: str, person_id: str, permission: str) -> None:
    execute(
        db,
        "INSERT INTO user_person_access (user_id, person_id, permission, granted_by_actor) "
        "VALUES (:u, :p, :perm, 'user:ada')",
        u=user_id,
        p=person_id,
        perm=permission,
    )


class Household:
    """ada (admin, logged in on the client), ben (editor: edit Ben, view Kid), val (viewer)."""

    def __init__(self, client: TestClient, db: Database, admin: SeededUser) -> None:
        self.client = client
        self.db = db
        self.admin = admin
        self.p_ben = insert_person(db, "Ben")
        self.p_kid = insert_person(db, "Kid")
        self.p_other = insert_person(db, "Other")
        self.ben = insert_user(db, "ben", Role.EDITOR, person_id=self.p_ben)
        grant(db, self.ben, self.p_ben, "edit")
        grant(db, self.ben, self.p_kid, "view")
        self.val = insert_user(db, "val", Role.VIEWER)
        self.dis = insert_user(db, "dis", Role.EDITOR, is_active=False)
        r = login(client, "ada")
        assert r.status_code == 200
        self.csrf: str = r.json()["csrf_token"]

    def create(self, expect: int | None = 201, **overrides: Any) -> Any:
        body: dict[str, Any] = {
            "name": "malcador",
            "description": "Reference Hermes agent",
            "sponsor_user_id": self.ben,
            "scopes": ["catalog:read", "proposals:write"],
            "person_grants": [{"person_id": self.p_ben, "permission": "view"}],
            "default_person_id": self.p_ben,
            "expires_at": None,
        }
        body.update(overrides)
        params = overrides.pop("_params", None)
        body.pop("_params", None)
        r = self.client.post(TOKENS, json=body, headers=csrf_headers(self.csrf), params=params)
        if expect is not None:
            assert r.status_code == expect, r.text
        return r

    def post(self, path: str, **kw: Any) -> Any:
        headers = csrf_headers(self.csrf, **kw.pop("headers", {}))
        return self.client.post(path, headers=headers, **kw)


@pytest.fixture
def house(client: TestClient, db: Database, admin: SeededUser) -> Household:
    return Household(client, db, admin)


@pytest.fixture
def anon(app: FastAPI) -> Any:
    """A second client without the admin's cookie (agents never hold cookies)."""
    with TestClient(app, base_url=LOCAL) as c:
        yield c


def _error(r: Any) -> dict[str, Any]:
    err: dict[str, Any] = r.json()["error"]
    return err


# --------------------------------------------------------------------------- issue


def test_create_shape_and_the_secret_is_shown_once(house: Household, db: Database) -> None:
    r = house.create()
    body = r.json()
    token = body["token"]
    assert TOKEN_RE.fullmatch(token) and len(token) == 60
    view = body["agent_token"]
    assert r.headers["Location"] == f"/api/v1/agent-tokens/{view['id']}"
    assert body["warnings"] == []
    assert view == {
        "id": view["id"],
        "name": "malcador",
        "description": "Reference Hermes agent",
        "public_id": token[4:16],
        "status": "ACTIVE",
        "sponsor": {"id": house.ben, "username": "ben", "is_active": True},
        "scopes": ["catalog:read", "proposals:write"],
        "effective_scopes": ["catalog:read", "proposals:write"],
        "person_grants": [{"person_id": house.p_ben, "display_name": "Ben", "permission": "view"}],
        "default_person_id": house.p_ben,
        "expires_at": None,
        "last_used_at": None,
        "created_at": view["created_at"],
        "created_by": "user:ada",
        "revoked_at": None,
    }
    secret = token[17:]
    assert (
        scalar(db, "SELECT secret_sha256 FROM agent_tokens")
        == hashlib.sha256(secret.encode()).hexdigest()
    )
    tables = ["agent_tokens", "agent_token_person_access", "audit_events", "idempotency_records"]
    assert secret not in all_text(db, tables)
    listed = house.client.get(TOKENS)
    detail = house.client.get(f"{TOKENS}/{view['id']}")
    for response in (listed, detail):
        assert response.status_code == 200
        assert secret not in response.text and token not in response.text
    assert "token" not in detail.json()
    assert detail.json() == view
    created = audit_rows(db, "agent_token.created")
    assert len(created) == 1 and created[0]["actor_label"] == "user:ada"
    assert created[0]["after"]["scopes"] == ["catalog:read", "proposals:write"]
    assert "secret_sha256" not in created[0]["after"]


def test_create_refuses_idempotency_key(house: Household, db: Database) -> None:
    r = house.client.post(
        TOKENS,
        json={"name": "x", "sponsor_user_id": house.ben, "scopes": ["catalog:read"]},
        headers=csrf_headers(house.csrf, **{"Idempotency-Key": "k-1"}),
    )
    assert r.status_code == 422
    assert _error(r)["details"]["errors"][0]["code"] == "idempotency_not_supported"
    assert count(db, "agent_tokens") == 0


def test_dry_run_returns_null_token_and_commits_nothing(house: Household, db: Database) -> None:
    r = house.create(expect=200, _params={"dry_run": "true"})
    body = r.json()
    assert body["token"] is None and body["dry_run"] is True and body["requires_review"] is False
    assert body["agent_token"]["name"] == "malcador"
    assert count(db, "agent_tokens") == 0 and count(db, "audit_events") == 0
    assert "location" not in r.headers


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"name": "Bad Name"}, "invalid_name"),
        ({"name": "x" * 41}, "invalid_name"),
        ({"scopes": ["catalog:nuke"]}, "unknown_scope"),
        ({"scopes": ["admin"]}, "scope_not_grantable"),
        ({"scopes": ["catalog:read", "proposals:approve"]}, "scope_not_grantable"),
        ({"scopes": []}, "scopes_required"),
        ({"sponsor_user_id": "VAL", "scopes": ["catalog:write"]}, "scope_exceeds_sponsor"),
        ({"sponsor_user_id": "VAL", "scopes": ["images:write"]}, "scope_exceeds_sponsor"),
        (
            {
                "person_grants": [{"person_id": "OTHER", "permission": "view"}],
                "default_person_id": None,
            },
            "grant_exceeds_sponsor",
        ),
        (
            {
                "person_grants": [{"person_id": "KID", "permission": "edit"}],
                "default_person_id": None,
            },
            "grant_exceeds_sponsor",
        ),
        (
            {
                "person_grants": [{"person_id": "nope", "permission": "view"}],
                "default_person_id": None,
            },
            "person_not_found",
        ),
        (
            {
                "person_grants": [
                    {"person_id": "BEN", "permission": "view"},
                    {"person_id": "BEN", "permission": "edit"},
                ]
            },
            "duplicate_grant",
        ),
        ({"default_person_id": "KID"}, "default_person_not_granted"),
        ({"person_grants": [], "default_person_id": "BEN"}, "default_person_not_granted"),
        ({"sponsor_user_id": "DIS", "scopes": ["catalog:read"]}, "sponsor_inactive"),
        ({"sponsor_user_id": "missing"}, "sponsor_not_found"),
        ({"expires_at": "2020-01-01T00:00:00Z"}, "expires_at_in_past"),
    ],
)
def test_issue_time_validation(
    house: Household, db: Database, overrides: dict[str, Any], code: str
) -> None:
    ids = {"VAL": house.val, "DIS": house.dis, "BEN": house.p_ben, "KID": house.p_kid}
    ids["OTHER"] = house.p_other

    def sub(value: Any) -> Any:
        if isinstance(value, str):
            return ids.get(value, value)
        if isinstance(value, list):
            return [sub(v) for v in value]
        if isinstance(value, dict):
            return {k: sub(v) for k, v in value.items()}
        return value

    r = house.create(expect=422, **{k: sub(v) for k, v in overrides.items()})
    assert code in [e["code"] for e in _error(r)["details"]["errors"]]
    assert count(db, "agent_tokens") == 0


def test_naive_expiry_is_rejected(house: Household) -> None:
    house.create(expect=422, expires_at="2030-01-01T00:00:00")


def test_admin_sponsor_may_grant_any_profile_but_never_admin(house: Household) -> None:
    r = house.create(
        name="butler",
        sponsor_user_id=house.admin.id,
        scopes=["catalog:read", "catalog:write", "activity:write", "images:write"],
        person_grants=[{"person_id": house.p_other, "permission": "edit"}],
        default_person_id=house.p_other,
    )
    assert "admin" not in r.json()["agent_token"]["effective_scopes"]
    house.create(expect=422, name="root", sponsor_user_id=house.admin.id, scopes=["admin"])


def test_names_are_unique_among_active_tokens(house: Household) -> None:
    first = house.create().json()["agent_token"]
    r = house.create(expect=422)
    assert _error(r)["details"]["errors"][0]["code"] == "name_taken"
    assert house.post(f"{TOKENS}/{first['id']}/revoke").status_code == 200
    house.create()  # the name is free again


def test_only_admins_manage_tokens(house: Household, app: FastAPI, anon: TestClient) -> None:
    token = house.create(scopes=["catalog:read", "catalog:write"]).json()["token"]
    with TestClient(app, base_url=LOCAL) as ben:
        csrf = login(ben, "ben").json()["csrf_token"]
        r = ben.post(
            TOKENS,
            json={"name": "x", "sponsor_user_id": house.ben, "scopes": ["catalog:read"]},
            headers=csrf_headers(csrf),
        )
        assert r.status_code == 403 and _error(r)["code"] == "INSUFFICIENT_SCOPE"
        assert ben.get(TOKENS).status_code == 403
    r = anon.get(TOKENS, headers=bearer(token))
    assert r.status_code == 403 and _error(r)["details"]["required_scope"] == "admin"


# --------------------------------------------------------------------------- use


def test_bearer_me_shape_and_effective_permissions(house: Household, anon: TestClient) -> None:
    created = house.create(
        scopes=["catalog:read", "catalog:write", "proposals:write"],
        person_grants=[
            {"person_id": house.p_ben, "permission": "edit"},
            {"person_id": house.p_kid, "permission": "view"},
        ],
    ).json()
    r = anon.get(ME, headers=bearer(created["token"]))
    assert r.status_code == 200
    assert r.json() == {
        "actor": {"kind": "agent", "id": created["agent_token"]["id"], "label": "agent:malcador"},
        "agent": {
            "name": "malcador",
            "sponsor": {"id": house.ben, "username": "ben"},
            "expires_at": None,
            "default_person_id": house.p_ben,
        },
        "effective_scopes": ["catalog:read", "catalog:write", "proposals:write"],
        "profiles": [
            {"person_id": house.p_ben, "display_name": "Ben", "permission": "edit"},
            {"person_id": house.p_kid, "display_name": "Kid", "permission": "view"},
        ],
    }


def test_read_token_gets_insufficient_scope_on_every_mutating_route(
    house: Household, app: FastAPI, anon: TestClient
) -> None:
    token = house.create(scopes=["catalog:read"], person_grants=[], default_person_id=None).json()[
        "token"
    ]
    skip = {"/api/v1/setup", "/api/v1/auth/login", "/api/v1/auth/logout"}
    # POST reads (intake resolve, §9.1-§9.2) need only catalog:read, which this token has.
    skip |= {r.path for r in ROUTES if r.method == "POST" and r.scope == "catalog:read"}
    checked = 0
    for path, item in app.openapi()["paths"].items():
        for method in item:
            if method.upper() not in {"POST", "PUT", "PATCH", "DELETE"} or path in skip:
                continue
            url = re.sub(r"\{[^}/]+\}", "00000000-0000-4000-8000-000000000000", path)
            r = anon.request(method.upper(), url, json={}, headers=bearer(token))
            assert r.status_code == 403, f"{method} {path}: {r.status_code}"
            assert _error(r)["code"] == "INSUFFICIENT_SCOPE"
            checked += 1
    assert checked >= 3


def test_bearer_ignores_cookies_and_is_csrf_exempt(house: Household, db: Database) -> None:
    token = house.create().json()["token"]
    c = house.client  # still holds ada's session cookie
    me = c.get(ME, headers=bearer(token)).json()
    assert me["actor"]["label"] == "agent:malcador"
    r = c.patch(SETTINGS, json={"timezone": "UTC"}, headers=bearer(token))
    assert r.status_code == 403 and _error(r)["code"] == "INSUFFICIENT_SCOPE"  # not CSRF_FAILED
    logout = c.post(LOGOUT, headers=bearer(token))
    assert logout.status_code == 403  # logout requires a browser session
    assert "set-cookie" not in logout.headers
    assert count(db, "user_sessions") == 1  # the cookie's session was not touched
    assert c.get(ME).json()["actor"]["label"] == "user:ada"


def test_revoked_token_fails_on_the_next_request(
    house: Household, anon: TestClient, db: Database
) -> None:
    created = house.create().json()
    token, token_id = created["token"], created["agent_token"]["id"]
    assert anon.get(ME, headers=bearer(token)).status_code == 200
    r = house.post(f"{TOKENS}/{token_id}/revoke", json={"reason": "rotated out"})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "REVOKED" and body["revoked_at"] and body["effective_scopes"] == []
    assert body["warnings"] == []
    r = anon.get(ME, headers=bearer(token))
    assert r.status_code == 401 and _error(r)["details"] == {"reason": "revoked"}
    assert r.headers["WWW-Authenticate"] == "Bearer"
    again = house.post(f"{TOKENS}/{token_id}/revoke")
    assert again.status_code == 200
    assert {**again.json(), "warnings": []} == body
    revoked = audit_rows(db, "agent_token.revoked")
    assert len(revoked) == 1 and revoked[0]["after"] == {
        "status": "REVOKED",
        "reason": "rotated out",
    }


def test_revoke_dry_run_unknown_and_idempotency_key(house: Household, db: Database) -> None:
    token_id = house.create().json()["agent_token"]["id"]
    r = house.post(f"{TOKENS}/{token_id}/revoke", params={"dry_run": "true"})
    assert r.status_code == 200 and r.json()["dry_run"] is True and r.json()["status"] == "REVOKED"
    assert scalar(db, "SELECT revoked_at FROM agent_tokens") is None
    r = house.post(f"{TOKENS}/00000000-0000-4000-8000-000000000000/revoke")
    assert r.status_code == 404 and _error(r)["code"] == "NOT_FOUND"
    first = house.post(f"{TOKENS}/{token_id}/revoke", headers={"Idempotency-Key": "rev-1"})
    replay = house.post(f"{TOKENS}/{token_id}/revoke", headers={"Idempotency-Key": "rev-1"})
    assert first.status_code == replay.status_code == 200
    assert replay.headers.get("Idempotent-Replayed") == "true"
    r = house.post(f"{TOKENS}/{token_id}/revoke", params={"dryrun": "true"})
    assert r.status_code == 422


def test_expired_token(house: Household, anon: TestClient, db: Database) -> None:
    token = house.create(expires_at="2099-01-01T00:00:00Z").json()["token"]
    assert anon.get(ME, headers=bearer(token)).json()["agent"]["expires_at"].startswith("2099")
    execute(db, "UPDATE agent_tokens SET expires_at = '2020-01-01T00:00:00.000Z'")
    r = anon.get(ME, headers=bearer(token))
    assert r.status_code == 401 and _error(r)["details"]["reason"] == "expired"
    assert house.client.get(TOKENS, params={"status": "EXPIRED"}).json()["total"] == 1


def test_disabling_the_sponsor_disables_the_token(
    house: Household, anon: TestClient, db: Database
) -> None:
    created = house.create().json()
    token = created["token"]
    execute(db, "UPDATE users SET is_active = 0 WHERE id = :u", u=house.ben)
    r = anon.get(ME, headers=bearer(token))
    assert r.status_code == 401 and _error(r)["details"] == {"reason": "sponsor_disabled"}
    view = house.client.get(f"{TOKENS}/{created['agent_token']['id']}").json()
    assert view["status"] == "SPONSOR_DISABLED" and view["effective_scopes"] == []
    assert view["sponsor"]["is_active"] is False
    execute(db, "UPDATE users SET is_active = 1 WHERE id = :u", u=house.ben)
    assert anon.get(ME, headers=bearer(token)).status_code == 200


def test_sponsor_downgrade_narrows_the_token_immediately(
    house: Household, anon: TestClient, db: Database
) -> None:
    token = house.create(
        scopes=["catalog:read", "catalog:write"],
        person_grants=[
            {"person_id": house.p_ben, "permission": "edit"},
            {"person_id": house.p_kid, "permission": "view"},
        ],
    ).json()["token"]
    execute(db, "UPDATE users SET role = 'viewer' WHERE id = :u", u=house.ben)
    execute(
        db,
        "UPDATE user_person_access SET permission = 'view' WHERE user_id = :u AND person_id = :p",
        u=house.ben,
        p=house.p_ben,
    )
    execute(
        db,
        "DELETE FROM user_person_access WHERE user_id = :u AND person_id = :p",
        u=house.ben,
        p=house.p_kid,
    )
    me = anon.get(ME, headers=bearer(token)).json()
    assert me["effective_scopes"] == ["catalog:read"]
    assert me["profiles"] == [
        {"person_id": house.p_ben, "display_name": "Ben", "permission": "view"}
    ]
    execute(db, "DELETE FROM user_person_access WHERE user_id = :u", u=house.ben)
    me = anon.get(ME, headers=bearer(token)).json()
    assert me["profiles"] == [] and me["agent"]["default_person_id"] is None


@pytest.mark.parametrize(
    "value",
    ["garbage", "slp_", "slp_unknownpubid_" + "a" * 43, "Bearer"],
    ids=["garbage", "prefix", "unknown-public-id", "scheme-word"],
)
def test_garbage_tokens(anon: TestClient, value: str) -> None:
    r = anon.get(ME, headers={"Authorization": f"Bearer {value}"})
    assert r.status_code == 401 and _error(r)["details"] == {"reason": "invalid"}
    assert r.headers["WWW-Authenticate"] == "Bearer"


def test_right_public_id_wrong_secret(house: Household, anon: TestClient) -> None:
    token = house.create().json()["token"]
    forged = token[:17] + ("A" if token[17] != "A" else "B") + token[18:]
    r = anon.get(ME, headers=bearer(forged))
    assert r.status_code == 401 and _error(r)["details"]["reason"] == "invalid"


def test_non_bearer_authorization_is_ignored(anon: TestClient) -> None:
    r = anon.get(ME, headers={"Authorization": "Basic YWRhOnNlY3JldA=="})
    assert r.status_code == 401 and _error(r)["details"]["reason"] == "missing"


def test_invalid_bearer_throttle(house: Household, app: FastAPI) -> None:
    token = house.create().json()["token"]
    with TestClient(app, base_url=LOCAL, client=("192.0.2.66", 1)) as c:
        for _ in range(30):
            assert c.get(ME, headers=bearer("slp_unknownpubid_" + "a" * 43)).status_code == 401
        r = c.get(ME, headers=bearer(token))
        assert r.status_code == 429 and int(r.headers["Retry-After"]) > 0
    with TestClient(app, base_url=LOCAL, client=("192.0.2.67", 1)) as other:
        assert other.get(ME, headers=bearer(token)).status_code == 200


def test_last_used_at_is_written_at_most_once_a_minute(
    house: Household, anon: TestClient, db: Database
) -> None:
    token = house.create().json()["token"]
    anon.get(ME, headers=bearer(token))
    first = scalar(db, "SELECT last_used_at FROM agent_tokens")
    assert first is not None
    anon.get(ME, headers=bearer(token))
    assert scalar(db, "SELECT last_used_at FROM agent_tokens") == first
    execute(db, "UPDATE agent_tokens SET last_used_at = '2026-01-01T00:00:00.000Z'")
    anon.get(ME, headers=bearer(token))
    assert scalar(db, "SELECT last_used_at FROM agent_tokens") > "2026-01-02"


def test_plain_http_bearer_use_is_warned_once_per_day(
    house: Household, app: FastAPI, caplog: pytest.LogCaptureFixture
) -> None:
    token = house.create().json()["token"]
    caplog.set_level(logging.WARNING, logger="slipcase.auth")

    def warnings() -> int:
        return sum(
            1
            for r in caplog.records
            if getattr(r, "event", None) == "auth.bearer_insecure_transport"
        )

    with TestClient(app, base_url=LOCAL, client=("127.0.0.1", 1)) as loopback:
        assert loopback.get(ME, headers=bearer(token)).status_code == 200
    assert warnings() == 0
    with TestClient(app, base_url=LOCAL, client=("192.0.2.9", 1)) as lan:
        assert lan.get(ME, headers=bearer(token)).status_code == 200  # warned, not rejected
        assert lan.get(ME, headers=bearer(token)).status_code == 200
    assert warnings() == 1
    with TestClient(app, base_url="https://localhost", client=("192.0.2.9", 1)) as tls:
        assert tls.get(ME, headers=bearer(token)).status_code == 200
    assert warnings() == 1


# --------------------------------------------------------------------------- listing


def test_list_filters_pagination_and_detail(house: Household, db: Database) -> None:
    ids = [house.create(name=f"bot{i}").json()["agent_token"]["id"] for i in range(3)]
    house.post(f"{TOKENS}/{ids[0]}/revoke")
    page = house.client.get(TOKENS, params={"limit": 2}).json()
    assert page["total"] == 3 and page["limit"] == 2 and page["offset"] == 0
    assert len(page["items"]) == 2
    everything = house.client.get(TOKENS).json()["items"]
    stamps = [(t["created_at"], t["id"]) for t in everything]
    by_id = sorted(stamps, key=lambda s: s[1])
    assert stamps == sorted(by_id, key=lambda s: s[0], reverse=True)  # -created_at, then id
    revoked = house.client.get(TOKENS, params={"status": "REVOKED"}).json()
    assert [t["id"] for t in revoked["items"]] == [ids[0]]
    assert house.client.get(TOKENS, params={"status": "ACTIVE"}).json()["total"] == 2
    assert house.client.get(TOKENS, params={"status": "BOGUS"}).status_code == 422
    assert house.client.get(TOKENS, params={"limit": 201}).status_code == 422
    r = house.client.get(f"{TOKENS}/00000000-0000-4000-8000-000000000000")
    assert r.status_code == 404


def test_fixture_tokens_report_their_status(client: TestClient, catalog_db: Database) -> None:
    assert login(client, "admin_demo").status_code == 200
    items = client.get(TOKENS).json()["items"]
    status = {t["public_id"]: t["status"] for t in items}
    assert status["demoactive01"] == "ACTIVE"
    assert status["demoorphan01"] == "SPONSOR_DISABLED"
    assert status["demoexpired1"] == "EXPIRED"
    active = next(t for t in items if t["public_id"] == "demoactive01")
    # editor_demo has can_review, but proposals:approve is never effective on a token
    assert active["effective_scopes"] == ["catalog:read", "proposals:write"]


def test_restored_token_requires_rotation_for_all_actors(house: Household, db: Database) -> None:
    from slipcase.db.models import Proposal
    from slipcase.domain.clock import utc_now_iso
    from slipcase.jobs.actors import InactiveActor, resolve_job_actor
    from slipcase.services.proposals.service import submitter_inactive_reason

    issued = house.create().json()
    token_id = issued["agent_token"]["id"]
    execute(db, "UPDATE agent_tokens SET secret_sha256 = 'redacted-by-backup'")
    items = house.client.get(TOKENS, params={"status": "NEEDS_ROTATION"}).json()["items"]
    assert [(item["id"], item["effective_scopes"]) for item in items] == [(token_id, [])]
    assert house.client.get(TOKENS, params={"status": "ACTIVE"}).json()["total"] == 0
    assert house.client.get(ME, headers=bearer(issued["token"])).status_code == 401
    with db.read() as session:
        with pytest.raises(InactiveActor) as inactive:
            resolve_job_actor(session, "agent", token_id)
        assert inactive.value.reason == "needs_rotation"
        proposal = Proposal(submitter_actor_kind="agent", submitter_actor_id=token_id)
        assert submitter_inactive_reason(session, proposal, utc_now_iso()) == "needs_rotation"
    rotated = house.post(f"{TOKENS}/{token_id}/rotate").json()
    assert rotated["agent_token"]["status"] == "ACTIVE"
    assert house.client.get(ME, headers=bearer(rotated["token"])).status_code == 200
