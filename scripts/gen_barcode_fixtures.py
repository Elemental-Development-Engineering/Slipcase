#!/usr/bin/env python3
"""Generate barcode fixture PNGs and manifest.json for scanner tests.

Clean symbols come from bwip-js (the generator here that emits a correct EAN-5
add-on); Pillow produces the degraded variants. All codes are fictional but
check-digit valid (they may coincide with a real code by chance; none were
taken from real products).

Run: cd backend && uv run python ../scripts/gen_barcode_fixtures.py
(requires `pnpm install` in frontend for bwip-js)
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageEnhance, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
OUT = ROOT / "tests" / "fixtures" / "media" / "barcodes"


def gtin_check(body: str) -> str:
    """GS1 check digit for a body of any length (rightmost body digit weighs 3)."""
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body)))
    return str((10 - total % 10) % 10)


def upce_expand(d: str) -> str:
    """Expand 6 UPC-E digits (no number system / check) to the 10 UPC-A digits."""
    last = d[5]
    if last in "012":
        return d[0:2] + last + "0000" + d[2:5]
    if last == "3":
        return d[0:3] + "00000" + d[3:5]
    if last == "4":
        return d[0:4] + "00000" + d[4]
    return d[0:5] + "0000" + last


def with_check(body: str) -> str:
    return body + gtin_check(body)


ISBN978 = with_check("978099887766")
ISBN979 = with_check("979888776655")
ISBN_ADDON_BASE = with_check("978155566677")
ADDON5 = "51995"
UPCA_DISC = with_check("78123450987")
UPCA_COVER = with_check("07224466881")
UPCE_6 = "123455"
UPCE = "0" + UPCE_6 + gtin_check("0" + upce_expand(UPCE_6))
EAN8 = with_check("9638507")

for code, n in [
    (ISBN978, 13),
    (ISBN979, 13),
    (ISBN_ADDON_BASE, 13),
    (UPCA_DISC, 12),
    (UPCA_COVER, 12),
    (UPCE, 8),
    (EAN8, 8),
]:
    assert len(code) == n and code.isdigit(), code

# file, bwip bcid, bwip text, expected raw (main code only), symbology, notes
CLEAN = [
    ("isbn13-978.png", "ean13", ISBN978, ISBN978, "ean_13", "ISBN-13, 978 prefix"),
    ("isbn13-979.png", "ean13", ISBN979, ISBN979, "ean_13", "ISBN-13, 979 prefix"),
    (
        "isbn13-978-addon5.png",
        "ean13",
        f"{ISBN_ADDON_BASE} {ADDON5}",
        ISBN_ADDON_BASE,
        "ean_13",
        f"EAN-13 book barcode with EAN-5 add-on ({ADDON5}); "
        "add-on must NOT be merged into rawValue",
    ),
    ("upca-disc.png", "upca", UPCA_DISC, UPCA_DISC, "upc_a", "UPC-A, disc-style"),
    (
        "upce.png",
        "upce",
        UPCE,
        UPCE,
        "upc_e",
        "UPC-E (8 digits incl. number system 0 and check); decoders may expand to UPC-A",
    ),
    ("ean8.png", "ean8", EAN8, EAN8, "ean_8", "EAN-8"),
    (
        "mass-market-cover-upca.png",
        "upca",
        UPCA_COVER,
        UPCA_COVER,
        "upc_a",
        "Mass-market paperback cover UPC (plain UPC-A)",
    ),
]


def degrade_rotate(im: Image.Image) -> Image.Image:
    return im.rotate(10, expand=True, resample=Image.BICUBIC, fillcolor=(255, 255, 255))


def degrade_lowcontrast(im: Image.Image) -> Image.Image:
    return ImageEnhance.Brightness(ImageEnhance.Contrast(im).enhance(0.25)).enhance(1.15)


def degrade_blur(im: Image.Image) -> Image.Image:
    return im.filter(ImageFilter.GaussianBlur(1.5))


def degrade_small(im: Image.Image) -> Image.Image:
    w = 200
    return im.resize((w, round(im.height * w / im.width)), Image.BILINEAR)


DEGRADES = {
    "rotate10": (degrade_rotate, "rotated ~10 degrees"),
    "lowcontrast": (degrade_lowcontrast, "low contrast (25%)"),
    "blur": (degrade_blur, "gaussian blur radius 1.5"),
    "small": (degrade_small, "downscaled to 200px wide"),
}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    items = [{"file": f, "bcid": b, "text": t} for f, b, t, *_ in CLEAN]
    manifest = []
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(  # noqa: S603 — fixed dev-only command, no untrusted input
            ["node", "scripts/render-barcode-fixtures.mjs", tmp],  # noqa: S607
            cwd=FRONTEND,
            check=True,
            input=json.dumps(items),
            text=True,
        )
        for f, _b, _t, raw, sym, notes in CLEAN:
            im = Image.open(Path(tmp) / f).convert("RGB")
            im.save(OUT / f, optimize=True)
            manifest.append(
                {
                    "file": f,
                    "expectedRawValue": raw,
                    "expectedSymbology": sym,
                    "notes": notes,
                    "degradation": None,
                }
            )
            if f in ("isbn13-978.png", "upca-disc.png", "upce.png"):
                for key, (fn, desc) in DEGRADES.items():
                    name = f.replace(".png", f"-{key}.png")
                    fn(im).save(OUT / name, optimize=True)
                    manifest.append(
                        {
                            "file": name,
                            "expectedRawValue": raw,
                            "expectedSymbology": sym,
                            "notes": f"{notes}; {desc}",
                            "degradation": key,
                        }
                    )
    (OUT / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"wrote {len(manifest)} fixtures to {OUT}")


if __name__ == "__main__":
    main()
