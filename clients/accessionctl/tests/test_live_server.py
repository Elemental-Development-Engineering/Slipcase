"""Agent flows against a real backend, under the M6 review policy (ADR-0006 §4).

Skipped unless ``ACCESSIONCTL_LIVE_URL`` and ``ACCESSIONCTL_LIVE_TOKEN`` are set. The token must
be an agent token with ``catalog:read``, ``catalog:write`` and ``proposals:write`` (the last is
what ``--review-fallback proposal`` needs). Optional ``ACCESSIONCTL_LIVE_READONLY_TOKEN``
(``catalog:read`` only) enables the scope-denial test.

The three scenario flows also need the **sponsor**, a person: set ``ACCESSIONCTL_LIVE_ADMIN_USER``
and ``ACCESSIONCTL_LIVE_ADMIN_PASSWORD`` (an admin of that server). Under the review policy an
agent cannot create a Work or Release, or edit one, directly, so the person (over REST, as the UI
does) creates the VERIFIED Release the agent then adds copies to, and approves the proposals the
agent files with ``--review-fallback proposal``.

What an agent may do directly (ADR-0006 §4): add a Holding to an existing VERIFIED Release with
``EXACT_IDENTIFIER`` evidence (a code stored on that Release), plus the writes the policy does not
judge (locations). Everything else is ``REVIEW_REQUIRED`` (exit 7); each flow asserts that at the
step where it is expected, and nowhere else.

The tests write uniquely named records to the target server; use a disposable instance. To run
them (from ``clients/accessionctl``), against a server started with a temporary ``DATA_DIR``::

    DATA_DIR=$T/data BACKUP_DIR=$T/backups PORT=18080 python -m accession          # backend/
    accession-admin create-admin --username liveadmin --display-name "Live Admin" \\
        --password-stdin                                                              # same env
    accession-admin tokens create --name live-agent --sponsor liveadmin \\
        --scope catalog:read --scope catalog:write --scope proposals:write --json
    ACCESSIONCTL_LIVE_URL=http://127.0.0.1:18080 ACCESSIONCTL_LIVE_TOKEN=acc_... \\
    ACCESSIONCTL_LIVE_ADMIN_USER=liveadmin ACCESSIONCTL_LIVE_ADMIN_PASSWORD=... \\
    pytest tests/test_live_server.py
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from accessionctl import cli

URL = os.environ.get("ACCESSIONCTL_LIVE_URL", "").rstrip("/")
TOKEN = os.environ.get("ACCESSIONCTL_LIVE_TOKEN", "")
READONLY_TOKEN = os.environ.get("ACCESSIONCTL_LIVE_READONLY_TOKEN", "")
ADMIN_USER = os.environ.get("ACCESSIONCTL_LIVE_ADMIN_USER", "")
ADMIN_PASSWORD = os.environ.get("ACCESSIONCTL_LIVE_ADMIN_PASSWORD", "")

pytestmark = pytest.mark.skipif(
    not (URL and TOKEN),
    reason="set ACCESSIONCTL_LIVE_URL and ACCESSIONCTL_LIVE_TOKEN to run against a live server",
)
needs_sponsor = pytest.mark.skipif(
    not (ADMIN_USER and ADMIN_PASSWORD),
    reason="set ACCESSIONCTL_LIVE_ADMIN_USER and ACCESSIONCTL_LIVE_ADMIN_PASSWORD (the sponsor)",
)

REVIEW_REQUIRED = 7  # exit code (api-contract §10)


class Result:
    def __init__(self, code: int, out: str, err: str) -> None:
        self.code = code
        self.out = out
        self.err = err

    def json(self) -> Any:
        return json.loads(self.out)


@pytest.fixture
def ctl(capsys: pytest.CaptureFixture[str]) -> Any:
    def run(*argv: str, token: str = TOKEN) -> Result:
        code = cli.main(list(argv), env={"ACCESSION_URL": URL, "ACCESSION_TOKEN": token})
        cap = capsys.readouterr()
        return Result(code, cap.out, cap.err)

    return run


class Person:
    """The signed-in sponsor (a REST session, as the web UI uses): creates what an agent may not
    and approves what it proposes."""

    def __init__(self) -> None:
        self.http = httpx.Client(base_url=URL, headers={"Origin": URL}, timeout=30)
        login = self.http.post(
            "/api/v1/auth/login", json={"username": ADMIN_USER, "password": ADMIN_PASSWORD}
        )
        assert login.status_code == 200, login.text
        self.csrf = str(login.json()["csrf_token"])

    def request(self, method: str, path: str, body: Any = None) -> httpx.Response:
        return self.http.request(method, path, json=body, headers={"X-CSRF-Token": self.csrf})

    def verified_release(
        self, work: dict[str, Any], *, formats: list[str], identifier: dict[str, str]
    ) -> tuple[str, str]:
        """A new Work and a VERIFIED Release carrying ``identifier`` (and no copy yet):
        ``(work_id, release_id)``. This is what makes an agent's later copy-add direct."""
        entry = {
            "work": {"mode": "new", **work},
            "release": {
                "mode": "new",
                "metadata_state": "VERIFIED",
                "formats": [{"code": f} for f in formats],
                "identifiers": [identifier],
            },
        }
        made = self.request("POST", "/api/v1/catalog-entries", entry)
        assert made.status_code == 201, made.text
        body = made.json()
        assert body["release"]["metadata_state"] == "VERIFIED"
        assert body["created"]["holding"] is False
        return str(body["work"]["id"]), str(body["release"]["id"])

    def approve(self, proposal_id: str) -> dict[str, Any]:
        r = self.request("POST", f"/api/v1/proposals/{proposal_id}/approve", {"note": "live test"})
        assert r.status_code == 200, r.text
        body: dict[str, Any] = r.json()
        assert body["status"] == "APPROVED", body
        return body


