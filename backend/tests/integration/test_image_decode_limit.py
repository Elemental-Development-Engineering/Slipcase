"""At most ``IMAGE_DECODE_CONCURRENCY`` image decodes run at once in the process (M4 R1-09).

The codec is replaced by a slow fake that records how many calls overlap; the bound is checked,
not the memory it protects.
"""

from __future__ import annotations

import io
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from accession.images import codec
from accession.images.limits import DECODE_SLOTS, DecodeSlots
from accession.jobs import JobState
from accession.main import create_app
from accession.services import images as image_service
from tests import image_fixtures as fx
from tests.catalog_support import new_entry
from tests.conftest import SeededUser, SetActor
from tests.factory import make_settings


class Overlap:
    """Counts concurrent calls of a wrapped function and keeps the maximum."""

    def __init__(self, delay: float = 0.05) -> None:
        self.delay = delay
        self.lock = threading.Lock()
        self.now = 0
        self.peak = 0
        self.calls = 0

    def wrap(self, real: Any) -> Any:
        def slow(*args: Any, **kwargs: Any) -> Any:
            with self.lock:
                self.now += 1
                self.calls += 1
                self.peak = max(self.peak, self.now)
            try:
                time.sleep(self.delay)
                return real(*args, **kwargs)
            finally:
                with self.lock:
                    self.now -= 1

        return slow


@pytest.fixture
def two_slots() -> Iterator[None]:
    before = DECODE_SLOTS.limit
    DECODE_SLOTS.set_limit(2)
    yield
    DECODE_SLOTS.set_limit(before)


def _run_threads(count: int, target: Any) -> None:
    errors: list[BaseException] = []

    def run() -> None:
        try:
            target()
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert not errors, errors


def test_decode_slots_bound_concurrency_and_can_be_resized() -> None:
    slots = DecodeSlots(2)
    overlap = Overlap(0.02)

    def work() -> None:
        with slots.slot():
            overlap.wrap(lambda: None)()

    _run_threads(8, work)
    assert overlap.calls == 8 and overlap.peak == 2
    assert slots.in_use == 0
    slots.set_limit(1)
    overlap = Overlap(0.02)
    _run_threads(4, work)
    assert overlap.peak == 1
    with pytest.raises(ValueError):
        slots.set_limit(0)


def test_prepare_image_holds_a_slot_for_the_decode(
    monkeypatch: pytest.MonkeyPatch, two_slots: None
) -> None:
    overlap = Overlap()
    monkeypatch.setattr(codec, "decode", overlap.wrap(codec.decode))
    data = fx.png()

    _run_threads(6, lambda: image_service.prepare_image(io.BytesIO(data), len(data)))
    assert overlap.calls == 6
    assert overlap.peak == 2  # six uploads at once, two decoding at a time
    assert DECODE_SLOTS.in_use == 0


def test_uploads_and_the_variants_job_share_the_slots(
    app: FastAPI,
    client: TestClient,
    set_actor: SetActor,
    editor: SeededUser,
    monkeypatch: pytest.MonkeyPatch,
    two_slots: None,
) -> None:
    set_actor(editor.actor)
    entry = client.post("/api/v1/catalog-entries", json=new_entry()).json()
    data = fx.png()
    for _ in range(2):
        response = client.post(
            "/api/v1/images",
            files={"file": ("p.png", data, "image/png")},
            data={"work_id": entry["work"]["id"]},
        )
        assert response.status_code == 201, response.text
    overlap = Overlap()
    in_use: list[int] = []
    real_load = codec.load_master

    def load(*args: Any, **kwargs: Any) -> Any:
        in_use.append(DECODE_SLOTS.in_use)
        return real_load(*args, **kwargs)

    monkeypatch.setattr(codec, "decode", overlap.wrap(codec.decode))
    monkeypatch.setattr(codec, "load_master", load)
    jobs: list[Any] = []
    threads = [threading.Thread(target=lambda: jobs.extend(app.state.jobs.drain()))]
    threads += [
        threading.Thread(target=lambda: image_service.prepare_image(io.BytesIO(data), len(data)))
        for _ in range(4)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert [j.state for j in jobs] == [JobState.SUCCEEDED, JobState.SUCCEEDED]
    assert in_use and all(n >= 1 for n in in_use)  # the job decodes inside a slot
    assert overlap.calls == 6 and overlap.peak <= 2


def test_the_limit_comes_from_settings(tmp_path: Path, two_slots: None) -> None:
    settings = make_settings(tmp_path, image_decode_concurrency=3)
    app = create_app(settings, web_dir=tmp_path / "no-web")
    assert DECODE_SLOTS.limit == 3
    assert app.state.image_decode_limiter.total_tokens == 3
