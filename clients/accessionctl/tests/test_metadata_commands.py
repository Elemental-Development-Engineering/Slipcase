"""M4 commands against ``httpx.MockTransport`` (api-contract section 11)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from accessionctl import metadata_commands
from tests.test_catalog_commands import ENV, REL, TOKEN, WORK, Rec, err, ok, run

CAND = "ca0d0000-0000-4000-8000-000000000002"
JOB = "0b000000-0000-4000-8000-000000000001"
IMG = "1a000000-0000-4000-8000-000000000001"
ATTRIBUTION = "This product uses the TMDB API but is not endorsed or certified by TMDB."


def candidate(**over: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "id": CAND,
        "source_kind": "PROVIDER",
        "provider": "tmdb",
        "provider_item_id": "movie:9001",
        "candidate_kind": "WORK",
        "lookup": None,
        "matched_work_id": WORK,
        "matched_release_id": None,
        "suggested": {
            "work.title": {
                "value": "The Lantern Keeper",
                "evidence": "title: The Lantern Keeper",
                "confidence": "PROBABLE_WORK",
            },
            "work.original_year": {
                "value": 1993,
                "evidence": "release_date: 1993-06-11",
                "confidence": "PROBABLE_WORK",
            },
        },
        "confidence_category": "PROBABLE_WORK",
        "provenance": {
            "provider": "tmdb",
            "retrieved_at": "2026-11-07T15:00:04.002Z",
            "source_url": "https://api.themoviedb.org/3/search/movie",
            "payload_sha256": None,
            "attribution": ATTRIBUTION,
            "from_cache": False,
        },
        "status": "OPEN",
        "job_id": None,
        "expires_at": "2026-12-07T15:00:04.010Z",
        "decided_at": None,
        "decided_by": None,
        "created_by": "agent:hermes",
        "created_at": "2026-11-07T15:00:04.010Z",
        "updated_at": "2026-11-07T15:00:04.010Z",
    }
    body.update(over)
    return body


def job(state: str = "PENDING", **over: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "id": JOB,
        "type": "METADATA_FETCH",
        "state": state,
        "payload": {"work_id": WORK},
        "actor": {"kind": "agent", "id": "x", "label": "agent:hermes"},
        "attempts": 0,
        "max_attempts": 5,
        "run_after": "2026-11-07T15:00:00.000Z",
        "claimed_at": None,
        "lease_expires_at": None,
        "last_error": None,
        "result": None,
        "dedupe_key": f"work:{WORK}",
        "completed_at": None,
        "created_at": "2026-11-07T15:00:00.000Z",
        "updated_at": "2026-11-07T15:00:00.000Z",
    }
    body.update(over)
    return body


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    slept: list[float] = []
    clock = [0.0]

    def fake_sleep(seconds: float) -> None:
        slept.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr(metadata_commands, "sleep", fake_sleep)
    monkeypatch.setattr(metadata_commands, "monotonic", lambda: clock[0])
    return slept


def sent_keys(rec: Rec) -> list[str]:
    return [r.headers.get("idempotency-key", "") for r in rec.requests]


# --------------------------------------------------------------------------- search


def test_metadata_search_body_and_output(capsys: pytest.CaptureFixture[str]) -> None:
    rec = ok({"candidates": [candidate()], "providers": ["tmdb"], "warnings": []})
    code = run(
        rec, "metadata", "search", "The Lantern Keeper", "--type", "film", "--creator", "B. Ex",
        "--year", "1993", "--provider", "TMDB", "--provider", "tmdb", "--limit", "5",
    )  # fmt: skip
    assert code == 0
    assert rec.last.method == "POST" and rec.last.url.path == "/api/v1/metadata/search"
    assert rec.sent() == {
        "query": "The Lantern Keeper",
        "type": "FILM",
        "creator": "B. Ex",
        "year": 1993,
        "providers": ["tmdb"],
        "limit": 5,
    }
    assert "idempotency-key" not in rec.last.headers  # a POST read
    assert rec.last.headers["authorization"] == f"Bearer {TOKEN}"
    out = capsys.readouterr().out
    assert CAND in out and "PROBABLE_WORK" in out and "The Lantern Keeper" in out
    assert f"source: {ATTRIBUTION}" in out  # attribution is shown with provider data


def test_metadata_search_json_and_warnings(capsys: pytest.CaptureFixture[str]) -> None:
    body = {
        "candidates": [],
        "providers": ["openlibrary", "tmdb"],
        "warnings": [{"code": "PROVIDER_UNAVAILABLE", "message": "tmdb: down", "details": {}}],
    }
    assert run(ok(body), "metadata", "search", "x", "--json") == 0
    assert json.loads(capsys.readouterr().out) == body
    assert run(ok(body), "metadata", "search", "x") == 0
    out = capsys.readouterr().out
    assert "no candidates" in out and "warning PROVIDER_UNAVAILABLE" in out


def test_metadata_search_errors_map_to_exit_codes() -> None:
    assert (
        run(err(503, "PROVIDER_UNAVAILABLE", reason="none_enabled"), "metadata", "search", "x") == 8
    )
    assert run(err(422, "VALIDATION_FAILED"), "metadata", "search", "x") == 6
    assert run(err(429, "RATE_LIMITED"), "metadata", "search", "x") == 9


@pytest.mark.parametrize(
    "argv",
    [
        ["metadata", "search", "   "],
        ["metadata", "search", "x" * 201],
        ["metadata", "search", "x", "--limit", "26"],
        ["metadata", "search", "x", "--type", "MUSIC"],
        ["metadata", "search", "x", "--provider", "Bad Name!"],
    ],
)
def test_metadata_search_usage_errors_make_no_request(argv: list[str]) -> None:
    rec = ok({})
    assert run(rec, *argv) == 2
    assert rec.requests == []


# --------------------------------------------------------------------------- candidates


def test_candidate_list_filters() -> None:
    body = {"total": 1, "limit": 50, "offset": 0, "items": [candidate()]}
    rec = ok(body)
    assert run(
        rec, "metadata", "candidate", "list", "--work-id", WORK, "--status", "open",
        "--job-id", JOB, "--limit", "10",
    ) == 0  # fmt: skip
    assert dict(rec.last.url.params) == {
        "work_id": WORK,
        "status": "OPEN",
        "job_id": JOB,
        "limit": "10",
    }


def test_candidate_list_prints_each_attribution_once(capsys: pytest.CaptureFixture[str]) -> None:
    other = candidate(id="c2", provenance={**candidate()["provenance"]})
    body = {"total": 2, "limit": 50, "offset": 0, "items": [candidate(), other]}
    assert run(ok(body), "metadata", "candidate", "list") == 0
    out = capsys.readouterr().out
    assert out.count(f"source: {ATTRIBUTION}") == 1


def test_candidate_get_shows_the_preview(capsys: pytest.CaptureFixture[str]) -> None:
    detail = candidate(
        preview=[
            {
                "field": "work.title",
                "current": "Lantern Keeper",
                "suggested": "The Lantern Keeper",
                "changes": True,
                "protected": True,
                "acceptable": True,
            },
            {
                "field": "work.original_year",
                "current": None,
                "suggested": 1993,
                "changes": True,
                "protected": False,
                "acceptable": True,
            },
        ]
    )
    rec = ok(detail)
    assert run(rec, "metadata", "candidate", "get", CAND) == 0
    assert rec.last.method == "GET" and rec.last.url.path == f"/api/v1/metadata/candidates/{CAND}"
    out = capsys.readouterr().out
    assert "work.title" in out and "changes,protected" in out and "evidence work.title" in out
    assert ATTRIBUTION in out
    assert run(err(404, "NOT_FOUND"), "metadata", "candidate", "get", CAND) == 4


ACCEPTED = {
    "candidate": candidate(status="ACCEPTED"),
    "applied": ["work.title"],
    "unchanged": ["work.original_year"],
    "work": {"id": WORK, "revision": 5},
    "release": None,
    "warnings": [],
}


def test_candidate_accept_sends_named_fields_and_revisions(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rec = ok(ACCEPTED)
    code = run(
        rec, "metadata", "candidate", "accept", CAND, "--field", "work.title",
        "--field", "work.original_year", "--expected-work-revision", '"4"',
        "--overwrite-confirmed", "--idempotency-key", "k-1",
    )  # fmt: skip
    assert code == 0
    assert rec.last.method == "POST"
    assert rec.last.url.path == f"/api/v1/metadata/candidates/{CAND}/accept"
    assert rec.sent() == {
        "fields": ["work.title", "work.original_year"],
        "expected_work_revision": 4,
        "overwrite_confirmed": True,
    }
    assert rec.last.headers["idempotency-key"] == "k-1" and "if-match" not in rec.last.headers
    assert "dry_run" not in rec.last.url.params
    captured = capsys.readouterr()
    assert "accepted candidate" in captured.out and "applied: work.title" in captured.out
    assert "idempotency-key: k-1" in captured.err


def test_candidate_accept_generates_an_idempotency_key() -> None:
    rec = ok(ACCEPTED)
    assert run(rec, "metadata", "candidate", "accept", CAND, "--field", "work.title",
               "--expected-work-revision", "1") == 0  # fmt: skip
    assert len(sent_keys(rec)[0]) >= 32


def test_candidate_accept_needs_the_expected_revision(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rec = ok(ACCEPTED)
    assert run(rec, "metadata", "candidate", "accept", CAND, "--field", "work.title") == 2
    assert "--expected-work-revision" in capsys.readouterr().err
    assert run(rec, "metadata", "candidate", "accept", CAND, "--field", "release.language") == 2
    assert "--expected-release-revision" in capsys.readouterr().err
    assert rec.requests == []


def test_candidate_accept_release_field_and_explicit_target() -> None:
    rec = ok(ACCEPTED)
    assert run(
        rec, "metadata", "candidate", "accept", CAND, "--field", "release.language",
        "--expected-release-revision", "2", "--release-id", REL, "--dry-run",
    ) == 0  # fmt: skip
    assert rec.last.url.params["dry_run"] == "true"
    assert rec.sent() == {
        "fields": ["release.language"],
        "expected_release_revision": 2,
        "release_id": REL,
    }


@pytest.mark.parametrize(
    "extra",
    [
        ["--field", "title"],
        ["--field", "work.title", "--field", "work.title"],
        ["--field", "work.title", "--expected-work-revision", "abc"],
        ["--field", "work.title", "--expected-work-revision", "1", "--field", "WORK.X"],
    ],
)
def test_candidate_accept_usage_errors(extra: list[str]) -> None:
    rec = ok(ACCEPTED)
    assert run(rec, "metadata", "candidate", "accept", CAND, *extra) == 2
    assert rec.requests == []


def test_candidate_accept_server_errors() -> None:
    args = ("metadata", "candidate", "accept", CAND, "--field", "work.title",
            "--expected-work-revision", "1")  # fmt: skip
    assert run(err(409, "REVISION_CONFLICT"), *args) == 5
    assert run(err(409, "CANDIDATE_NOT_OPEN", candidate_id="x"), *args) == 5
    assert run(err(422, "user_confirmed_field"), *args) == 6
    assert run(err(403, "REVIEW_REQUIRED"), *args) == 7


def test_candidate_decline(capsys: pytest.CaptureFixture[str]) -> None:
    rec = ok({"candidate": candidate(status="DECLINED"), "warnings": []})
    assert run(rec, "metadata", "candidate", "decline", CAND, "--idempotency-key", "d-1") == 0
    assert rec.last.url.path == f"/api/v1/metadata/candidates/{CAND}/decline"
    assert rec.last.content == b"" and rec.last.headers["idempotency-key"] == "d-1"
    assert "declined candidate" in capsys.readouterr().out
    assert run(err(409, "CANDIDATE_NOT_OPEN"), "metadata", "candidate", "decline", CAND) == 5


# --------------------------------------------------------------------------- enrich and jobs


def test_works_enrich_prints_the_job_id(capsys: pytest.CaptureFixture[str]) -> None:
    rec = ok({"job": job(), "created": True, "warnings": []}, 202)
    assert run(rec, "works", "enrich", WORK, "--provider", "openlibrary") == 0
    assert rec.last.method == "POST" and rec.last.url.path == f"/api/v1/works/{WORK}/enrich"
    assert rec.sent() == {"providers": ["openlibrary"]}
    assert len(rec.requests) == 1  # no polling without --wait
    out = capsys.readouterr().out
    assert f"queued job {JOB}" in out and f"accessionctl jobs get {JOB}" in out


def test_works_enrich_without_providers_sends_no_body() -> None:
    rec = ok({"job": job(), "created": False, "warnings": []}, 202)
    assert run(rec, "works", "enrich", WORK) == 0
    assert rec.last.content == b""


def test_works_enrich_json(capsys: pytest.CaptureFixture[str]) -> None:
    body = {"job": job(), "created": True, "warnings": []}
    assert run(ok(body, 202), "works", "enrich", WORK, "--json") == 0
    assert json.loads(capsys.readouterr().out) == body


def test_works_enrich_wait_polls_until_the_job_finishes(
    capsys: pytest.CaptureFixture[str], no_waiting: list[float]
) -> None:
    states = iter(["RUNNING", "RUNNING", "SUCCEEDED"])
    done = job(
        "SUCCEEDED",
        attempts=1,
        completed_at="2026-11-07T15:00:09.000Z",
        result={
            "work_id": WORK,
            "candidate_ids": [CAND],
            "providers": ["openlibrary"],
            "failures": [],
        },
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(202, json={"job": job(), "created": True, "warnings": []})
        assert request.url.path == f"/api/v1/jobs/{JOB}"
        state = next(states)
        return httpx.Response(200, json=done if state == "SUCCEEDED" else job(state))

    rec = Rec(handler)
    assert run(rec, "works", "enrich", WORK, "--wait", "--poll-interval", "3") == 0
    assert [r.method for r in rec.requests] == ["POST", "GET", "GET", "GET"]
    assert no_waiting == [3.0, 3.0]
    out = capsys.readouterr().out
    assert "SUCCEEDED" in out and CAND in out and f"--job-id {JOB}" in out


def test_works_enrich_wait_failed_job_exits_1(capsys: pytest.CaptureFixture[str]) -> None:
    failed = job("FAILED", attempts=5, last_error="ProviderUnavailable: tmdb: down")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(202, json={"job": job(), "created": True, "warnings": []})
        return httpx.Response(200, json=failed)

    assert run(Rec(handler), "works", "enrich", WORK, "--wait") == 1
    assert "last error: ProviderUnavailable" in capsys.readouterr().out


def test_works_enrich_wait_times_out_but_leaves_the_job(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = (
            {"job": job(), "created": True, "warnings": []}
            if request.method == "POST"
            else job("RUNNING")
        )
        return httpx.Response(202 if request.method == "POST" else 200, json=body)

    rec = Rec(handler)
    assert (
        run(rec, "works", "enrich", WORK, "--wait", "--timeout", "5", "--poll-interval", "2") == 1
    )
    assert "check later with" in capsys.readouterr().err
    assert len(rec.requests) <= 5


def _shared_job_rec(created: bool) -> Rec:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(
                202, json={"job": job("RUNNING"), "created": created, "warnings": []}
            )
        return httpx.Response(
            404,
            json={
                "error": {
                    "code": "NOT_FOUND",
                    "message": "job not found",
                    "details": {"resource_type": "job"},
                    "hint": None,
                    "request_id": "req_1",
                }
            },
        )

    return Rec(handler)


def test_works_enrich_wait_on_someone_elses_job_is_not_an_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rec = _shared_job_rec(created=False)
    assert run(rec, "works", "enrich", WORK, "--wait") == 0
    assert [r.method for r in rec.requests] == ["POST", "GET"]
    out = capsys.readouterr().out
    assert f"job {JOB} already queued for this Work" in out
    assert "note: someone else's lookup is already running" in out
    assert f"metadata candidate list --work-id {WORK}" in out


def test_works_enrich_wait_on_someone_elses_job_json(capsys: pytest.CaptureFixture[str]) -> None:
    assert run(_shared_job_rec(created=False), "works", "enrich", WORK, "--wait", "--json") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["created"] is False and out["job"]["state"] == "RUNNING"
    assert out["job_readable"] is False
    assert "someone else's lookup" in out["note"] and WORK in out["note"]


def test_works_enrich_wait_404_on_a_job_it_created_is_still_an_error() -> None:
    assert run(_shared_job_rec(created=True), "works", "enrich", WORK, "--wait") == 4


def test_works_enrich_dry_run_does_not_poll() -> None:
    rec = ok({"job": job(), "created": True, "dry_run": True, "warnings": []}, 200)
    assert run(rec, "works", "enrich", WORK, "--dry-run", "--wait") == 0
    assert len(rec.requests) == 1 and rec.last.url.params["dry_run"] == "true"


def test_works_enrich_errors() -> None:
    assert run(err(404, "NOT_FOUND"), "works", "enrich", WORK) == 4
    assert run(err(422, "provider_not_enabled"), "works", "enrich", WORK) == 6
    assert (
        run(err(503, "PROVIDER_UNAVAILABLE", reason="none_enabled"), "works", "enrich", WORK) == 8
    )


def test_jobs_get(capsys: pytest.CaptureFixture[str]) -> None:
    rec = ok(job("FAILED", attempts=2, last_error="boom"))
    assert run(rec, "jobs", "get", JOB) == 0
    assert rec.last.url.path == f"/api/v1/jobs/{JOB}"
    out = capsys.readouterr().out
    assert "FAILED" in out and "attempts: 2/5" in out and "last error: boom" in out
    assert run(err(404, "NOT_FOUND"), "jobs", "get", JOB) == 4


def test_server_text_is_stripped_of_control_characters(
    capsys: pytest.CaptureFixture[str],
) -> None:
    evil = candidate()
    evil["suggested"]["work.title"]["value"] = "Title\x1b[31m red \x07"
    assert run(ok({"candidates": [evil], "providers": ["tmdb"], "warnings": []}),
               "metadata", "search", "x") == 0  # fmt: skip
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\x07" not in out


# --------------------------------------------------------------------------- images

IMAGE_BODY = {
    "id": IMG,
    "owner": {"kind": "RELEASE", "id": REL},
    "role": "COVER",
    "is_primary": True,
    "position": 0,
    "variants": [],
    "variants_job_id": JOB,
    "warnings": [],
}


def jpeg(tmp_path: Path, size: int = 64) -> Path:
    path = tmp_path / "cover.jpg"
    path.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * size)
    return path


def test_images_upload_is_multipart_with_the_contract_field_names(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rec = ok(IMAGE_BODY, 201)
    code = run(
        rec, "images", "upload", str(jpeg(tmp_path)), "--release-id", REL, "--role", "cover",
        "--primary", "--position", "2", "--replaces", IMG, "--idempotency-key", "u-1",
    )  # fmt: skip
    assert code == 0
    request = rec.last
    assert request.method == "POST" and request.url.path == "/api/v1/images"
    assert request.headers["content-type"].startswith("multipart/form-data; boundary=")
    assert request.headers["idempotency-key"] == "u-1"
    body = request.content
    for fragment in (
        b'name="release_id"\r\n\r\n' + REL.encode(),
        b'name="role"\r\n\r\nCOVER',
        b'name="is_primary"\r\n\r\ntrue',
        b'name="position"\r\n\r\n2',
        b'name="replaces_image_id"\r\n\r\n' + IMG.encode(),
        b'name="file"; filename="cover.jpg"',
        b"\xff\xd8\xff\xe0",
    ):
        assert fragment in body
    assert b"work_id" not in body and b"holding_id" not in body
    assert TOKEN.encode() not in body  # the token only travels in the header
    out = capsys.readouterr().out
    assert f"image {IMG} uploaded" in out and f"variants pending: job {JOB}" in out


def test_images_upload_dry_run_and_defaults(tmp_path: Path) -> None:
    rec = ok({**IMAGE_BODY, "dry_run": True}, 200)
    assert run(rec, "images", "upload", str(jpeg(tmp_path)), "--work-id", WORK, "--dry-run") == 0
    assert rec.last.url.params["dry_run"] == "true"
    assert b'name="work_id"' in rec.last.content and b'name="role"' not in rec.last.content


def test_images_upload_usage_errors_make_no_request(tmp_path: Path) -> None:
    rec = ok(IMAGE_BODY, 201)
    assert run(rec, "images", "upload", str(jpeg(tmp_path))) == 2  # no owner
    assert (
        run(rec, "images", "upload", str(jpeg(tmp_path)), "--work-id", WORK, "--release-id", REL)
        == 2
    )
    assert run(rec, "images", "upload", str(tmp_path / "missing.jpg"), "--work-id", WORK) == 2
    assert (
        run(rec, "images", "upload", str(jpeg(tmp_path)), "--work-id", WORK, "--position", "1000")
        == 2
    )
    empty = tmp_path / "empty.jpg"
    empty.write_bytes(b"")
    assert run(rec, "images", "upload", str(empty), "--work-id", WORK) == 2
    big = tmp_path / "big.jpg"
    big.write_bytes(b"\0" * (metadata_commands.IMAGE_MAX_BYTES + 1))
    assert run(rec, "images", "upload", str(big), "--work-id", WORK) == 2
    assert rec.requests == []


def test_images_upload_server_errors(tmp_path: Path) -> None:
    args = ("images", "upload", str(jpeg(tmp_path)), "--work-id", WORK)
    assert run(err(413, "UPLOAD_TOO_LARGE"), *args) == 1
    assert run(err(415, "UNSUPPORTED_MEDIA_TYPE"), *args) == 1
    assert run(err(422, "image_decode_failed"), *args) == 6
    assert run(err(404, "NOT_FOUND"), *args) == 4
    assert run(err(403, "INSUFFICIENT_SCOPE"), *args) == 3


def test_images_list_reads_the_owner_summary(capsys: pytest.CaptureFixture[str]) -> None:
    images = [
        {"id": IMG, "role": "COVER", "is_primary": True, "position": 0, "width": 640, "height": 960}
    ]
    summary = {"total": 1, "cover_id": IMG, "items": images}
    rec = ok({"id": REL, "images": summary})
    assert run(rec, "images", "list", "--release-id", REL) == 0
    assert rec.last.url.path == f"/api/v1/releases/{REL}"
    out = capsys.readouterr().out
    assert IMG in out and "COVER" in out and "yes" in out and "640x960" in out
    assert "pending" in out and "1 image(s)" in out
    assert (
        run(ok({"id": REL, "images": summary}), "images", "list", "--release-id", REL, "--json")
        == 0
    )
    assert json.loads(capsys.readouterr().out) == summary
    empty = {"total": 0, "cover_id": None, "items": []}
    assert run(ok({"id": WORK, "images": empty}), "images", "list", "--work-id", WORK) == 0
    assert "no images" in capsys.readouterr().out
    assert (
        run(ok({"id": WORK, "images": empty}), "images", "list", "--work-id", WORK, "--json") == 0
    )
    assert json.loads(capsys.readouterr().out) == empty


def test_images_list_marks_only_the_cover_and_reports_ready_variants(
    capsys: pytest.CaptureFixture[str],
) -> None:
    other = "ffffffff-0000-4000-8000-000000000001"
    items = [
        {
            "id": other,
            "role": "BACK",
            "is_primary": False,
            "position": 1,
            "width": 10,
            "height": 20,
            "variants": [{"size": 320}],
        },
        {
            "id": IMG,
            "role": "COVER",
            "is_primary": True,
            "position": 0,
            "width": 640,
            "height": 960,
            "variants": [],
        },
    ]
    summary = {"total": 2, "cover_id": IMG, "items": items}
    assert run(ok({"id": WORK, "images": summary}), "images", "list", "--work-id", WORK) == 0
    rows = {line.split()[0]: line.split() for line in capsys.readouterr().out.splitlines()[1:3]}
    assert rows[other][1:5] == ["BACK", "no", "no", "1"] and rows[other][-1] == "ready"
    assert rows[IMG][1:5] == ["COVER", "yes", "yes", "0"] and rows[IMG][-1] == "pending"


def test_images_list_without_a_server_summary_is_an_error() -> None:
    assert run(ok({"id": WORK}), "images", "list", "--work-id", WORK) == 1
    # The old assumption, a bare array, is not an ImagesSummary either.
    assert run(ok({"id": WORK, "images": []}), "images", "list", "--work-id", WORK) == 1


def test_images_delete(capsys: pytest.CaptureFixture[str]) -> None:
    rec = ok({"id": IMG, "deleted": True, "warnings": []})
    assert run(rec, "images", "delete", IMG, "--idempotency-key", "x-1") == 0
    assert rec.last.method == "DELETE" and rec.last.url.path == f"/api/v1/images/{IMG}"
    assert rec.last.headers["idempotency-key"] == "x-1" and "if-match" not in rec.last.headers
    assert f"image {IMG} deleted" in capsys.readouterr().out
    dry = ok({"id": IMG, "deleted": True, "dry_run": True, "warnings": []})
    assert run(dry, "images", "delete", IMG, "--dry-run") == 0
    assert dry.last.url.params["dry_run"] == "true"
    assert run(err(404, "NOT_FOUND"), "images", "delete", IMG) == 4


IMAGE_VIEW = {
    **{k: v for k, v in IMAGE_BODY.items() if k != "warnings"},
    "mime_type": "image/jpeg",
    "width": 1600,
    "height": 2400,
    "byte_size": 812345,
    "sha256": "5b7d",
    "source": "USER_UPLOAD",
    "provider": None,
    "attribution": None,
    "source_url": None,
    "variants": [
        {
            "size": 320,
            "width": 320,
            "height": 480,
            "mime_type": "image/webp",
            "byte_size": 1,
            "url": f"/api/v1/images/{IMG}/variant/320",
        }
    ],
    "variants_job_id": None,
    "created_by": "user:ada",
    "created_at": "2026-11-07T16:00:00.000Z",
    "updated_at": "2026-11-07T16:00:00.000Z",
}


def test_images_get(capsys: pytest.CaptureFixture[str]) -> None:
    rec = ok(IMAGE_VIEW)
    assert run(rec, "images", "get", IMG) == 0
    assert rec.last.method == "GET" and rec.last.url.path == f"/api/v1/images/{IMG}"
    assert "idempotency-key" not in rec.last.headers
    out = capsys.readouterr().out
    assert f"image {IMG}  COVER  primary  position 0" in out
    assert f"owner: RELEASE {REL}" in out and "variant 320: 320x480" in out
    assert run(ok(IMAGE_VIEW), "images", "get", IMG, "--json") == 0
    assert json.loads(capsys.readouterr().out) == IMAGE_VIEW
    assert run(err(404, "NOT_FOUND"), "images", "get", IMG) == 4


def test_images_update_patches_only_the_given_fields(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rec = ok({**IMAGE_VIEW, "role": "BACK", "warnings": []})
    code = run(
        rec, "images", "update", IMG, "--role", "back", "--no-primary", "--position", "3",
        "--idempotency-key", "p-1",
    )  # fmt: skip
    assert code == 0
    assert rec.last.method == "PATCH" and rec.last.url.path == f"/api/v1/images/{IMG}"
    assert rec.sent() == {"role": "BACK", "is_primary": False, "position": 3}
    assert rec.last.headers["idempotency-key"] == "p-1"
    out = capsys.readouterr().out
    assert f"image {IMG} updated  BACK" in out and "idempotency key: p-1" in out

    rec = ok({**IMAGE_VIEW, "warnings": []})
    assert run(rec, "images", "update", IMG, "--primary") == 0
    assert rec.sent() == {"is_primary": True}
    generated = rec.last.headers["idempotency-key"]
    assert generated and generated in capsys.readouterr().err


def test_images_update_dry_run_and_json(capsys: pytest.CaptureFixture[str]) -> None:
    body = {**IMAGE_VIEW, "position": 2, "dry_run": True, "warnings": []}
    rec = ok(body)
    assert run(rec, "images", "update", IMG, "--position", "2", "--dry-run", "--json") == 0
    assert rec.last.url.params["dry_run"] == "true"
    assert json.loads(capsys.readouterr().out) == body


@pytest.mark.parametrize(
    "extra",
    [
        [],  # nothing to change
        ["--position", "1000"],
        ["--position", "-1"],
        ["--primary", "--no-primary"],
        ["--role", "poster"],
    ],
)
def test_images_update_usage_errors_make_no_request(extra: list[str]) -> None:
    rec = ok(IMAGE_VIEW)
    assert run(rec, "images", "update", IMG, *extra) == 2
    assert rec.requests == []


def test_images_update_server_errors() -> None:
    assert run(err(404, "NOT_FOUND"), "images", "update", IMG, "--primary") == 4
    assert run(err(422, "VALIDATION_FAILED"), "images", "update", IMG, "--primary") == 6
    assert run(err(503, "MAINTENANCE_IN_PROGRESS"), "images", "update", IMG, "--primary") == 8


# --------------------------------------------------------------------------- tokens


def test_the_token_is_never_an_argument() -> None:
    rec = ok({})
    assert run(rec, "jobs", "get", JOB, "--token", TOKEN) == 2
    assert rec.requests == []
    assert ENV["ACCESSION_TOKEN"] == TOKEN
