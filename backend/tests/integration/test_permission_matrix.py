"""The permission negative suite (M8 gate; M8-05; security.md §3, §4.4, §10 M8).

Every REST route the app serves and every MCP tool it lists is called with credentials that must
fail, and each call must get exactly the documented ``401``/``403`` and change nothing:

* ``no_token``: no credential at all → ``401 UNAUTHENTICATED`` (``missing``);
* ``revoked``, ``expired``, ``sponsor_disabled``: a token that would otherwise hold every
  grantable scope and every profile → ``401 UNAUTHENTICATED`` with that reason;
* ``missing_scope``: a token holding every grantable scope except the one the route needs →
  ``403 INSUFFICIENT_SCOPE`` naming it;
* ``agent_human_only``: a fully scoped token on a route only a person may use (admin, settings,
  token management, ``proposals:approve``, AI analyses, the session-only password change) →
  ``403``;
* ``unrelated_agent``: a token that is neither the resource's initiator nor an admin on a route
  scoped to them (a job, an AI analysis, a proposal) → ``403``/``404`` as documented;
* ``other_person``: a token granted one person (Avery) asking for another's (Blake's) activity →
  ``403 PROFILE_FORBIDDEN`` for lists and writes, ``404`` for a single session (§3).

Human sessions with valid CSRF credentials are also probed: a viewer cannot perform catalog,
image, proposal, AI or admin mutations, and a non-reviewing editor cannot decide proposals or
access any admin route.

"No side effects" is checked for every case: a fingerprint of every table (token
``last_used_at`` aside, which a successful authentication may touch) and of every file under
``$DATA_DIR`` (the SQLite files aside) is identical before and after.

The route list is **generated from the app's route registry** (``fastapi.routing``), and the MCP
tool list from the server's ``tools/list``. A route or tool with no entry in :data:`ROUTES` or
:data:`TOOLS` generates a failing case, so a new route cannot ship without a decision here. The
matrix is also checked against the contract index (:data:`slipcase.schemas.registry.ROUTES`).

CLI parity: the same refusals through ``slipcasectl`` (exit ``3``, the REST error code) for one
command per scope family.
"""

from __future__ import annotations

import hashlib
import json
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import httpx
import pytest
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts
from fastapi.testclient import TestClient
from sqlalchemy import text
from starlette.routing import Mount, WebSocketRoute

from slipcase.config import ENV_NAMES
from slipcase.db.session import Database
from slipcase.domain.clock import format_timestamp, new_id, utc_now, utc_now_iso
from slipcase.jobs import queue
from slipcase.jobs.model import JobType
from slipcase.main import create_app
from slipcase.mcp import TOOL_NAMES, TOOL_SCOPES
from slipcase.providers import http as provider_http
from slipcase.schemas.registry import ROUTES as CONTRACT_ROUTES
from slipcase.security.actor import (
    ALL_SCOPES,
    NOT_GRANTABLE_SCOPES,
    Actor,
    Role,
    StaticActorResolver,
)
from slipcase.security.throttle import SlidingWindowLimiter
from slipcase.security.tokens import generate_token
from slipcase.services.app_settings import store_setting
from tests.auth_helpers import csrf_headers, login
from tests.factory import create_test_database, insert_user, load_catalog_fixture, make_settings
from tests.image_fixtures import png

CLI_DIR = Path(__file__).resolve().parents[3] / "clients" / "slipcasectl"
if CLI_DIR.is_dir() and str(CLI_DIR) not in sys.path:
    sys.path.insert(0, str(CLI_DIR))

LOCAL = "http://localhost:8080"
API = "/api/v1"
ADMIN = "54b5f983-9109-46f6-81d0-7399b176743a"  # admin_demo (sponsor of the probe tokens)
DISABLED = "57ca0e46-cbe9-4a93-82f1-5e4b638ef0a5"  # viewer_disabled
AVERY = "bfd112fa-1663-41d2-b6b2-59b7ff3cad03"
BLAKE = "d5dc1093-c940-4faf-81b5-8c8dd7fc1aeb"
AVERY_SESSION = "70dc79a0-4152-47e5-8f4b-d4a08ec8536f"
BLAKE_SESSION = "b679eb48-3ec3-4fc1-be79-1624bf0c1dfa"
WORK = "5219cb79-63bf-4387-b55b-91ef576a8e14"
NIGHT_FREIGHT = "a192e6cd-127a-48b6-8b58-7bb043631fcd"  # a BOOK
GLASS_HARBOR = "b60a236f-0ff6-4553-9625-5da8de2ae969"  # a FILM
RELEASE = "c42f58f4-2497-4b2c-9a44-9f547018da2b"
PAPERBACK = "10ca850d-3581-4a2c-8a3a-2c1526195e01"
HOLDING = "b7b188db-5d80-4c13-bafc-11e23b45dde6"
IDENTIFIER = "28e11de8-04d1-4269-b81a-ab8ee34253ac"
LOCATION = "c581bfe3-4472-45ee-b5ff-c2e07238bbef"
PROVIDER = "b5d2dee5-6da6-4a30-af8b-625d4076de0b"
EDITOR_USER = "8c37bddd-3ab0-4816-a725-754c7045fb04"
MALCADOR = "02c21244-15e3-4d77-a1fa-ea3205591fec"
MISSING = "00000000-0000-4000-8000-000000000000"  # no such resource
GRANTABLE: tuple[str, ...] = tuple(sorted(ALL_SCOPES - NOT_GRANTABLE_SCOPES))
UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}

# --------------------------------------------------------------------------- the matrix

Kind = Literal["anonymous", "any", "scope", "relation"]


@dataclass(frozen=True)
class Rule:
    """What a route needs, as documented in api-contract §7 and security.md §3."""

    kind: Kind
    #: The effective capability needed before any resource-specific check.
    scope: str | None = None
    #: Agents are refused even with every grantable scope; the code they get.
    human_only: str | None = None
    #: The registry's ``scope`` string, when it is not :attr:`scope` itself.
    contract_scope: str | None = None
    #: Profile-bound: also probed with a token granted another person (``other_person``).
    person: bool = False


def anonymous() -> Rule:
    return Rule("anonymous")


def needs(scope: str, *, person: bool = False, contract: str | None = None) -> Rule:
    return Rule("scope", scope=scope, person=person, contract_scope=contract)


def human_only(
    scope: str, *, code: str = "INSUFFICIENT_SCOPE", contract: str | None = None
) -> Rule:
    return Rule("scope", scope=scope, human_only=code, contract_scope=contract)


