"""Search stays fast on a few thousand Works and uses its indexes (M2-07; plan §11 targets).

A synthetic household of :data:`WORKS` Works (each with a creator, a Release with a format and a
UPC, and most with a copy) is generated on top of the fixture. Timings are generous sanity
bounds, not benchmarks; the ``EXPLAIN QUERY PLAN`` assertions are the real guard against a
filter silently turning into a full scan.
"""

from __future__ import annotations

import statistics
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from accession.db.session import Database
from accession.domain.identifiers import gtin_check_digit
from accession.services import search_index
from accession.services.search import SearchSpec, compile_search, text_query
from tests.catalog_support import SEARCH
from tests.conftest import SeededUser, SetActor
from tests.factory import load_catalog_fixture

WORKS = 3000
NOW = "2026-01-05T12:00:00Z"
SHELVES = ("2ca6511e-d858-48a7-a314-e5f98b626dee", "b70ddfc3-150e-4243-a034-6a27027b0b7b")
LIVING_ROOM = "ae324156-7b7d-4bf0-aa29-0901fc76b493"
NAS = "7cbd20b3-7f84-474b-90d2-d298462f8116"
WORDS = ("amber", "basalt", "cinder", "delta", "ember", "fjord", "garnet", "harbor", "indigo")
FORMATS = ("DVD", "BLU_RAY", "PAPERBACK", "HARDCOVER", "UHD_4K_BLURAY")
TYPES = ("FILM", "FILM", "BOOK", "BOOK", "FILM")
#: Generous bound (seconds) on the **median** of :data:`RUNS` timings of one search over the
#: synthetic catalog. A median, because other suites share the machine and a single request can
#: be delayed by a scheduler hiccup; a real regression (a full scan) slows every run. The
#: 500 ms household target is measured at 10,000 Works by ``make perf`` (docs/performance.md).
BUDGET = 1.0
RUNS = 5


def _upc(i: int) -> str:
    body = f"04{i:09d}"
    return body + gtin_check_digit(body)


def _actor(n: str) -> dict[str, Any]:
    return {"created_by_actor": "user:perf", "created_at": NOW, "id": n}


def _generate(db: Database) -> None:
    rows: dict[str, list[dict[str, Any]]] = {
        "works": [],
        "work_creators": [],
        "releases": [],
        "release_contents": [],
        "release_formats": [],
        "identifiers": [],
        "holdings": [],
    }
    for i in range(WORKS):
        w, r = f"00000000-0000-4000-8000-{i:012d}", f"00000000-0000-4000-9000-{i:012d}"
        word = WORDS[i % len(WORDS)]
        fmt = FORMATS[i % len(FORMATS)]
        rows["works"].append(
            {
                **_actor(w),
                "type": TYPES[i % len(TYPES)],
                "title": f"Synthetic {word} {i}",
                "original_year": 1950 + i % 70,
                "metadata_state": "VERIFIED",
                "modified_by_actor": "user:perf",
                "updated_at": NOW,
            }
        )
        rows["work_creators"].append(
            {
                "id": f"00000000-0000-4000-a000-{i:012d}",
                "work_id": w,
                "name": f"Author {i % 97}",
                "role": "AUTHOR",
                "position": 0,
                "created_at": NOW,
            }
        )
        rows["releases"].append(
            {
                **_actor(r),
                "display_name": f"{word} {fmt.lower()} edition",
                "metadata_state": "VERIFIED",
                "modified_by_actor": "user:perf",
                "updated_at": NOW,
            }
        )
        rows["release_contents"].append(
            {
                "id": f"00000000-0000-4000-b000-{i:012d}",
                "release_id": r,
                "work_id": w,
                "sequence": 1,
                "content_role": "MAIN",
                "created_at": NOW,
            }
        )
        rows["release_formats"].append(
            {
                "id": f"00000000-0000-4000-c000-{i:012d}",
                "release_id": r,
                "format_code": fmt,
                "quantity": 1,
                "position": 1,
                "created_at": NOW,
            }
        )
        upc = _upc(i)
        rows["identifiers"].append(
            {
                **_actor(f"00000000-0000-4000-d000-{i:012d}"),
                "release_id": r,
                "scheme": "UPC_A",
                "input_scheme": "UPC_A",
                "raw_value": upc,
                "normalized_value": upc,
                "match_key": "00" + upc,
                "source": "MANUAL_ENTRY",
                "validation_state": "VALID",
            }
        )
        if i % 4:  # three quarters are owned
            physical = i % 8 != 1
            rows["holdings"].append(
                {
                    **_actor(f"00000000-0000-4000-e000-{i:012d}"),
                    "release_id": r,
                    "ownership_kind": "PHYSICAL" if physical else "OWNED_FILE",
                    "location_id": SHELVES[i % 2] if physical else None,
                    "digital_provider_id": None if physical else NAS,
                    "status": "OWNED" if i % 10 else "NO_LONGER_OWNED",
                    "modified_by_actor": "user:perf",
                    "updated_at": NOW,
                }
            )
    with db.write() as session:
        for table, items in rows.items():
            columns = sorted({c for item in items for c in item})
            stmt = text(
                f"INSERT INTO {table} ({', '.join(columns)}) "
                f"VALUES ({', '.join(':' + c for c in columns)})"
            )
            session.execute(stmt, [{c: item.get(c) for c in columns} for item in items])
        search_index.rebuild(session)


