"""Works, Releases and Holdings routes (M1-06; api-contract §4, §8.6-§8.8, D5, INV-23)."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from slipcase.db.session import Database
from tests.catalog_support import (
    ENTRIES,
    HOLDINGS,
    RELEASES,
    SEARCH,
    WORKS,
    audit_rows,
    fts_rows,
    new_entry,
    scalar,
    snapshot,
)
from tests.conftest import SeededUser, SetActor
from tests.factory import insert_person, insert_work

LANTERN = "5219cb79-63bf-4387-b55b-91ef576a8e14"
HARDCOVER = "c42f58f4-2497-4b2c-9a44-9f547018da2b"
PAPERBACK = "10ca850d-3581-4a2c-8a3a-2c1526195e01"
PAPERBACK_COPY = "f28b0f84-54fe-4a0b-9426-84ea22bf9152"
TRILOGY_RELEASE = "052886f1-b9f1-4a34-bda5-3ca954bff17b"
UNKNOWN = "00000000-0000-4000-8000-000000000000"


@pytest.fixture
def as_editor(set_actor: SetActor, editor: SeededUser) -> SeededUser:
    set_actor(editor.actor)
    return editor


def _codes(response: Any) -> dict[tuple[str | int, ...], str]:
    return {tuple(e["loc"]): e["code"] for e in response.json()["error"]["details"]["errors"]}


def _entry(client: TestClient, **kw: Any) -> dict[str, Any]:
    r = client.post(ENTRIES, json=new_entry(**kw))
    assert r.status_code == 201, r.text
    body: dict[str, Any] = r.json()
    return body


# --------------------------------------------------------------------------- GET works


def test_work_detail_with_release_summaries_and_etag(
    client: TestClient, catalog_db: Database, as_editor: SeededUser
) -> None:
    r = client.get(f"{WORKS}/{LANTERN}")
    assert r.status_code == 200
    assert r.headers["ETag"] == '"1"'
    body = r.json()
    assert body["title"] == "The Lantern Cartographer"
    assert body["sort_title"] == "Lantern Cartographer, The"
    assert body["created_by"] == body["modified_by"]
    assert [rel["id"] for rel in body["releases"]] == [HARDCOVER, PAPERBACK]  # by release_year
    hard = body["releases"][0]
    assert [f["code"] for f in hard.pop("formats")] == ["HARDCOVER"]
    assert "9781000000108" in {i["normalized_value"] for i in hard.pop("identifiers")}
    assert hard.pop("coverage_label") is None
    assert hard.pop("ui_url") == f"/releases/{HARDCOVER}"
    assert hard == {
        "id": HARDCOVER,
        "label": "The Lantern Cartographer (hardcover)",
        "display_name": "The Lantern Cartographer (hardcover)",
        "edition_name": hard["edition_name"],
        "release_year": hard["release_year"],
        "metadata_state": "VERIFIED",
        "owned_holding_count": 2,
        "revision": 1,
    }
    assert body["owned_holding_count"] == 3
    assert body["ui_url"] == f"/works/{LANTERN}"


def test_unknown_resources_are_404(client: TestClient, db: Database, as_editor: SeededUser) -> None:
    for path, kind in ((WORKS, "work"), (RELEASES, "release"), (HOLDINGS, "holding")):
        r = client.get(f"{path}/{UNKNOWN}")
        assert r.status_code == 404
        assert r.json()["error"]["details"] == {"resource_type": kind, "id": UNKNOWN}
        assert client.get(f"{path}/not-an-id").status_code == 404


def test_list_works_sorted_by_sort_key_with_pagination(
    client: TestClient, catalog_db: Database, as_editor: SeededUser
) -> None:
    full = client.get(WORKS, params={"limit": 200}).json()
    assert full["total"] == 12 and full["limit"] == 200 and full["offset"] == 0
    keys = [(i["sort_title"] or i["title"]).casefold() for i in full["items"]]
    assert keys == sorted(keys)
    pages = [client.get(WORKS, params={"limit": 5, "offset": o}).json() for o in (0, 5, 10)]
    assert [len(p["items"]) for p in pages] == [5, 5, 2]
    assert all(p["total"] == 12 for p in pages)
    assert [i["id"] for p in pages for i in p["items"]] == [i["id"] for i in full["items"]]
    assert client.get(WORKS, params={"offset": 50}).json()["items"] == []
    station = next(i for i in full["items"] if i["title"] == "Station Nine")
    assert station["release_count"] == 4 and station["owned_holding_count"] == 2


def test_list_works_filters_and_sorts(
    client: TestClient, catalog_db: Database, as_editor: SeededUser
) -> None:
    films = client.get(WORKS, params={"type": "FILM"}).json()
    assert films["total"] == 7 and {i["type"] for i in films["items"]} == {"FILM"}
    both = client.get(WORKS, params={"type": "BOOK,TV_SERIES"}).json()
    assert both["total"] == 5
    states = client.get(WORKS, params={"metadata_state": "VERIFIED"}).json()
    assert {i["metadata_state"] for i in states["items"]} == {"VERIFIED"}
    desc = client.get(WORKS, params={"sort": "-title", "limit": 200}).json()["items"]
    asc = client.get(WORKS, params={"sort": "title", "limit": 200}).json()["items"]
    assert [i["id"] for i in desc] == [i["id"] for i in reversed(asc)]
    newest = _entry(client, title="Brand New")["work"]["id"]
    assert client.get(WORKS, params={"sort": "-created_at"}).json()["items"][0]["id"] == newest
    assert client.get(WORKS, params={"sort": "-updated_at"}).json()["items"][0]["id"] == newest


@pytest.mark.parametrize(
    ("params", "loc", "code"),
    [
        ({"limit": 201}, ("query", "limit"), "less_than_equal"),
        ({"limit": 0}, ("query", "limit"), "greater_than_equal"),
        ({"offset": -1}, ("query", "offset"), "greater_than_equal"),
        ({"type": "BOOK,GAME"}, ("query", "type"), "invalid_type"),
        ({"metadata_state": "KNOWN"}, ("query", "metadata_state"), "invalid_metadata_state"),
        ({"sort": "year"}, ("query", "sort"), "literal_error"),
    ],
)
def test_list_works_rejects_bad_parameters(
    client: TestClient,
    as_editor: SeededUser,
    params: dict[str, Any],
    loc: tuple[str, ...],
    code: str,
) -> None:
    r = client.get(WORKS, params=params)
    assert r.status_code == 422
    assert _codes(r) == {loc: code}


# --------------------------------------------------------------------------- PATCH works


def test_patch_work_bumps_revision_once_and_audits(
    client: TestClient, db: Database, as_editor: SeededUser
) -> None:
    work_id = _entry(client)["work"]["id"]
    r = client.patch(
        f"{WORKS}/{work_id}",
        json={"sort_title": "Lantern Keeper, The", "original_year": 1992},
        headers={"If-Match": '"1"'},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["revision"] == 2 and body["warnings"] == []
    assert body["sort_title"] == "Lantern Keeper, The" and body["original_year"] == 1992
    assert body["modified_by"] == "user:ben"
    assert "dry_run" not in body
    row = audit_rows(db, action="work.updated")[0]
    assert row["before"] == {"original_year": 1993, "sort_title": None}
    assert row["after"] == {"original_year": 1992, "sort_title": "Lantern Keeper, The"}
    assert client.get(f"{WORKS}/{work_id}").headers["ETag"] == '"2"'


def test_patch_merge_semantics_null_clears(client: TestClient, as_editor: SeededUser) -> None:
    work_id = _entry(client)["work"]["id"]
    r = client.patch(
        f"{WORKS}/{work_id}",
        json={"original_year": None, "primary_language": "pt-BR"},
        headers={"If-Match": '"1"', "Content-Type": "application/merge-patch+json"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["original_year"] is None and r.json()["primary_language"] == "pt-BR"
    assert r.json()["title"] == "The Lantern Keeper"  # absent = unchanged


def test_patch_body_expected_revision(client: TestClient, as_editor: SeededUser) -> None:
    work_id = _entry(client)["work"]["id"]
    r = client.patch(f"{WORKS}/{work_id}", json={"title": "Renamed", "expected_revision": 1})
    assert r.status_code == 200 and r.json()["revision"] == 2


@pytest.mark.parametrize(
    ("headers", "body", "status", "code"),
    [
        ({}, {"title": "X"}, 428, "PRECONDITION_REQUIRED"),
        ({"If-Match": '"7"'}, {"title": "X"}, 409, "REVISION_CONFLICT"),
        ({}, {"title": "X", "expected_revision": 3}, 409, "REVISION_CONFLICT"),
        ({"If-Match": "1"}, {"title": "X"}, 422, "invalid_if_match"),
        ({"If-Match": 'W/"1"'}, {"title": "X"}, 422, "weak_validator_not_allowed"),
        ({"If-Match": "*"}, {"title": "X"}, 422, "invalid_if_match"),
        (
            {"If-Match": '"1"'},
            {"title": "X", "expected_revision": 2},
            422,
            "revision_precondition_mismatch",
        ),
        ({"If-Match": '"1"'}, {}, 422, "nothing_to_do"),
        ({"If-Match": '"1"'}, {"title": None}, 422, "null_not_allowed"),
        ({"If-Match": '"1"'}, {"metadata_state": None}, 422, "null_not_allowed"),
        ({"If-Match": '"1"'}, {"id": "x"}, 422, "extra_forbidden"),
    ],
)
def test_patch_work_preconditions_and_validation_write_nothing(
    client: TestClient,
    db: Database,
    as_editor: SeededUser,
    headers: dict[str, str],
    body: dict[str, Any],
    status: int,
    code: str,
) -> None:
    work_id = _entry(client)["work"]["id"]
    before = snapshot(db)
    r = client.patch(f"{WORKS}/{work_id}", json=body, headers=headers)
    assert r.status_code == status, r.text
    error = r.json()["error"]
    if status == 422:
        assert code in {e["code"] for e in error["details"]["errors"]}
    else:
        assert error["code"] == code
        assert error["details"]["current_revision"] == 1
    if status == 409:
        assert error["details"]["current"]["id"] == work_id
        assert error["details"]["current"]["revision"] == 1
        assert error["hint"].endswith('If-Match: "1".')
    assert snapshot(db) == before
    assert scalar(db, "SELECT revision FROM works WHERE id = :i", i=work_id) == 1


def test_patch_unknown_work_is_404(client: TestClient, as_editor: SeededUser) -> None:
    r = client.patch(f"{WORKS}/{UNKNOWN}", json={"title": "X"}, headers={"If-Match": '"1"'})
    assert r.status_code == 404


def test_patch_work_type_is_allowed_in_db001(client: TestClient, as_editor: SeededUser) -> None:
    """INV-24's blockers (activity sessions, season coverage) do not exist before DB-002/005."""
    work_id = _entry(client)["work"]["id"]
    r = client.patch(f"{WORKS}/{work_id}", json={"type": "FILM"}, headers={"If-Match": '"1"'})
    assert r.status_code == 200 and r.json()["type"] == "FILM"


