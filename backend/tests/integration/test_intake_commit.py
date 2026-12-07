"""M3-06: ``POST /intake/commit`` — the atomic, idempotent scan add (api-contract §9.3).

The commit is the ``catalog-entries`` command plus the scanned identifier in one transaction.
A network retry (same ``Idempotency-Key``) replays the first result and never adds a second
Holding, also under concurrent threads; a second phone that scanned the same new item (different
key) gets ``409 POSSIBLE_DUPLICATE``.
"""

from __future__ import annotations

import threading
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from accession.config import Settings
from accession.db.engine import create_db_engine
from accession.db.session import Database
from accession.domain.identifiers import gtin_check_digit
from accession.errors import AppError
from accession.schemas.intake import IntakeCommitRequest
from accession.services.idempotency import fingerprint
from accession.services.intake import CommitIntake
from accession.services.pipeline import MutationOptions, MutationOutcome, Pipeline
from tests.catalog_support import audit_rows, fixture_agent, fixture_user, scalar
from tests.conftest import SetActor
from tests.integration.m2_api import release, work

COMMIT = "/api/v1/intake/commit"
RESOLVE = "/api/v1/intake/resolve"

EDITOR = "8c37bddd-3ab0-4816-a725-754c7045fb04"
READ_AGENT = "02c21244-15e3-4d77-a1fa-ea3205591fec"
PAPERBACK = "10ca850d-3581-4a2c-8a3a-2c1526195e01"  # holds ISBN 9781000000207
LANTERN = "5219cb79-63bf-4387-b55b-91ef576a8e14"
GH_DVD = "3f1e8858-3972-49ff-b446-3a534762a9f6"  # holds UPC-E 08501103 (UPC-A 085000000113)


def _gtin(body: str) -> str:
    return body + gtin_check_digit(body)


NEW_UPC = "088000000145"  # valid, not in the fixture
NEW_ISBN = _gtin("978100000999")


@pytest.fixture
def as_editor(set_actor: SetActor, catalog_db: Database) -> None:
    set_actor(fixture_user(EDITOR))


def _scan(raw: str = NEW_UPC, **extra: Any) -> dict[str, Any]:
    return {"raw_code": raw, "symbology": "UPC_A", "media_hint": "FILM"} | extra


def _new_body(scan: dict[str, Any] | None = None, **extra: Any) -> dict[str, Any]:
    return {
        "work": {"mode": "new", "type": "FILM", "title": "Harbor Lights"},
        "release": {
            "mode": "new",
            "display_name": "DVD",
            "formats": [{"code": "DVD", "quantity": 1}],
        },
        "holding": {"ownership_kind": "PHYSICAL", "condition": "GOOD"},
        "scan": scan or _scan(),
    } | extra