@pytest.fixture
def person() -> Iterator[Person]:
    p = Person()
    try:
        yield p
    finally:
        p.http.close()


def _entry(title: str) -> dict[str, Any]:
    return {
        "work": {"mode": "new", "type": "BOOK", "title": title, "original_year": 1993},
        "release": {"mode": "new", "edition_name": "Paperback"},
        "holding": {"ownership_kind": "PHYSICAL"},
    }


def _copy_entry(release_id: str, code: str, **holding: Any) -> dict[str, Any]:
    """A copy of an existing Release, with the code stored on it as ``EXACT_IDENTIFIER``
    evidence: the one write an agent may make without review."""
    return {
        "release": {"mode": "existing", "release_id": release_id},
        "holding": {"ownership_kind": "PHYSICAL", **holding},
        "evidence": {"identifiers": [{"scheme": "CUSTOM", "value": code}]},
    }


def _write(tmp_path: Path, name: str, body: dict[str, Any]) -> str:
    path = tmp_path / name
    path.write_text(json.dumps(body))
    return str(path)


def _isbn13(prefix12: str) -> str:
    total = sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(prefix12))
    return prefix12 + str((10 - total % 10) % 10)


def _owned(ctl: Any, release_id: str) -> int:
    holdings = ctl("release", "show", release_id, "--json").json()["holdings"]
    return sum(1 for h in holdings if h["status"] == "OWNED")


