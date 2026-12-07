"""Image fixtures must be byte-identical across calls: idempotency tests replay the same upload and
compare SHA-256 fingerprints (M4 R1-30)."""

from __future__ import annotations

import time

from tests import image_fixtures as fx


def test_fixtures_are_stable_across_a_second_boundary() -> None:
    first = (fx.jpeg_with_gps(), fx.png(), fx.webp())
    time.sleep(1.05)  # LittleCMS stamps ICC headers to the second
    assert (fx.jpeg_with_gps(), fx.png(), fx.webp()) == first
