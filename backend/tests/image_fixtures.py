"""Synthetic image fixtures for M4-06/M4-07 (carried over from M0-08). Everything but the HEIC is
generated in memory: no real photograph, no real location.

* :func:`jpeg_with_gps` — a JPEG whose EXIF has an orientation tag, camera make/model and a GPS
  IFD (a fictional position), plus XMP, an ICC profile and a JPEG comment;
* :func:`png` / :func:`webp` / :func:`heic` — the other accepted types (each with EXIF; the HEIC
  one is a committed file, ``tests/fixtures/photo.heic``, as nothing in the app can encode HEIC);
* :func:`oversized` — over the 15 MB upload limit (only random bytes after a JPEG signature);
* :func:`truncated_jpeg` — a valid JPEG cut in half;
* :func:`bomb_png` — a tiny PNG whose header declares 100 000 x 100 000 pixels;
* :func:`many_pixels_png` — a real, small (well-compressed) PNG of just over 50 megapixels;
* :func:`polyglot` — JPEG bytes followed by an HTML/JS payload (name and type say PNG);
* :data:`SVG` / :data:`HTML` / :func:`gif` — not accepted image types.
"""

from __future__ import annotations

import functools
import io
import struct
import zlib
from pathlib import Path
from typing import Final

from PIL import ExifTags, Image, ImageCms

#: Committed binary fixtures (see ``tests/fixtures/README.md``).
FIXTURES: Final = Path(__file__).parent / "fixtures"

#: A fictional position (in the sea off Null Island), degrees, minutes, seconds.
GPS_LAT: Final = (1.0, 2.0, 3.0)
GPS_LON: Final = (4.0, 5.0, 6.0)
XMP: Final = (
    b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/'
    b'22-rdf-syntax-ns#"><rdf:Description xmlns:dc="http://purl.org/dc/elements/1.1/" '
    b'dc:creator="Fixture Person"/></rdf:RDF></x:xmpmeta>'
)
SVG: Final = (
    b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
    b"<script>alert(1)</script></svg>"
)
HTML: Final = b"<!DOCTYPE html><html><body><script>alert(document.cookie)</script></body></html>"


def exif_with_gps(orientation: int = 1) -> Image.Exif:
    exif = Image.Exif()
    exif[ExifTags.Base.Make] = "FixtureCam"
    exif[ExifTags.Base.Model] = "Synthetic 1"
    exif[ExifTags.Base.Orientation] = orientation
    exif[ExifTags.IFD.GPSInfo] = {
        ExifTags.GPS.GPSLatitudeRef: "N",
        ExifTags.GPS.GPSLatitude: GPS_LAT,
        ExifTags.GPS.GPSLongitudeRef: "E",
        ExifTags.GPS.GPSLongitude: GPS_LON,
    }
    return exif


@functools.cache
def _icc() -> bytes:
    """Built once per process: LittleCMS stamps the profile header with the current time, so
    rebuilding it in a later second would change the fixture bytes (and their SHA-256)."""
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB"))
    return bytes(profile.tobytes())


def _picture(width: int, height: int, mode: str = "RGB") -> Image.Image:
    """A deterministic gradient (not a flat colour, so encoders do real work)."""
    image = Image.linear_gradient("L").resize((width, height))
    if mode == "L":
        return image
    rgb = Image.merge("RGB", (image, image.rotate(90), Image.new("L", (width, height), 90)))
    if mode == "RGBA":
        rgb.putalpha(Image.new("L", (width, height), 200))
    return rgb


def jpeg_with_gps(width: int = 64, height: int = 48, *, orientation: int = 6) -> bytes:
    out = io.BytesIO()
    _picture(width, height).save(
        out,
        format="JPEG",
        exif=exif_with_gps(orientation),
        icc_profile=_icc(),
        xmp=XMP,
        comment=b"fixture comment: secret note",
        quality=90,
    )
    return out.getvalue()


def png(width: int = 40, height: int = 30, *, alpha: bool = True) -> bytes:
    from PIL import PngImagePlugin

    info = PngImagePlugin.PngInfo()
    info.add_text("Comment", "fixture text chunk")
    info.add_text("XML:com.adobe.xmp", XMP.decode())
    out = io.BytesIO()
    _picture(width, height, "RGBA" if alpha else "RGB").save(
        out, format="PNG", pnginfo=info, exif=exif_with_gps(), icc_profile=_icc()
    )
    return out.getvalue()


def webp(width: int = 50, height: int = 70) -> bytes:
    out = io.BytesIO()
    _picture(width, height).save(
        out, format="WEBP", exif=exif_with_gps(), xmp=XMP, icc_profile=_icc(), quality=80
    )
    return out.getvalue()


def heic() -> bytes:
    """A 64 x 32 HEIC with EXIF incl. GPS. Committed, not generated: ``pi-heif`` only decodes
    (``tests/fixtures/make_heic.py`` made it with ``pillow-heif``)."""
    return (FIXTURES / "photo.heic").read_bytes()


def gif() -> bytes:
    out = io.BytesIO()
    _picture(8, 8).convert("P").save(out, format="GIF")
    return out.getvalue()


def oversized(size: int) -> bytes:
    """``size`` bytes that start like a JPEG (the size check comes before any decode)."""
    head = jpeg_with_gps()
    return head + b"\0" * max(0, size - len(head))


def truncated_jpeg() -> bytes:
    data = jpeg_with_gps(320, 240)
    return data[: len(data) // 2]


def _chunk(kind: bytes, payload: bytes) -> bytes:
    return (
        struct.pack(">I", len(payload))
        + kind
        + payload
        + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
    )


def bomb_png(width: int = 100_000, height: int = 100_000) -> bytes:
    """A ~100-byte PNG declaring ``width`` x ``height`` (8-bit greyscale) pixels."""
    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    idat = zlib.compress(b"\0" * 1024)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", header)
        + _chunk(b"IDAT", idat)
        + _chunk(b"IEND", b"")
    )


def many_pixels_png(width: int = 10_000, height: int = 5_001) -> bytes:
    """A real decodable PNG just over 50 MP (a flat 1-bit image compresses to a few KB)."""
    out = io.BytesIO()
    Image.new("1", (width, height), 0).save(out, format="PNG")
    return out.getvalue()


def polyglot() -> bytes:
    """A JPEG with an HTML/JS payload appended (and a misleading name/type at upload)."""
    return jpeg_with_gps() + b"\n" + HTML


def large_jpeg(width: int = 2400, height: int = 1600) -> bytes:
    out = io.BytesIO()
    _picture(width, height).save(out, format="JPEG", exif=exif_with_gps(1), quality=85)
    return out.getvalue()
