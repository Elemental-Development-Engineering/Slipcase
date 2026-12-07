"""Shared fixtures.

* ``settings`` / ``data_dir`` — a temporary ``DATA_DIR`` per test; the process environment is
  scrubbed of every Accession variable so a developer's ``BASE_URL`` or ``TZ`` cannot leak in.
* ``db`` — a database migrated to head (copied from a per-session template).
* ``catalog_db`` — ``db`` plus the whole of ``tests/fixtures/catalog/catalog.json``.
* ``app`` / ``client`` — ``create_app(settings)`` and a lifespan-running ``TestClient`` whose
  default ``Host`` is ``localhost:8080``.
* ``set_actor`` — inject the authenticated actor: ``set_actor(actor)`` (``None`` = anonymous).
* ``admin`` — a real admin user row plus its ``Actor``.
* ``no_review`` — the M1 ``NeverRequireReview`` hook instead of the M6 review policy.
* no real network for providers: :func:`accession.providers.http.default_transport` and
  ``system_resolver`` fail in every test, so a provider request that is not routed through an
  ``httpx.MockTransport`` and a fake resolver raises instead of leaving the machine.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from accession.config import ENV_NAMES, Settings
from accession.db.session import Database
from accession.domain.review import NeverRequireReview
from accession.main import create_app
from accession.providers import http as provider_http
from accession.security.actor import Actor, Role, StaticActorResolver, set_actor_resolver
from accession.services.pipeline import set_review_policy
from tests.factory import (
    build_template_db,
    create_test_database,
    insert_user,
    load_catalog_fixture,
    make_settings,
    user_actor,
)

SetActor = Callable[[Actor | None], None]


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ENV_NAMES.values():
        monkeypatch.delenv(name, raising=False)


class RealNetworkUsed(AssertionError):
    pass


def _no_transport() -> object:
    raise RealNetworkUsed("a provider tried to use the real network transport in a test")


def _no_resolver(host: str) -> list[str]:
    raise RealNetworkUsed(f"a provider tried to resolve {host!r} with real DNS in a test")


@pytest.fixture(autouse=True)
def _no_provider_network(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(provider_http, "default_transport", _no_transport)
    monkeypatch.setattr(provider_http, "system_resolver", _no_resolver)


@pytest.fixture(scope="session")
def migrated_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_template_db(tmp_path_factory.mktemp("template") / "catalog.sqlite3")


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path)


@pytest.fixture
def data_dir(settings: Settings) -> Path:
    return settings.data_dir


@pytest.fixture
def db(settings: Settings, migrated_template: Path) -> Iterator[Database]:
    database = create_test_database(settings, migrated_template)
    yield database
    database.dispose()


@pytest.fixture
def catalog_db(db: Database) -> Database:
    load_catalog_fixture(db)
    return db


@pytest.fixture
def app(settings: Settings, db: Database, tmp_path: Path) -> FastAPI:
    return create_app(settings, web_dir=tmp_path / "no-web-build")


@pytest.fixture
def no_review(app: FastAPI) -> None:
    """Swap the M6 review policy for the M1 ``NeverRequireReview`` hook, for tests about
    something other than review that have an agent write the catalog directly."""
    set_review_policy(app, NeverRequireReview())


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app, base_url="http://localhost:8080") as c:
        yield c


@pytest.fixture
def set_actor(app: FastAPI) -> SetActor:
    def _set(actor: Actor | None) -> None:
        set_actor_resolver(app, StaticActorResolver(actor))

    return _set


@dataclass(frozen=True)
class SeededUser:
    id: str
    username: str
    actor: Actor


@pytest.fixture
def admin(db: Database) -> SeededUser:
    user_id = insert_user(db, "ada", Role.ADMIN)
    return SeededUser(user_id, "ada", user_actor(user_id, "ada", Role.ADMIN))


@pytest.fixture
def editor(db: Database) -> SeededUser:
    user_id = insert_user(db, "ben", Role.EDITOR)
    return SeededUser(user_id, "ben", user_actor(user_id, "ben", Role.EDITOR))
