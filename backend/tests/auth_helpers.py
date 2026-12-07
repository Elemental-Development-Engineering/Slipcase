"""Helpers for the auth, setup and agent-token tests (WP-A2)."""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from slipcase.db.session import Database
from tests.factory import FIXTURE_PASSWORD

LOCAL = "http://localhost:8080"
SETUP_PASSWORD = "correct horse battery staple"
SETUP = "/api/v1/setup"
LOGIN = "/api/v1/auth/login"
LOGOUT = "/api/v1/auth/logout"
ME = "/api/v1/auth/me"
TOKENS = "/api/v1/agent-tokens"
SETTINGS = "/api/v1/settings"


def fresh_code(app: FastAPI) -> str:
    """Rotate the app's setup code and return the new plain code (tests only)."""
    code: str = app.state.auth.setup_code.issue()
    return code


def setup_body(code: str, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "setup_code": code,
        "username": "ada",
        "password": SETUP_PASSWORD,
        "display_name": "Ada",
    }
    body.update(overrides)
    return body


def login(
    client: TestClient,
    username: str,
    password: str = FIXTURE_PASSWORD,
    *,
    origin: str | None = LOCAL,
    **headers: str,
) -> httpx.Response:
    h = dict(headers)
    if origin is not None:
        h["Origin"] = origin
    return client.post(LOGIN, json={"username": username, "password": password}, headers=h)


def csrf_headers(csrf: str, origin: str = LOCAL, **extra: str) -> dict[str, str]:
    return {"Origin": origin, "X-CSRF-Token": csrf, **extra}


def bearer(token: str, **extra: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", **extra}


def cookie_attributes(response: httpx.Response) -> list[str]:
    raw = response.headers.get_list("set-cookie")[0]
    return [part.strip() for part in raw.split(";")]


def audit_rows(db: Database, action: str | None = None) -> list[dict[str, Any]]:
    sql = (
        "SELECT action, entity_type, entity_id, actor_kind, actor_id, actor_label, "
        "sponsor_user_id, before, after, summary FROM audit_events"
    )
    params: dict[str, Any] = {}
    if action is not None:
        sql += " WHERE action = :a"
        params["a"] = action
    with db.read() as s:
        rows = [dict(r._mapping) for r in s.execute(text(sql + " ORDER BY seq"), params)]
    for row in rows:
        for key in ("before", "after"):
            if row[key] is not None:
                row[key] = json.loads(row[key])
    return rows


def stored_base_url(db: Database) -> str | None:
    with db.read() as s:
        value = s.execute(
            text("SELECT value FROM app_settings WHERE key = 'base_url'")
        ).scalar_one_or_none()
    return json.loads(value) if value is not None else None


def execute(db: Database, sql: str, **params: Any) -> None:
    with db.write() as s:
        s.execute(text(sql), params)


def scalar(db: Database, sql: str, **params: Any) -> Any:
    with db.read() as s:
        return s.execute(text(sql), params).scalar_one_or_none()


def all_text(db: Database, tables: Iterable[str]) -> str:
    """Every value of every row of ``tables`` as one string (for secret-leak scans)."""
    chunks: list[str] = []
    with db.read() as s:
        for table in tables:
            for row in s.execute(text(f"SELECT * FROM {table}")):
                chunks.extend(str(v) for v in row)
    return "\n".join(chunks)