def test_patch_with_unchanged_values_is_a_true_no_op(
    client: TestClient, db: Database, as_editor: SeededUser
) -> None:
    """R1-21: same values → 200 with the unchanged resource, no revision bump, no audit row."""
    work_id = _entry(client)["work"]["id"]
    current = client.get(f"{WORKS}/{work_id}").json()
    before = snapshot(db)
    r = client.patch(
        f"{WORKS}/{work_id}",
        json={"title": "The Lantern Keeper", "original_year": current["original_year"]},
        headers={"If-Match": '"1"'},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["revision"] == 1 and body["warnings"] == []
    # Write responses never carry personal history (api-contract §12.1 A15).
    assert body["activity"] is None and current["activity"] == []
    assert {k: v for k, v in body.items() if k not in ("warnings", "activity")} == {
        k: v for k, v in current.items() if k != "activity"
    }
    assert snapshot(db) == before
    assert audit_rows(db, action="work.updated") == []
    # The precondition still applies to a no-op.
    stale = client.patch(
        f"{WORKS}/{work_id}", json={"title": "The Lantern Keeper"}, headers={"If-Match": '"9"'}
    )
    assert stale.status_code == 409


def test_patch_partial_no_op_audits_only_changed_fields(
    client: TestClient, db: Database, as_editor: SeededUser
) -> None:
    work_id = _entry(client)["work"]["id"]
    r = client.patch(
        f"{WORKS}/{work_id}",
        json={"title": "The Lantern Keeper", "original_year": 1990},
        headers={"If-Match": '"1"'},
    )
    assert r.status_code == 200 and r.json()["revision"] == 2
    row = audit_rows(db, action="work.updated")[0]
    assert row["before"] == {"original_year": 1993} and row["after"] == {"original_year": 1990}


def test_no_op_patch_release_and_holding(
    client: TestClient, catalog_db: Database, as_editor: SeededUser
) -> None:
    release = client.get(f"{RELEASES}/{PAPERBACK}").json()
    holding = client.get(f"{HOLDINGS}/{PAPERBACK_COPY}").json()
    before = snapshot(catalog_db)
    r = client.patch(
        f"{RELEASES}/{PAPERBACK}",
        json={"edition_name": release["edition_name"], "release_year": release["release_year"]},
        headers={"If-Match": f'"{release["revision"]}"'},
    )
    assert r.status_code == 200, r.text
    assert r.json()["revision"] == release["revision"]
    r = client.patch(
        f"{HOLDINGS}/{PAPERBACK_COPY}",
        json={"status": holding["status"], "notes": holding["notes"]},
        headers={"If-Match": f'"{holding["revision"]}"'},
    )
    assert r.status_code == 200, r.text
    assert r.json()["revision"] == holding["revision"]
    assert snapshot(catalog_db) == before


def test_no_op_patch_with_idempotency_key_stores_and_replays_the_response(
    client: TestClient, db: Database, as_editor: SeededUser
) -> None:
    work_id = _entry(client)["work"]["id"]
    before = snapshot(db)
    headers = {"If-Match": '"1"', "Idempotency-Key": "no-op-patch-1"}
    first = client.patch(
        f"{WORKS}/{work_id}", json={"title": "The Lantern Keeper"}, headers=headers
    )
    assert first.status_code == 200 and first.json()["revision"] == 1
    after = snapshot(db)
    assert after["idempotency_records"] == before["idempotency_records"] + 1
    assert {k: v for k, v in after.items() if k != "idempotency_records"} == {
        k: v for k, v in before.items() if k != "idempotency_records"
    }
    again = client.patch(
        f"{WORKS}/{work_id}", json={"title": "The Lantern Keeper"}, headers=headers
    )
    assert again.status_code == 200
    assert again.headers["Idempotent-Replayed"] == "true"
    assert again.json() == first.json()


def test_title_change_refreshes_search(
    client: TestClient, db: Database, as_editor: SeededUser
) -> None:
    work_id = _entry(client)["work"]["id"]
    client.patch(f"{WORKS}/{work_id}", json={"title": "Moonwater"}, headers={"If-Match": '"1"'})
    assert [i["id"] for i in client.get(SEARCH, params={"q": "moonwater"}).json()["items"]] == [
        work_id
    ]
    assert client.get(SEARCH, params={"q": "lantern keeper"}).json()["total"] == 0


def test_patch_dry_run_changes_nothing(
    client: TestClient, db: Database, as_editor: SeededUser
) -> None:
    work_id = _entry(client)["work"]["id"]
    before, before_fts = snapshot(db), fts_rows(db)
    r = client.patch(
        f"{WORKS}/{work_id}",
        json={"title": "Moonwater"},
        params={"dry_run": "true"},
        headers={"If-Match": '"1"'},
    )
    assert r.status_code == 200
    assert r.json()["title"] == "Moonwater" and r.json()["revision"] == 2
    assert r.json()["dry_run"] is True
    assert snapshot(db) == before and fts_rows(db) == before_fts
    assert scalar(db, "SELECT title FROM works WHERE id = :i", i=work_id) == "The Lantern Keeper"


# --------------------------------------------------------------------------- releases


def test_release_detail_contents_and_holdings(
    client: TestClient, catalog_db: Database, as_editor: SeededUser
) -> None:
    r = client.get(f"{RELEASES}/{TRILOGY_RELEASE}")
    assert r.status_code == 200 and r.headers["ETag"] == '"1"'
    body = r.json()
    assert [c["sequence"] for c in body["contents"]] == [1, 2, 3]
    assert body["contents"][0]["work"] == {
        "id": "118ef23e-9319-4dc9-ab2a-fd253735dc69",
        "type": "FILM",
        "title": "Ember Gate: Ignition",
        "cover": None,
    }
    assert body["holdings"] == [
        {
            "id": "8e8b1116-878c-4379-b5b3-a4f2cf09eb59",
            "ownership_kind": "PHYSICAL",
            "status": "OWNED",
            "condition": "NEW",
            "owner_person": {
                "id": "bfd112fa-1663-41d2-b6b2-59b7ff3cad03",
                "display_name": "Avery Quill",
            },
            "location": {
                "id": "4293e712-28b8-4450-8599-b99178efe767",
                "name": "Media Cabinet",
                "path": ["Fictional House", "Office", "Media Cabinet"],
            },
            "digital_provider": None,
            "revision": 1,
            "ui_url": "/holdings/8e8b1116-878c-4379-b5b3-a4f2cf09eb59",
        }
    ]
    assert body["ui_url"] == f"/releases/{TRILOGY_RELEASE}"


def test_patch_release_scalars_and_search_by_release_name(
    client: TestClient, db: Database, as_editor: SeededUser
) -> None:
    entry = _entry(client)
    release_id, work_id = entry["release"]["id"], entry["work"]["id"]
    r = client.patch(
        f"{RELEASES}/{release_id}",
        json={
            "edition_name": "Anniversary printing",
            "release_date": "1994-03-01",
            "cut": "UNKNOWN",
            "metadata_state": "VERIFIED",
            "formats": [{"code": "PAPERBACK"}],  # INV-08: VERIFIED needs a format
        },
        headers={"If-Match": '"1"'},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["revision"] == 2 and body["release_date"] == "1994-03-01"
    assert body["metadata_state"] == "VERIFIED" and body["warnings"] == []
    hits = client.get(SEARCH, params={"q": "anniversary"}).json()["items"]
    assert [h["id"] for h in hits] == [work_id]
    row = audit_rows(db, action="release.updated")[0]
    assert row["work_id"] == work_id and row["entity_id"] == release_id
    assert scalar(db, "SELECT revision FROM works WHERE id = :i", i=work_id) == 1


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"release_date": "1995-01-01"}, "release_year_mismatch"),
        ({"release_year": None, "release_date": "1994-01-01"}, "release_year_mismatch"),
        ({"release_date": "1994-13-01"}, "invalid_date"),
        ({"contents": []}, "too_short"),  # INV-01: a Release keeps >=1 content
        ({"formats": [{"code": "CUSTOM_NOPE"}]}, "unknown_format_code"),
        ({"metadata_state": "VERIFIED"}, "verified_release_requires_format"),  # INV-08
        ({"metadata_state": None}, "null_not_allowed"),
        ({}, "nothing_to_do"),
    ],
)
def test_patch_release_validation(
    client: TestClient, db: Database, as_editor: SeededUser, body: dict[str, Any], code: str
) -> None:
    release_id = _entry(client)["release"]["id"]
    before = snapshot(db)
    r = client.patch(f"{RELEASES}/{release_id}", json=body, headers={"If-Match": '"1"'})
    assert r.status_code == 422
    assert code in set(_codes(r).values())
    assert snapshot(db) == before


