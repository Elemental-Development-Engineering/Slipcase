"""Variant sizing (contract §11.6): exactly 320 / 1200 px wide, never upscaled."""

from __future__ import annotations

import pytest

from accession.images.codec import WEBP_MAX_DIMENSION, _fit_box


@pytest.mark.parametrize(
    ("width", "height", "fit", "expected"),
    [
        (581, 400, 320, (320, 220)),
        (1212, 900, 320, (320, 238)),
        (1212, 900, 1200, (1200, 891)),
        (3024, 4032, 320, (320, 427)),
        (4032, 3024, 320, (320, 240)),
        (4032, 3024, 1200, (1200, 900)),
        (3024, 4032, 1200, (1200, 1600)),
        (100, 60, 320, (100, 60)),  # tiny: never upscaled
        (320, 500, 320, (320, 500)),
        (1200, 1200, 1200, (1200, 1200)),
        (4000, 1, 320, (320, 1)),  # the short side never reaches zero
    ],
)
def test_fit_box(width: int, height: int, fit: int, expected: tuple[int, int]) -> None:
    assert _fit_box(width, height, fit) == expected


def test_fit_box_caps_height_for_webp() -> None:
    width = round(100 * WEBP_MAX_DIMENSION / 40000)
    assert _fit_box(100, 40000, 320) == (width, WEBP_MAX_DIMENSION)


@pytest.mark.parametrize("fit", [320, 1200])
def test_fit_box_is_exact_for_every_width(fit: int) -> None:
    # Every integer width up to 3x the target, no step: the old float formula
    # (int(width * (fit / width))) truncated to fit - 1 for a scattering of single widths, which a
    # strided sweep can step over. ~2.5k widths x 6 heights runs in a few milliseconds.
    for width in range(fit + 1, fit * 3 + 1):
        for height in (1, 2, 399, 400, 900, 4032):
            w, h = _fit_box(width, height, fit)
            assert w == fit, f"{width}x{height} fit {fit}: width {w}"
            assert h >= 1, f"{width}x{height} fit {fit}: height {h}"
