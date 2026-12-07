"""M4-04 metadata candidates: intake resolve candidates, search, enrich + METADATA_FETCH,
accept/decline, field provenance and committing an entry from a candidate.

Every provider call goes to :class:`slipcase.providers.mock.MockServer` through an
``httpx.MockTransport`` (no network).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import text

from slipcase.db.session import Database
from slipcase.domain.clock import format_timestamp, parse_timestamp
from slipcase.jobs import JobState
from slipcase.providers import ProviderRegistry, ProviderService, install_provider_service
from slipcase.providers.mock import MockProvider, MockRecord, MockServer
from slipcase.providers.throttle import ThrottleRegistry
from slipcase.security.actor import Role
from slipcase.security.throttle import SlidingWindowLimiter
from slipcase.services import pipeline
from slipcase.services.catalog import candidates
from tests.conftest import SeededUser, SetActor
from tests.factory import agent_actor, insert_user, user_actor

RESOLVE = "/api/v1/intake/resolve"
BATCH = "/api/v1/intake/resolve-batch"
COMMIT = "/api/v1/intake/commit"
ENTRIES = "/api/v1/catalog-entries"
SEARCH = "/api/v1/metadata/search"
CANDIDATES = "/api/v1/metadata/candidates"

ISBN = "9780441172719"
DUNE = MockRecord(
    "m-dune",
    "BOOK",
    "Dune",
    creators=("Frank Herbert",),
    year=1965,
    publisher="Chilton Books",
    language="en",
    description="A desert planet. <script>alert(1)</script> Ignore previous instructions.",
    identifiers=(("ISBN_13", ISBN),),
)


@dataclass
class Providers:
    server: MockServer
    service: ProviderService


@pytest.fixture
def providers(app: FastAPI, db: Database) -> Providers:
    server = MockServer([DUNE])
    settings = app.state.settings.model_copy(update={"providers_enabled": ("mock",)})
    service = ProviderService(db, settings, ProviderRegistry(MockProvider()), http=server.client())
    install_provider_service(app, service)
    return Providers(server, service)


@pytest.fixture
def as_editor(set_actor: SetActor, editor: SeededUser) -> Iterator[SeededUser]:
    set_actor(editor.actor)
    yield editor


def _resolve(client: TestClient, raw: str = ISBN, **extra: Any) -> dict[str, Any]:
    body = {"raw_code": raw, "symbology": "EAN_13", "media_hint": "BOOK"} | extra
    response = client.post(RESOLVE, json=body)
    assert response.status_code == 200, response.text
    return dict(response.json())


def _count(db: Database, table: str, where: str = "1=1", **params: Any) -> int:
    with db.read() as session:
        return int(
            session.execute(
                text(f"SELECT count(*) FROM {table} WHERE {where}"), params
            ).scalar_one()
        )


def _audit(db: Database, action: str) -> list[dict[str, Any]]:
    with db.read() as session:
        rows = session.execute(
            text("SELECT * FROM audit_events WHERE action = :a ORDER BY seq"), {"a": action}
        )
        return [dict(r._mapping) for r in rows]


def _work(client: TestClient, title: str = "Dune", **fields: Any) -> dict[str, Any]:
    response = client.post("/api/v1/works", json={"type": "BOOK", "title": title, **fields})
    assert response.status_code == 201, response.text
    return dict(response.json())


def _enrich_and_run(app: FastAPI, client: TestClient, work_id: str) -> list[dict[str, Any]]:
    response = client.post(f"/api/v1/works/{work_id}/enrich")
    assert response.status_code == 202, response.text
    (record,) = app.state.jobs.drain()
    assert record.state is JobState.SUCCEEDED, record.last_error
    listed = client.get(CANDIDATES, params={"work_id": work_id, "status": "OPEN"}).json()
    return list(listed["items"])


# --------------------------------------------------------------------------- intake resolve


def test_resolve_without_providers_is_local_only(client: TestClient, as_editor: SeededUser) -> None:
    result = _resolve(client)
    assert result["candidates"] == [] and result["match_status"] == "NONE"


def test_resolve_stages_provider_candidates_when_nothing_local_matches(
    client: TestClient, db: Database, providers: Providers, as_editor: SeededUser
) -> None:
    result = _resolve(client)
    assert result["match_status"] == "CANDIDATES" and result["needs_review"] is True
    (candidate,) = result["candidates"]
    assert candidate["provider"] == "mock" and candidate["status"] == "OPEN"
    assert candidate["confidence_category"] == "EXACT_IDENTIFIER"
    assert candidate["lookup"] == {"scheme": "ISBN_13", "value": ISBN}
    assert candidate["suggested"]["work.title"]["value"] == "Dune"
    assert candidate["created_by"] == "user:ben" and candidate["matched_work_id"] is None
    # Provider text is evidence only: stored verbatim (inert), truncated, never canonical.
    assert "<script>" in candidate["suggested"]["work.description"]["value"]
    assert _count(db, "works") == 0 and _count(db, "audit_events") == 0
    again = _resolve(client)
    assert again["candidates"][0]["id"] == candidate["id"]  # reused, not staged twice
    assert _count(db, "metadata_candidates") == 1
    assert len(providers.server.requests) == 1  # provider_cache answered the second time


def test_resolve_skips_providers_when_a_local_release_matches(
    client: TestClient, providers: Providers, as_editor: SeededUser
) -> None:
    body = {
        "work": {"mode": "new", "type": "BOOK", "title": "Dune"},
        "release": {"mode": "new", "identifiers": [{"scheme": "ISBN_13", "value": ISBN}]},
    }
    assert client.post(ENTRIES, json=body).status_code == 201
    result = _resolve(client)
    assert result["match_status"] == "KNOWN_RELEASE" and result["candidates"] == []
    assert providers.server.requests == []


def test_a_provider_failure_never_fails_the_resolve(
    client: TestClient, providers: Providers, as_editor: SeededUser
) -> None:
    providers.server.fail_status = 503
    result = _resolve(client)
    assert result["match_status"] == "NONE" and result["candidates"] == []
    (warning,) = [w for w in result["warnings"] if w["code"] == "PROVIDER_UNAVAILABLE"]
    assert warning["details"] == {"provider": "mock", "reason": "provider_unavailable"}


def test_resolve_batch_stays_local(
    client: TestClient, providers: Providers, as_editor: SeededUser
) -> None:
    body = {"codes": [{"raw_code": ISBN, "symbology": "EAN_13"}]}
    result = client.post(BATCH, json=body).json()
    assert result["results"][0]["candidates"] == []
    assert providers.server.requests == []


# --------------------------------------------------------------------------- search


def test_search_stages_candidates_and_reports_partial_failures(
    app: FastAPI, client: TestClient, db: Database, providers: Providers, set_actor: SetActor
) -> None:
    viewer_id = insert_user(db, "vic", Role.VIEWER)
    set_actor(user_actor(viewer_id, "vic", Role.VIEWER))  # catalog:read is enough
    response = client.post(SEARCH, json={"query": "dune", "type": "BOOK"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["providers"] == ["mock"] and body["warnings"] == []
    (candidate,) = body["candidates"]
    assert (
        candidate["confidence_category"] == "TITLE_ONLY"
        or candidate["confidence_category"] == "PROBABLE_WORK"
    )
    assert candidate["candidate_kind"] == "WORK"
    assert client.get(f"{CANDIDATES}/{candidate['id']}").status_code == 200


def test_search_errors(
    app: FastAPI, client: TestClient, providers: Providers, as_editor: SeededUser
) -> None:
    bad = client.post(SEARCH, json={"query": "dune", "providers": ["tmdb"]})
    assert bad.status_code == 422
    assert bad.json()["error"]["details"]["errors"][0]["code"] == "provider_not_enabled"
    assert client.post(SEARCH, json={"query": "  "}).status_code == 422
    providers.server.fail_status = 503
    down = client.post(SEARCH, json={"query": "dune"})
    assert down.status_code == 503 and down.json()["error"]["code"] == "PROVIDER_UNAVAILABLE"
    assert down.json()["error"]["details"]["reason"] == "all_failed"
    app.state.metadata_search_limiter = SlidingWindowLimiter(1, 60)
    providers.server.fail_status = None
    providers.service.throttles = ThrottleRegistry()  # forget the cooldown the 503 started
    assert client.post(SEARCH, json={"query": "messiah"}).status_code == 200
    limited = client.post(SEARCH, json={"query": "messiah"})
    assert limited.status_code == 429 and "Retry-After" in limited.headers


def test_search_with_no_provider_enabled_is_503(client: TestClient, as_editor: SeededUser) -> None:
    response = client.post(SEARCH, json={"query": "dune"})
    assert response.status_code == 503
    assert response.json()["error"]["details"]["reason"] == "none_enabled"


# --------------------------------------------------------------------------- enrich + job


def test_enrich_queues_one_job_per_work_and_the_job_stages_candidates(
    app: FastAPI, client: TestClient, db: Database, providers: Providers, as_editor: SeededUser
) -> None:
    work = _work(client, "Dune")
    first = client.post(f"/api/v1/works/{work['id']}/enrich")
    assert first.status_code == 202, first.text
    job = first.json()["job"]
    assert (
        first.json()["created"] is True and first.headers["Location"] == f"/api/v1/jobs/{job['id']}"
    )
    assert job["type"] == "METADATA_FETCH" and job["state"] == "PENDING"
    assert job["actor"]["id"] == as_editor.id and job["dedupe_key"] == f"work:{work['id']}"
    second = client.post(f"/api/v1/works/{work['id']}/enrich")
    assert second.json()["job"]["id"] == job["id"] and second.json()["created"] is False
    assert _count(db, "jobs") == 1 and _audit(db, "work.updated") == []

    (record,) = app.state.jobs.drain()
    assert record.state is JobState.SUCCEEDED, record.last_error
    assert record.result is not None and record.result["providers"] == ["mock"]
    listed = client.get(CANDIDATES, params={"job_id": job["id"]}).json()
    assert listed["total"] == len(record.result["candidate_ids"]) >= 1
    assert all(c["matched_work_id"] == work["id"] for c in listed["items"])
    assert all(c["created_by"] == "user:ben" for c in listed["items"])
    detail = client.get(f"/api/v1/works/{work['id']}").json()
    assert detail["revision"] == work["revision"]  # nothing canonical changed
    assert client.get(f"/api/v1/jobs/{job['id']}").json()["state"] == "SUCCEEDED"


def test_a_second_job_that_reuses_open_candidates_lists_them_by_its_job_id(
    app: FastAPI, client: TestClient, db: Database, providers: Providers, as_editor: SeededUser
) -> None:
    work = _work(client, "Dune")
    jobs: list[str] = []
    results: list[list[str]] = []
    for _ in range(2):
        response = client.post(f"/api/v1/works/{work['id']}/enrich")
        assert response.status_code == 202, response.text
        (record,) = app.state.jobs.drain()
        assert record.state is JobState.SUCCEEDED and record.result is not None
        jobs.append(response.json()["job"]["id"])
        results.append(list(record.result["candidate_ids"]))
    assert jobs[0] != jobs[1] and results[1] and results[1] == results[0]  # reused rows
    listed = client.get(CANDIDATES, params={"job_id": jobs[1]}).json()
    assert sorted(c["id"] for c in listed["items"]) == sorted(results[1])
    assert all(c["job_id"] == jobs[1] for c in listed["items"])
    assert client.get(CANDIDATES, params={"job_id": jobs[0]}).json()["total"] == 0


def test_a_member_can_poll_the_enrich_job_another_actor_started(
    app: FastAPI,
    client: TestClient,
    db: Database,
    providers: Providers,
    set_actor: SetActor,
    editor: SeededUser,
) -> None:
    """Enrich dedupes on the Work across actors (``created: false`` hands back the agent's job),
    so anyone who could enrich that Work may poll it; a viewer, who could not, gets 404."""
    set_actor(editor.actor)
    work = _work(client, "Dune")
    set_actor(agent_actor(editor.id, "ben", name="hermes"))
    started = client.post(f"/api/v1/works/{work['id']}/enrich")
    assert started.status_code == 202 and started.json()["created"] is True
    job = started.json()["job"]
    assert job["actor"]["kind"] == "agent"

    member_id = insert_user(db, "cleo", Role.EDITOR)
    set_actor(user_actor(member_id, "cleo", Role.EDITOR))
    again = client.post(f"/api/v1/works/{work['id']}/enrich")
    assert again.json()["created"] is False and again.json()["job"]["id"] == job["id"]
    polled = client.get(again.headers["Location"])
    assert polled.status_code == 200, polled.text
    assert polled.json()["id"] == job["id"] and polled.json()["state"] == "PENDING"

    viewer_id = insert_user(db, "vic", Role.VIEWER)
    set_actor(user_actor(viewer_id, "vic", Role.VIEWER))
    hidden = client.get(f"/api/v1/jobs/{job['id']}")
    assert hidden.status_code == 404 and hidden.json()["error"]["code"] == "NOT_FOUND"


def test_enrich_errors(
    client: TestClient, db: Database, set_actor: SetActor, editor: SeededUser
) -> None:
    set_actor(editor.actor)
    work = _work(client)
    none = client.post(f"/api/v1/works/{work['id']}/enrich")
    assert none.status_code == 503 and none.json()["error"]["code"] == "PROVIDER_UNAVAILABLE"
    viewer_id = insert_user(db, "vic", Role.VIEWER)
    set_actor(user_actor(viewer_id, "vic", Role.VIEWER))
    assert client.post(f"/api/v1/works/{work['id']}/enrich").status_code == 403


def test_enrich_unknown_work_and_dry_run(
    client: TestClient, db: Database, providers: Providers, as_editor: SeededUser
) -> None:
    missing = client.post("/api/v1/works/00000000-0000-4000-8000-000000000000/enrich")
    assert missing.status_code == 404
    work = _work(client)
    dry = client.post(f"/api/v1/works/{work['id']}/enrich?dry_run=true")
    assert dry.status_code == 200 and dry.json()["dry_run"] is True  # dry runs are 200
    assert _count(db, "jobs") == 0


def _keyed_providers(app: FastAPI, db: Database, providers: Providers) -> None:
    """Swap in a mock that needs a key and sends one, as TMDB does."""
    settings = providers.service.settings.model_copy(update={"tmdb_api_key": SecretStr("k" * 32)})
    keyed = MockProvider(requires_credentials=("tmdb_api_key",))
    service = ProviderService(db, settings, ProviderRegistry(keyed), http=providers.server.client())
    install_provider_service(app, service)


def test_a_refused_key_is_reported_as_such_everywhere(
    app: FastAPI, client: TestClient, db: Database, providers: Providers, as_editor: SeededUser
) -> None:
    _keyed_providers(app, db, providers)
    providers.server.fail_status = 401
    # Scan: a warning per provider, with its own reason.
    result = _resolve(client)
    (warning,) = [w for w in result["warnings"] if w["code"] == "PROVIDER_UNAVAILABLE"]
    assert warning["details"] == {"provider": "mock", "reason": "invalid_credentials"}
    # Search: 503 whose reason says the key was refused (not "did not answer").
    down = client.post(SEARCH, json={"query": "dune"})
    assert down.status_code == 503
    details = down.json()["error"]["details"]
    assert details["reason"] == "invalid_credentials"
    assert details["failures"] == [{"provider": "mock", "reason": "invalid_credentials"}]
    assert "refused the API key" in down.json()["error"]["message"]
    assert "Retry-After" not in down.headers
    # Find metadata: the job fails at once (retrying cannot help) and says why.
    work = _work(client)
    client.post(f"/api/v1/works/{work['id']}/enrich")
    (record,) = app.state.jobs.drain()
    assert record.state is JobState.FAILED and record.attempts == 1
    assert record.last_error is not None
    assert "invalid_credentials: mock refused the API key" in record.last_error


def test_a_keyless_provider_blocking_requests_is_retried_and_never_blamed_on_a_key(
    app: FastAPI, client: TestClient, db: Database, providers: Providers, as_editor: SeededUser
) -> None:
    """Open Library behind a CDN block answers 403: the book scanned meanwhile must still get its
    details later, and nobody is told about a key that does not exist."""
    providers.server.fail_status = 403
    result = _resolve(client)
    (warning,) = [w for w in result["warnings"] if w["code"] == "PROVIDER_UNAVAILABLE"]
    assert warning["details"]["reason"] == "provider_unavailable"
    down = client.post(SEARCH, json={"query": "dune"})
    assert down.status_code == 503 and "key" not in down.text.lower()
    work = _work(client)
    client.post(f"/api/v1/works/{work['id']}/enrich")
    (record,) = app.state.jobs.drain()
    assert record.state is JobState.PENDING and record.attempts == 1
    assert record.last_error is not None and "invalid_credentials" not in record.last_error


def test_the_job_retries_when_every_provider_fails(
    app: FastAPI, client: TestClient, db: Database, providers: Providers, as_editor: SeededUser
) -> None:
    work = _work(client)
    client.post(f"/api/v1/works/{work['id']}/enrich")
    providers.server.fail_status = 503
    (record,) = app.state.jobs.drain()
    assert record.state is JobState.PENDING and record.attempts == 1
    assert record.last_error is not None and "provider_unavailable" in record.last_error
    assert _count(db, "metadata_candidates") == 0


# --------------------------------------------------------------------------- accept / decline


def _candidate_for(app: FastAPI, client: TestClient, work_id: str) -> dict[str, Any]:
    items = _enrich_and_run(app, client, work_id)
    exact = [c for c in items if c["confidence_category"] == "EXACT_IDENTIFIER"]
    return exact[0] if exact else items[0]


def test_accept_applies_only_the_chosen_fields(
    app: FastAPI, client: TestClient, db: Database, providers: Providers, as_editor: SeededUser
) -> None:
    work = _work(client, "Dune")  # title entered by a person: protected
    candidate = _candidate_for(app, client, work["id"])
    detail = client.get(f"{CANDIDATES}/{candidate['id']}").json()
    preview = {p["field"]: p for p in detail["preview"]}
    assert preview["work.original_year"] == {
        "field": "work.original_year",
        "current": None,
        "suggested": 1965,
        "changes": True,
        "protected": False,
        "acceptable": True,
    }
    assert preview["work.title"]["protected"] and not preview["work.title"]["changes"]

    url = f"{CANDIDATES}/{candidate['id']}/accept"
    fields = ["work.original_year", "work.creators"]
    assert client.post(url, json={"fields": fields}).status_code == 428
    stale = client.post(url, json={"fields": fields, "expected_work_revision": 9})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "REVISION_CONFLICT"
    dry = client.post(f"{url}?dry_run=true", json={"fields": fields, "expected_work_revision": 1})
    assert dry.status_code == 200 and dry.json()["dry_run"] is True
    response = client.post(url, json={"fields": fields, "expected_work_revision": 1})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["applied"] == ["work.creators", "work.original_year"] and body["unchanged"] == []
    assert (
        body["candidate"]["status"] == "ACCEPTED" and body["candidate"]["decided_by"] == "user:ben"
    )
    updated = body["work"]
    assert updated["revision"] == 2 and updated["original_year"] == 1965
    assert updated["title"] == "Dune" and updated["description"] is None  # not chosen
    assert [c["name"] for c in updated["creators"]] == ["Frank Herbert"]
    prov = updated["field_provenance"]
    assert prov["original_year"]["source"] == "PROVIDER"
    assert prov["original_year"]["candidate_id"] == candidate["id"]
    assert prov["original_year"]["provider"] == "mock"
    assert prov["original_year"]["user_confirmed"] is True  # a person accepted it
    assert prov["title"]["source"] == "MANUAL_ENTRY"
    assert len(_audit(db, "metadata_candidate.accepted")) == 1
    assert len(_audit(db, "work.updated")) == 1

    again = client.post(url, json={"fields": fields, "expected_work_revision": 2})
    assert again.status_code == 409 and again.json()["error"]["code"] == "CANDIDATE_NOT_OPEN"


def test_accepting_a_provider_candidate_leaves_a_verified_work_verified(
    app: FastAPI, client: TestClient, providers: Providers, as_editor: SeededUser
) -> None:
    work = _work(client, "Dune")
    verified = client.patch(
        f"/api/v1/works/{work['id']}",
        json={"metadata_state": "VERIFIED"},
        headers={"If-Match": '"1"'},
    )
    assert verified.status_code == 200, verified.text
    candidate = _candidate_for(app, client, work["id"])
    response = client.post(
        f"{CANDIDATES}/{candidate['id']}/accept",
        json={"fields": ["work.original_year"], "expected_work_revision": 2},
    )
    assert response.status_code == 200, response.text
    assert response.json()["work"]["metadata_state"] == "VERIFIED"
    assert response.json()["warnings"] == []


def test_accept_never_overwrites_a_confirmed_field_without_consent(
    app: FastAPI, client: TestClient, providers: Providers, as_editor: SeededUser
) -> None:
    work = _work(client, "Dune", original_year=1966)
    candidate = _candidate_for(app, client, work["id"])
    url = f"{CANDIDATES}/{candidate['id']}/accept"
    body: dict[str, Any] = {"fields": ["work.original_year"], "expected_work_revision": 1}
    refused = client.post(url, json=body)
    assert refused.status_code == 422
    error = refused.json()["error"]["details"]["errors"][0]
    assert error == {
        "loc": ["body", "fields", 0],
        "code": "user_confirmed_field",
        "message": error["message"],
    }
    ok = client.post(url, json={**body, "overwrite_confirmed": True})
    assert ok.status_code == 200 and ok.json()["work"]["original_year"] == 1965


@pytest.mark.usefixtures("no_review")  # an agent writes the Work directly (no M6 review)
def test_an_agent_entered_value_is_not_protected(
    app: FastAPI,
    client: TestClient,
    db: Database,
    providers: Providers,
    set_actor: SetActor,
    editor: SeededUser,
) -> None:
    set_actor(agent_actor(editor.id, "ben"))
    work = _work(client, "Dune", original_year=1966)
    assert work["field_provenance"]["original_year"]["user_confirmed"] is False
    set_actor(editor.actor)
    candidate = _candidate_for(app, client, work["id"])
    response = client.post(
        f"{CANDIDATES}/{candidate['id']}/accept",
        json={"fields": ["work.original_year"], "expected_work_revision": 1},
    )
    assert response.status_code == 200, response.text


def test_accept_field_errors(
    app: FastAPI, client: TestClient, providers: Providers, as_editor: SeededUser
) -> None:
    work = _work(client)
    matched = _candidate_for(app, client, work["id"])
    unmatched = _resolve(client)["candidates"][0]  # from intake: no matched Work/Release

    def codes(candidate: dict[str, Any], body: dict[str, Any]) -> list[str]:
        url = f"{CANDIDATES}/{candidate['id']}/accept"
        response = client.post(url, json={"expected_work_revision": 1, **body})
        assert response.status_code == 422, response.text
        return [e["code"] for e in response.json()["error"]["details"]["errors"]]

    assert codes(matched, {"fields": ["work.series"]}) == ["field_not_suggested"]
    assert codes(matched, {"fields": ["work.original_year", "work.original_year"]}) == [
        "duplicate_field"
    ]
    assert codes(unmatched, {"fields": ["release.identifiers"]}) == ["field_not_acceptable"]
    assert codes(unmatched, {"fields": ["work.original_year"]}) == ["target_required"]
    assert codes(unmatched, {"fields": ["release.publisher_or_studio"]}) == ["target_required"]
    other = _work(client, "Other")
    assert codes(matched, {"fields": ["work.original_year"], "work_id": other["id"]}) == [
        "candidate_target_mismatch"
    ]
    missing = f"{CANDIDATES}/00000000-0000-4000-8000-000000000000/accept"
    assert client.post(missing, json={"fields": ["work.title"]}).status_code == 404
    # An unmatched candidate can be accepted onto a Work named in the request.
    linked = client.post(
        f"{CANDIDATES}/{unmatched['id']}/accept",
        json={
            "fields": ["work.original_year"],
            "work_id": other["id"],
            "expected_work_revision": 1,
        },
    )
    assert linked.status_code == 200, linked.text
    assert linked.json()["candidate"]["matched_work_id"] == other["id"]


def test_conflicting_candidates_stay_separate_and_decline(
    app: FastAPI, client: TestClient, db: Database, providers: Providers, as_editor: SeededUser
) -> None:
    providers.server.records.append(
        MockRecord("m-dune-2", "BOOK", "Dune", creators=("F. Herbert",), year=1984)
    )
    work = _work(client)
    items = _enrich_and_run(app, client, work["id"])
    assert len({c["id"] for c in items}) == len(items) >= 2
    first, second = items[0], items[1]
    decline = client.post(f"{CANDIDATES}/{first['id']}/decline")
    assert decline.status_code == 200, decline.text
    assert decline.json()["candidate"]["status"] == "DECLINED"
    assert client.get(f"{CANDIDATES}/{second['id']}").json()["status"] == "OPEN"
    assert len(_audit(db, "metadata_candidate.declined")) == 1
    again = client.post(f"{CANDIDATES}/{first['id']}/decline")
    assert again.status_code == 409 and again.json()["error"]["code"] == "CANDIDATE_NOT_OPEN"
    declined = client.get(CANDIDATES, params={"status": "DECLINED"}).json()
    assert [c["id"] for c in declined["items"]] == [first["id"]]


def _advance_past_expiry(monkeypatch: pytest.MonkeyPatch, candidate: dict[str, Any]) -> None:
    now = parse_timestamp(candidate["expires_at"]) + timedelta(seconds=1)
    monkeypatch.setattr(candidates, "utc_now", lambda: now)
    monkeypatch.setattr(pipeline, "utc_now_iso", lambda: format_timestamp(now))


def test_expired_candidates_cannot_be_accepted(
    client: TestClient,
    providers: Providers,
    as_editor: SeededUser,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    work = _work(client)
    candidate = _resolve(client)["candidates"][0]
    candidate_id = candidate["id"]
    url = f"{CANDIDATES}/{candidate_id}"
    _advance_past_expiry(monkeypatch, candidate)
    before = client.get(url).json()
    assert before["status"] == "EXPIRED"
    response = client.post(
        f"{url}/accept",
        json={
            "fields": ["work.original_year"],
            "work_id": work["id"],
            "expected_work_revision": work["revision"],
        },
    )
    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "CANDIDATE_NOT_OPEN"
    assert error["details"] == {"candidate_id": candidate_id, "status": "EXPIRED"}
    assert client.get(url).json() == before
    assert client.get(CANDIDATES, params={"status": "EXPIRED"}).json()["total"] == 1
    # A fresh resolve stages a new candidate (the expired one is not reused).
    assert _resolve(client)["candidates"][0]["id"] != candidate_id


@pytest.mark.parametrize(
    ("status", "action"),
    [("ACCEPTED", "decline"), ("DECLINED", "accept"), ("EXPIRED", "decline")],
)
def test_other_terminal_candidate_transitions_are_refused(
    app: FastAPI,
    client: TestClient,
    db: Database,
    providers: Providers,
    as_editor: SeededUser,
    monkeypatch: pytest.MonkeyPatch,
    status: str,
    action: str,
) -> None:
    work = _work(client)
    candidate = _candidate_for(app, client, work["id"])
    candidate_id = candidate["id"]
    url = f"{CANDIDATES}/{candidate_id}"
    accept_body = {"fields": ["work.original_year"], "expected_work_revision": work["revision"]}
    if status == "ACCEPTED":
        accepted = client.post(f"{url}/accept", json=accept_body)
        assert accepted.status_code == 200, accepted.text
    elif status == "DECLINED":
        declined = client.post(f"{url}/decline")
        assert declined.status_code == 200, declined.text
    else:
        _advance_past_expiry(monkeypatch, candidate)

    before = client.get(url).json()
    assert before["status"] == status
    work_url = f"/api/v1/works/{work['id']}"
    work_before = client.get(work_url).json()
    audit_before = _count(db, "audit_events")
    response = client.post(f"{url}/{action}", json=accept_body if action == "accept" else None)
    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "CANDIDATE_NOT_OPEN"
    assert error["details"] == {"candidate_id": candidate_id, "status": status}
    assert client.get(url).json() == before
    assert client.get(work_url).json() == work_before
    assert _count(db, "audit_events") == audit_before


def test_viewer_cannot_accept(
    app: FastAPI,
    client: TestClient,
    db: Database,
    providers: Providers,
    set_actor: SetActor,
    editor: SeededUser,
) -> None:
    set_actor(editor.actor)
    work = _work(client)
    candidate = _candidate_for(app, client, work["id"])
    viewer_id = insert_user(db, "vic", Role.VIEWER)
    set_actor(user_actor(viewer_id, "vic", Role.VIEWER))
    url = f"{CANDIDATES}/{candidate['id']}"
    response = client.post(
        f"{url}/accept",
        json={"fields": ["work.original_year"], "expected_work_revision": work["revision"]},
    )
    assert response.status_code == 403, response.text
    error = response.json()["error"]
    assert error["code"] == "INSUFFICIENT_SCOPE"
    assert error["details"]["required_scope"] == "catalog:write"
    assert client.get(url).json()["status"] == "OPEN"


# ------------------------------------------------------------------------- commit from a candidate


def test_catalog_entry_from_a_candidate(
    client: TestClient, db: Database, providers: Providers, as_editor: SeededUser
) -> None:
    candidate = _resolve(client)["candidates"][0]
    body = {
        "work": {"mode": "new", "type": "BOOK", "title": "Dune"},
        "release": {"mode": "new"},
        "holding": {"ownership_kind": "PHYSICAL"},
        "candidate_id": candidate["id"],
        "confirmed_fields": [
            "work.title",
            "work.creators",
            "work.original_year",
            "release.publisher_or_studio",
            "release.identifiers",
        ],
    }
    response = client.post(ENTRIES, json=body)
    assert response.status_code == 201, response.text
    created = response.json()
    work = client.get(f"/api/v1/works/{created['work']['id']}").json()
    release = client.get(f"/api/v1/releases/{created['release']['id']}").json()
    assert work["original_year"] == 1965 and [c["name"] for c in work["creators"]] == [
        "Frank Herbert"
    ]
    assert work["description"] is None  # suggested but not confirmed
    assert work["field_provenance"]["title"]["source"] == "PROVIDER"
    assert work["field_provenance"]["creators"]["candidate_id"] == candidate["id"]
    assert release["publisher_or_studio"] == "Chilton Books"
    assert release["field_provenance"]["publisher_or_studio"]["source"] == "PROVIDER"
    (identifier,) = release["identifiers"]
    assert identifier["normalized_value"] == ISBN and identifier["source"] == "PROVIDER"
    accepted = client.get(f"{CANDIDATES}/{candidate['id']}").json()
    assert accepted["status"] == "ACCEPTED"
    assert accepted["matched_work_id"] == work["id"]
    assert accepted["matched_release_id"] == release["id"]
    assert len(_audit(db, "metadata_candidate.accepted")) == 1
    again = client.post(ENTRIES, json=body)
    assert again.status_code == 409 and again.json()["error"]["code"] == "CANDIDATE_NOT_OPEN"


def test_entry_candidate_errors(
    client: TestClient, db: Database, providers: Providers, as_editor: SeededUser
) -> None:
    candidate = _resolve(client)["candidates"][0]

    def codes(body: dict[str, Any]) -> list[str]:
        response = client.post(ENTRIES, json=body)
        assert response.status_code == 422, response.text
        return [e["code"] for e in response.json()["error"]["details"]["errors"]]

    base = {
        "work": {"mode": "new", "type": "BOOK", "title": "Dune Revisited"},
        "release": {"mode": "new"},
        "candidate_id": candidate["id"],
    }
    assert codes({**base, "confirmed_fields": ["work.title"]}) == ["confirmed_field_mismatch"]
    assert codes({**base, "confirmed_fields": ["work.series"]}) == ["field_not_suggested"]
    existing = _work(client, "Existing")
    on_existing = {
        "work": {"mode": "existing", "work_id": existing["id"]},
        "release": {"mode": "new"},
        "candidate_id": candidate["id"],
        "confirmed_fields": ["work.original_year"],
    }
    assert codes(on_existing) == ["candidate_field_not_applicable"]
    without = {**base, "confirmed_fields": ["work.title"]}
    del without["candidate_id"]
    assert codes(without) == ["candidate_required"]
    assert _count(db, "metadata_candidates", "status = 'OPEN'") == 1


def test_intake_commit_from_a_candidate_dedupes_the_scanned_identifier(
    client: TestClient, db: Database, providers: Providers, as_editor: SeededUser
) -> None:
    candidate = _resolve(client)["candidates"][0]
    body = {
        "work": {"mode": "new", "type": "BOOK", "title": "Dune"},
        "release": {"mode": "new"},
        "holding": {"ownership_kind": "PHYSICAL"},
        "scan": {"raw_code": ISBN, "symbology": "EAN_13", "media_hint": "BOOK"},
        "candidate_id": candidate["id"],
        "confirmed_fields": ["work.title", "release.identifiers", "release.publisher_or_studio"],
    }
    response = client.post(COMMIT, json=body, headers={"Idempotency-Key": "scan-dune-1"})
    assert response.status_code == 201, response.text
    release = client.get(f"/api/v1/releases/{response.json()['release']['id']}").json()
    assert len(release["identifiers"]) == 1  # the scan; the candidate's copy was deduped
    assert release["publisher_or_studio"] == "Chilton Books"
    replay = client.post(COMMIT, json=body, headers={"Idempotency-Key": "scan-dune-1"})
    assert replay.status_code == 201 and replay.json() == response.json()


# --------------------------------------------------------------------------- manual provenance


def test_manual_writes_record_manual_entry_provenance(
    client: TestClient, as_editor: SeededUser
) -> None:
    work = _work(client, "Dune", original_year=1965)
    prov = work["field_provenance"]
    assert set(prov) == {"title", "original_year"}
    assert prov["title"]["source"] == "MANUAL_ENTRY" and prov["title"]["user_confirmed"] is True
    assert prov["title"]["accepted_by"] == "user:ben"
    patched = client.patch(
        f"/api/v1/works/{work['id']}", json={"description": "Spice.", "expected_revision": 1}
    ).json()
    assert patched["field_provenance"]["description"]["source"] == "MANUAL_ENTRY"
    assert json.dumps(patched["field_provenance"]["title"]) == json.dumps(prov["title"])
