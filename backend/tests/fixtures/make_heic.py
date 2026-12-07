"""Regenerate ``photo.heic`` (M4 R1-10). Not run by the tests and not part of the app.

The app ships ``pi-heif``, which decodes HEIC but cannot encode it (no HEVC encoder), so the
HEIC fixture is made once with ``pillow-heif`` in a throwaway environment outside the project::

    cd backend
    uv run --no-project --with pillow==13.0.0 --with pillow-heif==1.8.1 \\
        python tests/fixtures/make_heic.py tests/fixtures/photo.heic

The picture and EXIF match ``tests.image_fixtures`` (a 64 x 32 gradient; camera make/model and a
fictional GPS position), so the sanitising tests find the same needles in it.
"""

from __future__ import annotations

import sys

from PIL import ExifTags, Image
from pillow_heif import register_heif_opener  # type: ignore[import-not-found]


def main(path: str) -> None:
    register_heif_opener()
    width, height = 64, 32
    grey = Image.linear_gradient("L").resize((width, height))
    picture = Image.merge("RGB", (grey, grey.rotate(90), Image.new("L", (width, height), 90)))
    exif = Image.Exif()
    exif[ExifTags.Base.Make] = "FixtureCam"
    exif[ExifTags.Base.Model] = "Synthetic 1"
    exif[ExifTags.Base.Orientation] = 1
    exif[ExifTags.IFD.GPSInfo] = {
        ExifTags.GPS.GPSLatitudeRef: "N",
        ExifTags.GPS.GPSLatitude: (1.0, 2.0, 3.0),
        ExifTags.GPS.GPSLongitudeRef: "E",
        ExifTags.GPS.GPSLongitude: (4.0, 5.0, 6.0),
    }
    picture.save(path, format="HEIF", exif=exif, quality=80)


if __name__ == "__main__":
    main(sys.argv[1])