def relation(contract: str, *, scope: str | None = None) -> Rule:
    """The resource's own initiator/submitter, or an admin (or a reviewer for proposals)."""
    return Rule("relation", scope=scope, contract_scope=contract)


READ = needs("catalog:read")
WRITE = needs("catalog:write")
ADMIN_ONLY = human_only("admin")

#: Every served route → its rule. Path ids are filled from :data:`PATH_VALUES`.
ROUTES: dict[tuple[str, str], Rule] = {
    # runtime, setup and login are anonymous by design (security.md §2)
    ("GET", "/healthz"): anonymous(),
    ("HEAD", "/healthz"): anonymous(),
    ("GET", "/readyz"): anonymous(),
    ("HEAD", "/readyz"): anonymous(),
    ("GET", f"{API}/version"): anonymous(),
    ("GET", f"{API}/setup"): anonymous(),
    ("POST", f"{API}/setup"): anonymous(),
    ("POST", f"{API}/auth/login"): anonymous(),
    ("GET", "/{path:path}"): anonymous(),  # SPA shell and assets; data loads through the API
    ("HEAD", "/{path:path}"): anonymous(),
    ("POST", f"{API}/auth/logout"): human_only("session", code="CSRF_FAILED", contract="session"),
    ("GET", f"{API}/auth/me"): Rule("any"),
    ("GET", "/openapi.json"): Rule("any"),
    ("GET", f"{API}/agent-guide"): Rule("any"),
    ("POST", f"{API}/auth/password"): human_only(
        "session", code="INSUFFICIENT_SCOPE", contract="session"
    ),
    # settings and token administration: people only (admin is never grantable)
    ("GET", f"{API}/settings"): ADMIN_ONLY,
    ("PATCH", f"{API}/settings"): ADMIN_ONLY,
    ("PUT", f"{API}/settings/providers/{{name}}/credential"): ADMIN_ONLY,
    ("DELETE", f"{API}/settings/providers/{{name}}/credential"): ADMIN_ONLY,
    ("POST", f"{API}/agent-tokens"): ADMIN_ONLY,
    ("GET", f"{API}/agent-tokens"): ADMIN_ONLY,
    ("GET", f"{API}/agent-tokens/{{id}}"): ADMIN_ONLY,
    ("PATCH", f"{API}/agent-tokens/{{id}}"): ADMIN_ONLY,
    ("POST", f"{API}/agent-tokens/{{id}}/revoke"): ADMIN_ONLY,
    ("POST", f"{API}/agent-tokens/{{id}}/rotate"): ADMIN_ONLY,
    ("GET", f"{API}/agent-tokens/{{id}}/snippets"): ADMIN_ONLY,
    ("GET", f"{API}/agent-tokens/{{id}}/audit-events"): ADMIN_ONLY,
    # catalog
    ("POST", f"{API}/catalog-entries"): WRITE,
    ("GET", f"{API}/works"): READ,
    ("POST", f"{API}/works"): WRITE,
    ("GET", f"{API}/works/{{id}}"): READ,
    ("PATCH", f"{API}/works/{{id}}"): WRITE,
    ("GET", f"{API}/works/{{id}}/releases"): READ,
    ("POST", f"{API}/works/{{id}}/identifiers"): WRITE,
    ("POST", f"{API}/works/{{id}}/enrich"): WRITE,
    ("POST", f"{API}/releases"): WRITE,
    ("GET", f"{API}/releases/{{id}}"): READ,
    ("PATCH", f"{API}/releases/{{id}}"): WRITE,
    ("GET", f"{API}/releases/{{id}}/holdings"): READ,
    ("POST", f"{API}/releases/{{id}}/identifiers"): WRITE,
    ("POST", f"{API}/holdings"): WRITE,
    ("GET", f"{API}/holdings/{{id}}"): READ,
    ("PATCH", f"{API}/holdings/{{id}}"): WRITE,
    ("GET", f"{API}/identifiers/lookup"): READ,
    ("DELETE", f"{API}/identifiers/{{id}}"): WRITE,
    ("GET", f"{API}/search"): READ,
    ("GET", f"{API}/reference-data"): READ,
    ("GET", f"{API}/media-formats"): READ,
    ("POST", f"{API}/media-formats"): WRITE,
    ("GET", f"{API}/media-formats/{{code}}"): READ,
    ("PATCH", f"{API}/media-formats/{{code}}"): WRITE,
    ("GET", f"{API}/locations"): READ,
    ("POST", f"{API}/locations"): WRITE,
    ("GET", f"{API}/locations/{{id}}"): READ,
    ("PATCH", f"{API}/locations/{{id}}"): WRITE,
    ("GET", f"{API}/digital-providers"): READ,
    ("POST", f"{API}/digital-providers"): WRITE,
    ("GET", f"{API}/digital-providers/{{id}}"): READ,
    ("PATCH", f"{API}/digital-providers/{{id}}"): WRITE,
    ("GET", f"{API}/series-groups"): READ,
    # scan intake (resolve is a POST read)
    ("POST", f"{API}/intake/resolve"): READ,
    ("POST", f"{API}/intake/resolve-batch"): READ,
    ("POST", f"{API}/intake/commit"): WRITE,
    # metadata, jobs, images
    ("GET", f"{API}/metadata/candidates"): READ,
    ("GET", f"{API}/metadata/candidates/{{id}}"): READ,
    ("POST", f"{API}/metadata/search"): READ,
    ("POST", f"{API}/metadata/candidates/{{id}}/accept"): WRITE,
    ("POST", f"{API}/metadata/candidates/{{id}}/decline"): WRITE,
    ("GET", f"{API}/jobs"): ADMIN_ONLY,
    ("GET", f"{API}/jobs/{{id}}"): relation("initiator_or_admin"),
    ("POST", f"{API}/images"): needs("images:write"),
    ("GET", f"{API}/images/{{id}}"): READ,
    ("GET", f"{API}/images/{{id}}/variant/{{size}}"): READ,
    ("PATCH", f"{API}/images/{{id}}"): needs("images:write"),
    ("DELETE", f"{API}/images/{{id}}"): needs("images:write"),
    # backups and export (api-contract §15): people only, admin
    ("GET", f"{API}/export"): ADMIN_ONLY,
    ("GET", f"{API}/admin/backups"): ADMIN_ONLY,
    ("POST", f"{API}/admin/backups"): ADMIN_ONLY,
    # people, users, activity
    ("GET", f"{API}/people"): READ,
    ("POST", f"{API}/people"): ADMIN_ONLY,
    ("PATCH", f"{API}/people/{{id}}"): ADMIN_ONLY,
    ("GET", f"{API}/people/{{id}}/activity"): needs("activity:read", person=True),
    ("GET", f"{API}/activity-sessions"): needs("activity:read", person=True),
    ("POST", f"{API}/activity-sessions"): needs("activity:write", person=True),
    ("GET", f"{API}/activity-sessions/{{id}}"): needs("activity:read", person=True),
    ("PATCH", f"{API}/activity-sessions/{{id}}"): needs("activity:write", person=True),
    ("GET", f"{API}/users"): ADMIN_ONLY,
    ("POST", f"{API}/users"): ADMIN_ONLY,
    ("GET", f"{API}/users/{{id}}"): ADMIN_ONLY,
    ("PATCH", f"{API}/users/{{id}}"): ADMIN_ONLY,
    ("PUT", f"{API}/users/{{id}}/person-access"): ADMIN_ONLY,
    # proposals and the change feed
    ("POST", f"{API}/proposals"): needs("proposals:write"),
    ("GET", f"{API}/proposals"): needs(
        "proposals:write", contract="proposals_write_own_or_approve"
    ),
    ("GET", f"{API}/proposals/{{id}}"): relation("submitter_or_approve"),
    ("POST", f"{API}/proposals/{{id}}/approve"): human_only("proposals:approve"),
    ("POST", f"{API}/proposals/{{id}}/reject"): human_only("proposals:approve"),
    ("POST", f"{API}/proposals/{{id}}/withdraw"): relation("submitter", scope="proposals:write"),
    ("GET", f"{API}/changes"): READ,
    # AI-assisted intake (M7): starting an analysis is a person's choice
    ("GET", f"{API}/ai/status"): READ,
    ("POST", f"{API}/ai/analyses"): human_only(
        "catalog:write", code="HUMAN_REQUIRED", contract="catalog:write+person"
    ),
    ("GET", f"{API}/ai/analyses/{{id}}"): relation("initiator_or_admin"),
}

