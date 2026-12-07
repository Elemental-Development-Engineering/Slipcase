"""The HEIC decoder is the decode-only ``pi-heif`` build (ADR-0007; M4 R1-10).

``pillow-heif`` bundles the GPL-2.0 ``libx265`` HEVC encoder; ``pi-heif`` ships only the LGPL
``libheif`` + ``libde265`` decoder, which is all Accession needs (HEIC masters become JPEG/PNG).
"""

from __future__ import annotations

import importlib.util
import io

import pi_heif
from PIL import Image

from accession.images import codec
from tests import image_fixtures as fx


def test_pillow_heif_is_not_installed() -> None:
    assert importlib.util.find_spec("pillow_heif") is None


def test_no_hevc_encoder_ships() -> None:
    info = pi_heif.libheif_info()
    assert not info["HEIF"]  # no HEIC encoder
    assert all("265" not in name for name in info["encoders"])
    assert "libde265" in info["decoders"]


def test_heic_is_decoded_and_re_encoded_without_its_metadata() -> None:
    data = fx.heic()
    assert codec.sniff(data[: codec.SNIFF_BYTES]) == "HEIF"
    decoded = codec.decode(io.BytesIO(data), "HEIF")
    assert decoded.size == (64, 32)
    master = codec.sanitize(decoded, "HEIF")
    assert master.mime_type == "image/jpeg" and (master.width, master.height) == (64, 32)
    assert b"FixtureCam" not in master.data
    assert Image.open(io.BytesIO(master.data)).format == "JPEG"