def test_patch_release_stale_revision(client: TestClient, as_editor: SeededUser) -> None:
    release_id = _entry(client)["release"]["id"]
    r = client.patch(f"{RELEASES}/{release_id}", json={"notes": "x"}, headers={"If-Match": '"2"'})
    assert r.status_code == 409
    assert r.json()["error"]["details"]["current"]["contents"][0]["sequence"] == 1


# --------------------------------------------------------------------------- holdings


def test_post_holding_creates_a_copy(
    client: TestClient, catalog_db: Database, as_editor: SeededUser
) -> None:
    person = insert_person(catalog_db, "Dana")
    body = {
        "release_id": PAPERBACK,
        "ownership_kind": "PHYSICAL",
        "owner_person_id": person,
        "condition": "FAIR",
        "acquired_on": "2026-10-01",
        "purchase_amount_minor": 1899,
        "currency_code": "USD",
        "notes": "Second copy, garage",
    }
    r = client.post(HOLDINGS, json=body)
    assert r.status_code == 201, r.text
    holding = r.json()
    assert r.headers["Location"] == f"/api/v1/holdings/{holding['id']}"
    assert holding["release"] == {"id": PAPERBACK, "label": "The Lantern Cartographer (paperback)"}
    assert holding["works"] == [
        {"id": LANTERN, "type": "BOOK", "title": "The Lantern Cartographer", "cover": None}
    ]
    assert holding["owner_person"] == {"id": person, "display_name": "Dana"}
    assert holding["status"] == "OWNED" and holding["revision"] == 1
    assert holding["purchase_amount_minor"] == 1899 and holding["currency_code"] == "USD"
    assert holding["created_by"] == "user:ben"
    assert [w["code"] for w in holding["warnings"]] == ["ALREADY_OWNED"]
    got = client.get(f"{HOLDINGS}/{holding['id']}")
    assert got.headers["ETag"] == '"1"'
    assert got.json() == {k: v for k, v in holding.items() if k != "warnings"}
    assert audit_rows(catalog_db, action="holding.created")[0]["work_id"] == LANTERN