#: What an unrelated agent gets on a ``relation`` route: (probe token, status, code). An
#: ``IMAGE_VARIANTS`` job is readable with ``catalog:read`` while its image exists (a deliberate
#: relaxation, api-contract §11.5), so the job probe uses a token without catalog scopes.
RELATION_REFUSAL: dict[tuple[str, str], tuple[str, int, str]] = {
    ("GET", f"{API}/jobs/{{id}}"): ("no_catalog", 404, "NOT_FOUND"),
    ("GET", f"{API}/ai/analyses/{{id}}"): ("full", 404, "NOT_FOUND"),
    ("GET", f"{API}/proposals/{{id}}"): ("full", 404, "NOT_FOUND"),
    ("POST", f"{API}/proposals/{{id}}/withdraw"): ("full", 404, "NOT_FOUND"),
}

#: ``other_person`` probes: Blake's activity asked for by a token granted only Avery.
OTHER_PERSON: dict[tuple[str, str], dict[str, Any]] = {
    ("GET", f"{API}/people/{{id}}/activity"): {
        "url": f"{API}/people/{BLAKE}/activity",
        "expect": (403, "PROFILE_FORBIDDEN"),
    },
    ("GET", f"{API}/activity-sessions"): {
        "url": f"{API}/activity-sessions",
        "params": {"person_id": BLAKE},
        "expect": (403, "PROFILE_FORBIDDEN"),
    },
    ("POST", f"{API}/activity-sessions"): {
        "url": f"{API}/activity-sessions",
        "json": {"person_id": BLAKE, "work_id": NIGHT_FREIGHT, "state": "COMPLETED"},
        "expect": (403, "PROFILE_FORBIDDEN"),
    },
    ("GET", f"{API}/activity-sessions/{{id}}"): {
        "url": f"{API}/activity-sessions/{BLAKE_SESSION}",
        "expect": (404, "NOT_FOUND"),
    },
    ("PATCH", f"{API}/activity-sessions/{{id}}"): {
        "url": f"{API}/activity-sessions/{BLAKE_SESSION}",
        "json": {"state": "COMPLETED"},
        "headers": {"If-Match": '"1"'},
        "expect": (404, "NOT_FOUND"),
    },
}

#: Real resources for path parameters (``image``/``job``/``proposal`` are created per module).
PATH_VALUES: dict[str, str] = {
    "/works/": WORK,
    "/releases/": RELEASE,
    "/holdings/": HOLDING,
    "/identifiers/": IDENTIFIER,
    "/locations/": LOCATION,
    "/digital-providers/": PROVIDER,
    "/people/": AVERY,
    "/users/": EDITOR_USER,
    "/agent-tokens/": MALCADOR,
    "/activity-sessions/": AVERY_SESSION,
    "/media-formats/": "DVD",
    "/metadata/candidates/": MISSING,
}  # "/ai/analyses/" is seeded per module: a real analysis, started by a person

# --------------------------------------------------------------------------- MCP tools

#: Every MCP tool → (scope, arguments that would succeed for a fully scoped token).
TOOLS: dict[str, tuple[str, dict[str, Any]]] = {
    "catalog_search": ("catalog:read", {"q": "lantern"}),
    "catalog_get_work": ("catalog:read", {"work_id": WORK}),
    "catalog_get_release": ("catalog:read", {"release_id": RELEASE}),
    "catalog_get_holding": ("catalog:read", {"holding_id": HOLDING}),
    "catalog_get_reference_data": ("catalog:read", {}),
    "catalog_query_activity": ("activity:read", {"person_id": [AVERY]}),
    "catalog_resolve_barcode": ("catalog:read", {"raw_code": "9781000000207"}),
    "catalog_list_pending_proposals": ("proposals:write", {}),
    "catalog_get_proposal": ("proposals:write", {"proposal_id": MISSING}),
    "catalog_add_holding": (
        "catalog:write",
        {"release_id": PAPERBACK, "ownership_kind": "PHYSICAL"},
    ),
    "catalog_update_holding": (
        "catalog:write",
        {"holding_id": HOLDING, "expected_revision": 1, "notes": "x"},
    ),
    "catalog_create_entry": (
        "catalog:write",
        {
            "release": {"mode": "existing", "release_id": PAPERBACK},
            "holding": {"ownership_kind": "PHYSICAL"},
        },
    ),
    "catalog_record_reading": (
        "activity:write",
        {"person_id": AVERY, "work_id": NIGHT_FREIGHT, "state": "COMPLETED"},
    ),
    "catalog_record_viewing": (
        "activity:write",
        {"person_id": AVERY, "work_id": GLASS_HARBOR, "state": "COMPLETED"},
    ),
    "catalog_propose_change": (
        "proposals:write",
        {
            "operations": [
                {
                    "command": "UpdateHolding",
                    "target_entity_type": "holding",
                    "target_id": HOLDING,
                    "expected_revision": 1,
                    "payload": {"notes": "x"},
                }
            ]
        },
    ),
}

