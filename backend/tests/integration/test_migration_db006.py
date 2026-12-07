"""DB-006 (migration 0005): every CHECK on ``proposals`` and ``proposal_operations`` rejects a
violating row (INV-28 self-approval, status/reviewer/withdrawn/applied_result coupling, agent
sponsor, operation target/revision coupling) and admits the matching good row."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from typing import Any

import pytest

from accession.db.session import Database


def _insert(conn: sqlite3.Connection, table: str, **cols: object) -> None:
    names = ", ".join(cols)
    marks = ", ".join("?" for _ in cols)
    conn.execute(f"INSERT INTO {table} ({names}) VALUES ({marks})", tuple(cols.values()))


@pytest.fixture
def conn(db: Database) -> Iterator[sqlite3.Connection]:
    c = sqlite3.connect(db.engine.url.database or "", isolation_level=None)
    c.execute("PRAGMA foreign_keys=ON")
    for uid, name in (("u1", "ada"), ("u2", "ben")):
        _insert(
            c,
            "users",
            id=uid,
            username=name,
            display_name=name.title(),
            password_hash="x",
            role="editor",
        )
    yield c
    c.close()


def _proposal(**cols: Any) -> dict[str, Any]:
    return {
        "id": "p1",
        "origin": "DIRECT",
        "submitter_actor_kind": "agent",
        "submitter_actor_id": "tok",
        "submitter_label": "agent:x",
        "sponsor_user_id": "u1",
        **cols,
    }


def _bad(conn: sqlite3.Connection, **cols: Any) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        _insert(conn, "proposals", **_proposal(id="bad", **cols))


NOW = "2026-01-01T00:00:00Z"
APPROVED: dict[str, Any] = {
    "status": "APPROVED",
    "reviewer_user_id": "u2",
    "reviewed_at": NOW,
    "applied_result": "{}",
}
OWN: dict[str, Any] = {
    "submitter_actor_kind": "user",
    "submitter_actor_id": "u1",
    "sponsor_user_id": None,
}


def test_valid_rows_are_admitted(conn: sqlite3.Connection) -> None:
    _insert(conn, "proposals", **_proposal())
    _insert(conn, "proposals", **_proposal(id="p2", **APPROVED))
    _insert(conn, "proposals", **_proposal(id="p3", status="WITHDRAWN", withdrawn_at=NOW))
    _insert(
        conn,
        "proposals",
        **_proposal(id="p4", status="REJECTED", reviewer_user_id="u2", reviewed_at=NOW),
    )


def test_agent_proposal_needs_a_sponsor(conn: sqlite3.Connection) -> None:
    _bad(conn, sponsor_user_id=None)
    _insert(conn, "proposals", **_proposal(id="ok", **OWN))  # a user submitter needs none


def test_status_reviewer_withdrawn_applied_result_coupling(conn: sqlite3.Connection) -> None:
    _bad(conn, status="APPROVED", applied_result="{}")  # no reviewer
    _bad(conn, status="REJECTED")  # no reviewer
    _bad(conn, reviewer_user_id="u2", reviewed_at=NOW)  # PENDING with a reviewer
    _bad(conn, reviewer_user_id="u2")  # reviewer without reviewed_at
    _bad(conn, status="WITHDRAWN")  # no withdrawn_at
    _bad(conn, withdrawn_at=NOW)  # PENDING but withdrawn_at
    _bad(conn, **{**APPROVED, "applied_result": None})  # APPROVED without applied_result
    _bad(conn, **{**APPROVED, "status": "REJECTED"})  # applied_result on a REJECTED one
    _bad(conn, status="BOGUS")


def test_break_glass_and_modified_only_on_approved(conn: sqlite3.Connection) -> None:
    _bad(conn, break_glass=1)
    _bad(conn, modified_by_reviewer=1)


def test_inv28_self_approval_is_rejected(conn: sqlite3.Connection) -> None:
    _bad(conn, **{**OWN, **APPROVED, "reviewer_user_id": "u1"})  # approves their own
    _insert(  # break-glass is the one allowed exception
        conn,
        "proposals",
        **_proposal(id="bg", **{**OWN, **APPROVED, "reviewer_user_id": "u1"}, break_glass=1),
    )
    _insert(conn, "proposals", **_proposal(id="other", **{**OWN, **APPROVED}))  # u2 reviews u1


def _op(**cols: Any) -> dict[str, Any]:
    return {
        "id": "o1",
        "proposal_id": "p1",
        "seq": 1,
        "command": "UpdateRelease",
        "target_entity_type": "release",
        "target_id": "r1",
        "expected_revision": 3,
        **cols,
    }


def test_operation_target_and_expected_revision_move_together(conn: sqlite3.Connection) -> None:
    _insert(conn, "proposals", **_proposal())
    _insert(conn, "proposal_operations", **_op())
    _insert(
        conn,
        "proposal_operations",
        **_op(id="o2", seq=2, target_entity_type=None, target_id=None, expected_revision=None),
    )
    bads: tuple[dict[str, Any], ...] = (
        {"expected_revision": None},  # target without a revision
        {"target_id": None, "target_entity_type": None},  # revision without a target
        {"target_entity_type": None},  # target without a type
        {"expected_revision": 0},
    )
    for n, bad in enumerate(bads):
        with pytest.raises(sqlite3.IntegrityError):
            _insert(conn, "proposal_operations", **_op(id=f"bad{n}", seq=10 + n, **bad))
