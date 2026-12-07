"""Helpers shared by the catalog tests (M1-06/M1-07)."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import text

from accession.db.session import Database
from accession.security.actor import Actor
from tests.factory import load_catalog_json

ENTRIES = "/api/v1/catalog-entries"
HOLDINGS = "/api/v1/holdings"
WORKS = "/api/v1/works"
RELEASES = "/api/v1/releases"
SEARCH = "/api/v1/search"

#: Tables a catalog write may touch; ``snapshot`` counts them to prove "nothing written".
WRITE_TABLES = (
    "works",
    "releases",
    "release_contents",
    "holdings",
    "audit_events",
    "idempotency_records",
    "search_docs",
)


def new_entry(
    title: str = "The Lantern Keeper",
    *,
    work_type: str = "BOOK",
    release: dict[str, Any] | None = None,
    holding: dict[str, Any] | None = None,
    with_holding: bool = True,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "work": {"mode": "new", "type": work_type, "title": title, "original_year": 1993},
        "release": {"mode": "new", "display_name": "Paperback", "release_year": 1994}
        | (release or {}),
    }
    if with_holding:
        body["holding"] = {"ownership_kind": "PHYSICAL", "condition": "GOOD"} | (holding or {})
    return body


def snapshot(db: Database) -> dict[str, int]:
    with db.read() as session:
        return {
            t: int(session.execute(text(f"SELECT count(*) FROM {t}")).scalar_one())
            for t in WRITE_TABLES
        }


def fts_rows(db: Database) -> list[tuple[str, ...]]:
    with db.read() as session:
        rows = session.execute(
            text(
                "SELECT d.work_id, i.title, i.releases FROM search_docs d "
                "JOIN search_index i ON i.rowid = d.doc_rowid ORDER BY d.work_id"
            )
        )
        return [tuple(str(v) for v in r) for r in rows]


def audit_rows(db: Database, **where: Any) -> list[dict[str, Any]]:
    clause = " AND ".join(f"{k} = :{k}" for k in where) or "1=1"
    with db.read() as session:
        rows = session.execute(
            text(f"SELECT * FROM audit_events WHERE {clause} ORDER BY seq"), where
        )
        out = []
        for r in rows:
            row = dict(r._mapping)
            for key in ("before", "after"):
                if row[key] is not None:
                    row[key] = json.loads(row[key])
            out.append(row)
        return out


def scalar(db: Database, sql: str, **params: Any) -> Any:
    with db.read() as session:
        return session.execute(text(sql), params).scalar_one()


def fixture_agent(token_id: str) -> Actor:
    """The effective ``Actor`` of a fixture agent token (scopes ∩ sponsor, D24)."""
    data = load_catalog_json()
    token = next(t for t in data["agent_tokens"] if t["id"] == token_id)
    sponsor = next(u for u in data["users"] if u["id"] == token["sponsor_user_id"])
    return Actor.for_agent(
        token_id=token["id"],
        name=token["name"],
        token_scopes=token["scopes"],
        sponsor_user_id=sponsor["id"],
        sponsor_username=sponsor["username"],
        sponsor_role=sponsor["role"],
        sponsor_can_review=bool(sponsor["can_review"]),
    )


def fixture_user(user_id: str) -> Actor:
    data = load_catalog_json()
    user = next(u for u in data["users"] if u["id"] == user_id)
    return Actor.for_user(
        user_id=user["id"],
        username=user["username"],
        role=user["role"],
        can_review=bool(user["can_review"]),
    )


def scenario(name: str) -> dict[str, Any]:
    data: dict[str, Any] = load_catalog_json()["_scenarios"][name]
    return data