#: Tools asked about another person (Blake) by a token granted only Avery.
TOOL_OTHER_PERSON: dict[str, dict[str, Any]] = {
    "catalog_query_activity": {"person_id": [BLAKE]},
    "catalog_record_reading": {"person_id": BLAKE, "work_id": NIGHT_FREIGHT, "state": "COMPLETED"},
    "catalog_record_viewing": {"person_id": BLAKE, "work_id": GLASS_HARBOR, "state": "STOPPED"},
}

# --------------------------------------------------------------------------- the world


@dataclass
class World:
    app: FastAPI
    db: Database
    client: TestClient
    data_dir: Path
    tokens: dict[str, str] = field(default_factory=dict)
    ids: dict[str, str] = field(default_factory=dict)

    # ---------------------------------------------------------------- tokens

    def issue(
        self,
        scopes: list[str] | tuple[str, ...],
        *,
        sponsor: str = ADMIN,
        grants: dict[str, str] | None = None,
        revoked: bool = False,
        expires_at: str | None = None,
    ) -> tuple[str, str]:
        issued, token_id, now = generate_token(), new_id(), utc_now_iso()
        with self.db.write() as s:
            s.execute(
                text(
                    "INSERT INTO agent_tokens (id, public_id, secret_sha256, name, "
                    "sponsor_user_id, scopes, created_by_user_id, revoked_at, "
                    "revoked_by_user_id, expires_at, created_at, updated_at) "
                    "VALUES (:id, :p, :h, :n, :sp, :sc, :by, :rv, :rby, :exp, :t, :t)"
                ),
                {
                    "id": token_id,
                    "p": issued.public_id,
                    "h": issued.secret_sha256,
                    "n": f"probe-{token_id[:8]}",
                    "sp": sponsor,
                    "sc": json.dumps(list(scopes)),
                    "by": ADMIN,
                    "rv": format_timestamp(utc_now()) if revoked else None,
                    "rby": ADMIN if revoked else None,
                    "exp": expires_at,
                    "t": now,
                },
            )
            for person_id, permission in (grants or {}).items():
                s.execute(
                    text(
                        "INSERT INTO agent_token_person_access (token_id, person_id, permission) "
                        "VALUES (:t, :p, :perm)"
                    ),
                    {"t": token_id, "p": person_id, "perm": permission},
                )
        return issued.token, token_id

    def token(self, case: str, route_scope: str | None = None) -> str:
        """The probe token for ``case`` (cached; one per missing scope)."""
        key = f"{case}:{route_scope}"
        if key not in self.tokens:
            everyone = {AVERY: "edit", BLAKE: "edit"}
            if case == "full":
                token, _ = self.issue(GRANTABLE, grants=everyone)
            elif case == "revoked":
                token, _ = self.issue(GRANTABLE, grants=everyone, revoked=True)
            elif case == "expired":
                token, _ = self.issue(
                    GRANTABLE, grants=everyone, expires_at="2020-01-01T00:00:00.000Z"
                )
            elif case == "sponsor_disabled":
                token, _ = self.issue(GRANTABLE, sponsor=DISABLED)
            elif case == "missing_scope":
                scopes = tuple(s for s in GRANTABLE if s != route_scope)
                token, _ = self.issue(scopes, grants=everyone)
            elif case == "avery_only":
                token, _ = self.issue(GRANTABLE, grants={AVERY: "edit"})
            elif case == "no_catalog":
                token, _ = self.issue(["activity:read"], grants=everyone)
            else:  # pragma: no cover - a typo in a case name
                raise KeyError(case)
            self.tokens[key] = token
        return self.tokens[key]

    # ---------------------------------------------------------------- calls

    def concrete(self, path: str) -> str:
        out = path.replace("{size}", "320").replace("/providers/{name}/", "/providers/tmdb/")
        for prefix, value in {**PATH_VALUES, **self.ids}.items():
            out = out.replace(f"{prefix}{{id}}", f"{prefix}{value}")
            out = out.replace(f"{prefix}{{code}}", f"{prefix}{value}")
        assert "{" not in out, out
        return out

    def call(
        self,
        method: str,
        url: str,
        token: str | None,
        *,
        json_body: Any = None,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        # Each case starts from a clean invalid-bearer throttle (30 a minute per client IP).
        self.app.state.auth.bearer_limiter = SlidingWindowLimiter(30, 60)
        h = dict(headers or {})
        if token is not None:
            h["Authorization"] = f"Bearer {token}"
        body = json_body if json_body is not None else ({} if method in UNSAFE else None)
        return self.client.request(method, url, json=body, params=params, headers=h)

    def mcp(self, token: str | None, name: str, arguments: dict[str, Any]) -> Any:
        self.app.state.auth.bearer_limiter = SlidingWindowLimiter(30, 60)
        headers = {"Accept": "application/json, text/event-stream"}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        message = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
        return self.client.post("/mcp", json=message, headers=headers)

    # ---------------------------------------------------------------- side effects

    def fingerprint(self) -> dict[str, str]:
        """A digest per table and of the files under ``$DATA_DIR`` (see the module docs)."""
        out: dict[str, str] = {}
        with self.db.read() as s:
            tables = [
                r[0]
                for r in s.execute(
                    text(
                        "SELECT name FROM sqlite_master WHERE type = 'table' "
                        "AND name NOT LIKE 'sqlite_%' ORDER BY name"
                    )
                )
            ]
            for table in tables:
                columns = [r[1] for r in s.execute(text(f"PRAGMA table_info('{table}')"))]
                if table == "agent_tokens":
                    columns = [c for c in columns if c != "last_used_at"]
                select = ", ".join(f'"{c}"' for c in columns)
                rows = s.execute(text(f'SELECT {select} FROM "{table}" ORDER BY 1')).all()
                out[table] = hashlib.sha256(repr(rows).encode()).hexdigest()
        out["$DATA_DIR"] = tree_digest(self.data_dir)
        return out


def tree_digest(root: Path) -> str:
    """A digest of every file under ``root`` (SQLite files aside): its path and the SHA-256 of
    its **contents**, so a same-size rewrite of a file is still a change."""
    files = sorted(
        (str(p.relative_to(root)), hashlib.sha256(p.read_bytes()).hexdigest())
        for p in root.rglob("*")
        if p.is_file() and ".sqlite3" not in p.name
    )
    return hashlib.sha256(repr(files).encode()).hexdigest()


def _route_table(app: FastAPI) -> tuple[list[tuple[str, str]], list[str]]:
    """Every (method, path) the app routes, from FastAPI's own registry, and the routes this
    matrix cannot judge. A mounted sub-application, a WebSocket route or a route context with no
    methods would be served with no per-method entry and silently skipped, so each is a problem
    that fails the suite until the matrix learns about it."""
    served: list[tuple[str, str]] = []
    problems: list[str] = []
    for context in iter_route_contexts(app.routes):
        route = context.original_route
        label = f"{type(route).__name__} {context.path}"
        if isinstance(route, Mount):
            problems.append(f"{label}: a mount serves paths this matrix never enumerates")
        elif isinstance(route, WebSocketRoute):
            problems.append(f"{label}: a WebSocket route has no method and no scope probe")
        elif not context.methods:
            problems.append(f"{label}: a route with no methods answers every method")
        else:
            served.extend((m, context.path) for m in sorted(context.methods))
    return served, problems


def _served_routes(app: FastAPI) -> list[tuple[str, str]]:
    return _route_table(app)[0]


def _collection_app() -> FastAPI:
    """An app built only to read its route table at collection time (create_app is lazy)."""
    import tempfile

    return create_app(make_settings(Path(tempfile.mkdtemp(prefix="slipcase-routes-"))))


SERVED, ROUTE_PROBLEMS = _route_table(_collection_app())


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory, migrated_template: Path) -> Iterator[World]:
    with pytest.MonkeyPatch.context() as mp:
        for name in ENV_NAMES.values():
            mp.delenv(name, raising=False)

        def no_network(*_args: object) -> Any:
            raise AssertionError("the permission suite must never reach the network")

        mp.setattr(provider_http, "default_transport", no_network)
        mp.setattr(provider_http, "system_resolver", no_network)
        root = tmp_path_factory.mktemp("permission-matrix")
        settings = make_settings(root)
        db = create_test_database(settings, migrated_template)
        load_catalog_fixture(db)
        with db.write() as s:
            store_setting(s, "mcp_enabled", True, actor_label="system:test", now=utc_now_iso())
        app = create_app(settings, web_dir=root / "no-web-build")
        with TestClient(app, base_url=LOCAL) as client:
            w = World(app, db, client, settings.data_dir)
            _seed_resources(w)
            yield w
        db.dispose()