@pytest.fixture
def big_catalog(db: Database, set_actor: SetActor, editor: SeededUser) -> Database:
    load_catalog_fixture(db)
    _generate(db)
    set_actor(editor.actor)
    return db


SCENARIOS: list[dict[str, Any]] = [
    {},
    {"q": "ember"},
    {"q": "synthetic amber 12"},
    {"q": _upc(1234)},
    {"q": "0" + _upc(1234)},  # EAN-13 spelling of the UPC-A
    {"identifier": "0" + _upc(42)},
    {"creator": "author 5"},
    {"type": "FILM", "owned_formats_only": "DVD"},
    {"format": "DVD", "location_id": LIVING_ROOM},
    {"ownership_kind": "OWNED_FILE", "digital_provider_id": NAS},
    {"owned": "false", "sort": "-year"},
    {"missing": "identifiers"},
    {"year_from": 1990, "year_to": 1995, "sort": "year", "limit": 200},
    {"q": "harbor", "type": "BOOK", "owned": "true", "offset": 100},
    {"q": "ember", "owned": "true"},  # FTS plus an ownership set (M8-06: used to cost ~0.5 s)
    {"q": "delta", "location_id": LIVING_ROOM, "format": "DVD"},
    {"q": "garnet", "owned_formats_only": "DVD", "type": "FILM"},
]


def test_searches_answer_within_budget(client: TestClient, big_catalog: Database) -> None:
    for params in SCENARIOS:
        client.get(SEARCH, params=params)  # warm-up: statement and page caches
        timings: list[float] = []
        for _ in range(RUNS):
            started = time.perf_counter()
            r = client.get(SEARCH, params=params)
            timings.append(time.perf_counter() - started)
            assert r.status_code == 200, (params, r.text)
        assert statistics.median(timings) < BUDGET, (params, timings)
    page = client.get(SEARCH, params={"q": "0" + _upc(1234)}).json()
    assert [i["title"] for i in page["items"]] == [f"Synthetic {WORDS[1234 % len(WORDS)]} 1234"]
    assert page["items"][0]["matched_on"] == ["identifiers"]
    films_dvd = client.get(SEARCH, params={"type": "FILM", "owned_formats_only": "DVD"}).json()
    assert films_dvd["total"] > 100
    assert client.get(SEARCH).json()["total"] == WORKS + 12


def _plan(db: Database, spec: SearchSpec) -> str:
    compiled = compile_search(spec)
    with db.read() as session:
        rows = session.execute(
            text(f"EXPLAIN QUERY PLAN {compiled.page_sql}"), compiled.params
        ).all()
    return "\n".join(str(r[-1]) for r in rows)


def test_query_plans_use_the_indexes(big_catalog: Database) -> None:
    # ownership filters are one uncorrelated set, built once (not once per Work)
    owned = _plan(big_catalog, SearchSpec(owned=True, ownership_kinds=("PHYSICAL",)))
    assert "LIST SUBQUERY" in owned and "CORRELATED" not in owned
    assert "sqlite_autoindex_release_contents" in owned

    shelf = _plan(big_catalog, SearchSpec(location_ids=SHELVES, formats=("DVD",)))
    assert "ix_holdings_location_id" in shelf

    ident = _plan(big_catalog, SearchSpec(identifier_keys=("00" + _upc(7),)))
    assert "ix_identifiers_match_key" in ident

    fts = _plan(big_catalog, SearchSpec(text=text_query("ember"), sort="relevance"))
    assert "VIRTUAL TABLE INDEX" in fts

    by_type = _plan(big_catalog, SearchSpec(types=("BOOK",)))
    assert "ix_works_type_sort" in by_type
    assert "TEMP B-TREE" not in by_type  # the index already gives the title order

    present = _plan(big_catalog, SearchSpec(formats=("DVD",)))
    assert "ix_release_formats_format_code" in present

    # a text match drives the plan: set conditions are filters on its rows, never the loop that
    # probes the FTS table once per owned Work (0.5 s at 10,000 Works)
    for spec in (
        SearchSpec(text=text_query("ember"), owned=True, sort="relevance"),
        SearchSpec(text=text_query("ember"), owned_formats_only=("DVD",), sort="relevance"),
        SearchSpec(text=text_query("ember"), missing=("identifiers",), sort="relevance"),
    ):
        plan = _plan(big_catalog, spec)
        assert "SEARCH d USING INTEGER PRIMARY KEY" in plan, plan
        assert "sqlite_autoindex_search_docs_1" not in plan, plan

    formats_only = _plan(big_catalog, SearchSpec(owned_formats_only=("DVD",)))
    assert "SCAN rf" not in formats_only and "SCAN release_formats" not in formats_only
