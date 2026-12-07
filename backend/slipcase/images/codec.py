"""Image decoding and sanitising (ADR-0007 "Ingestion"/"Sanitizing", security.md T10; M4-06).

No function here trusts a filename or a declared ``Content-Type``:

* :func:`sniff` recognises JPEG, PNG, WebP and HEIC/HEIF by their **signature** (anything else
  is :class:`UnsupportedImage` → ``415``);
* :func:`decode` opens the bytes with **only** the Pillow plugin the signature names (so a file
  cannot be smuggled through a different decoder), refuses more than
  :data:`~slipcase.schemas.images.IMAGE_MAX_PIXELS` before any pixel is decoded (Pillow's own
  ``DecompressionBombWarning``/``Error`` are turned into the same refusal), then forces a **full
  decode** (a truncated or corrupt file is :class:`ImageDecodeFailed`);
* :func:`sanitize` applies the EXIF orientation, converts an embedded ICC profile to sRGB, then
  drops **every** piece of metadata (EXIF incl. GPS, XMP, ICC, comments, text chunks) and
  re-encodes a master (JPEG, PNG or WebP);
* :func:`make_variant` makes the 320/1200 px WebP variants from a decoded master.

Peak memory is kept near one decoded image: the metadata strip clears the image in place instead
of copying its pixels, a variant is resampled straight from the master (no full-size copy), and a
JPEG master is decoded at the smallest DCT scale that still covers the largest variant
(``Image.draft``). How many decodes run at once is bounded by :mod:`slipcase.images.limits`.

These are pure functions on bytes: they never touch ``$DATA_DIR`` (a dry run can call them).
"""

from __future__ import annotations

import contextlib
import hashlib
import io
from dataclasses import dataclass
from typing import IO, Final, Literal

from pi_heif import register_heif_opener  # type: ignore[import-untyped]  # no py.typed
from PIL import Image, ImageCms, ImageOps

from slipcase.schemas.images import IMAGE_MAX_PIXELS

__all__ = [
    "ACCEPTED_TYPES",
    "WEBP_MAX_DIMENSION",
    "EncodedImage",
    "ImageDecodeFailed",
    "ImageError",
    "ImageTooManyPixels",
    "SniffedKind",
    "UnsupportedImage",
    "decode",
    "load_master",
    "make_variant",
    "sanitize",
    "sniff",
]

Image.MAX_IMAGE_PIXELS = IMAGE_MAX_PIXELS
IMAGE_MAX_DIMENSION: Final = 16383
MAX_ICC_PROFILE_BYTES: Final = 65536

register_heif_opener()

SniffedKind = Literal["JPEG", "PNG", "WEBP", "HEIF"]
MasterMime = Literal["image/jpeg", "image/png", "image/webp"]

#: ``details.accepted`` of ``415 UNSUPPORTED_MEDIA_TYPE``.
ACCEPTED_TYPES: Final = ("image/jpeg", "image/png", "image/webp", "image/heic", "image/heif")
#: WebP cannot encode a side longer than this.
WEBP_MAX_DIMENSION: Final = IMAGE_MAX_DIMENSION
#: Bytes :func:`sniff` needs.
SNIFF_BYTES: Final = 64

_HEIF_BRANDS: Final = frozenset(
    {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"hevm", b"hevs", b"mif1", b"msf1"}
)
_HEIF_EXACT: Final = _HEIF_BRANDS - {b"mif1", b"msf1"}
_PLUGIN: Final[dict[str, str]] = {"JPEG": "JPEG", "PNG": "PNG", "WEBP": "WEBP", "HEIF": "HEIF"}
_MASTER_FORMAT: Final[dict[str, tuple[str, MasterMime, str]]] = {
    "JPEG": ("JPEG", "image/jpeg", "jpg"),
    "PNG": ("PNG", "image/png", "png"),
    "WEBP": ("WEBP", "image/webp", "webp"),
}
_SRGB = ImageCms.createProfile("sRGB")


class ImageError(Exception):
    """A rejected image; ``code`` is the stable field code of the ``422``/``415``."""

    code: str = "image_decode_failed"


class UnsupportedImage(ImageError):
    code = "unsupported_media_type"