def _seed_resources(w: World) -> None:
    """A real image (and its IMAGE_VARIANTS job) and a real pending proposal, so the routes on
    them are probed against resources that exist."""
    uploader, _ = w.issue(["catalog:read", "images:write"])
    r = w.client.post(
        f"{API}/images",
        files={"file": ("cover.png", png(), "image/png")},
        data={"release_id": PAPERBACK, "role": "COVER"},
        headers={"Authorization": f"Bearer {uploader}"},
    )
    assert r.status_code == 201, r.text
    w.ids["/images/"] = r.json()["id"]
    with w.db.read() as s:
        job_id = s.execute(text("SELECT id FROM jobs ORDER BY created_at DESC")).scalar()
    assert job_id is not None
    w.ids["/jobs/"] = str(job_id)
    proposer, _ = w.issue(["catalog:read", "proposals:write"])
    r = w.client.post(
        f"{API}/proposals",
        json=TOOLS["catalog_propose_change"][1],
        headers={"Authorization": f"Bearer {proposer}"},
    )
    assert r.status_code == 201, r.text
    w.ids["/proposals/"] = r.json()["id"]
    # A real AI analysis, started by a person who is not the probe tokens' sponsor (jobs are not
    # run in tests): an unrelated agent's GET must be refused for an analysis that exists.
    starter = Actor.for_user(user_id=EDITOR_USER, username="editor_demo", role="editor")
    with w.db.write() as s:
        queued = queue.enqueue(
            s,
            job_type=JobType.AI_CANDIDATE,
            payload={
                "source": "TEXT",
                "description": "A paperback called The Lantern Cartographer",
                "work_type": "BOOK",
            },
            actor=starter,
        )
    w.ids["/ai/analyses/"] = queued.job.id
    # Every probe token exists before any case takes its "before" fingerprint.
    for case in ("full", "revoked", "expired", "sponsor_disabled", "avery_only", "no_catalog"):
        w.token(case)
    for scope in GRANTABLE:
        w.token("missing_scope", scope)


# --------------------------------------------------------------------------- case generation


@dataclass(frozen=True)
class Case:
    method: str
    path: str
    case: str

    @property
    def id(self) -> str:
        return f"{self.method} {self.path} [{self.case}]"


def _cases() -> list[Case]:
    out: list[Case] = [Case("*", problem, "UNSUPPORTED_ROUTE") for problem in ROUTE_PROBLEMS]
    for method, path in SERVED:
        rule = ROUTES.get((method, path))
        if rule is None:
            out.append(Case(method, path, "NO_MATRIX_ENTRY"))
            continue
        if rule.kind == "anonymous":
            continue
        out.extend(Case(method, path, c) for c in ("no_token", "revoked", "expired"))
        out.append(Case(method, path, "sponsor_disabled"))
        if rule.kind == "scope" and rule.human_only is None:
            out.append(Case(method, path, "missing_scope"))
        if rule.human_only is not None:
            out.append(Case(method, path, "agent_human_only"))
        if rule.kind == "relation":
            out.append(Case(method, path, "unrelated_agent"))
        if rule.person:
            out.append(Case(method, path, "other_person"))
    return out


CASES = _cases()


def _error(r: Any) -> dict[str, Any]:
    body = r.json()
    assert "error" in body, body
    error: dict[str, Any] = body["error"]
    return error


