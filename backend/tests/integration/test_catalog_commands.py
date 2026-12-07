"""Entity commands (``AddWork``, ``AddRelease``) run through the pipeline directly.

``POST /works`` and ``POST /releases`` (M2) wrap these; the composite, intake commit (M3) and
proposals (M6) share the same implementation (plan §6.2 "keep the domain layer's separate entity
commands").
"""

from __future__ import annotations

import pytest

from accession.config import Settings
from accession.db.session import Database
from accession.errors import AppError
from accession.schemas.catalog import ReleaseCreateRequest, WorkFields
from accession.services import search_index
from accession.services.catalog.commands import AddRelease, AddWork
from accession.services.pipeline import MutationOptions, Pipeline
from tests.catalog_support import audit_rows, scalar, snapshot
from tests.conftest import SeededUser
from tests.factory import insert_work


def _run(db: Database, command: object, actor: object, op: str = "POST /api/v1/works") -> dict:
    outcome = Pipeline(db).run(command, actor, MutationOptions(operation=op))  # type: ignore[arg-type]
    assert outcome.status == 201
    body: dict = outcome.body
    return body


def test_add_work_creates_a_work_with_no_releases(
    db: Database, settings: Settings, editor: SeededUser
) -> None:
    data = WorkFields(type="FILM", title="Glass Harbor", metadata_state="VERIFIED")
    body = _run(db, AddWork(settings, data), editor.actor)
    assert body["releases"] == [] and body["revision"] == 1 and body["warnings"] == []
    assert [r["action"] for r in audit_rows(db)] == ["work.created"]
    with db.read() as s:
        assert search_index.find_drift(s) == []
    assert scalar(db, "SELECT count(*) FROM search_docs WHERE work_id = :i", i=body["id"]) == 1


def _release(name: str | None, work_ids: list[str]) -> ReleaseCreateRequest:
    return ReleaseCreateRequest.model_validate(
        {"display_name": name, "contents": [{"work_id": w} for w in work_ids]}
    )


def test_add_release_links_several_works_in_order(
    db: Database, settings: Settings, editor: SeededUser
) -> None:
    works = [insert_work(db, f"Ember Gate {n}", "FILM") for n in (1, 2, 3)]
    data = _release("Ember Gate Trilogy (box)", works)
    body = _run(db, AddRelease(settings, data), editor.actor, "POST /api/v1/releases")
    assert [(c["work"]["id"], c["sequence"]) for c in body["contents"]] == list(
        zip(works, (1, 2, 3), strict=True)
    )
    (row,) = audit_rows(db, action="release.created")
    assert row["work_id"] == works[0] and len(row["after"]["contents"]) == 3
    with db.read() as s:
        assert search_index.find_drift(s) == []  # every contained Work's document was refreshed


@pytest.mark.parametrize(
    ("work_ids", "status", "code"),
    [
        (["dup", "dup"], 422, "duplicate_release_content"),
        (["00000000-0000-4000-8000-000000000000"], 404, "NOT_FOUND"),
    ],
)
def test_add_release_invariants(
    db: Database,
    settings: Settings,
    editor: SeededUser,
    work_ids: list[str],
    status: int,
    code: str,
) -> None:
    if work_ids == ["dup", "dup"]:
        work = insert_work(db, "Twice")
        work_ids = [work, work]
    before = snapshot(db)
    with pytest.raises(AppError) as info:
        Pipeline(db).run(
            AddRelease(settings, _release(None, work_ids)),
            editor.actor,
            MutationOptions(operation="POST /api/v1/releases"),
        )
    assert info.value.status == status
    if status == 422:
        assert info.value.details["errors"][0]["code"] == code
    else:
        assert info.value.code == code
    assert snapshot(db) == before