@pytest.mark.parametrize(
    ("body", "status", "code"),
    [
        ({"release_id": UNKNOWN, "ownership_kind": "PHYSICAL"}, 404, "NOT_FOUND"),
        ({"release_id": PAPERBACK}, 422, "missing"),
        (
            {"release_id": PAPERBACK, "ownership_kind": "PHYSICAL", "owner_person_id": UNKNOWN},
            404,
            "NOT_FOUND",
        ),
        (
            {
                "release_id": PAPERBACK,
                "ownership_kind": "STOREFRONT_ENTITLEMENT",
                "condition": "NEW",
            },
            422,
            "condition_requires_physical",
        ),
        (
            {
                "release_id": PAPERBACK,
                "ownership_kind": "PHYSICAL",
                "currency_code": "usd",
                "purchase_amount_minor": 1,
            },
            422,
            "string_pattern_mismatch",
        ),
    ],
)
def test_post_holding_errors_write_nothing(
    client: TestClient,
    catalog_db: Database,
    as_editor: SeededUser,
    body: dict[str, Any],
    status: int,
    code: str,
) -> None:
    before = snapshot(catalog_db)
    r = client.post(HOLDINGS, json=body)
    assert r.status_code == status, r.text
    if status == 422:
        assert code in set(_codes(r).values())
    else:
        assert r.json()["error"]["code"] == code
    assert snapshot(catalog_db) == before