def _expect(r: Any, status: int, code: str, label: str) -> dict[str, Any]:
    assert r.status_code == status, f"{label}: {r.status_code} {r.text[:300]}"
    error = _error(r)
    assert error["code"] == code, f"{label}: {error}"
    return error


@pytest.mark.parametrize("case", CASES, ids=[c.id for c in CASES])
def test_route_refuses_the_credential(world: World, case: Case) -> None:
    if case.case == "UNSUPPORTED_ROUTE":
        pytest.fail(f"the app serves a route the permission matrix cannot judge: {case.path}")
    if case.case == "NO_MATRIX_ENTRY":
        pytest.fail(
            f"{case.method} {case.path} is served but has no entry in ROUTES: decide who may "
            "call it and add it to the permission matrix (and to docs/security-test-matrix.md)."
        )
    rule = ROUTES[(case.method, case.path)]
    url = world.concrete(case.path)
    label = case.id
    before = world.fingerprint()

    if case.case == "no_token":
        r = world.call(case.method, url, None)
        error = _expect(r, 401, "UNAUTHENTICATED", label)
        assert error["details"] == {"reason": "missing"}, label
        assert r.headers.get("WWW-Authenticate") == "Bearer", label
    elif case.case in ("revoked", "expired", "sponsor_disabled"):
        r = world.call(case.method, url, world.token(case.case))
        error = _expect(r, 401, "UNAUTHENTICATED", label)
        assert error["details"] == {"reason": case.case}, label
        assert r.headers.get("WWW-Authenticate") == "Bearer", label
    elif case.case == "missing_scope":
        assert rule.scope is not None
        r = world.call(case.method, url, world.token("missing_scope", rule.scope))
        error = _expect(r, 403, "INSUFFICIENT_SCOPE", label)
        assert error["details"]["required_scope"] == rule.scope, label
        assert rule.scope not in error["details"]["effective_scopes"], label
    elif case.case == "agent_human_only":
        assert rule.human_only is not None
        r = world.call(case.method, url, world.token("full"))
        error = _expect(r, 403, rule.human_only, label)
        if rule.human_only == "INSUFFICIENT_SCOPE":
            assert error["details"]["required_scope"] == rule.scope, label
    elif case.case == "unrelated_agent":
        probe_token, status, code = RELATION_REFUSAL[(case.method, case.path)]
        _expect(world.call(case.method, url, world.token(probe_token)), status, code, label)
    elif case.case == "other_person":
        probe = OTHER_PERSON[(case.method, case.path)]
        r = world.call(
            case.method,
            probe["url"],
            world.token("avery_only"),
            json_body=probe.get("json"),
            params=probe.get("params"),
            headers=probe.get("headers"),
        )
        status, code = probe["expect"]
        error = _expect(r, status, code, label)
        assert BLAKE not in json.dumps(error.get("details", {})) or code == "PROFILE_FORBIDDEN"
    else:  # pragma: no cover
        raise AssertionError(case.case)

    assert world.fingerprint() == before, f"{label}: the refused call changed something"


EDITOR_REFUSED_SCOPES = {"proposals:approve", "admin"}
VIEWER_MUTATION_SCOPES = EDITOR_REFUSED_SCOPES | {
    "catalog:write",
    "images:write",
    "proposals:write",
}


def _human_cases() -> list[Case]:
    cases: list[Case] = []
    for method, path in SERVED:
        rule = ROUTES.get((method, path))
        if rule is None:
            continue  # The agent matrix already fails on unclassified routes.
        if method in UNSAFE and rule.scope in VIEWER_MUTATION_SCOPES:
            cases.append(Case(method, path, Role.VIEWER))
        if rule.scope in EDITOR_REFUSED_SCOPES:
            cases.append(Case(method, path, Role.EDITOR))
    return cases


HUMAN_CASES = _human_cases()


@pytest.fixture(scope="module")
def human_sessions(world: World) -> dict[str, dict[str, str]]:
    sessions: dict[str, dict[str, str]] = {}
    for role in (Role.VIEWER, Role.EDITOR):
        username = f"matrix-{role}"
        insert_user(world.db, username, role, can_review=False)
        response = login(world.client, username)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["user"]["role"] == role
        assert body["user"]["can_review"] is False
        sessions[role] = csrf_headers(
            body["csrf_token"], Cookie=response.headers["set-cookie"].split(";", 1)[0]
        )
        world.client.cookies.clear()
    return sessions


@pytest.mark.parametrize("case", HUMAN_CASES, ids=[case.id for case in HUMAN_CASES])
def test_route_refuses_the_human_role(
    world: World, human_sessions: dict[str, dict[str, str]], case: Case
) -> None:
    rule = ROUTES[(case.method, case.path)]
    before = world.fingerprint()
    response = world.call(
        case.method, world.concrete(case.path), None, headers=human_sessions[case.case]
    )
    error = _expect(response, 403, "INSUFFICIENT_SCOPE", case.id)
    assert error["details"]["required_scope"] == rule.scope, case.id
    assert rule.scope not in error["details"]["effective_scopes"], case.id
    assert world.fingerprint() == before, f"{case.id}: the refused call changed something"


# --------------------------------------------------------------------------- matrix hygiene


def test_the_app_serves_nothing_the_matrix_cannot_judge() -> None:
    """No mount, no WebSocket route and no method-less route in the real app (each would be
    served with no per-method entry)."""
    assert ROUTE_PROBLEMS == []


def test_route_table_flags_mounts_websockets_and_method_less_routes() -> None:
    from starlette.applications import Starlette
    from starlette.endpoints import HTTPEndpoint
    from starlette.routing import Route

    class AnyMethod(HTTPEndpoint):
        pass

    probe = FastAPI()

    @probe.get("/fine")
    def fine() -> dict[str, str]:
        return {}

    probe.mount("/sub", Starlette())
    probe.router.routes.append(Route("/anything", AnyMethod))

    @probe.websocket("/ws")
    async def ws(socket: Any) -> None:  # pragma: no cover - never connected
        await socket.close()

    served, problems = _route_table(probe)
    assert ("GET", "/fine") in served
    assert any("Mount /sub" in p for p in problems), problems
    assert any("/anything" in p and "no methods" in p for p in problems), problems
    assert any("WebSocketRoute /ws" in p for p in problems), problems