@needs_sponsor
def test_m1_gate_agent_flow(ctl: Any, person: Person, tmp_path: Path) -> None:
    # Unique single word: FTS matches by prefix, so a fresh token cannot collide with old runs.
    word = "Lanternkeeper" + uuid.uuid4().hex[:10]
    isbn = _isbn13(f"978{uuid.uuid4().int % 10**9:09d}")
    # The sponsor catalogues the (VERIFIED) paperback; the agent adds the copy.
    work_id, release_id = person.verified_release(
        {"type": "BOOK", "title": f"{word} Chronicle", "original_year": 1993},
        formats=["PAPERBACK"],
        identifier={"scheme": "ISBN_13", "value": isbn},
    )
    entry = {
        "release": {"mode": "existing", "release_id": release_id},
        "holding": {"ownership_kind": "PHYSICAL"},
        "evidence": {"identifiers": [{"scheme": "ISBN_13", "value": isbn}]},
    }
    entry_file = _write(tmp_path, "entry.json", entry)
    key = f"live-{uuid.uuid4()}"

    # 1. auth check: an agent actor with the scopes the token was issued with.
    me = ctl("auth", "check", "--json")
    assert me.code == 0, me.err
    body = me.json()
    assert body["actor"]["kind"] == "agent"
    assert body["agent"]["sponsor"]["username"]
    assert {"catalog:read", "catalog:write"} <= set(body["effective_scopes"])
    assert body.get("user") is None
    assert TOKEN not in me.out + me.err

    # 2. search finds the sponsor's Work: no copy yet. Lower-case --type is accepted.
    before = ctl("search", word, "--type", "book", "--json")
    assert before.code == 0, before.err
    assert [w["id"] for w in before.json()["items"]] == [work_id]
    assert _owned(ctl, release_id) == 0

    # 3. REVIEW_REQUIRED, expected here: an agent cannot create a new Work and Release. The dry
    # run says so without filing anything; the real call is refused with the reason (exit 7).
    new_file = _write(tmp_path, "new.json", _entry(f"{word} Agent Draft"))
    dry_new = ctl("catalog", "add", "--file", new_file, "--dry-run", "--json")
    assert dry_new.code == 0, dry_new.err
    assert dry_new.json()["requires_review"] is True
    assert "UNVERIFIED_RELEASE_MAPPING" in json.dumps(dry_new.json()["review"])
    refused = ctl("catalog", "add", "--file", new_file, "--json")
    assert refused.code == REVIEW_REQUIRED, refused.out + refused.err
    assert "REVIEW_REQUIRED" in refused.err and "UNVERIFIED_RELEASE_MAPPING" in refused.err
    assert ctl("search", word, "--json").json()["total"] == 1  # nothing was created

    # ... and a copy with no identifier evidence is reviewed as well.
    no_evidence = {k: v for k, v in entry.items() if k != "evidence"}
    refused_copy = ctl("catalog", "add", "--file", _write(tmp_path, "bare.json", no_evidence))
    assert refused_copy.code == REVIEW_REQUIRED, refused_copy.err
    assert _owned(ctl, release_id) == 0

    # 4. dry run of the allowed write: 200, no review, would-be rows reported, nothing written.
    dry = ctl("catalog", "add", "--file", entry_file, "--dry-run", "--json")
    assert dry.code == 0, dry.err
    dry_body = dry.json()
    assert dry_body["dry_run"] is True
    assert dry_body["requires_review"] is False
    assert dry_body["review"] is None
    assert dry_body["created"] == {
        "work": False,
        "release": False,
        "holding": True,
        "additional_works": [],
    }
    assert "DRY RUN" in ctl("catalog", "add", "--file", entry_file, "--dry-run").out
    assert _owned(ctl, release_id) == 0

    # 5. real add (a fresh key; reusing a dry run's key would also be legal).
    real = ctl("catalog", "add", "--file", entry_file, "--idempotency-key", key, "--json")
    assert real.code == 0, real.err
    real_body = real.json()
    assert "dry_run" not in real_body or real_body["dry_run"] in (None, False)
    assert real_body["created"] == dry_body["created"]
    assert real_body["holding"]["status"] == "OWNED"
    holding_id = real_body["holding"]["id"]

    # 6. retry with the same key: same stored result, no second holding.
    retry = ctl("catalog", "add", "--file", entry_file, "--idempotency-key", key)
    assert retry.code == 0, retry.err
    assert holding_id in retry.out
    assert "replayed" in retry.out
    retry_json = ctl("catalog", "add", "--file", entry_file, "--idempotency-key", key, "--json")
    assert retry_json.json() == real_body

    # The same key with a different payload is a conflict (exit 5).
    other = _write(
        tmp_path, "other.json", {**entry, "holding": {"ownership_kind": "PHYSICAL", "notes": "x"}}
    )
    mismatch = ctl("catalog", "add", "--file", other, "--idempotency-key", key)
    assert mismatch.code == 5
    assert "IDEMPOTENCY_MISMATCH" in mismatch.err

    # 7. work show + search find exactly one Work holding exactly one owned copy.
    shown = ctl("work", "show", work_id, "--json")
    assert shown.code == 0, shown.err
    shown_body = shown.json()
    assert shown_body["title"] == f"{word} Chronicle"
    assert shown_body["owned_holding_count"] == 1
    assert [r["owned_holding_count"] for r in shown_body["releases"]] == [1]
    found = ctl("search", word, "--type", "book", "--json").json()
    assert found["total"] == 1
    assert found["items"][0]["id"] == work_id
    assert word in ctl("work", "show", work_id).out


def test_unknown_work_type_is_validation_error(ctl: Any) -> None:
    res = ctl("search", "x", "--type", "movie")
    assert res.code == 6
    assert "invalid_type" in res.err


def test_bad_token_is_exit_3(ctl: Any) -> None:
    res = ctl("auth", "check", token="acc_notarealtoke_" + "x" * 43)
    assert res.code == 3
    assert "reason: invalid" in res.err