def _existing_body(release_id: str, scan: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {
        "release": {"mode": "existing", "release_id": release_id},
        "holding": {"ownership_kind": "PHYSICAL"},
        "scan": scan,
    } | extra


def _post(client: TestClient, body: dict[str, Any], key: str | None = "k1", **params: str) -> Any:
    headers = {"Idempotency-Key": key} if key is not None else {}
    return client.post(COMMIT, json=body, headers=headers, params=params)


def _holdings(db: Database, release_id: str) -> int:
    return int(scalar(db, "SELECT count(*) FROM holdings WHERE release_id = :r", r=release_id))


def _table_counts(db: Database) -> dict[str, Any]:
    with db.read() as session:
        names = session.execute(
            text("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")
        ).scalars()
        return {n: session.execute(text(f'SELECT count(*) FROM "{n}"')).scalar_one() for n in names}


# --------------------------------------------------------------------------- new release


def test_new_release_stores_the_scanned_identifier(
    client: TestClient, as_editor: None, catalog_db: Database
) -> None:
    assert client.post(RESOLVE, json=_scan()).json()["match_status"] == "NONE"
    r = _post(client, _new_body())
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["created"] == {
        "work": True,
        "release": True,
        "holding": True,
        "additional_works": [],
        "identifier": True,
    }
    assert r.headers["Location"] == f"/api/v1/holdings/{body['holding']['id']}"
    ident = body["identifier"]
    assert (ident["scheme"], ident["normalized_value"], ident["input_scheme"]) == (
        "UPC_A",
        NEW_UPC,
        "UPC_A",
    )
    assert ident["symbology"] == "UPC_A"
    assert ident["source"] == "OPTICAL_SCAN"
    assert ident["validation_state"] == "VALID"
    assert ident["evidence"] is None
    release_id = body["release"]["id"]
    detail = client.get(f"/api/v1/releases/{release_id}").json()
    assert [i["id"] for i in detail["identifiers"]] == [ident["id"]]
    assert body["release"]["revision"] == detail["revision"] == 1
    # one command: work, release, identifier and holding audited together
    rows = audit_rows(catalog_db, request_id=r.headers["X-Request-ID"])
    assert [row["action"] for row in rows] == [
        "work.created",
        "release.created",
        "identifier.added",
        "holding.created",
    ]
    assert len({row["command_id"] for row in rows}) == 1
    # the next scan of the same code finds it
    resolved = client.post(RESOLVE, json=_scan()).json()
    assert resolved["match_status"] == "OWNED"
    assert [m["release_id"] for m in resolved["matches"]] == [release_id]


def test_same_key_retry_replays_and_never_adds_a_second_holding(
    client: TestClient, as_editor: None, catalog_db: Database
) -> None:
    first = _post(client, _new_body(), key="scan-001")
    assert first.status_code == 201
    retry = _post(client, _new_body(), key="scan-001")
    assert retry.status_code == 201
    assert retry.headers["Idempotent-Replayed"] == "true"
    assert retry.json() == first.json()
    assert retry.headers["Location"] == first.headers["Location"]
    release_id = first.json()["release"]["id"]
    assert _holdings(catalog_db, release_id) == 1
    assert scalar(catalog_db, "SELECT count(*) FROM works WHERE title = 'Harbor Lights'") == 1


def test_second_phone_with_a_new_key_gets_possible_duplicate(
    client: TestClient, as_editor: None, catalog_db: Database
) -> None:
    first = _post(client, _new_body(), key="phone-a").json()
    before = _table_counts(catalog_db)
    r = _post(client, _new_body(), key="phone-b")
    assert r.status_code == 409
    error = r.json()["error"]
    assert error["code"] == "POSSIBLE_DUPLICATE"
    assert error["details"]["matches"] == [
        {
            "release_id": first["release"]["id"],
            "work_ids": [first["work"]["id"]],
            "scheme": "UPC_A",
            "normalized_value": NEW_UPC,
            "owned_count": 1,
        }
    ]
    assert _table_counts(catalog_db) == before
    # acknowledged: a second Release, the collision reported, never merged
    ack = _post(client, _new_body(acknowledge_duplicates=True), key="phone-b")
    assert ack.status_code == 201, ack.text
    assert ack.json()["release"]["id"] != first["release"]["id"]
    assert "IDENTIFIER_COLLISION" in [w["code"] for w in ack.json()["warnings"]]


def test_concurrent_retries_produce_one_holding(
    catalog_db: Database, settings: Settings, as_editor: None
) -> None:
    actor = fixture_user(EDITOR)
    body = _new_body()
    options = MutationOptions(
        operation="POST /api/v1/intake/commit",
        idempotency_key="race",
        fingerprint=fingerprint(
            method="POST", route="/api/v1/intake/commit", path_params={}, body=body, query={}
        ),
    )
    results: list[MutationOutcome] = []
    errors: list[BaseException] = []
    barrier = threading.Barrier(4)

    def worker() -> None:
        local = Database(create_db_engine(settings.database_path))
        try:
            barrier.wait()
            command = CommitIntake(settings, IntakeCommitRequest.model_validate(body))
            results.append(Pipeline(local).run(command, actor, options))
        except BaseException as exc:
            errors.append(exc)
        finally:
            local.dispose()

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert sum(1 for r in results if not r.replayed) == 1
    assert len({r.body["holding"]["id"] for r in results}) == 1
    assert scalar(catalog_db, "SELECT count(*) FROM works WHERE title = 'Harbor Lights'") == 1
    release_id = results[0].body["release"]["id"]
    assert _holdings(catalog_db, release_id) == 1
    assert (
        scalar(
            catalog_db, "SELECT count(*) FROM identifiers WHERE normalized_value = :v", v=NEW_UPC
        )
        == 1
    )


def test_two_phones_racing_with_different_keys_create_one_release(
    catalog_db: Database, settings: Settings, as_editor: None
) -> None:
    """Both resolved ``NONE``; the commits serialise, and the loser gets the winner's Release."""
    actor = fixture_user(EDITOR)
    body = _new_body()
    outcomes: list[MutationOutcome] = []
    errors: list[BaseException] = []
    barrier = threading.Barrier(2)

    def worker(key: str) -> None:
        options = MutationOptions(
            operation="POST /api/v1/intake/commit",
            idempotency_key=key,
            fingerprint=fingerprint(
                method="POST", route="/api/v1/intake/commit", path_params={}, body=body, query={}
            ),
        )
        local = Database(create_db_engine(settings.database_path))
        try:
            barrier.wait()
            command = CommitIntake(settings, IntakeCommitRequest.model_validate(body))
            outcomes.append(Pipeline(local).run(command, actor, options))
        except BaseException as exc:
            errors.append(exc)
        finally:
            local.dispose()

    threads = [threading.Thread(target=worker, args=(k,)) for k in ("phone-a", "phone-b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    (winner,) = outcomes
    (loser,) = errors
    assert isinstance(loser, AppError) and loser.code == "POSSIBLE_DUPLICATE"
    assert loser.details["matches"][0]["release_id"] == winner.body["release"]["id"]
    assert scalar(catalog_db, "SELECT count(*) FROM works WHERE title = 'Harbor Lights'") == 1


def test_idempotency_key_is_required_except_on_dry_run(
    client: TestClient, as_editor: None, catalog_db: Database
) -> None:
    r = _post(client, _new_body(), key=None)
    assert r.status_code == 422
    (error,) = r.json()["error"]["details"]["errors"]
    assert (error["loc"], error["code"]) == (
        ["header", "Idempotency-Key"],
        "idempotency_key_required",
    )
    assert _post(client, _new_body(), key=None, dry_run="true").status_code == 200


def test_dry_run_writes_nothing(client: TestClient, as_editor: None, catalog_db: Database) -> None:
    before = _table_counts(catalog_db)
    r = _post(client, _new_body(), key="dry-1", dry_run="true")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["dry_run"] is True and body["requires_review"] is False
    assert body["identifier"]["normalized_value"] == NEW_UPC
    assert _table_counts(catalog_db) == before
    # the key was not consumed: the real call creates
    assert _post(client, _new_body(), key="dry-1").status_code == 201


def test_scanned_code_must_not_also_be_in_release_identifiers(
    client: TestClient, as_editor: None
) -> None:
    body = _new_body()
    body["release"]["identifiers"] = [
        {"scheme": "EAN_13", "value": "0" + NEW_UPC, "symbology": "EAN_13"}
    ]
    r = _post(client, body)
    assert r.status_code == 422
    (error,) = r.json()["error"]["details"]["errors"]
    assert error["loc"] == ["body", "release", "identifiers", 0, "value"]
    assert error["code"] == "scan_identifier_conflict"


def test_other_release_identifiers_are_kept(client: TestClient, as_editor: None) -> None:
    body = _new_body(_scan(NEW_ISBN, symbology="EAN_13", media_hint="BOOK"))
    body["work"]["type"] = "BOOK"
    body["release"] = {"mode": "new", "display_name": "Paperback"}
    body["release"]["identifiers"] = [{"scheme": "OPEN_LIBRARY_EDITION", "value": "OL777M"}]
    r = _post(client, body)
    assert r.status_code == 201, r.text
    detail = client.get(f"/api/v1/releases/{r.json()['release']['id']}").json()
    assert sorted(i["scheme"] for i in detail["identifiers"]) == ["ISBN_13", "OPEN_LIBRARY_EDITION"]


# --------------------------------------------------------------------------- existing release


def test_existing_release_add_copy_with_code_already_attached(
    client: TestClient, as_editor: None, catalog_db: Database
) -> None:
    revision = scalar(catalog_db, "SELECT revision FROM releases WHERE id = :r", r=PAPERBACK)
    scan = {"raw_code": "9781000000207", "symbology": "ean_13", "addon": "51299"}
    r = _post(client, _existing_body(PAPERBACK, scan))
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["created"]["identifier"] is False
    assert body["created"]["holding"] is True
    assert body["release"]["revision"] == revision  # nothing attached, no bump
    assert body["work"]["id"] == LANTERN
    codes = [w["code"] for w in body["warnings"]]
    assert "ALREADY_OWNED" in codes and "IDENTIFIER_ALREADY_ATTACHED" in codes
    assert body["identifier"]["normalized_value"] == "9781000000207"
    assert _holdings(catalog_db, PAPERBACK) == 2
    actions = [
        row["action"] for row in audit_rows(catalog_db, request_id=r.headers["X-Request-ID"])
    ]
    assert actions == ["holding.created"]


def test_existing_release_gets_the_scanned_code_attached(
    client: TestClient, as_editor: None, catalog_db: Database
) -> None:
    w = work(client, "FILM", "Quiet Tide")
    rel = release(client, [w], display_name="DVD", formats=["DVD"])
    scan = {"raw_code": "0" + NEW_UPC, "symbology": "EAN_13", "media_hint": "FILM"}
    r = _post(client, _existing_body(rel["id"], scan))
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["created"]["identifier"] is True
    assert body["release"]["revision"] == rel["revision"] + 1  # INV-23: bumped once
    ident = body["identifier"]
    assert (ident["scheme"], ident["input_scheme"], ident["normalized_value"]) == (
        "UPC_A",
        "EAN_13",
        NEW_UPC,
    )
    rows = audit_rows(catalog_db, request_id=r.headers["X-Request-ID"])
    assert [row["action"] for row in rows] == ["holding.created", "identifier.added"]
    assert len({row["command_id"] for row in rows}) == 1
    detail = client.get(f"/api/v1/releases/{rel['id']}").json()
    assert detail["revision"] == body["release"]["revision"]
    assert [i["normalized_value"] for i in detail["identifiers"]] == [NEW_UPC]
    resolved = client.post(RESOLVE, json={"raw_code": NEW_UPC}).json()
    assert resolved["match_status"] == "OWNED"


def test_existing_release_when_the_code_is_on_another_release(
    client: TestClient, as_editor: None, catalog_db: Database
) -> None:
    w = work(client, "FILM", "Glass Harbor Again")
    rel = release(client, [w], display_name="DVD", formats=["DVD"])
    scan = {"raw_code": "08501103", "symbology": "upc_e"}  # stored on Glass Harbor (DVD)
    before = _table_counts(catalog_db)
    r = _post(client, _existing_body(rel["id"], scan))
    assert r.status_code == 409
    (match,) = r.json()["error"]["details"]["matches"]
    assert match["release_id"] == GH_DVD
    assert _table_counts(catalog_db) == before
    ack = _post(client, _existing_body(rel["id"], scan, acknowledge_duplicates=True), key="k2")
    assert ack.status_code == 201, ack.text
    assert ack.json()["identifier"]["input_scheme"] == "UPC_E"
    assert "IDENTIFIER_COLLISION" in [w["code"] for w in ack.json()["warnings"]]


# --------------------------------------------------------------------------- invalid and add-ons


def test_wrong_check_digit_is_400_unless_accepted(client: TestClient, as_editor: None) -> None:
    bad = _scan("036000291453")
    r = _post(client, _new_body(bad))
    assert r.status_code == 400
    error = r.json()["error"]
    assert error["code"] == "INVALID_IDENTIFIER"
    assert error["details"]["expected_check_digit"] == "2"
    assert error["details"]["loc"] == ["body", "scan", "raw_code"]
    ok = _post(client, _new_body(bad | {"accept_invalid": True}))
    assert ok.status_code == 201, ok.text
    ident = ok.json()["identifier"]
    assert (ident["scheme"], ident["validation_state"], ident["input_scheme"]) == (
        "CUSTOM",
        "INVALID_CHECKSUM",
        "UPC_A",
    )
    assert ident["normalized_value"] == "036000291453"
    assert "IDENTIFIER_STORED_AS_CUSTOM" in [w["code"] for w in ok.json()["warnings"]]


def test_unsupported_scan_is_400_even_with_accept_invalid(
    client: TestClient, as_editor: None
) -> None:
    r = _post(client, _new_body({"raw_code": "not-a-barcode", "accept_invalid": True}))
    assert r.status_code == 400
    assert r.json()["error"]["details"]["warnings"] == ["UNRECOGNIZED_CHARACTERS"]


def test_addon_is_stored_only_as_evidence(client: TestClient, as_editor: None) -> None:
    body = _new_body(_scan(NEW_ISBN, symbology="EAN_13", media_hint="BOOK", addon="51299"))
    body["work"]["type"] = "BOOK"
    body["release"] = {"mode": "new", "display_name": "Paperback"}
    r = _post(client, body)
    assert r.status_code == 201, r.text
    ident = r.json()["identifier"]
    assert ident["raw_value"] == NEW_ISBN
    assert ident["normalized_value"] == NEW_ISBN
    assert ident["evidence"] == {"addon": {"symbology": "EAN_5", "value": "51299"}}
    typed = _new_body({"raw_code": f"{_gtin('978100000998')} 90000"})
    typed["work"] = {"mode": "new", "type": "BOOK", "title": "Second Book"}
    typed["release"] = {"mode": "new", "display_name": "Paperback"}
    t = _post(client, typed, key="k2")
    assert t.status_code == 201, t.text
    assert t.json()["identifier"]["raw_value"] == _gtin("978100000998")
    assert t.json()["identifier"]["evidence"] == {"addon": {"symbology": "EAN_5", "value": "90000"}}
    assert t.json()["identifier"]["source"] == "MANUAL_ENTRY"


def test_addon_symbology_is_rejected(client: TestClient, as_editor: None) -> None:
    r = _post(client, _new_body({"raw_code": NEW_ISBN, "symbology": "EAN-13+5"}))
    assert r.status_code == 400
    assert r.json()["error"]["details"]["warnings"] == ["ADDON_SYMBOLOGY_UNSUPPORTED"]


# --------------------------------------------------------------------------- permissions


@pytest.mark.parametrize("dry_run", [False, True])
def test_read_token_cannot_commit(
    client: TestClient, set_actor: SetActor, catalog_db: Database, dry_run: bool
) -> None:
    set_actor(fixture_agent(READ_AGENT))
    before = _table_counts(catalog_db)
    params = {"dry_run": "true"} if dry_run else {}
    r = _post(client, _new_body(), key="ro-1", **params)
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "INSUFFICIENT_SCOPE"
    assert r.json()["error"]["details"]["required_scope"] == "catalog:write"
    assert _table_counts(catalog_db) == before


def test_matrix_errors_are_the_catalog_entry_errors(client: TestClient, as_editor: None) -> None:
    body = _new_body()
    del body["work"]
    r = _post(client, body)
    assert r.status_code == 422
    assert r.json()["error"]["details"]["errors"][0]["code"] == "release_requires_content"
    missing = _existing_body("00000000-0000-4000-8000-000000000000", _scan())
    assert _post(client, missing).status_code == 404


def test_ambiguous_8_digit_commit_hits_the_duplicate_guard(
    client: TestClient, as_editor: None, catalog_db: Database
) -> None:
    """M3 review R1-03: committing the typed code as a new Release can't bypass POSSIBLE_DUPLICATE
    by being read as EAN-8 while the same symbol is stored as UPC-E on another Release."""
    before = _table_counts(catalog_db)
    r = _post(client, _new_body(_scan("08501103", symbology=None)))
    assert r.status_code == 409, r.text
    assert [m["release_id"] for m in r.json()["error"]["details"]["matches"]] == [GH_DVD]
    assert _table_counts(catalog_db) == before
    ack = _post(
        client, _new_body(_scan("08501103", symbology=None), acknowledge_duplicates=True), key="k2"
    )
    assert ack.status_code == 201, ack.text
    assert ack.json()["identifier"]["scheme"] == "EAN_8"
    assert "AMBIGUOUS_8_DIGIT" in [w["code"] for w in ack.json()["warnings"]]


def test_ambiguous_typed_code_adds_a_copy_to_the_release_holding_its_upc_e_reading(
    client: TestClient, as_editor: None
) -> None:
    """M3 round 2 R2-01: the release resolve found is the target, not a duplicate of itself."""
    resolved = client.post("/api/v1/intake/resolve", json={"raw_code": "08501103"}).json()
    assert [m["release_id"] for m in resolved["matches"]] == [GH_DVD]
    r = _post(client, _existing_body(GH_DVD, {"raw_code": "08501103"}))
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["created"]["identifier"] is False  # the UPC-E row already there is the code
    assert body["identifier"]["input_scheme"] == "UPC_E"
    codes = [w["code"] for w in body["warnings"]]
    assert "IDENTIFIER_ALREADY_ATTACHED" in codes and "POSSIBLE_DUPLICATE" not in codes
    stored = client.get(f"/api/v1/releases/{GH_DVD}").json()["identifiers"]
    assert [(i["scheme"], i["normalized_value"]) for i in stored].count(("EAN_8", "08501103")) == 0


def test_add_a_copy_instead_after_the_new_release_409_succeeds(
    client: TestClient, as_editor: None
) -> None:
    """The UI's recovery after POSSIBLE_DUPLICATE (re-send to the matched Release) must work."""
    first = _post(client, _new_body(_scan("08501103", symbology=None)))
    assert first.status_code == 409
    target = first.json()["error"]["details"]["matches"][0]["release_id"]
    again = _post(client, _existing_body(target, {"raw_code": "08501103"}), key="k2")
    assert again.status_code == 201, again.text


def test_camera_upc_e_finds_a_typed_ambiguous_ean_8(
    client: TestClient, as_editor: None, catalog_db: Database
) -> None:
    """R2-02: typed first (stored as EAN-8, no symbology), scanned later as UPC-E → same item."""
    w = work(client, "FILM", "Typed First")
    rel = release(client, [w], display_name="DVD", formats=["DVD"])
    typed = _post(client, _existing_body(rel["id"], {"raw_code": "01234565"}))
    assert typed.status_code == 201 and typed.json()["identifier"]["scheme"] == "EAN_8"
    scanned = {"raw_code": "01234565", "symbology": "upc_e"}
    resolved = client.post("/api/v1/intake/resolve", json=scanned).json()
    assert resolved["match_status"] == "OWNED"
    assert [m["release_id"] for m in resolved["matches"]] == [rel["id"]]
    before = _table_counts(catalog_db)
    dup = _post(client, _new_body(_scan(**scanned)), key="k2")
    assert dup.status_code == 409, dup.text
    assert _table_counts(catalog_db) == before


def test_scanned_ean_8_does_not_match_a_scanned_upc_e_with_the_same_digits(
    client: TestClient, as_editor: None
) -> None:
    """Loose keys only match *typed* EAN-8 rows: two scanned symbologies stay distinct."""
    w = work(client, "FILM", "Scanned Twice")
    rel = release(client, [w], display_name="DVD", formats=["DVD"])
    upce = _post(client, _existing_body(rel["id"], {"raw_code": "01234565", "symbology": "upc_e"}))
    assert upce.status_code == 201, upce.text
    resolved = client.post(
        "/api/v1/intake/resolve", json={"raw_code": "01234565", "symbology": "ean_8"}
    ).json()
    assert resolved["match_status"] == "NONE"


def test_ambiguous_warning_appears_once_and_field_errors_come_before_duplicates(
    client: TestClient, as_editor: None
) -> None:
    """R2-03 (one warning) and R2-04 (422 before 409, as catalog-entries orders them)."""
    ack = _post(
        client,
        _existing_body(GH_DVD, {"raw_code": "01234565"}, acknowledge_duplicates=True),
    )
    assert ack.status_code == 201, ack.text
    codes = [w["code"] for w in ack.json()["warnings"]]
    assert codes.count("AMBIGUOUS_8_DIGIT") == 1
    bad = _new_body(_scan("08501103", symbology=None))
    bad["holding"] = {"ownership_kind": "PHYSICAL", "condition": "NOT_A_CONDITION"}
    r = _post(client, bad, key="k3")
    assert r.status_code == 422, r.text


def test_search_identifier_filter_finds_either_reading(client: TestClient, as_editor: None) -> None:
    """M3 round 3 R3-01: search's identifier= agrees with resolve for ambiguous 8-digit codes."""

    def found(**params: str) -> list[str]:
        body = client.get("/api/v1/search", params=params).json()
        return [w["id"] for w in body["items"]]

    resolved = client.post("/api/v1/intake/resolve", json={"raw_code": "08501103"}).json()
    gh = resolved["matches"][0]["work_ids"][0]
    assert gh in found(identifier="08501103")  # typed → the stored UPC-E reading
    w = work(client, "FILM", "Typed Then Searched")
    rel = release(client, [w], display_name="DVD", formats=["DVD"])
    assert _post(client, _existing_body(rel["id"], {"raw_code": "01234565"})).status_code == 201
    assert w in found(identifier="012345000065")  # UPC-A form → the typed EAN-8 row
    # Free-text q= can't apply the symbology condition, so it never uses loose keys (R4-02).
    scanned = work(client, "FILM", "Scanned EAN-8")
    srel = release(client, [scanned], display_name="DVD", formats=["DVD"])
    ean8 = {"raw_code": "01234565", "symbology": "ean_8"}
    ack = _existing_body(srel["id"], ean8, acknowledge_duplicates=True)  # same digits as above
    assert _post(client, ack, key="k5").status_code == 201
    assert scanned not in found(q="012345000065")
    assert scanned not in found(identifier="012345000065")


def test_a_non_settling_symbology_is_treated_like_no_symbology(
    client: TestClient, as_editor: None
) -> None:
    """R3-02: only an EAN-8/UPC-E symbology settles the 8-digit tie (as in the classifier)."""
    resolved = client.post(
        "/api/v1/intake/resolve", json={"raw_code": "08501103", "symbology": "code_128"}
    ).json()
    assert [m["release_id"] for m in resolved["matches"]] == [GH_DVD]


def test_both_readings_in_one_request_are_one_identifier(
    client: TestClient, as_editor: None
) -> None:
    """R3-03: in-request de-duplication and scan_identifier_conflict use the same rule."""
    w = work(client, "FILM", "Two Spellings")
    r = client.post(
        "/api/v1/releases",
        json={
            "contents": [{"work_id": w}],
            "display_name": "DVD",
            "formats": [{"code": "DVD", "quantity": 1}],
            "identifiers": [
                {"scheme": "EAN_8", "value": "01234565"},
                {"scheme": "UPC_A", "value": "012345000065"},
            ],
        },
    )
    assert r.status_code == 201, r.text
    assert len(client.get(f"/api/v1/releases/{r.json()['id']}").json()["identifiers"]) == 1
    body = _new_body(_scan("085000000113"))
    body["release"]["identifiers"] = [{"scheme": "EAN_8", "value": "08501103"}]
    conflict = _post(client, body, key="k9")
    assert conflict.status_code == 422, conflict.text
    assert conflict.json()["error"]["details"]["reason"] == "scan_identifier_conflict"


@pytest.mark.parametrize(
    ("symbology", "scheme", "stored"),
    [
        ("org.gs1.UPC-E", "UPC_A", "UPC_E"),
        ("UPC-E0", "UPC_A", "UPC_E"),
        ("VNBarcodeSymbologyUPCE", "UPC_A", "UPC_E"),
        ("FORMAT_UPC_E", "UPC_A", "UPC_E"),
        ("org.gs1.EAN-8", "EAN_8", "EAN_8"),
    ],
)
def test_commit_stores_the_reading_resolve_showed_for_platform_symbology_names(
    client: TestClient, as_editor: None, symbology: str, scheme: str, stored: str
) -> None:
    """R4-01: free-text decoder names settle the 8-digit tie the same way at resolve and commit."""
    scan = {"raw_code": "01234565", "symbology": symbology}
    resolved = client.post("/api/v1/intake/resolve", json=scan).json()
    assert resolved["classification"]["scheme"] == scheme
    w = work(client, "FILM", f"Platform {symbology}")
    rel = release(client, [w], display_name="DVD", formats=["DVD"])
    r = _post(client, _existing_body(rel["id"], scan), key=f"k-{symbology}")
    assert r.status_code == 201, r.text
    row = r.json()["identifier"]
    assert (row["scheme"], row["symbology"]) == (scheme, stored)
    assert not {"AMBIGUOUS_8_DIGIT", "IDENTIFIER_SCHEME_RECLASSIFIED"} & {
        w["code"] for w in r.json()["warnings"]
    }
