"""M2 catalog writes through the API: optimistic locking, duplicates, moves, identifiers and the
reference resources (api-contract §8.12-§8.20; plan M2-09)."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from accession.db.session import Database
from tests.catalog_support import audit_rows, scalar, snapshot
from tests.conftest import SeededUser, SetActor
from tests.factory import agent_actor
from tests.integration.m2_api import (
    API,
    codes,
    get,
    holding,
    location,
    ok,
    provider,
    release,
    upc,
    work,
)

UNKNOWN = "00000000-0000-4000-8000-000000000000"


@pytest.fixture
def as_editor(set_actor: SetActor, editor: SeededUser) -> SeededUser:
    set_actor(editor.actor)
    return editor


def _film(client: TestClient) -> tuple[str, dict[str, Any]]:
    w = work(client, "FILM", "Orchard Field")
    return w, release(
        client, [w], display_name="DVD", formats=["DVD"], identifiers=[upc("099999000016")]
    )


# --------------------------------------------------------------------------- M2-09 locking


@pytest.mark.usefixtures("no_review")  # M6 approval of a stale proposal: test_proposals_api
def test_concurrent_human_and_agent_patch_conflict_instead_of_losing_data(
    client: TestClient, set_actor: SetActor, editor: SeededUser
) -> None:
    set_actor(editor.actor)
    w, rel = _film(client)
    human_etag = client.get(f"{API}/works/{w}").headers["ETag"]
    release_etag = client.get(f"{API}/releases/{rel['id']}").headers["ETag"]

    set_actor(agent_actor(editor.id, editor.username))
    agent = client.patch(
        f"{API}/works/{w}", json={"description": "Agent summary"}, headers={"If-Match": human_etag}
    )
    assert ok(agent, 200)["revision"] == 2
    agent_rel = client.patch(
        f"{API}/releases/{rel['id']}",
        json={"formats": [{"code": "DVD", "quantity": 2}]},
        headers={"If-Match": release_etag},
    )
    assert ok(agent_rel, 200)["formats"][0]["quantity"] == 2

    set_actor(editor.actor)
    human = client.patch(
        f"{API}/works/{w}", json={"description": "Human summary"}, headers={"If-Match": human_etag}
    )
    assert human.status_code == 409
    err = human.json()["error"]
    assert err["code"] == "REVISION_CONFLICT"
    assert err["details"]["current_revision"] == 2
    assert err["details"]["current"]["description"] == "Agent summary"
    human_rel = client.patch(
        f"{API}/releases/{rel['id']}",
        json={"formats": [{"code": "BLU_RAY", "quantity": 1}]},
        headers={"If-Match": release_etag},
    )
    assert human_rel.status_code == 409
    # nothing was lost: the agent's writes stand
    assert get(client, f"/works/{w}")["description"] == "Agent summary"
    assert [f["code"] for f in get(client, f"/releases/{rel['id']}")["formats"]] == ["DVD"]


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/works/{work}", {"description": "x"}),
        ("/releases/{release}", {"notes": "x"}),
        ("/holdings/{holding}", {"notes": "x"}),
        ("/locations/{location}", {"notes": "x"}),
        ("/digital-providers/{provider}", {"notes": "x"}),
    ],
)
def test_patch_without_precondition_is_428(
    client: TestClient, as_editor: SeededUser, path: str, body: dict[str, Any]
) -> None:
    w, rel = _film(client)
    ids = {
        "work": w,
        "release": rel["id"],
        "holding": holding(client, rel["id"]),
        "location": location(client, "Office"),
        "provider": provider(client, "Home NAS", "LOCAL_STORAGE"),
    }
    r = client.patch(API + path.format(**ids), json=body)
    assert r.status_code == 428, r.text
    assert r.json()["error"]["code"] == "PRECONDITION_REQUIRED"


# --------------------------------------------------------------------------- duplicates


def test_new_release_with_a_known_barcode_is_possible_duplicate_until_acknowledged(
    client: TestClient, db: Database, as_editor: SeededUser
) -> None:
    w, rel = _film(client)
    holding(client, rel["id"])
    before = snapshot(db)
    r = release(
        client,
        [w],
        display_name="DVD (reprint)",
        formats=["DVD"],
        identifiers=[{"scheme": "EAN_13", "value": "0099999000016"}],
        status=409,
    )
    err = r["error"]
    assert err["code"] == "POSSIBLE_DUPLICATE"
    assert err["details"]["matches"] == [
        {
            "release_id": rel["id"],
            "work_ids": [w],
            "scheme": "UPC_A",
            "normalized_value": "099999000016",
            "owned_count": 1,
        }
    ]
    assert snapshot(db) == before  # never merged, never half-written
    again = release(
        client,
        [w],
        display_name="DVD (reprint)",
        formats=["DVD"],
        identifiers=[{"scheme": "EAN_13", "value": "0099999000016"}],
        acknowledge_duplicates=True,
    )
    assert "IDENTIFIER_COLLISION" in {x["code"] for x in again["warnings"]}
    assert scalar(db, "SELECT count(*) FROM releases") == 2


def test_catalog_entry_possible_duplicate(client: TestClient, as_editor: SeededUser) -> None:
    _, rel = _film(client)
    body = {
        "work": {"mode": "new", "type": "FILM", "title": "Orchard Field (again)"},
        "release": {"mode": "new", "identifiers": [upc("099999000016")]},
        "holding": {"ownership_kind": "PHYSICAL"},
    }
    r = client.post(f"{API}/catalog-entries", json=body)
    assert r.status_code == 409 and r.json()["error"]["code"] == "POSSIBLE_DUPLICATE"
    assert r.json()["error"]["details"]["matches"][0]["release_id"] == rel["id"]
    ok(client.post(f"{API}/catalog-entries", json=body | {"acknowledge_duplicates": True}))


# --------------------------------------------------------------------------- moves


def test_moving_a_copy_does_not_rewrite_the_release(
    client: TestClient, db: Database, as_editor: SeededUser
) -> None:
    _, rel = _film(client)
    shelf, garage = location(client, "Shelf"), location(client, "Garage")
    copy = holding(client, rel["id"], location_id=shelf)
    release_rev = get(client, f"/releases/{rel['id']}")["revision"]
    moved = ok(
        client.patch(
            f"{API}/holdings/{copy}", json={"location_id": garage}, headers={"If-Match": '"1"'}
        ),
        200,
    )
    assert moved["location"]["path"] == ["Garage"] and moved["revision"] == 2
    assert get(client, f"/releases/{rel['id']}")["revision"] == release_rev
    (row,) = audit_rows(db, action="holding.updated")
    assert row["before"] == {"location_id": shelf} and row["after"] == {"location_id": garage}


def test_moving_a_location_changes_no_holding(
    client: TestClient, db: Database, as_editor: SeededUser
) -> None:
    _, rel = _film(client)
    office, living = location(client, "Office"), location(client, "Living Room")
    shelf = location(client, "Shelf", office)
    copy = holding(client, rel["id"], location_id=shelf)
    stamp = scalar(db, "SELECT updated_at || revision FROM holdings WHERE id = :i", i=copy)
    out = ok(
        client.patch(
            f"{API}/locations/{shelf}", json={"parent_id": living}, headers={"If-Match": '"1"'}
        ),
        200,
    )
    assert out["path"] == ["Living Room", "Shelf"] and out["revision"] == 2
    assert scalar(db, "SELECT updated_at || revision FROM holdings WHERE id = :i", i=copy) == stamp
    assert get(client, f"/holdings/{copy}")["location"]["path"] == ["Living Room", "Shelf"]
    assert get(client, f"/locations/{living}")["total_holding_count"] == 1
    assert get(client, f"/locations/{office}")["total_holding_count"] == 0


def test_ownership_kind_change_when_the_result_is_valid(
    client: TestClient, as_editor: SeededUser
) -> None:
    w = work(client, "FILM", "Orchard Field")
    rel = release(client, [w], formats=["DVD", "DIGITAL_VIDEO_LICENSE"])
    shelf, store = location(client, "Shelf"), provider(client, "Store", "STOREFRONT")
    copy = holding(client, rel["id"], location_id=shelf, condition="GOOD")
    out = ok(
        client.patch(
            f"{API}/holdings/{copy}",
            json={
                "ownership_kind": "STOREFRONT_ENTITLEMENT",
                "location_id": None,
                "condition": None,
                "digital_provider_id": store,
            },
            headers={"If-Match": '"1"'},
        ),
        200,
    )
    assert out["ownership_kind"] == "STOREFRONT_ENTITLEMENT"
    assert out["location"] is None and out["digital_provider"]["id"] == store


# --------------------------------------------------------------------------- release rules


def test_release_formats_and_contents_patch_rules(
    client: TestClient, as_editor: SeededUser
) -> None:
    w, rel = _film(client)
    copy = holding(client, rel["id"])
    url, rev = f"{API}/releases/{rel['id']}", {"If-Match": '"1"'}
    r = client.patch(url, json={"formats": []}, headers=rev)  # INV-08: VERIFIED keeps a format
    assert r.status_code == 422 and "verified_release_requires_format" in codes(r).values()
    r = client.patch(url, json={"formats": [{"code": "DIGITAL_VIDEO_LICENSE"}]}, headers=rev)
    assert r.status_code == 422  # INV-05 for the existing physical copy
    assert codes(r) == {("body", "formats"): "formats_incompatible_with_holdings"}
    assert r.json()["error"]["details"]["holding_ids"] == [copy]
    other = work(client, "FILM", "Orchard Field: Bonus")
    out = ok(
        client.patch(
            url,
            json={"contents": [{"work_id": w}, {"work_id": other, "content_role": "BONUS"}]},
            headers=rev,
        ),
        200,
    )
    assert [(c["work"]["id"], c["content_role"]) for c in out["contents"]] == [
        (w, "MAIN"),
        (other, "BONUS"),
    ]
    assert [r["id"] for r in get(client, f"/works/{other}")["releases"]] == [rel["id"]]


def test_works_releases_and_release_holdings_pages(
    client: TestClient, as_editor: SeededUser
) -> None:
    w = work(client, "BOOK", "The Lantern Keeper")
    old = release(client, [w], display_name="Hardcover", release_year=1993, formats=["HARDCOVER"])
    new = release(client, [w], display_name="Paperback", release_year=1994, formats=["PAPERBACK"])
    page = get(client, f"/works/{w}/releases?sort=-release_year&limit=1")
    assert [r["id"] for r in page["items"]] == [new["id"]] and page["total"] == 2
    assert client.get(f"{API}/works/{UNKNOWN}/releases").status_code == 404
    lost = holding(client, old["id"], status="LOST")
    holding(client, old["id"])
    page = get(client, f"/releases/{old['id']}/holdings?status=LOST")
    assert [h["id"] for h in page["items"]] == [lost]
    assert client.get(f"{API}/releases/{UNKNOWN}/holdings").status_code == 404


def test_post_works_with_creators_and_series(client: TestClient, as_editor: SeededUser) -> None:
    body = {
        "type": "BOOK",
        "title": "The Lantern Keeper",
        "creators": [{"name": "Avery Quill", "role": "AUTHOR"}],
        "series": [{"name": "Lantern Cycle", "kind": "BOOK_SERIES", "sort_index": 1}],
    }
    r = client.post(f"{API}/works", json=body)
    out = ok(r)
    assert r.headers["Location"] == f"/api/v1/works/{out['id']}"
    assert out["releases"] == [] and out["creators"][0]["name"] == "Avery Quill"
    assert "SERIES_CREATED" in {w["code"] for w in out["warnings"]}
    groups = get(client, "/series-groups?q=lantern")
    assert [(g["name"], g["member_count"]) for g in groups["items"]] == [("Lantern Cycle", 1)]
    assert get(client, "/series-groups?kind=FILM_FRANCHISE")["items"] == []


# --------------------------------------------------------------------------- identifiers


def test_identifier_attach_delete_and_owner_revision(
    client: TestClient, db: Database, as_editor: SeededUser
) -> None:
    _, rel = _film(client)
    url = f"{API}/releases/{rel['id']}/identifiers"
    r = client.post(url, json=upc("099999000023"), headers={"If-Match": '"3"'})
    assert r.status_code == 409  # optional If-Match, checked against the owner's revision
    added = ok(client.post(url, json=upc("099999000023"), headers={"If-Match": '"1"'}))
    assert added["created"] is True and added["owner"]["revision"] == 2
    ident = added["identifier"]["id"]
    gone = ok(client.delete(f"{API}/identifiers/{ident}"), 200)
    assert gone["identifier"]["id"] == ident and gone["owner"]["revision"] == 3
    assert [a["action"] for a in audit_rows(db, entity_id=ident)] == [
        "identifier.added",
        "identifier.removed",
    ]
    assert client.delete(f"{API}/identifiers/{ident}").status_code == 404
    assert len(get(client, f"/releases/{rel['id']}")["identifiers"]) == 1


def test_identifier_owner_rules(client: TestClient, as_editor: SeededUser) -> None:
    w, _ = _film(client)
    r = client.post(f"{API}/works/{w}/identifiers", json=upc("099999000023"))
    assert r.status_code == 422  # barcodes belong to Releases
    custom = {"scheme": "CUSTOM", "value": "SHELF-42", "custom_label": "Shelf tag"}
    assert ok(client.post(f"{API}/works/{w}/identifiers", json=custom))["owner"]["kind"] == "WORK"
    r = client.get(f"{API}/identifiers/lookup", params={"value": "099999000017"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "INVALID_IDENTIFIER"


# --------------------------------------------------------------------------- reference resources


def test_media_formats(client: TestClient, db: Database, as_editor: SeededUser) -> None:
    body = {
        "code": "CUSTOM_LASERDISC",
        "display_name": "LaserDisc",
        "kind": "PHYSICAL",
        "sort_order": 95,
    }
    r = client.post(f"{API}/media-formats", json=body)
    assert ok(r) == body | {"built_in": False, "release_count": 0, "warnings": []}
    assert r.headers["Location"] == "/api/v1/media-formats/CUSTOM_LASERDISC"
    r = client.post(f"{API}/media-formats", json=body)
    assert r.status_code == 422 and codes(r) == {("body", "code"): "format_code_taken"}
    url = f"{API}/media-formats/CUSTOM_LASERDISC"
    r = client.patch(url, json={"display_name": "Laserdisc"}, headers={"If-Match": '"1"'})
    assert codes(r) == {("header", "If-Match"): "precondition_not_supported"}
    assert (
        ok(client.patch(url, json={"display_name": "Laserdisc"}), 200)["display_name"]
        == "Laserdisc"
    )
    assert ok(client.patch(url, json={"display_name": "Laserdisc"}), 200)["warnings"] == []
    assert len(audit_rows(db, action="media_format.updated")) == 1  # the repeat is a no-op
    r = client.patch(f"{API}/media-formats/DVD", json={"display_name": "Disc"})
    assert codes(r) == {("path", "code"): "built_in_format_immutable"}
    assert client.get(f"{API}/media-formats/CUSTOM_NOPE").status_code == 404
    assert "ETag" not in client.get(url).headers
    page = get(client, "/media-formats?kind=PHYSICAL&built_in=false")
    assert [f["code"] for f in page["items"]] == ["CUSTOM_LASERDISC"]
    w = work(client, "FILM", "Harbor Lights")
    release(client, [w], formats=["CUSTOM_LASERDISC"])
    assert get(client, "/media-formats/CUSTOM_LASERDISC")["release_count"] == 1


def test_locations_tree_rules(client: TestClient, as_editor: SeededUser) -> None:
    house = location(client, "House")
    office = location(client, "Office", house)
    shelf = location(client, "Shelf", office)
    garage = location(client, "Garage")
    r = client.post(f"{API}/locations", json={"name": "office", "parent_id": house})
    assert codes(r) == {("body", "name"): "location_name_taken"}
    assert (
        client.post(f"{API}/locations", json={"name": "X", "parent_id": UNKNOWN}).status_code == 404
    )
    url, rev = f"{API}/locations/{house}", {"If-Match": '"1"'}
    assert codes(client.patch(url, json={"parent_id": house}, headers=rev)) == {
        ("body", "parent_id"): "location_self_parent"
    }
    assert codes(client.patch(url, json={"parent_id": shelf}, headers=rev)) == {
        ("body", "parent_id"): "location_cycle"
    }
    deep = garage
    for n in range(7):
        deep = location(client, f"Level {n}", deep)
    assert codes(client.post(f"{API}/locations", json={"name": "Too deep", "parent_id": deep})) == {
        ("body", "parent_id"): "location_depth_exceeded"
    }
    order = [loc["name"] for loc in get(client, "/locations?limit=200")["items"]]
    assert order[:4] == ["Garage", "Level 0", "Level 1", "Level 2"]
    assert order.index("House") < order.index("Office") < order.index("Shelf")
    assert [loc["id"] for loc in get(client, "/locations?parent_id=root")["items"]] == [
        garage,
        house,
    ]
    detail = client.get(f"{API}/locations/{shelf}")
    assert detail.headers["ETag"] == '"1"'
    assert [a["name"] for a in detail.json()["ancestors"]] == ["House", "Office"]
    assert detail.json()["depth"] == 3 and detail.json()["ui_url"].endswith(f"/locations/{shelf}")


def test_digital_providers(client: TestClient, as_editor: SeededUser) -> None:
    store = provider(client, "Example Video Store", "STOREFRONT")
    r = client.post(
        f"{API}/digital-providers", json={"label": "example video STORE", "kind": "OTHER"}
    )
    assert codes(r) == {("body", "label"): "provider_label_taken"}
    url = f"{API}/digital-providers/{store}"
    r = client.patch(url, json={"website_url": "ftp://x.invalid"}, headers={"If-Match": '"1"'})
    assert codes(r) == {("body", "website_url"): "invalid_website_url"}
    out = ok(
        client.patch(
            url,
            json={"website_url": "https://store.example.invalid", "kind": "OTHER"},
            headers={"If-Match": '"1"'},
        ),
        200,
    )
    assert out["revision"] == 2 and out["kind"] == "OTHER"
    assert client.get(url).headers["ETag"] == '"2"'
    provider(client, "Alpha Files", "LOCAL_STORAGE")
    labels = [p["label"] for p in get(client, "/digital-providers")["items"]]
    assert labels == ["Alpha Files", "Example Video Store"]
    assert [p["label"] for p in get(client, "/digital-providers?kind=LOCAL_STORAGE")["items"]] == [
        "Alpha Files"
    ]


def test_reference_writes_are_dry_runnable_and_idempotent(
    client: TestClient, db: Database, as_editor: SeededUser
) -> None:
    before = snapshot(db)
    dry = ok(
        client.post(f"{API}/locations", json={"name": "Attic"}, params={"dry_run": "true"}), 200
    )
    assert dry["dry_run"] is True and snapshot(db) == before
    headers = {"Idempotency-Key": "loc-attic-1"}
    first = client.post(f"{API}/locations", json={"name": "Attic"}, headers=headers)
    replay = client.post(f"{API}/locations", json={"name": "Attic"}, headers=headers)
    assert first.status_code == replay.status_code == 201
    assert first.content == replay.content
    assert replay.headers["Location"] == first.headers["Location"]
    assert scalar(db, "SELECT count(*) FROM locations") == 1


# --------------------------------------------------------------------------- review R1-01, R1-02


def test_resending_unchanged_child_sets_without_optional_keys_is_a_no_op(
    client: TestClient, db: Database, as_editor: SeededUser
) -> None:
    """R1-01: an item omitting nullable optional keys equals the stored row (no bump, no audit)."""
    w = work(
        client, "FILM", "Quiet Harbour", creators=[{"name": "Xavier Director", "role": "DIRECTOR"}]
    )
    rel = release(client, [w], formats=[{"code": "BLU_RAY"}, {"code": "DVD"}])
    work_rev = get(client, f"/works/{w}")["revision"]
    audits = len(audit_rows(db))

    r = client.patch(
        f"{API}/works/{w}",
        json={"creators": [{"name": "Xavier Director", "role": "DIRECTOR"}]},
        headers={"If-Match": f'"{work_rev}"'},
    )
    assert ok(r, 200)["revision"] == work_rev
    r = client.patch(
        f"{API}/releases/{rel['id']}",
        json={"formats": [{"code": "BLU_RAY"}, {"code": "DVD"}]},
        headers={"If-Match": f'"{rel["revision"]}"'},
    )
    assert ok(r, 200)["revision"] == rel["revision"]
    assert len(audit_rows(db)) == audits

    # A real change still bumps.
    r = client.patch(
        f"{API}/releases/{rel['id']}",
        json={"formats": [{"code": "DVD"}, {"code": "BLU_RAY"}]},
        headers={"If-Match": f'"{rel["revision"]}"'},
    )
    assert ok(r, 200)["revision"] == rel["revision"] + 1


def test_formats_check_counts_retired_holdings_and_says_how_to_fix_it(
    client: TestClient, as_editor: SeededUser
) -> None:
    """R1-02: INV-05 holds for every copy (status moves back to OWNED freely, INV-07)."""
    w = work(client, "FILM", "Lantern Bay")
    rel = release(client, [w], formats=["DVD", "DIGITAL_VIDEO_LICENSE"])
    store = provider(client, "Store", "STOREFRONT")
    copy = holding(client, rel["id"], "STOREFRONT_ENTITLEMENT", digital_provider_id=store)
    ok(
        client.patch(
            f"{API}/holdings/{copy}",
            json={"status": "NO_LONGER_OWNED"},
            headers={"If-Match": '"1"'},
        ),
        200,
    )
    url = f"{API}/releases/{rel['id']}"
    r = client.patch(url, json={"formats": [{"code": "DVD"}]}, headers={"If-Match": '"1"'})
    assert r.status_code == 422
    assert codes(r) == {("body", "formats"): "formats_incompatible_with_holdings"}
    message = r.json()["error"]["details"]["errors"][0]["message"]
    assert "including retired ones" in message and "Retire" not in message
    assert r.json()["error"]["details"]["holding_ids"] == [copy]

    # The suggested fix works: change the copy's ownership kind, then the formats.
    ok(
        client.patch(
            f"{API}/holdings/{copy}",
            json={"ownership_kind": "OWNED_FILE", "digital_provider_id": None},
            headers={"If-Match": '"2"'},
        ),
        200,
    )
    ok(client.patch(url, json={"formats": [{"code": "DVD"}]}, headers={"If-Match": '"1"'}), 200)


def test_clearing_season_coverage_resets_a_kept_all_seasons_known(
    client: TestClient, as_editor: SeededUser
) -> None:
    """R1-04: ``season_coverage: []`` clears coverage even when all_seasons_known was true."""
    tv = work(client, "TV_SERIES", "Field Office")
    seasons = [{"season_number": n, "coverage_status": "COMPLETE"} for n in (1, 2)]
    rel = release(
        client,
        [{"work_id": tv, "all_seasons_known": True, "season_coverage": seasons}],
        formats=["DVD"],
    )
    out = ok(
        client.patch(
            f"{API}/releases/{rel['id']}",
            json={"contents": [{"work_id": tv, "season_coverage": []}]},
            headers={"If-Match": f'"{rel["revision"]}"'},
        ),
        200,
    )
    content = out["contents"][0]
    assert content["season_coverage"] == [] and content["all_seasons_known"] is False
