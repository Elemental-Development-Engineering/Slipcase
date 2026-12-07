"""A household built entirely through REST for the M5 tests (domain-model §8.6 gate rows).

* Ada — admin (U1), linked to person Ada (P1); logged in on ``house.ada``.
* Ben — viewer (U2), created with ``create_person``; grants: Ben ``edit``, Cleo ``view``;
  logged in on ``house.ben``.
* Cleo — a person without a login (P3).

Books: ``lantern`` (owned: one Release, one PHYSICAL Holding) and ``atlas`` (unowned: a Work
with no Release). Real sessions and real bearer tokens are used, so grants are recomputed per
request exactly as in production.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from accession.db.session import Database
from tests.auth_helpers import LOCAL, TOKENS, bearer, csrf_headers, login
from tests.catalog_support import new_entry

API = "/api/v1"
SESSIONS = f"{API}/activity-sessions"
BEN_PASSWORD = "a long household passphrase for ben"


class Browser:
    """A logged-in browser session (cookie + CSRF token)."""

    def __init__(self, client: TestClient, username: str, password: str | None = None) -> None:
        self.client = client
        r = login(client, username) if password is None else login(client, username, password)
        assert r.status_code == 200, r.text
        self.csrf: str = r.json()["csrf_token"]
        self.user_id: str = r.json()["user"]["id"]

    def _headers(self, extra: dict[str, str] | None) -> dict[str, str]:
        return csrf_headers(self.csrf, **(extra or {}))

    def get(self, path: str, **params: Any) -> httpx.Response:
        return self.client.get(path, params=params or None)

    def post(self, path: str, json: Any, headers: dict[str, str] | None = None) -> httpx.Response:
        return self.client.post(path, json=json, headers=self._headers(headers))

    def patch(
        self, path: str, json: Any, *, revision: int | None = None, **extra: str
    ) -> httpx.Response:
        headers = dict(extra)
        if revision is not None:
            headers["If-Match"] = f'"{revision}"'
        return self.client.patch(path, json=json, headers=self._headers(headers))

    def put(self, path: str, json: Any) -> httpx.Response:
        return self.client.put(path, json=json, headers=self._headers(None))


class Agent:
    """A bearer-token client (agents never hold cookies)."""

    def __init__(self, client: TestClient, token: str) -> None:
        self.client = client
        self._token = token

    def get(self, path: str, **params: Any) -> httpx.Response:
        return self.client.get(path, params=params or None, headers=bearer(self._token))

    def post(self, path: str, json: Any) -> httpx.Response:
        return self.client.post(path, json=json, headers=bearer(self._token))

    def patch(self, path: str, json: Any, *, revision: int) -> httpx.Response:
        return self.client.patch(
            path, json=json, headers=bearer(self._token, **{"If-Match": f'"{revision}"'})
        )


def ok(r: httpx.Response, status: int = 200) -> Any:
    assert r.status_code == status, r.text
    return r.json() if r.content else None


def error(r: httpx.Response, status: int) -> dict[str, Any]:
    assert r.status_code == status, r.text
    body: dict[str, Any] = r.json()["error"]
    return body


def field_codes(r: httpx.Response) -> list[str]:
    return [e["code"] for e in error(r, 422)["details"]["errors"]]


class Household:
    def __init__(self, app: FastAPI, db: Database, stack: list[TestClient]) -> None:
        self.app = app
        self.db = db
        self._stack = stack
        self.ada = Browser(self._client(), "ada")
        self.p_ada = ok(self.ada.post(f"{API}/people", {"display_name": "Ada"}), 201)["id"]
        ok(self.ada.patch(f"{API}/users/{self.ada.user_id}", {"person_id": self.p_ada}))
        ben = ok(
            self.ada.post(
                f"{API}/users",
                {
                    "username": "ben",
                    "display_name": "Ben",
                    "password": BEN_PASSWORD,
                    "role": "viewer",
                    "create_person": True,
                },
            ),
            201,
        )
        self.u_ben, self.p_ben = ben["id"], ben["person"]["id"]
        self.p_cleo = ok(
            self.ada.post(f"{API}/people", {"display_name": "Cleo", "notes": "No login."}), 201
        )["id"]
        ok(
            self.ada.put(
                f"{API}/users/{self.u_ben}/person-access",
                {
                    "grants": [
                        {"person_id": self.p_ben, "permission": "edit"},
                        {"person_id": self.p_cleo, "permission": "view"},
                    ]
                },
            )
        )
        self.ben = Browser(self._client(), "ben", BEN_PASSWORD)
        entry = ok(self.ada.post(f"{API}/catalog-entries", new_entry("The Lantern Keeper")), 201)
        self.lantern = entry["work"]["id"]
        self.lantern_release = entry["release"]["id"]
        self.lantern_copy = entry["holding"]["id"]
        self.atlas = ok(
            self.ada.post(f"{API}/works", {"type": "BOOK", "title": "The Borrowed Atlas"}), 201
        )["id"]

    def _client(self) -> TestClient:
        client = TestClient(self.app, base_url=LOCAL)
        client.__enter__()
        self._stack.append(client)
        return client

    def agent(
        self,
        *,
        sponsor: str,
        scopes: list[str],
        grants: list[dict[str, str]],
        default_person_id: str | None = None,
        name: str = "malcador",
    ) -> Agent:
        body = {
            "name": name,
            "description": "M5 test agent",
            "sponsor_user_id": sponsor,
            "scopes": scopes,
            "person_grants": grants,
            "default_person_id": default_person_id,
            "expires_at": None,
        }
        issued = ok(self.ada.post(TOKENS, body), 201)
        return Agent(self._client(), issued["token"])

    def log(self, who: Browser | Agent, **body: Any) -> httpx.Response:
        return who.post(SESSIONS, body)


@contextmanager
def household(app: FastAPI, db: Database) -> Iterator[Household]:
    stack: list[TestClient] = []
    try:
        yield Household(app, db, stack)
    finally:
        for client in reversed(stack):
            client.__exit__(None, None, None)
