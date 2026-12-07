"""``GET /api/v1/search`` M1 subset (api-contract §8.9, D10, INV-30)."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from accession.db.session import Database
from accession.services import search_index
from tests.catalog_support import ENTRIES, SEARCH, new_entry
from tests.conftest import SeededUser, SetActor


@pytest.fixture
def as_editor(set_actor: SetActor, editor: SeededUser) -> SeededUser:
    set_actor(editor.actor)
    return editor


def _ids(client: TestClient, **params: Any) -> list[str]:
    r = client.get(SEARCH, params=params)
    assert r.status_code == 200, r.text
    return [i["id"] for i in r.json()["items"]]


def _titles(client: TestClient, **params: Any) -> list[str]:
    return [i["title"] for i in client.get(SEARCH, params=params).json()["items"]]


def test_created_entry_is_found_by_title_prefix_and_release_name(
    client: TestClient, db: Database, as_editor: SeededUser
) -> None:
    body = new_entry("The Lantern Keeper", release={"edition_name": "Moonlit Printing"})
    work_id = client.post(ENTRIES, json=body).json()["work"]["id"]
    assert _ids(client, q="lantern keeper") == [work_id]
    assert _ids(client, q="lant kee") == [work_id]  # each token prefix-matches
    assert _ids(client, q="moonlit") == [work_id]  # release names are indexed
    assert _ids(client, q="lantern zebra") == []  # all tokens must match
    item = client.get(SEARCH, params={"q": "lantern"}).json()["items"][0]
    assert item["release_count"] == 1 and item["owned_holding_count"] == 1
    assert item["ui_url"] == f"/works/{work_id}"
    with db.read() as session:
        assert search_index.find_drift(session) == []


def test_diacritics_and_case_are_folded(
    client: TestClient, catalog_db: Database, as_editor: SeededUser
) -> None:
    assert _titles(client, q="MAREES lentes") == ["Les Marées Lentes"]


def test_type_filter(client: TestClient, catalog_db: Database, as_editor: SeededUser) -> None:
    assert set(_titles(client, q="lantern")) == {"The Lantern Cartographer", "Paper Lanterns"}
    assert _titles(client, q="lantern", type="FILM") == ["Paper Lanterns"]
    assert _titles(client, q="lantern", type="BOOK,TV_SERIES") == ["The Lantern Cartographer"]
    r = client.get(SEARCH, params={"q": "lantern", "type": "GAME"})
    assert r.status_code == 422


def test_ranking_then_sort_key_then_id(
    client: TestClient, catalog_db: Database, as_editor: SeededUser
) -> None:
    titles = _titles(client, q="ember gate")
    assert sorted(titles) == ["Ember Gate: Ashfall", "Ember Gate: Dawnline", "Ember Gate: Ignition"]
    # equal bm25 scores fall back to the sort key (sort_title "Ember Gate 1 Ignition", ...)
    assert titles == ["Ember Gate: Ignition", "Ember Gate: Ashfall", "Ember Gate: Dawnline"]


def test_empty_query_lists_by_sort_key_and_paginates(
    client: TestClient, catalog_db: Database, as_editor: SeededUser
) -> None:
    everything = client.get(SEARCH).json()
    assert everything["total"] == 12
    assert client.get(SEARCH, params={"q": "   "}).json()["total"] == 12
    page = client.get(SEARCH, params={"limit": 4, "offset": 8}).json()
    assert page["limit"] == 4 and page["offset"] == 8 and page["total"] == 12
    assert [i["id"] for i in page["items"]] == [i["id"] for i in everything["items"][8:12]]
    hits = client.get(SEARCH, params={"q": "glass", "limit": 1}).json()
    assert hits["total"] == 1 and len(hits["items"]) == 1


@pytest.mark.parametrize(
    "q", ['"lantern', "lantern OR night", "lan*", "title:lantern", "-night", "NEAR(a b)"]
)
def test_fts_syntax_is_treated_as_text(
    client: TestClient, catalog_db: Database, as_editor: SeededUser, q: str
) -> None:
    r = client.get(SEARCH, params={"q": q})
    assert r.status_code == 200  # never an FTS5 syntax error


def test_operators_are_literals(
    client: TestClient, catalog_db: Database, as_editor: SeededUser
) -> None:
    # "OR" is a token that must match, so nothing has both "lantern" and "or"+"night"
    assert _titles(client, q="lantern OR night") == []


def test_query_without_tokens_matches_nothing(
    client: TestClient, catalog_db: Database, as_editor: SeededUser
) -> None:
    assert client.get(SEARCH, params={"q": "!!! ..."}).json() == {
        "items": [],
        "total": 0,
        "limit": 50,
        "offset": 0,
    }


def test_query_length_limit(client: TestClient, as_editor: SeededUser) -> None:
    assert client.get(SEARCH, params={"q": "a" * 200}).status_code == 200
    r = client.get(SEARCH, params={"q": "a" * 201})
    assert r.status_code == 422
    assert r.json()["error"]["details"]["errors"][0]["loc"] == ["query", "q"]


def test_creator_names_and_identifiers_are_searchable(
    client: TestClient, catalog_db: Database, as_editor: SeededUser
) -> None:
    """DB-002 extends the document with creators, series and identifiers (M2-07)."""
    lantern = "5219cb79-63bf-4387-b55b-91ef576a8e14"
    assert _ids(client, q="Mira Okonkwo-Hale") == [lantern]  # a work_creators fixture row
    assert _ids(client, q="9781000000108") == [lantern]  # its hardcover's ISBN-13
    assert _ids(client, q="1000000109") == [lantern]  # … and the derived ISBN-10
