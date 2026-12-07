"""``POST /api/v1/catalog-entries`` (M1-06, D20, api-contract §8.5)."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from slipcase.db.session import Database
from slipcase.errors import AppError, ErrorCode
from slipcase.services.app_settings import store_setting
from slipcase.services.catalog import entry_commands as commands
from tests.catalog_support import (
    ENTRIES,
    audit_rows,
    fts_rows,
    new_entry,
    scalar,
    snapshot,
)
from tests.conftest import SeededUser, SetActor
from tests.factory import insert_person, insert_work

PAPERBACK = "10ca850d-3581-4a2c-8a3a-2c1526195e01"  # fixture: The Lantern Cartographer
LANTERN = "5219cb79-63bf-4387-b55b-91ef576a8e14"
TRILOGY_RELEASE = "052886f1-b9f1-4a34-bda5-3ca954bff17b"
GLASS_HARBOR = "b60a236f-0ff6-4553-9625-5da8de2ae969"


@pytest.fixture
def as_editor(set_actor: SetActor, editor: SeededUser) -> SeededUser:
    set_actor(editor.actor)
    return editor


def _codes(response: Any) -> dict[tuple[str | int, ...], str]:
    return {tuple(e["loc"]): e["code"] for e in response.json()["error"]["details"]["errors"]}


# --------------------------------------------------------------------------- happy path


def test_one_transaction_creates_three_linked_records(
    client: TestClient, db: Database, as_editor: SeededUser
) -> None:
    before = snapshot(db)
    r = client.post(ENTRIES, json=new_entry())
    assert r.status_code == 201, r.text
    body = r.json()
    work, release, holding = body["work"], body["release"], body["holding"]
    assert r.headers["Location"] == f"/api/v1/holdings/{holding['id']}"
    assert body["created"] == {
        "work": True,
        "release": True,
        "holding": True,
        "additional_works": [],
    }
    # a new Release without formats is flagged (api-contract §8.11)
    assert [w["code"] for w in body["warnings"]] == ["FORMAT_NOT_VERIFIED"]
    assert "dry_run" not in body and "requires_review" not in body
    assert work == {
        "id": work["id"],
        "type": "BOOK",
        "title": "The Lantern Keeper",
        "metadata_state": "PROVISIONAL",
        "revision": 1,
        "ui_url": f"/works/{work['id']}",
    }
    assert release["label"] == "Paperback" and release["revision"] == 1
    assert holding["status"] == "OWNED" and holding["ownership_kind"] == "PHYSICAL"

    after = snapshot(db)
    for table in ("works", "releases", "release_contents", "holdings", "search_docs"):
        assert after[table] == before[table] + 1, table
    assert (
        scalar(
            db,
            "SELECT count(*) FROM release_contents WHERE release_id = :r AND work_id = :w "
            "AND sequence = 1 AND content_role = 'MAIN'",
            r=release["id"],
            w=work["id"],
        )
        == 1
    )
    assert (
        scalar(db, "SELECT release_id FROM holdings WHERE id = :h", h=holding["id"])
        == (release["id"])
    )
    # one audit row per entity, one command id, attributed to the editor
    rows = audit_rows(db)
    assert [r["action"] for r in rows] == ["work.created", "release.created", "holding.created"]
    assert len({r["command_id"] for r in rows}) == 1
    assert {r["actor_label"] for r in rows} == {"user:ben"}
    assert all(r["work_id"] == work["id"] for r in rows)
    assert rows[1]["after"]["contents"] == [
        {
            "work_id": work["id"],
            "sequence": 1,
            "content_role": "MAIN",
            "notes": None,
            "all_seasons_known": None,
            "season_coverage": [],
        }
    ]
    assert rows[2]["after"]["condition"] == "GOOD"


def test_defaults_and_actor_columns(
    client: TestClient, db: Database, as_editor: SeededUser
) -> None:
    body = new_entry(
        release={"metadata_state": "VERIFIED", "formats": [{"code": "PAPERBACK"}]},
        holding={"condition": None},
    )
    r = client.post(ENTRIES, json=body)
    assert r.status_code == 201
    work_id = r.json()["work"]["id"]
    assert r.json()["release"]["metadata_state"] == "VERIFIED"
    assert scalar(db, "SELECT metadata_state FROM works WHERE id = :i", i=work_id) == "PROVISIONAL"
    assert scalar(db, "SELECT created_by_actor FROM works WHERE id = :i", i=work_id) == "user:ben"
    assert scalar(db, "SELECT revision FROM works WHERE id = :i", i=work_id) == 1


def test_without_holding_location_is_the_release(
    client: TestClient, db: Database, as_editor: SeededUser
) -> None:
    r = client.post(ENTRIES, json=new_entry(with_holding=False))
    assert r.status_code == 201
    body = r.json()
    assert body["holding"] is None
    assert body["created"] == {
        "work": True,
        "release": True,
        "holding": False,
        "additional_works": [],
    }
    assert r.headers["Location"] == f"/api/v1/releases/{body['release']['id']}"
    assert snapshot(db)["holdings"] == 0


def test_text_is_trimmed_and_blank_optional_text_is_null(
    client: TestClient, db: Database, as_editor: SeededUser
) -> None:
    body = new_entry("  Spaced Title  ", release={"display_name": "   ", "edition_name": " 2nd "})
    r = client.post(ENTRIES, json=body)
    assert r.status_code == 201
    assert r.json()["work"]["title"] == "Spaced Title"
    release_id = r.json()["release"]["id"]
    assert scalar(db, "SELECT display_name FROM releases WHERE id = :i", i=release_id) is None
    assert r.json()["release"]["label"] == "2nd"


def test_unlabelled_release_shows_computed_label(client: TestClient, as_editor: SeededUser) -> None:
    body = new_entry(release={"display_name": None})
    r = client.post(ENTRIES, json=body)
    assert r.json()["release"]["label"] == "Unidentified release"


def test_absolute_ui_url_when_base_url_configured(
    client: TestClient, db: Database, as_editor: SeededUser
) -> None:
    with db.write() as s:
        store_setting(s, "base_url", "https://catalog.example.lan", actor_label="t", now="x")
    r = client.post(ENTRIES, json=new_entry())
    assert r.status_code == 201, r.text
    work_id = r.json()["work"]["id"]
    assert r.json()["work"]["ui_url"] == f"https://catalog.example.lan/works/{work_id}"


# --------------------------------------------------------------------------- matrix (§8.5)


def test_existing_work_new_release(
    client: TestClient, catalog_db: Database, as_editor: SeededUser
) -> None:
    body = {
        "work": {"mode": "existing", "work_id": LANTERN},
        "release": {"mode": "new", "edition_name": "Book club edition"},
        "holding": {"ownership_kind": "PHYSICAL"},
    }
    r = client.post(ENTRIES, json=body)
    assert r.status_code == 201, r.text
    assert r.json()["created"] == {
        "work": False,
        "release": True,
        "holding": True,
        "additional_works": [],
    }
    assert r.json()["work"]["id"] == LANTERN
    # the new edition name is in the Work's search document (release names are indexed)
    doc = dict((w, rel) for w, _t, rel in fts_rows(catalog_db))
    assert "Book club edition" in doc[LANTERN]
    assert scalar(catalog_db, "SELECT revision FROM works WHERE id = :i", i=LANTERN) == 1


def test_existing_work_existing_release_adds_a_copy_with_already_owned(
    client: TestClient, catalog_db: Database, as_editor: SeededUser
) -> None:
    body = {
        "work": {"mode": "existing", "work_id": LANTERN},
        "release": {"mode": "existing", "release_id": PAPERBACK},
        "holding": {"ownership_kind": "PHYSICAL", "condition": "FAIR", "notes": "Second copy"},
    }
    r = client.post(ENTRIES, json=body)
    assert r.status_code == 201
    assert r.json()["created"] == {
        "work": False,
        "release": False,
        "holding": True,
        "additional_works": [],
    }
    assert r.json()["warnings"] == [
        {
            "code": "ALREADY_OWNED",
            "message": "This release already has 1 owned copy.",
            "details": {"owned_count": 1},
        }
    ]
    assert scalar(catalog_db, "SELECT revision FROM releases WHERE id = :i", i=PAPERBACK) == 1


def test_work_omitted_existing_release_reports_first_content_work(
    client: TestClient, catalog_db: Database, as_editor: SeededUser
) -> None:
    body = {
        "release": {"mode": "existing", "release_id": TRILOGY_RELEASE},
        "holding": {"ownership_kind": "PHYSICAL"},
    }
    r = client.post(ENTRIES, json=body)
    assert r.status_code == 201
    assert r.json()["work"]["id"] == "118ef23e-9319-4dc9-ab2a-fd253735dc69"  # sequence 1
    assert r.json()["created"]["work"] is False


@pytest.mark.parametrize(
    ("body", "loc", "code"),
    [
        (
            {
                "work": {"mode": "new", "type": "BOOK", "title": "X"},
                "release": {"mode": "existing", "release_id": PAPERBACK},
                "holding": {"ownership_kind": "PHYSICAL"},
            },
            ("body", "work"),
            "work_release_mismatch",
        ),
        ({"release": {"mode": "new"}}, ("body", "work"), "release_requires_content"),
        (
            {
                "work": {"mode": "existing", "work_id": LANTERN},
                "release": {"mode": "existing", "release_id": PAPERBACK},
            },
            ("body", "holding"),
            "nothing_to_do",
        ),
        (
            {"release": {"mode": "existing", "release_id": PAPERBACK}},
            ("body", "holding"),
            "nothing_to_do",
        ),
        (
            {
                "work": {"mode": "existing", "work_id": GLASS_HARBOR},
                "release": {"mode": "existing", "release_id": PAPERBACK},
                "holding": {"ownership_kind": "PHYSICAL"},
            },
            ("body", "work", "work_id"),
            "release_does_not_contain_work",
        ),
    ],
    ids=[
        "new+existing",
        "omitted+new",
        "existing+existing-no-holding",
        "omitted+existing-no-holding",
        "no-content-link",
    ],
)
def test_invalid_matrix_rows(
    client: TestClient,
    catalog_db: Database,
    as_editor: SeededUser,
    body: dict[str, Any],
    loc: tuple[str, ...],
    code: str,
) -> None:
    before = snapshot(catalog_db)
    r = client.post(ENTRIES, json=body)
    assert r.status_code == 422, r.text
    assert _codes(r) == {loc: code}
    assert r.json()["error"]["details"]["reason"] == code
    assert snapshot(catalog_db) == before


@pytest.mark.parametrize(
    ("body", "resource"),
    [
        (
            {
                "work": {"mode": "existing", "work_id": "00000000-0000-4000-8000-000000000000"},
                "release": {"mode": "new"},
            },
            "work",
        ),
        (
            {
                "release": {
                    "mode": "existing",
                    "release_id": "00000000-0000-4000-8000-000000000000",
                },
                "holding": {"ownership_kind": "PHYSICAL"},
            },
            "release",
        ),
        (
            new_entry(holding={"owner_person_id": "00000000-0000-4000-8000-000000000000"}),
            "person",
        ),
    ],
)
def test_unknown_references_are_404(
    client: TestClient, db: Database, as_editor: SeededUser, body: dict[str, Any], resource: str
) -> None:
    before = snapshot(db)
    r = client.post(ENTRIES, json=body)
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "NOT_FOUND"
    assert r.json()["error"]["details"] == {
        "resource_type": resource,
        "id": "00000000-0000-4000-8000-000000000000",
    }
    assert snapshot(db) == before


def test_owner_person_is_linked(client: TestClient, db: Database, as_editor: SeededUser) -> None:
    person = insert_person(db, "Ada")
    r = client.post(ENTRIES, json=new_entry(holding={"owner_person_id": person.upper()}))
    assert r.status_code == 201  # ids are case-normalised
    holding_id = r.json()["holding"]["id"]
    assert scalar(db, "SELECT owner_person_id FROM holdings WHERE id = :i", i=holding_id) == person


# --------------------------------------------------------------------------- validation


@pytest.mark.parametrize(
    ("patch", "loc", "code"),
    [
        (
            {"holding": {"ownership_kind": "OWNED_FILE", "condition": "GOOD"}},
            ("body", "holding", "condition"),
            "condition_requires_physical",
        ),
        (
            {"holding": {"ownership_kind": "PHYSICAL", "purchase_amount_minor": 1899}},
            ("body", "holding", "currency_code"),
            "purchase_amount_and_currency_together",
        ),
        (
            {"holding": {"ownership_kind": "PHYSICAL", "currency_code": "USD"}},
            ("body", "holding", "purchase_amount_minor"),
            "purchase_amount_and_currency_together",
        ),
        (
            {
                "holding": {
                    "ownership_kind": "PHYSICAL",
                    "purchase_amount_minor": 5,
                    "currency_code": "ZZZ",
                }
            },
            ("body", "holding", "currency_code"),
            "unknown_currency_code",
        ),
        (
            {
                "holding": {
                    "ownership_kind": "PHYSICAL",
                    "purchase_amount_minor": -1,
                    "currency_code": "USD",
                }
            },
            ("body", "holding", "purchase_amount_minor"),
            "greater_than_equal",
        ),
        (
            {"holding": {"ownership_kind": "PHYSICAL", "acquired_on": "2026-02-30"}},
            ("body", "holding", "acquired_on"),
            "invalid_date",
        ),
        (
            {"holding": {"ownership_kind": "PHYSICAL", "acquired_on": 20261001}},
            ("body", "holding", "acquired_on"),
            "string_type",
        ),
        (
            {"holding": {"ownership_kind": "PHYSICAL", "status": "SOLD"}},
            ("body", "holding", "status"),
            "literal_error",
        ),
        (
            {"holding": {"ownership_kind": "PHYSICAL", "location_id": "x"}},
            ("body", "holding", "location_id"),
            "string_pattern_mismatch",
        ),
        (  # INV-06: condition applies only to physical copies
            {"holding": {"ownership_kind": "OWNED_FILE", "condition": "GOOD"}},
            ("body", "holding", "condition"),
            "condition_requires_physical",
        ),
        (  # INV-08: VERIFIED needs a format
            {"release": {"mode": "new", "metadata_state": "VERIFIED"}},
            ("body", "release", "formats"),
            "verified_release_requires_format",
        ),
        (
            {"release": {"mode": "new", "release_date": "1994-05-01"}},
            ("body", "release", "release_year"),
            "release_year_mismatch",
        ),
        (
            {"release": {"mode": "new", "release_year": 1993, "release_date": "1994-05-01"}},
            ("body", "release", "release_year"),
            "release_year_mismatch",
        ),
        (
            {"release": {"mode": "new", "cut": "BOOTLEG"}},
            ("body", "release", "cut"),
            "literal_error",
        ),
        (
            {"release": {"mode": "new", "language": "english language"}},
            ("body", "release", "language"),
            "invalid_language_tag",
        ),
        (
            {"release": {"mode": "new", "display_name": "x" * 301}},
            ("body", "release", "display_name"),
            "string_too_long",
        ),
        (
            {"release": {"mode": "new", "formats": [{"code": "LASERDISC"}]}},
            ("body", "release", "formats", 0, "code"),
            "unknown_format_code",
        ),
        (
            {"work": {"mode": "new", "type": "BOOK", "title": "   "}},
            ("body", "work", "title"),
            "string_too_short",
        ),
        (
            {"work": {"mode": "new", "type": "BOOK", "title": "x" * 501}},
            ("body", "work", "title"),
            "string_too_long",
        ),
        (
            {"work": {"mode": "new", "type": "GAME", "title": "X"}},
            ("body", "work", "type"),
            "literal_error",
        ),
        (
            {"work": {"mode": "new", "type": "BOOK", "title": "X", "original_year": 0}},
            ("body", "work", "original_year"),
            "greater_than_equal",
        ),
        (
            {"work": {"mode": "new", "type": "BOOK", "title": "X", "original_year": "1993"}},
            ("body", "work", "original_year"),
            "int_type",
        ),
        (
            {"work": {"mode": "existing", "work_id": "not-a-uuid"}},
            ("body", "work", "work_id"),
            "string_pattern_mismatch",
        ),
        (
            {"work": {"mode": "existing", "work_id": LANTERN, "title": "X"}},
            ("body", "work", "title"),
            "extra_forbidden",
        ),
        ({"work": {"mode": "copy"}}, ("body", "work"), "union_tag_invalid"),
    ],
)
def test_field_and_invariant_errors_create_nothing(
    client: TestClient,
    db: Database,
    as_editor: SeededUser,
    patch: dict[str, Any],
    loc: tuple[str, ...],
    code: str,
) -> None:
    body = new_entry() | patch
    before = snapshot(db)
    r = client.post(ENTRIES, json=body)
    assert r.status_code == 422, r.text
    assert loc in _codes(r), _codes(r)
    assert _codes(r)[loc] == code
    assert snapshot(db) == before


def test_unknown_top_level_field_and_query_parameter(
    client: TestClient, as_editor: SeededUser
) -> None:
    # (``confirmed_fields`` was the example until M4 made it a real field.)
    r = client.post(ENTRIES, json=new_entry() | {"provider_hints": []})
    assert r.status_code == 422 and _codes(r) == {("body", "provider_hints"): "extra_forbidden"}
    r = client.post(ENTRIES, json=new_entry(), params={"dryrun": "true"})
    assert r.status_code == 422
    assert _codes(r) == {("query", "dryrun"): "unknown_query_parameter"}
    r = client.post(ENTRIES, json=new_entry(), params={"dry_run": "yes"})
    assert r.status_code == 422


def test_acknowledge_duplicates_is_accepted(client: TestClient, as_editor: SeededUser) -> None:
    r = client.post(ENTRIES, json=new_entry() | {"acknowledge_duplicates": True})
    assert r.status_code == 201


def test_failure_after_staging_creates_nothing(
    client: TestClient, db: Database, as_editor: SeededUser, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Work and Release are staged, then the Holding step fails: the transaction rolls back."""
    before_fts = fts_rows(db)
    before = snapshot(db)

    def boom(*_args: Any, **_kw: Any) -> Any:
        raise AppError(422, ErrorCode.VALIDATION_FAILED, "injected failure")

    monkeypatch.setattr(commands, "_stage_holding", boom)
    r = client.post(ENTRIES, json=new_entry())
    assert r.status_code == 422
    assert snapshot(db) == before
    assert fts_rows(db) == before_fts