def test_fingerprint_sees_a_same_size_rewrite_of_a_file(tmp_path: Path) -> None:
    """The side-effect fingerprint hashes file contents, not path and size."""
    (tmp_path / "images").mkdir()
    photo = tmp_path / "images" / "a.bin"
    photo.write_bytes(b"AAAA")
    before = tree_digest(tmp_path)
    photo.write_bytes(b"BBBB")  # same path, same size
    assert tree_digest(tmp_path) != before
    photo.write_bytes(b"AAAA")
    assert tree_digest(tmp_path) == before
    (tmp_path / "catalog.sqlite3").write_bytes(b"ignored")  # SQLite files are tabled separately
    assert tree_digest(tmp_path) == before


def test_the_matrix_names_only_served_routes() -> None:
    stale = set(ROUTES) - set(SERVED)
    assert not stale, f"matrix entries for routes the app no longer serves: {sorted(stale)}"


def test_the_matrix_agrees_with_the_contract_index() -> None:
    """``slipcase.schemas.registry`` (the api-contract §7 index) and this matrix name the same
    capability for every indexed route."""
    for entry in CONTRACT_ROUTES:
        rule = ROUTES[(entry.method, entry.path)]
        expected = rule.contract_scope or rule.scope or rule.kind
        if rule.kind == "any":
            expected = "any"
        assert entry.scope == expected, (entry.method, entry.path, entry.scope, expected)


def test_every_agent_reachable_route_is_probed_for_each_bad_credential() -> None:
    probed = {(c.method, c.path) for c in CASES}
    for key, rule in ROUTES.items():
        if rule.kind == "anonymous":
            continue
        assert key in probed, key
    # the gate's own list (plan §14 M8): admin, approve, AI analyses, settings writes, tokens
    human = {key for key, rule in ROUTES.items() if rule.human_only}
    assert ("PATCH", f"{API}/settings") in human
    assert ("POST", f"{API}/proposals/{{id}}/approve") in human
    assert ("POST", f"{API}/ai/analyses") in human
    assert {k for k in ROUTES if k[1].startswith(f"{API}/agent-tokens")} <= human
    assert {k for k in ROUTES if k[1].startswith(f"{API}/users")} <= human


def test_anonymous_routes_are_exactly_the_documented_set() -> None:
    anonymous_routes = {k for k, r in ROUTES.items() if r.kind == "anonymous"}
    assert anonymous_routes == {
        ("GET", "/healthz"),
        ("HEAD", "/healthz"),
        ("GET", "/readyz"),
        ("HEAD", "/readyz"),
        ("GET", f"{API}/version"),
        ("GET", f"{API}/setup"),
        ("POST", f"{API}/setup"),
        ("POST", f"{API}/auth/login"),
        ("GET", "/{path:path}"),
        ("HEAD", "/{path:path}"),
    }


def test_the_analysis_probed_by_an_unrelated_agent_exists(world: World) -> None:
    """The ``unrelated_agent`` case on ``GET /ai/analyses/{id}`` must hit a real analysis: its
    starter (a person) reads it, so the agent's 404 is the permission check, not a missing id."""
    analysis_id = world.ids["/ai/analyses/"]
    assert analysis_id != MISSING
    starter = Actor.for_user(user_id=EDITOR_USER, username="editor_demo", role="editor")
    saved = world.app.state.actor_resolver
    world.app.state.actor_resolver = StaticActorResolver(starter)
    try:
        r = world.client.get(f"{API}/ai/analyses/{analysis_id}")
    finally:
        world.app.state.actor_resolver = saved
    assert r.status_code == 200, r.text
    assert r.json()["id"] == analysis_id and r.json()["actor"]["id"] == EDITOR_USER
    agent = world.call("GET", f"{API}/ai/analyses/{analysis_id}", world.token("full"))
    assert agent.status_code == 404 and agent.json()["error"]["code"] == "NOT_FOUND"


def test_logout_with_a_bad_token_touches_nothing(world: World) -> None:
    """Invalid credentials cannot end a session."""
    before = world.fingerprint()
    for case in ("revoked", "expired", "sponsor_disabled"):
        r = world.call("POST", f"{API}/auth/logout", world.token(case))
        assert r.status_code == 401, (case, r.status_code)
    assert world.fingerprint() == before


# --------------------------------------------------------------------------- MCP


def _tool_result(r: Any) -> dict[str, Any]:
    assert r.status_code == 200, r.text
    body = r.json()
    result: dict[str, Any] = body["result"]
    return result


def _listed_tools(world: World) -> list[str]:
    r = world.client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {world.token('full')}",
        },
    )
    assert r.status_code == 200, r.text
    return [t["name"] for t in r.json()["result"]["tools"]]


def test_every_listed_tool_has_a_matrix_entry(world: World) -> None:
    listed = _listed_tools(world)
    assert set(listed) == set(TOOL_NAMES) == set(TOOLS), set(listed) ^ set(TOOLS)
    for name, (scope, _args) in TOOLS.items():
        assert TOOL_SCOPES[name] == scope, name


#: Every MCP resource → the scope reading it needs (``None``: any authenticated agent).
RESOURCES: dict[str, str | None] = {
    "slipcase://agent-guide": None,
    "slipcase://reference-data": "catalog:read",
}