@pytest.mark.skipif(not READONLY_TOKEN, reason="set ACCESSIONCTL_LIVE_READONLY_TOKEN")
def test_read_only_token_cannot_add(ctl: Any, tmp_path: Path) -> None:
    entry_file = tmp_path / "entry.json"
    entry_file.write_text(json.dumps(_entry("Never written " + uuid.uuid4().hex[:8])))
    res = ctl("catalog", "add", "--file", str(entry_file), token=READONLY_TOKEN)
    assert res.code == 3
    assert "INSUFFICIENT_SCOPE" in res.err
    assert "required scope: catalog:write" in res.err


@needs_sponsor
def test_m2_catalog_scenario(ctl: Any, person: Person, tmp_path: Path) -> None:
    """A film Work with a creator and a combo Release (two formats), a copy at a location, an
    owned-formats-only search, a reviewed move, a stale-revision conflict and an identifier round
    trip (api-contract 8.12-8.23), with the sponsor doing what the review policy reserves."""
    word = "Zorblax" + uuid.uuid4().hex[:10]  # one token: matches nothing from earlier runs
    code = "ZX" + uuid.uuid4().hex[:12]
    # The sponsor catalogues the Work and a VERIFIED Blu-ray + DVD Release with a code.
    work_id, release_id = person.verified_release(
        {
            "type": "FILM",
            "title": f"{word} Odyssey",
            "creators": [{"name": f"{word} Example", "role": "DIRECTOR"}],
        },
        formats=["BLU_RAY", "DVD"],
        identifier={"scheme": "CUSTOM", "value": code},
    )
    shown = ctl("release", "show", release_id, "--json")
    assert [f["code"] for f in shown.json()["formats"]] == ["BLU_RAY", "DVD"]

    # Two shelves to move between: locations are not reviewed, so the agent makes them.
    office = ctl("location", "create", "--name", f"Office {word}", "--json")
    assert office.code == 0, office.err
    office_id = office.json()["id"]
    shelf_a = ctl("location", "create", "--name", "Shelf A", "--parent", office_id, "--json")
    shelf_b = ctl("location", "create", "--name", "Shelf B", "--parent", office_id, "--json")
    assert shelf_a.code == 0 and shelf_b.code == 0, shelf_a.err + shelf_b.err
    a_id, b_id = shelf_a.json()["id"], shelf_b.json()["id"]
    listed = ctl("location", "list", "--parent", office_id)
    assert listed.code == 0 and "Shelf A" in listed.out and "Shelf B" in listed.out

    # REVIEW_REQUIRED, expected here: an agent's new Work. The dry run reports it and writes
    # nothing; the real call is refused (exit 7) and nothing is created.
    args = ["--type", "film", "--title", f"{word} Agent Cut", "--creator", f"{word} Other:director"]
    dry = ctl("work", "create", *args, "--dry-run", "--json")
    assert dry.code == 0, dry.err
    assert dry.json()["dry_run"] is True and dry.json()["requires_review"] is True
    refused = ctl("work", "create", *args, "--json")
    assert refused.code == REVIEW_REQUIRED, refused.out + refused.err
    assert "REVIEW_REQUIRED" in refused.err
    assert ctl("search", "--creator", f"{word} Other", "--json").json()["total"] == 0

    # A copy at Shelf A: direct, because the Release is VERIFIED and the code is stored on it.
    entry_file = _write(tmp_path, "copy.json", _copy_entry(release_id, code, location_id=a_id))
    held = ctl("catalog", "add", "--file", entry_file, "--json")
    assert held.code == 0, held.err
    holding_id = held.json()["holding"]["id"]
    current = ctl("holding", "show", holding_id, "--json").json()
    assert current["location"]["id"] == a_id
    revision = current["revision"]

    # Owned only on a set containing both formats: found. Only DVD: excluded (combo case).
    both = ctl("search", "--creator", word, "--owned-formats-only", "BLU_RAY,DVD", "--json")
    assert both.code == 0, both.err
    assert [w["id"] for w in both.json()["items"]] == [work_id]
    assert (
        ctl("search", "--creator", word, "--owned-formats-only", "DVD", "--json").json()["total"]
        == 0
    )
    # The location filter includes descendants.
    assert ctl("search", "--creator", word, "--location", office_id, "--json").json()["total"] == 1

    # Moving the copy edits a stored field, so it is reviewed. REVIEW_REQUIRED, expected here:
    assert ctl("holding", "edit", holding_id, "--location", b_id).code == 2  # revision required
    direct = ctl("holding", "edit", holding_id, "--location", b_id, "--if-match", str(revision))
    assert direct.code == REVIEW_REQUIRED, direct.err
    assert "USER_CONFIRMED_FIELD_CHANGE" in direct.err
    assert ctl("holding", "show", holding_id, "--json").json()["location"]["id"] == a_id
    # ... so the agent files it as a proposal (202, still at Shelf A), and the sponsor approves.
    filed = ctl(
        *("holding", "edit", holding_id, "--location", b_id, "--if-match", str(revision)),
        *("--review-fallback", "proposal", "--json"),
    )
    assert filed.code == 0, filed.err
    assert filed.json()["status"] == "PENDING" and filed.json()["origin"] == "REVIEW_FALLBACK"
    assert ctl("holding", "show", holding_id, "--json").json()["location"]["id"] == a_id
    person.approve(filed.json()["proposal_id"])
    moved = ctl("holding", "show", holding_id, "--json").json()
    assert moved["location"]["id"] == b_id
    assert moved["revision"] == revision + 1
    # An edit against the old revision is a conflict, decided before any review (exit 5).
    stale = ctl("holding", "edit", holding_id, "--location", a_id, "--if-match", str(revision))
    assert stale.code == 5
    assert "REVISION_CONFLICT" in stale.err
    assert ctl("holding", "show", holding_id, "--json").json()["location"]["id"] == b_id

    # Identifier round trip on the Release. Attaching is a stored-field edit: reviewed
    # (expected exit 7), then filed as a proposal and approved by the sponsor.
    extra = "ZY" + uuid.uuid4().hex[:12]
    attach_args = ("identifier", "attach", "--release", release_id, "--scheme", "CUSTOM")
    refused_attach = ctl(*attach_args, "--value", extra, "--json")
    assert refused_attach.code == REVIEW_REQUIRED, refused_attach.err
    nothing = ctl("identifier", "lookup", "--scheme", "CUSTOM", "--value", extra, "--json")
    assert nothing.code == 0 and nothing.json()["matches"] == []  # nothing was attached
    attach = ctl(*attach_args, "--value", extra, "--review-fallback", "proposal", "--json")
    assert attach.code == 0, attach.err
    person.approve(attach.json()["proposal_id"])
    found = ctl("identifier", "lookup", "--scheme", "CUSTOM", "--value", extra, "--json")
    assert [m["release_id"] for m in found.json()["matches"]] == [release_id]
    ident_id = found.json()["matches"][0]["identifier_id"]
    # Removing one is destructive: REVIEW_REQUIRED (expected), so the sponsor deletes it.
    refused_delete = ctl("identifier", "delete", ident_id)
    assert refused_delete.code == REVIEW_REQUIRED, refused_delete.err
    assert "DESTRUCTIVE_OPERATION" in refused_delete.err
    assert person.request("DELETE", f"/api/v1/identifiers/{ident_id}").status_code in (200, 204)
    assert ctl("identifier", "delete", ident_id).code == 4  # NOT_FOUND now