class ImageDecodeFailed(ImageError):
    code = "image_decode_failed"


class ImageTooManyPixels(ImageError):
    code = "image_too_many_pixels"


@dataclass(frozen=True, slots=True)
class EncodedImage:
    """Encoded bytes plus the facts the ``images`` row / variant entry records."""

    data: bytes
    mime_type: MasterMime
    extension: str
    width: int
    height: int
    #: The sniffed *source* format (``jpeg``/``png``/``webp``/``heic``), set only on a master from
    #: :func:`slipcase.services.images.prepare_image`; ``UploadImage`` logs it once committed.
    source_kind: str | None = None

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.data).hexdigest()

    @property
    def byte_size(self) -> int:
        return len(self.data)


def _heif_brand(head: bytes) -> bool:
    if head[4:8] != b"ftyp" or len(head) < 12:
        return False
    major = head[8:12]
    if major in _HEIF_EXACT:
        return True
    if major not in _HEIF_BRANDS:
        return False
    # mif1/msf1 are generic HEIF brands also used by AVIF: require a HEVC compatible brand.
    size = int.from_bytes(head[0:4], "big")
    compatible = head[16 : min(size, len(head))]
    brands = {compatible[i : i + 4] for i in range(0, len(compatible) - 3, 4)}
    return bool(brands & _HEIF_EXACT)


def sniff(head: bytes) -> SniffedKind:
    """The image kind from the first bytes, or :class:`UnsupportedImage`."""
    if head.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "WEBP"
    if _heif_brand(head):
        return "HEIF"
    raise UnsupportedImage("Not a JPEG, PNG, WebP or HEIC/HEIF image.")