def test_holding_status_moves_freely_and_every_move_is_audited(
    client: TestClient, catalog_db: Database, as_editor: SeededUser
) -> None:
    revision = 1
    for status in ("LOST", "OWNED", "NO_LONGER_OWNED", "OWNED"):
        r = client.patch(
            f"{HOLDINGS}/{PAPERBACK_COPY}",
            json={"status": status},
            headers={"If-Match": f'"{revision}"'},
        )
        assert r.status_code == 200, r.text
        revision += 1
        assert r.json()["status"] == status and r.json()["revision"] == revision
    rows = audit_rows(catalog_db, action="holding.updated")
    assert [(r["before"]["status"], r["after"]["status"]) for r in rows] == [
        ("OWNED", "LOST"),
        ("LOST", "OWNED"),
        ("OWNED", "NO_LONGER_OWNED"),
        ("NO_LONGER_OWNED", "OWNED"),
    ]
    assert rows[0]["summary"] == "Holding status OWNED → LOST"
    assert client.delete(f"{HOLDINGS}/{PAPERBACK_COPY}").status_code == 405  # never deleted


def test_patch_holding_fields_and_release_correction(
    client: TestClient, catalog_db: Database, as_editor: SeededUser
) -> None:
    r = client.patch(
        f"{HOLDINGS}/{PAPERBACK_COPY}",
        json={
            "release_id": HARDCOVER,
            "condition": None,
            "purchase_amount_minor": 500,
            "currency_code": "EUR",
            "notes": "Was filed under the wrong edition",
        },
        headers={"If-Match": '"1"'},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["release"]["id"] == HARDCOVER and body["condition"] is None
    assert body["currency_code"] == "EUR" and body["revision"] == 2
    row = audit_rows(catalog_db, action="holding.updated")[0]
    assert row["before"]["release_id"] == PAPERBACK and row["after"]["release_id"] == HARDCOVER


@pytest.mark.parametrize(
    ("body", "status", "code"),
    [
        (  # the copy keeps its shelf location: INV-04 for the resulting row
            {"ownership_kind": "OWNED_FILE", "condition": None},
            422,
            "location_requires_physical",
        ),
        ({"currency_code": None}, 422, "purchase_amount_and_currency_together"),
        ({"release_id": UNKNOWN}, 404, "NOT_FOUND"),
        ({"owner_person_id": UNKNOWN}, 404, "NOT_FOUND"),
        ({"status": None}, 422, "null_not_allowed"),
        ({"release_id": None}, 422, "null_not_allowed"),
        ({"location_id": UNKNOWN}, 404, "NOT_FOUND"),
    ],
)
def test_patch_holding_errors(
    client: TestClient,
    catalog_db: Database,
    as_editor: SeededUser,
    body: dict[str, Any],
    status: int,
    code: str,
) -> None:
    before = snapshot(catalog_db)
    r = client.patch(f"{HOLDINGS}/{PAPERBACK_COPY}", json=body, headers={"If-Match": '"1"'})
    assert r.status_code == status, r.text
    if status == 422:
        assert code in set(_codes(r).values())
    else:
        assert r.json()["error"]["code"] == code
    assert snapshot(catalog_db) == before


def test_patch_holding_same_kind_is_allowed(
    client: TestClient, catalog_db: Database, as_editor: SeededUser
) -> None:
    r = client.patch(
        f"{HOLDINGS}/{PAPERBACK_COPY}",
        json={"ownership_kind": "PHYSICAL", "notes": "checked"},
        headers={"If-Match": '"1"'},
    )
    assert r.status_code == 200


def test_owned_counts_follow_holding_status(
    client: TestClient, catalog_db: Database, as_editor: SeededUser
) -> None:
    def owned() -> int:
        return int(client.get(f"{WORKS}/{LANTERN}").json()["owned_holding_count"])

    assert owned() == 3
    client.patch(
        f"{HOLDINGS}/{PAPERBACK_COPY}", json={"status": "LOST"}, headers={"If-Match": '"1"'}
    )
    assert owned() == 2


def test_empty_work_has_no_releases(
    client: TestClient, db: Database, as_editor: SeededUser
) -> None:
    work_id = insert_work(db, "Orphan")  # INV-02: a Work may have zero Releases
    body = client.get(f"{WORKS}/{work_id}").json()
    assert body["releases"] == [] and body["owned_holding_count"] == 0