def _mcp_rpc(world: World, token: str | None, method: str, params: dict[str, Any] | None) -> Any:
    world.app.state.auth.bearer_limiter = SlidingWindowLimiter(30, 60)
    headers = {"Accept": "application/json, text/event-stream"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    message: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        message["params"] = params
    return world.client.post("/mcp", json=message, headers=headers)


def test_every_listed_resource_has_a_matrix_entry(world: World) -> None:
    """A new MCP resource cannot ship without a decision here (like a new tool or route)."""
    r = _mcp_rpc(world, world.token("full"), "resources/list", None)
    assert r.status_code == 200, r.text
    listed = {str(x["uri"]) for x in r.json()["result"]["resources"]}
    assert listed == set(RESOURCES), listed ^ set(RESOURCES)


_RESOURCE_CASES = [
    (uri, case)
    for uri in RESOURCES
    for case in ("no_token", "revoked", "expired", "sponsor_disabled")
] + [(uri, "missing_scope") for uri, scope in RESOURCES.items() if scope is not None]


@pytest.mark.parametrize(
    ("uri", "case"), _RESOURCE_CASES, ids=[f"{u} [{c}]" for u, c in _RESOURCE_CASES]
)
def test_resource_refuses_the_credential(world: World, uri: str, case: str) -> None:
    before = world.fingerprint()
    scope = RESOURCES[uri]
    if case == "missing_scope":
        assert scope is not None
        r = _mcp_rpc(world, world.token("missing_scope", scope), "resources/read", {"uri": uri})
        assert r.status_code == 200, r.text
        error = r.json()["error"]
        assert error["data"]["error"]["code"] == "INSUFFICIENT_SCOPE", error
        assert error["data"]["error"]["details"]["required_scope"] == scope, error
    else:
        token = None if case == "no_token" else world.token(case)
        r = _mcp_rpc(world, token, "resources/read", {"uri": uri})
        assert r.status_code == 401, r.text
        reason = "missing" if case == "no_token" else case
        assert r.json()["error"]["details"] == {"reason": reason}
        assert r.headers.get("WWW-Authenticate") == "Bearer"
    assert world.fingerprint() == before, f"{uri} [{case}] changed something"


def test_a_fully_scoped_token_reads_every_resource(world: World) -> None:
    """The control: the probes above fail because of the credential, not the URI."""
    for uri in RESOURCES:
        r = _mcp_rpc(world, world.token("full"), "resources/read", {"uri": uri})
        assert r.status_code == 200 and "result" in r.json(), (uri, r.text)


TOOL_CASES = [
    (name, case)
    for name in TOOL_NAMES
    for case in ("no_token", "revoked", "expired", "sponsor_disabled", "missing_scope")
] + [(name, "other_person") for name in TOOL_OTHER_PERSON]


@pytest.mark.parametrize(("name", "case"), TOOL_CASES, ids=[f"{n} [{c}]" for n, c in TOOL_CASES])
def test_tool_refuses_the_credential(world: World, name: str, case: str) -> None:
    if name not in TOOLS:
        pytest.fail(f"MCP tool {name} has no entry in TOOLS (permission matrix)")
    scope, args = TOOLS[name]
    before = world.fingerprint()
    if case in ("no_token", "revoked", "expired", "sponsor_disabled"):
        token = None if case == "no_token" else world.token(case)
        r = world.mcp(token, name, args)
        assert r.status_code == 401, r.text
        reason = "missing" if case == "no_token" else case
        assert r.json()["error"]["details"] == {"reason": reason}
        assert r.headers.get("WWW-Authenticate") == "Bearer"
    elif case == "missing_scope":
        result = _tool_result(world.mcp(world.token("missing_scope", scope), name, args))
        assert result["isError"] is True, result
        error = result["structuredContent"]["error"]
        assert error["code"] == "INSUFFICIENT_SCOPE" and error["details"]["required_scope"] == scope
    else:
        result = _tool_result(world.mcp(world.token("avery_only"), name, TOOL_OTHER_PERSON[name]))
        assert result["isError"] is True, result
        assert result["structuredContent"]["error"]["code"] == "PROFILE_FORBIDDEN"
    assert world.fingerprint() == before, f"{name} [{case}] changed something"


def test_a_fully_scoped_token_reaches_every_tool(world: World) -> None:
    """The control: the probes above fail because of the credential, not the arguments."""
    for name, (_scope, args) in TOOLS.items():
        result = _tool_result(
            world.mcp(
                world.token("full"),
                name,
                {**args, "dry_run": True} if name in DRY_RUN_TOOLS else args,
            )
        )
        if result.get("isError"):
            code = result["structuredContent"]["error"]["code"]
            assert code in CONTROL_OK_ERRORS, (name, result["structuredContent"])


#: Write tools are called with ``dry_run`` in the control so it writes nothing.
DRY_RUN_TOOLS = {
    "catalog_add_holding",
    "catalog_update_holding",
    "catalog_create_entry",
    "catalog_record_reading",
    "catalog_record_viewing",
    "catalog_propose_change",
}
#: Errors that prove the call got past authentication and the scope check.
CONTROL_OK_ERRORS = {"NOT_FOUND", "REVIEW_REQUIRED", "ACTIVE_SESSION_EXISTS", "REVISION_CONFLICT"}


# --------------------------------------------------------------------------- CLI parity

#: One ``slipcasectl`` command per scope family → the scope its route needs.
CLI_COMMANDS: list[tuple[list[str], str]] = [
    (["search", "lantern"], "catalog:read"),
    (["work", "show", WORK], "catalog:read"),
    (["holding", "create", "--release", PAPERBACK, "--kind", "PHYSICAL"], "catalog:write"),
    (["activity", "list", "--person", AVERY], "activity:read"),
    (["proposal", "list"], "proposals:write"),
]
CLI_CASES = [
    (argv, scope, case)
    for argv, scope in CLI_COMMANDS
    for case in ("revoked", "expired", "missing_scope")
]


class _AppTransport(httpx.BaseTransport):
    """Routes the CLI's ``httpx`` requests into the in-process app through the TestClient."""

    def __init__(self, client: TestClient) -> None:
        self.client = client

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        r = self.client.request(
            request.method,
            str(request.url),
            content=request.read(),
            headers=dict(request.headers),
        )
        return httpx.Response(r.status_code, headers=r.headers.items(), content=r.content)


@pytest.mark.parametrize(
    ("argv", "scope", "case"),
    CLI_CASES,
    ids=[f"{' '.join(a[:2])} [{c}]" for a, _s, c in CLI_CASES],
)
def test_cli_refuses_the_credential(
    world: World, capsys: pytest.CaptureFixture[str], argv: list[str], scope: str, case: str
) -> None:
    from slipcasectl import cli

    token = world.token(case, scope if case == "missing_scope" else None)
    world.app.state.auth.bearer_limiter = SlidingWindowLimiter(30, 60)
    before = world.fingerprint()
    capsys.readouterr()
    code = cli.main(
        [*argv, "--json"],
        env={"SLIPCASE_URL": LOCAL, "SLIPCASE_TOKEN": token},
        transport=_AppTransport(world.client),
    )
    out = capsys.readouterr()
    text_out = out.out + out.err
    assert code == 3, text_out  # exit code 3: 401/403 (api-contract §10)
    expected = "INSUFFICIENT_SCOPE" if case == "missing_scope" else "UNAUTHENTICATED"
    assert expected in text_out, text_out
    assert token not in text_out  # the CLI never echoes the secret
    assert world.fingerprint() == before


def test_cli_without_a_token_exits_3_without_calling(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    from slipcasectl import cli

    capsys.readouterr()
    code = cli.main(
        ["search", "lantern", "--json"],
        env={"SLIPCASE_URL": LOCAL},
        transport=_AppTransport(world.client),
    )
    assert code == 3, capsys.readouterr()
