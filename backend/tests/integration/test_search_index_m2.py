"""The DB-002 search document stays in sync and recovers (M2-07 verify; D10, INV-30, ADR-0004).

"Fixture search and index recovery match the DB": the documents equal a fresh build from the
canonical rows, every write keeps them current, and a dropped or corrupted index rebuilt with
``accession-admin reindex`` answers every query exactly as before.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from accession.admin import cli
from accession.config import Settings
from accession.db.session import Database
from accession.domain.clock import new_id
from accession.services import search_index
from tests.catalog_support import HOLDINGS, RELEASES, SEARCH, WORKS
from tests.conftest import SeededUser, SetActor

LANTERN = "5219cb79-63bf-4387-b55b-91ef576a8e14"
EMBER_ASHFALL = "00d4df6d-5963-4c71-93f2-79b9878c6f31"
TRILOGY_BOX = "052886f1-b9f1-4a34-bda5-3ca954bff17b"
PAPER_LANTERNS_DVD = "dd849054-a14c-4553-9af9-bb898f61f010"

#: A cross-section of the search surface: text over every column, identifiers in several
#: spellings, and the structured filters (which never depend on the index).
QUERIES: list[dict[str, Any]] = [
    {},
    {"q": "lantern"},
    {"q": "ember gate"},
    {"q": "noor"},
    {"q": "Greta"},
    {"q": "paperback"},
    {"q": "0085000000229"},
    {"q": "1-00-000010-9"},
    {"q": "OL90001W"},
    {"q": "marees"},
    {"creator": "halvorsen"},
    {"q": "glass", "format": "DVD"},
    {"owned_formats_only": "DVD"},
    {"type": "FILM", "owned": "true", "sort": "-year"},
    {"identifier": "087000000193"},
]


def _results(client: TestClient) -> list[list[tuple[str, tuple[str, ...]]]]:
    out = []
    for params in QUERIES:
        r = client.get(SEARCH, params=params)
        assert r.status_code == 200, (params, r.text)
        out.append([(i["id"], tuple(i["matched_on"])) for i in r.json()["items"]])
    return out


def _document(db: Database, work_id: str) -> dict[str, list[str]]:
    with db.read() as s:
        row = s.execute(
            text(
                "SELECT i.title, i.creators, i.series, i.releases, i.identifiers "
                "FROM search_docs d JOIN search_index i ON i.rowid = d.doc_rowid "
                "WHERE d.work_id = :id"
            ),
            {"id": work_id},
        ).one()
    return {c: (v.split("\n") if v else []) for c, v in zip(search_index.COLUMNS, row, strict=True)}


@pytest.fixture
def as_editor(set_actor: SetActor, editor: SeededUser, catalog_db: Database) -> SeededUser:
    set_actor(editor.actor)
    return editor


def test_document_columns_for_the_fixture(catalog_db: Database) -> None:
    doc = _document(catalog_db, LANTERN)
    assert doc["title"] == ["The Lantern Cartographer", "Lantern Cartographer, The"]
    assert doc["creators"] == ["Mira Okonkwo-Hale"]
    assert "The Lantern Cartographer (hardcover)" in doc["releases"]
    assert "First edition" in doc["releases"]
    # normalised values, the derived ISBN-10 and the GTIN-14 match key; provider IDs too
    assert {"9781000000108", "1000000109", "09781000000108", "OL90001W", "OL90001M"} <= set(
        doc["identifiers"]
    )
    # a Work in a box set carries the box's identifiers
    assert {"15010000000551", "5010000000554", "05010000000554"} <= set(
        _document(catalog_db, EMBER_ASHFALL)["identifiers"]
    )
    with catalog_db.read() as s:
        assert search_index.find_drift(s) == []


def test_series_are_in_the_document(catalog_db: Database) -> None:
    group = new_id()
    with catalog_db.write() as s:
        s.execute(
            text(
                "INSERT INTO series_groups (id, name, kind) VALUES (:id, 'Cartography Cycle', "
                "'BOOK_SERIES')"
            ),
            {"id": group},
        )
        s.execute(
            text("INSERT INTO series_members (id, series_group_id, work_id) VALUES (:i, :g, :w)"),
            {"i": new_id(), "g": group, "w": LANTERN},
        )
        assert search_index.find_drift(s) == [LANTERN]  # a write outside the service drifts
        search_index.refresh_works(s, [LANTERN])
        assert search_index.find_drift(s) == []
    assert _document(catalog_db, LANTERN)["series"] == ["Cartography Cycle"]


def test_writes_keep_every_touched_document_current(
    client: TestClient, as_editor: SeededUser, catalog_db: Database
) -> None:
    def search_ids(q: str) -> list[str]:
        return [i["id"] for i in client.get(SEARCH, params={"q": q}).json()["items"]]

    r = client.patch(
        f"{WORKS}/{LANTERN}", json={"title": "The Lantern Surveyor"}, headers={"If-Match": '"1"'}
    )
    assert r.status_code == 200, r.text
    assert search_ids("surveyor") == [LANTERN]
    assert search_ids("cartographer") == [LANTERN]  # still in the unchanged sort title
    # a Release rename refreshes every Work it contains (the trilogy box: three Works)
    rel = client.get(f"{RELEASES}/{TRILOGY_BOX}").json()
    r = client.patch(
        f"{RELEASES}/{TRILOGY_BOX}",
        json={"display_name": "Emberlight Collection"},
        headers={"If-Match": f'"{rel["revision"]}"'},
    )
    assert r.status_code == 200, r.text
    assert len(search_ids("emberlight")) == 3
    r = client.post(HOLDINGS, json={"release_id": PAPER_LANTERNS_DVD, "ownership_kind": "PHYSICAL"})
    assert r.status_code == 201
    with catalog_db.read() as s:
        assert search_index.find_drift(s) == []


@pytest.fixture
def env(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("BACKUP_DIR", str(settings.backup_dir))
    return settings


def _doctor_search_status(capsys: pytest.CaptureFixture[str]) -> str:
    assert cli.main(["doctor", "--json"]) == 0
    checks = {c["name"]: c for c in json.loads(capsys.readouterr().out)}
    status: str = checks["search_index"]["status"]
    return status


def _corrupt_everything(db: Database) -> None:
    with db.write() as s:
        # a stale document: the Lantern's text replaced with something else
        rowid = s.execute(
            text("SELECT doc_rowid FROM search_docs WHERE work_id = :id"), {"id": LANTERN}
        ).scalar_one()
        s.execute(text("DELETE FROM search_index WHERE rowid = :r"), {"r": rowid})
        s.execute(
            text(
                "INSERT INTO search_index (rowid, title, creators, series, releases, identifiers) "
                "VALUES (:r, 'garbage', '', '', '', '')"
            ),
            {"r": rowid},
        )
        # a missing document and an orphaned FTS row
        s.execute(
            text(
                "DELETE FROM search_index WHERE rowid = (SELECT doc_rowid FROM search_docs "
                "WHERE work_id = :id)"
            ),
            {"id": EMBER_ASHFALL},
        )
        s.execute(
            text(
                "INSERT INTO search_index (rowid, title, creators, series, releases, identifiers) "
                "VALUES (999999, 'orphan', '', '', '', '')"
            )
        )


@pytest.mark.parametrize("damage", ["drop", "corrupt"])
def test_index_recovery_matches_the_database(
    client: TestClient,
    as_editor: SeededUser,
    catalog_db: Database,
    env: Settings,
    capsys: pytest.CaptureFixture[str],
    damage: str,
) -> None:
    before = _results(client)
    assert _doctor_search_status(capsys) == "ok"
    if damage == "drop":
        with catalog_db.write() as s:
            s.execute(text("DELETE FROM search_index"))
            s.execute(text("DELETE FROM search_docs"))
    else:
        _corrupt_everything(catalog_db)
    assert _results(client) != before  # the damage is visible to search
    with catalog_db.read() as s:
        drift = search_index.find_drift(s)
    assert drift  # … and to the drift check
    assert _doctor_search_status(capsys) == "warn"
    assert cli.main(["reindex"]) == 0
    assert "reindexed 12 work(s)" in capsys.readouterr().out
    assert _doctor_search_status(capsys) == "ok"
    assert _results(client) == before