def _fit_box(width: int, height: int, fit: int) -> tuple[int, int]:
    """The variant size: ``fit`` px wide, or ``WEBP_MAX_DIMENSION`` tall if that binds first.

    Never upscaled. The constrained side is exactly the target; the other side is rounded
    (half up, integer arithmetic, so no float error) and is at least 1."""
    if width <= fit and height <= WEBP_MAX_DIMENSION:
        return width, height
    if fit * height <= WEBP_MAX_DIMENSION * width:  # the width limit binds (or ties)
        return fit, max(1, (2 * height * fit + width) // (2 * width))
    return max(1, (2 * width * WEBP_MAX_DIMENSION + height) // (2 * height)), WEBP_MAX_DIMENSION


def decode(
    fp: IO[bytes],
    kind: SniffedKind,
    *,
    max_pixels: int = IMAGE_MAX_PIXELS,
    fit: int | None = None,
) -> Image.Image:
    """Open ``fp`` with the plugin for ``kind`` only, check the pixel bound, decode fully.

    With ``fit``, a JPEG is decoded at a reduced DCT scale that still covers a ``fit`` px wide
    variant (``Image.draft``; other formats decode at full size)."""
    try:
        image = Image.open(fp, formats=[_PLUGIN[kind]])
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise ImageTooManyPixels("The image has too many pixels.") from exc
    except Exception as exc:  # UnidentifiedImageError, OSError, SyntaxError, struct.error …
        raise ImageDecodeFailed("The image could not be decoded.") from exc
    width, height = image.size
    if width <= 0 or height <= 0:
        raise ImageDecodeFailed("The image has no pixels.")
    if width * height > max_pixels or max(width, height) > IMAGE_MAX_DIMENSION:
        raise ImageTooManyPixels("The image has too many pixels.")
    if fit is not None and kind == "JPEG":
        image.draft("RGB", _fit_box(width, height, fit))
    try:
        image.load()  # the full decode: truncated or corrupt data fails here
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise ImageTooManyPixels("The image has too many pixels.") from exc
    except Exception as exc:
        raise ImageDecodeFailed("The image could not be decoded.") from exc
    return image


def _has_alpha(image: Image.Image) -> bool:
    return image.mode in ("RGBA", "LA", "PA", "RGBa", "La") or "transparency" in image.info


def _to_display_mode(image: Image.Image, target: str) -> Image.Image:
    if image.mode.startswith(("I;16", "I", "F")) and image.mode not in ("RGB", "RGBA"):
        # 16-bit / 32-bit greyscale: scale to 8 bits before the colour conversion.
        image = image.convert("I").point(lambda value: value * (1 / 256)).convert("L")
    icc = image.info.get("icc_profile")
    if (
        isinstance(icc, bytes)
        and 0 < len(icc) <= MAX_ICC_PROFILE_BYTES
        and image.mode in ("RGB", "RGBA", "L", "CMYK")
    ):
        try:
            source = ImageCms.ImageCmsProfile(io.BytesIO(icc))
            out_mode = target if image.mode != "CMYK" else "RGB"
            converted = ImageCms.profileToProfile(image, source, _SRGB, outputMode=out_mode)
            if converted is not None:
                image = converted
        except Exception:  # noqa: S110 - an unusable profile is simply dropped
            pass
    if image.mode != target:
        image = image.convert(target)
    return image


def _clean(image: Image.Image) -> Image.Image:
    """``image`` with no metadata at all: only the pixels survive.

    In place (the caller owns ``image``, a decode or a conversion of one): copying the pixels
    would double the peak memory of a large upload. The encoders read metadata only from
    ``info`` (EXIF, XMP, ICC, comments, text chunks, transparency) and the parsed EXIF cache."""
    image.getexif().clear()
    image.info = {}
    return image


def sanitize(image: Image.Image, kind: SniffedKind) -> EncodedImage:
    """Orientation applied, colour converted to sRGB, every metadata block dropped, re-encoded.

    JPEG stays JPEG, PNG stays PNG, WebP stays WebP; HEIC/HEIF becomes JPEG (PNG when it has
    an alpha channel).
    """
    # In place: without it an image needing no rotation is still copied in full. Unreadable
    # EXIF keeps the stored pixel order.
    with contextlib.suppress(Exception):
        ImageOps.exif_transpose(image, in_place=True)
    oriented = image
    alpha = _has_alpha(oriented) and kind != "JPEG"
    target = "RGBA" if alpha else "RGB"
    pixels = _clean(_to_display_mode(oriented, target))
    kind_out = ("PNG" if alpha else "JPEG") if kind == "HEIF" else kind
    plugin, mime, extension = _MASTER_FORMAT[kind_out]
    buffer = io.BytesIO()
    try:
        if plugin == "JPEG":
            pixels.save(buffer, format="JPEG", quality=90, optimize=True)
        elif plugin == "PNG":
            pixels.save(buffer, format="PNG", compress_level=6)
        else:
            pixels.save(buffer, format="WEBP", quality=90, method=4)
    except (OSError, ValueError) as exc:
        raise ImageDecodeFailed("The image could not be re-encoded.") from exc
    return EncodedImage(buffer.getvalue(), mime, extension, pixels.width, pixels.height)


def load_master(data: bytes, mime_type: str, *, fit: int | None = None) -> Image.Image:
    """Decode a stored master (our own re-encoded file) for variant generation; ``fit`` is the
    widest variant wanted (a JPEG master is then decoded no larger than it needs)."""
    kind: SniffedKind = {"image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP"}[mime_type]  # type: ignore[assignment]
    if sniff(data[:SNIFF_BYTES]) != kind:
        raise ImageDecodeFailed("The stored master does not match its type.")
    return decode(io.BytesIO(data), kind, fit=fit)


def make_variant(master: Image.Image, size: int) -> EncodedImage:
    """A WebP ``size`` px wide (never upscaled; the height also capped for WebP).

    Resampled straight from ``master`` (``reducing_gap`` reduces first, as ``thumbnail`` does),
    so no full-size copy of the master is made and ``master`` is left unchanged."""
    mode = "RGBA" if _has_alpha(master) else "RGB"
    source = master if master.mode == mode else master.convert(mode)
    box = _fit_box(source.width, source.height, size)
    variant = (
        source.copy()
        if box == source.size
        else source.resize(box, Image.Resampling.LANCZOS, reducing_gap=3.0)
    )
    pixels = _clean(variant)
    buffer = io.BytesIO()
    pixels.save(buffer, format="WEBP", quality=80, method=4)
    return EncodedImage(buffer.getvalue(), "image/webp", "webp", pixels.width, pixels.height)