def test_database_constraint_failure_creates_nothing(
    client: TestClient, db: Database, as_editor: SeededUser, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A DB CHECK failure mid-command (here: an injected bad enum) rolls everything back."""
    original = commands._stage_holding

    def bad_kind(ctx: Any, release_id: str, data: Any, work_id: Any) -> Any:
        return original(ctx, release_id, data.model_copy(update={"status": "SOLD"}), work_id)

    monkeypatch.setattr(commands, "_stage_holding", bad_kind)
    before = snapshot(db)
    r = client.post(ENTRIES, json=new_entry())
    assert r.status_code == 422
    assert _codes(r) == {("body",): "constraint_violation"}
    assert snapshot(db) == before


# --------------------------------------------------------------------------- warnings


def test_possible_duplicate_work_warning(
    client: TestClient, db: Database, as_editor: SeededUser
) -> None:
    existing = insert_work(db, "The Lantern-Keeper!")
    insert_work(db, "The Lantern Keeper", "FILM")  # other type: not a duplicate
    r = client.post(ENTRIES, json=new_entry("the lantern keeper"))
    assert r.status_code == 201
    assert [w for w in r.json()["warnings"] if w["code"] != "FORMAT_NOT_VERIFIED"] == [
        {
            "code": "POSSIBLE_DUPLICATE_WORK",
            "message": "A Work of this type with the same title already exists.",
            "details": {"work_ids": [existing]},
        }
    ]


def test_already_owned_counts_only_owned_copies(
    client: TestClient, catalog_db: Database, as_editor: SeededUser
) -> None:
    # Night Freight's mass-market release has one LOST holding and nothing OWNED
    body = {
        "release": {"mode": "existing", "release_id": "da64b10f-a2a8-4bb1-b5af-dbad01094a18"},
        "holding": {"ownership_kind": "PHYSICAL"},
    }
    assert client.post(ENTRIES, json=body).json()["warnings"] == []
    second = client.post(ENTRIES, json=body).json()["warnings"]
    assert second[0]["details"] == {"owned_count": 1}
    third = client.post(ENTRIES, json=body).json()["warnings"]
    assert third[0]["message"] == "This release already has 2 owned copies."


# --------------------------------------------------------------------------- dry run


def test_dry_run_commits_nothing(client: TestClient, db: Database, as_editor: SeededUser) -> None:
    before, before_fts = snapshot(db), fts_rows(db)
    r = client.post(
        ENTRIES,
        json=new_entry(),
        params={"dry_run": "true"},
        headers={"Idempotency-Key": "dry-1"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["dry_run"] is True and body["requires_review"] is False and body["review"] is None
    assert body["created"] == {
        "work": True,
        "release": True,
        "holding": True,
        "additional_works": [],
    }
    assert body["work"]["title"] == "The Lantern Keeper"
    assert "Location" not in r.headers
    assert snapshot(db) == before  # no rows, no audit, no idempotency record, no FTS doc
    assert fts_rows(db) == before_fts
    # the key was not consumed: the real request with the same key creates the entry
    real = client.post(ENTRIES, json=new_entry(), headers={"Idempotency-Key": "dry-1"})
    assert real.status_code == 201
    assert real.json()["work"]["id"] != body["work"]["id"]  # dry-run ids are not reserved
    assert "Idempotent-Replayed" not in real.headers


def test_dry_run_reports_invariant_errors(client: TestClient, as_editor: SeededUser) -> None:
    r = client.post(ENTRIES, json={"release": {"mode": "new"}}, params={"dry_run": "true"})
    assert r.status_code == 422
    assert _codes(r) == {("body", "work"): "release_requires_content"}
