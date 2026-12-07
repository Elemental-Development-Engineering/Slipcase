"""Synthetic household catalog for the M8-06 load test: 10,000 Works and 20,000 Holdings.

Run from ``backend/`` (it needs the backend's virtualenv)::

    cd backend && DATA_DIR=/tmp/accession-perf/data uv run python ../scripts/perf/seed.py

Writes into the ``DATA_DIR`` database, which must be empty or absent (it is migrated first). Never
point it at real data: it refuses a database that already has Works, and the data is plainly
synthetic. Deterministic: the same ``--seed`` gives the same rows, ids and timestamps.

How the rows get in: the reference data (3 people, users ``admin_demo``/``editor_demo``, 7
locations, 2 digital providers) comes from the test fixture loader; the 10k Works, their Releases,
Release contents and formats, creators, identifiers, Holdings, activity sessions and the audit trail
are bulk ``INSERT``s that follow the storage contract (the same shape ``test_search_performance.py``
uses; the domain path costs ~5-10 ms a write and would take well over the budget for ~60k rows),
and the FTS index is then built by the real ``search_index.rebuild`` (drift is asserted at the end).
The benchmark's writers do go through the real mutation pipeline over HTTP.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

BACKEND = Path(__file__).resolve().parents[2] / "backend"
sys.path.insert(0, str(BACKEND))

from sqlalchemy import text  # noqa: E402

from accession.config import load_settings  # noqa: E402
from accession.db.engine import create_db_engine  # noqa: E402
from accession.db.migrations import upgrade_to_head  # noqa: E402
from accession.db.session import Database  # noqa: E402
from accession.domain.identifiers import gtin_check_digit  # noqa: E402
from accession.services import search_index  # noqa: E402
from tests.factory import load_catalog_fixture  # noqa: E402

WORKS_TARGET = 10_000
HOLDINGS_TARGET = 20_000
ACTOR = "user:admin_demo"

#: Fixture ids (tests/fixtures/catalog/catalog.json).
PEOPLE = (
    "bfd112fa-1663-41d2-b6b2-59b7ff3cad03",  # Avery Quill
    "d5dc1093-c940-4faf-81b5-8c8dd7fc1aeb",  # Blake Marlowe
    "1bd74023-9547-48fc-9d75-7791307949cd",  # Casey Thorn
)
PHYSICAL_LOCATIONS = (  # Living Room, Bookcase A, Shelf 1, Shelf 2, Office, Media Cabinet
    "ae324156-7b7d-4bf0-aa29-0901fc76b493",
    "2ca6511e-d858-48a7-a314-e5f98b626dee",
    "b70ddfc3-150e-4243-a034-6a27027b0b7b",
)
NAS = "7cbd20b3-7f84-474b-90d2-d298462f8116"
STOREFRONT = "b5d2dee5-6da6-4a30-af8b-625d4076de0b"

WORDS = (
    "amber basalt cinder delta ember fjord garnet harbor indigo juniper kestrel lantern meadow "
    "nimbus orchard paragon quartz raven saffron tundra umber velvet willow xenon yarrow zephyr "
    "atlas beacon cobalt dune echo flint glacier hollow iris jasper kelp lagoon mirage nectar "
    "obsidian pebble quill ridge summit thistle upland vesper wren yonder zenith aurora bramble "
    "canyon driftwood estuary foxglove gable heron isle jetty knoll lichen moor nettle ocean "
    "prairie quarry reef sable timber vale wharf ivory copper silver crimson hidden last "
    "second silent burning broken distant electric forgotten golden hungry iron little midnight "
    "northern paper quiet restless scarlet thousand wandering winter summer autumn river mountain "
    "garden station kingdom orchid memory shadow signal voyage archive harvest lighthouse mosaic "
    "parable relic sparrow trail tower"
).split()
GIVEN = (
    "Ada Ben Cleo Dara Eli Fay Gus Hana Ivo Jun Kai Lena Milo Nora Omar Pia Quin Rhea Sol Tess "
    "Uma Vic Wes Xia Yara Zane Anya Bram Cass Dev Esme Finn Gia Hugo Isla Jory Kira Leo Maya Nico"
).split()
FAMILY = (
    "Abbott Barlow Castillo Dunmore Everett Farrow Gallagher Hartwell Iverson Jarvis Kowalski "
    "Lindqvist Marchetti Nakamura Okafor Pemberton Quincy Rasmussen Sandoval Thackeray Underhill "
    "Vasquez Whitlock Yamada Zielinski Ashdown Brightwell Calloway Dalgleish Ellery Fontaine"
).split()
PUBLISHERS = "Northfield Press|Lanternlight Books|Harbor & Reed|Cinder Pictures|Basalt Home Video|Delta Studios".split(
    "|"
)

BOOK_FORMATS = (("PAPERBACK", 55), ("HARDCOVER", 35), ("MASS_MARKET_PAPERBACK", 10))
VIDEO_FORMATS = (("DVD", 40), ("BLU_RAY", 40), ("UHD_4K_BLURAY", 20))


def _pick(rng: random.Random, weighted: tuple[tuple[str, int], ...]) -> str:
    return rng.choices([v for v, _ in weighted], [w for _, w in weighted])[0]


class Gen:
    def __init__(self, seed: int) -> None:
        self.rng = random.Random(seed)
        self.base = datetime(2023, 1, 1, tzinfo=UTC)
        self.span = (datetime(2026, 10, 1, tzinfo=UTC) - self.base).total_seconds()
        self.rows: dict[str, list[dict[str, Any]]] = {
            t: []
            for t in (
                "works",
                "work_creators",
                "releases",
                "release_contents",
                "release_formats",
                "release_season_coverage",
                "identifiers",
                "holdings",
                "activity_sessions",
                "audit_events",
            )
        }
        self.creators = [f"{self.rng.choice(GIVEN)} {self.rng.choice(FAMILY)}" for _ in range(1500)]
        self.used_titles: set[str] = set()
        self.used_codes: set[str] = set()

    def uid(self) -> str:
        return str(uuid.UUID(int=self.rng.getrandbits(128), version=4))

    def stamp(self) -> str:
        t = self.base + timedelta(seconds=self.rng.random() * self.span)
        return t.strftime("%Y-%m-%dT%H:%M:%SZ")

    def title(self) -> str:
        while True:
            n = self.rng.choice((2, 2, 3, 3, 4))
            words = [self.rng.choice(WORDS) for _ in range(n)]
            t = " ".join(words).title()
            if self.rng.random() < 0.25:
                t = "The " + t
            if t not in self.used_titles:
                self.used_titles.add(t)
                return t

    def code(self, prefix: str, length: int) -> str:
        """A check-digit-valid GTIN-ish code, unique across the dataset."""
        while True:
            body = prefix + "".join(
                str(self.rng.randrange(10)) for _ in range(length - 1 - len(prefix))
            )
            full = body + gtin_check_digit(body)
            if full not in self.used_codes:
                self.used_codes.add(full)
                return full

    def audit(
        self,
        action: str,
        entity: str,
        entity_id: str,
        at: str,
        *,
        work: str | None,
        person: str | None = None,
        after: dict[str, Any] | None = None,
    ) -> None:
        self.rows["audit_events"].append(
            {
                "id": self.uid(),
                "occurred_at": at,
                "command_id": self.uid(),
                "actor_kind": "user",
                "actor_id": "admin_demo",
                "actor_label": ACTOR,
                "action": action,
                "entity_type": entity,
                "entity_id": entity_id,
                "work_id": work,
                "person_id": person,
                "after": json.dumps(after or {}),
                "summary": f"{action} {entity}",
            }
        )

    def build(self) -> None:
        rng = self.rng
        releases: list[tuple[str, str, str]] = []  # (release id, work id, kind: BOOK|VIDEO)
        for _ in range(WORKS_TARGET):
            wtype = rng.choices(["BOOK", "FILM", "TV_SERIES"], [45, 42, 13])[0]
            wid, created = self.uid(), self.stamp()
            state = rng.choices(["VERIFIED", "PROVISIONAL", "NEEDS_VERIFICATION"], [85, 10, 5])[0]
            year = rng.randint(1925, 2026)
            self.rows["works"].append(
                {
                    "id": wid, "type": wtype, "title": self.title(), "original_year": year,
                    "primary_language": rng.choice(["en", "en", "en", "fr", "de", "ja"]),
                    "metadata_state": state, "created_by_actor": ACTOR, "modified_by_actor": ACTOR,
                    "created_at": created, "updated_at": created,
                }
            )  # fmt: skip
            self.audit(
                "create", "work", wid, created, work=wid, after={"title": "…", "type": wtype}
            )
            roles = ("AUTHOR",) if wtype == "BOOK" else ("DIRECTOR", "WRITER")
            for pos, name in enumerate(rng.sample(self.creators, rng.choice((1, 1, 2, 3)))):
                self.rows["work_creators"].append(
                    {"id": self.uid(), "work_id": wid, "name": name, "role": roles[min(pos, len(roles) - 1)], "position": pos, "created_at": created}
                )  # fmt: skip
            kind = "BOOK" if wtype == "BOOK" else "VIDEO"
            n_releases = 2 if rng.random() < 0.18 else 1  # a second edition for ~18 %
            for edition in range(n_releases):
                rid = self.uid()
                fmt = _pick(rng, BOOK_FORMATS if kind == "BOOK" else VIDEO_FORMATS)
                self.rows["releases"].append(
                    {
                        "id": rid, "display_name": f"{fmt.replace('_', ' ').title()} edition" + (" (reissue)" if edition else ""),
                        "publisher_or_studio": rng.choice(PUBLISHERS), "release_year": min(2026, year + rng.randint(0, 30)),
                        "metadata_state": state, "created_by_actor": ACTOR, "modified_by_actor": ACTOR,
                        "created_at": created, "updated_at": created,
                    }
                )  # fmt: skip
                cid = self.uid()
                self.rows["release_contents"].append(
                    {"id": cid, "release_id": rid, "work_id": wid, "sequence": 1, "content_role": "MAIN", "created_at": created}
                )  # fmt: skip
                self.rows["release_formats"].append(
                    {"id": self.uid(), "release_id": rid, "format_code": fmt, "quantity": 1, "position": 1, "created_at": created}
                )  # fmt: skip
                if wtype == "TV_SERIES":
                    for season in range(1, rng.randint(2, 6)):
                        self.rows["release_season_coverage"].append(
                            {"id": self.uid(), "release_content_id": cid, "season_number": season, "coverage_status": "COMPLETE", "verified": 1, "created_at": created}
                        )  # fmt: skip
                if rng.random() < 0.9:  # ~10 % have no barcode (the "missing identifiers" filter)
                    if kind == "BOOK":
                        value, scheme, symb = self.code("978", 13), "ISBN_13", "EAN_13"
                    else:
                        value, scheme, symb = self.code("0", 12), "UPC_A", "UPC_A"
                    self.rows["identifiers"].append(
                        {
                            "id": self.uid(), "release_id": rid, "scheme": scheme, "input_scheme": scheme,
                            "raw_value": value, "normalized_value": value, "match_key": value.rjust(14, "0"),
                            "symbology": symb, "source": rng.choice(["OPTICAL_SCAN", "MANUAL_ENTRY"]),
                            "validation_state": "VALID", "created_by_actor": ACTOR, "created_at": created,
                        }
                    )  # fmt: skip
                releases.append((rid, wid, kind))
        self._holdings(releases)
        self._activity()

    def _holdings(self, releases: list[tuple[str, str, str]]) -> None:
        rng = self.rng
        # ~95 % of releases are owned at least once; the remaining copies go to random owned releases.
        owned = [r for r in releases if rng.random() < 0.95]
        picks = list(owned)
        while len(picks) < HOLDINGS_TARGET:
            picks.append(rng.choice(owned))
        rng.shuffle(picks)
        for rid, wid, kind in picks[:HOLDINGS_TARGET]:
            created = self.stamp()
            hid = self.uid()
            roll = rng.random()
            row: dict[str, Any] = {
                "id": hid, "release_id": rid, "owner_person_id": rng.choice(PEOPLE) if rng.random() < 0.6 else None,
                "status": rng.choices(["OWNED", "NO_LONGER_OWNED", "LOST"], [93, 5, 2])[0],
                "created_by_actor": ACTOR, "modified_by_actor": ACTOR, "created_at": created, "updated_at": created,
            }  # fmt: skip
            if kind == "BOOK" and roll < 0.12 or kind == "VIDEO" and roll < 0.18:
                row |= {"ownership_kind": "OWNED_FILE", "digital_provider_id": NAS}
            elif roll < 0.22:
                row |= {
                    "ownership_kind": "STOREFRONT_ENTITLEMENT",
                    "digital_provider_id": STOREFRONT,
                }
            else:
                row |= {
                    "ownership_kind": "PHYSICAL",
                    "location_id": rng.choice(PHYSICAL_LOCATIONS),
                    "condition": rng.choice(["NEW", "GOOD", "GOOD", "FAIR"]),
                }
            self.rows["holdings"].append(row)
            self.audit("create", "holding", hid, created, work=wid, after={"release_id": "…"})

    def _activity(self) -> None:
        rng = self.rng
        works = self.rows["works"]
        for person in PEOPLE:
            open_works: set[str] = set()
            for _ in range(1100):
                w = rng.choice(works)
                read = w["type"] == "BOOK"
                state = rng.choices(
                    ["COMPLETED", "READING", "WANT_TO_READ", "DID_NOT_FINISH"] if read else ["COMPLETED", "WATCHING", "PLAN_TO_WATCH", "STOPPED"],
                    [70, 8, 15, 7],
                )[0]  # fmt: skip
                if state not in ("COMPLETED", "DID_NOT_FINISH", "STOPPED"):
                    if w["id"] in open_works:  # one open session per (person, work)
                        continue
                    open_works.add(w["id"])
                start = self.base + timedelta(days=rng.randint(0, 1300))
                done = state in ("COMPLETED", "DID_NOT_FINISH", "STOPPED")
                started = (
                    None if state in ("WANT_TO_READ", "PLAN_TO_WATCH") else start.date().isoformat()
                )
                sid, at = self.uid(), self.stamp()
                self.rows["activity_sessions"].append(
                    {
                        "id": sid, "person_id": person, "work_id": w["id"], "activity_type": "READ" if read else "WATCH",
                        "state": state, "started_on": started,
                        "completed_on": (start + timedelta(days=rng.randint(0, 40))).date().isoformat() if done and started else None,
                        "created_by_actor": ACTOR, "modified_by_actor": ACTOR, "created_at": at, "updated_at": at,
                    }
                )  # fmt: skip
                self.audit(
                    "create",
                    "activity_session",
                    sid,
                    at,
                    work=w["id"],
                    person=person,
                    after={"state": state},
                )


def insert_all(db: Database, rows: dict[str, list[dict[str, Any]]]) -> None:
    with db.write() as session:
        for table, items in rows.items():
            if not items:
                continue
            columns = sorted({c for item in items for c in item})
            stmt = text(
                f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join(':' + c for c in columns)})"
            )
            for start in range(0, len(items), 5000):
                session.execute(
                    stmt,
                    [{c: item.get(c) for c in columns} for item in items[start : start + 5000]],
                )
            print(f"  {table:<26}{len(items):>7}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seed", type=int, default=20261107)
    args = parser.parse_args()
    settings = load_settings()
    path = settings.database_path
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_db_engine(path)
    upgrade_to_head(engine, db_path=path, snapshot_dir=None)
    db = Database(engine)
    try:
        with db.read() as session:
            existing = session.execute(text("SELECT count(*) FROM works")).scalar_one()
        if existing:
            print(f"perf seed: refusing, {path} already has {existing} works", file=sys.stderr)
            return 1
        started = time.perf_counter()
        # Reference data only (people, users, locations, providers): the fixture's works are dropped
        # below so that the totals are exactly WORKS_TARGET / HOLDINGS_TARGET.
        load_catalog_fixture(db)
        with db.write() as session:
            session.execute(text("DELETE FROM search_index"))
            session.execute(text("DELETE FROM search_docs"))
            for table in (
                "activity_sessions",
                "holdings",
                "identifiers",
                "release_season_coverage",
                "release_formats",
                "release_contents",
                "series_members",
                "series_groups",
                "work_creators",
                "releases",
                "works",
            ):
                session.execute(text(f"DELETE FROM {table}"))
            session.execute(text("DELETE FROM audit_events"))
        gen = Gen(args.seed)
        gen.build()
        print(
            f"perf seed: generated in {time.perf_counter() - started:.1f}s, inserting", flush=True
        )
        insert_all(db, gen.rows)
        with db.write() as session:
            search_index.rebuild(
                session
            )  # no ANALYZE: the app never runs it, so neither does the seed
        with db.read() as session:
            drift = search_index.find_drift(session)
            fk = session.execute(text("PRAGMA foreign_key_check")).all()
            counts = {
                t: session.execute(text(f"SELECT count(*) FROM {t}")).scalar_one()
                for t in (
                    "works",
                    "releases",
                    "holdings",
                    "identifiers",
                    "activity_sessions",
                    "audit_events",
                    "search_docs",
                )
            }
        if drift or fk:
            print(
                f"perf seed: FAILED consistency (drift={len(drift)}, fk={len(fk)})", file=sys.stderr
            )
            return 1
        print(f"perf seed: done in {time.perf_counter() - started:.1f}s {counts}")
        return 0
    finally:
        db.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