@needs_sponsor
def test_m3_scan_scenario(ctl: Any, person: Person, tmp_path: Path) -> None:
    """scan add -> resolve OWNED -> read-only batch file -> idempotent re-add (api-contract 9),
    then a code for a new item: reviewed, filed as a proposal, approved by the sponsor."""
    seed = uuid.uuid4().int % 10**9
    known = _isbn13(f"978{seed:09d}")
    unknown = _isbn13(f"979{(seed + 1) % 10**9:09d}")
    bad = known[:-1] + str((int(known[-1]) + 1) % 10)
    word = "Scanlantern" + uuid.uuid4().hex[:10]
    key = f"live-scan-{uuid.uuid4()}"
    # The sponsor catalogues the VERIFIED paperback (ISBN `known`); the agent scans copies of it.
    _work_id, release_id = person.verified_release(
        {"type": "BOOK", "title": f"{word} Chronicle", "original_year": 1993},
        formats=["PAPERBACK"],
        identifier={"scheme": "ISBN_13", "value": known},
    )
    add_args = ("scan", "add", known, "--symbology", "EAN_13", "--hint", "book")
    add_args += ("--release-id", release_id)

    # 1. Known but not owned; a dry run writes nothing.
    assert "match status: KNOWN_RELEASE" in ctl("scan", "resolve", known).out
    dry = ctl(*add_args, "--dry-run", "--json")
    assert dry.code == 0, dry.err
    assert dry.json()["dry_run"] is True and dry.json()["requires_review"] is False
    assert "match status: KNOWN_RELEASE" in ctl("scan", "resolve", known).out

    # 2. scan add a copy by its code (direct: the Release is VERIFIED, the code is stored on
    # it); resolve then reports it OWNED.
    add = ctl(*add_args, "--idempotency-key", key, "--json")
    assert add.code == 0, add.err
    added = add.json()
    assert added["created"]["identifier"] is False and added["created"]["holding"] is True
    assert added["identifier"]["normalized_value"] == known
    res = ctl("scan", "resolve", known, "--hint", "book")
    assert res.code == 0, res.err
    assert "match status: OWNED" in res.out and "Paperback" in res.out
    resolved = ctl("scan", "resolve", known, "--json").json()
    assert resolved["match_status"] == "OWNED"
    assert resolved["matches"][0]["release_id"] == release_id
    assert resolved["matches"][0]["owned_holding_count"] == 1

    # 3. A mixed file never writes: per-code statuses, exit 6 for the invalid code, DB unchanged.
    def snapshot() -> tuple[int, int]:
        return int(ctl("search", word, "--json").json()["total"]), _owned(ctl, release_id)

    before = snapshot()
    codes = tmp_path / "codes.txt"
    codes.write_text(f"# mixed\n{known},book\n\n{unknown}\n{bad}\n")
    mixed = ctl("scan", "resolve", "--file", str(codes), "--json")
    assert mixed.code == 6, mixed.err
    results = mixed.json()["results"]
    assert [r.get("match_status") or r["error"]["code"] for r in results] == [
        "OWNED",
        "NONE",
        "INVALID_IDENTIFIER",
    ]
    assert results[2]["error"]["details"]["expected_check_digit"] == known[-1]
    table = ctl("scan", "resolve", "--file", str(codes))
    assert table.code == 6
    assert "INVALID_IDENTIFIER (expected check digit" in table.out
    assert snapshot() == before
    assert "match status: NONE" in ctl("scan", "resolve", unknown).out  # nothing was created
    ok_file = tmp_path / "ok.txt"
    ok_file.write_text(f"{known}\n{unknown}\n")
    assert ctl("scan", "resolve", "--file", str(ok_file)).code == 0

    # 4. The same add with the same key, twice more: replayed, still one holding.
    for _ in range(2):
        again = ctl(*add_args, "--idempotency-key", key, "--json")
        assert again.code == 0, again.err
        assert again.json() == added
    assert _owned(ctl, release_id) == 1

    # 5. The same code as a second new Release is a possible duplicate (exit 5), decided before
    # any review.
    dup = ctl("scan", "add", known, "--work-type", "book", "--work-title", f"{word} Again")
    assert dup.code == 5
    assert "POSSIBLE_DUPLICATE" in dup.err and "--release-id" in dup.err
    assert _owned(ctl, release_id) == 1

    # 6. Another copy on the existing Release by its code makes it two (still direct).
    second = ctl("scan", "add", known, "--release-id", release_id, "--json")
    assert second.code == 0, second.err
    assert second.json()["created"]["identifier"] is False
    assert _owned(ctl, release_id) == 2

    # 7. A code that is new to the catalog needs a new Work and Release: REVIEW_REQUIRED,
    # expected here (exit 7), nothing created. The same call with --review-fallback proposal
    # files it (202); the sponsor approves, and the code then resolves as owned.
    new_args = ("scan", "add", unknown, "--work-type", "book", "--work-title", f"{word} Newcomer")
    refused = ctl(*new_args, "--json")
    assert refused.code == REVIEW_REQUIRED, refused.out + refused.err
    assert "UNVERIFIED_RELEASE_MAPPING" in refused.err
    assert "match status: NONE" in ctl("scan", "resolve", unknown).out
    filed = ctl(*new_args, "--review-fallback", "proposal", "--json")
    assert filed.code == 0, filed.err
    assert filed.json()["status"] == "PENDING"
    assert "match status: NONE" in ctl("scan", "resolve", unknown).out  # not applied yet
    person.approve(filed.json()["proposal_id"])
    assert "match status: OWNED" in ctl("scan", "resolve", unknown).out
