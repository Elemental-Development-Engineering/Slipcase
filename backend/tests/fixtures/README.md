# Test fixtures

- `photo.heic`: a 64 x 32 synthetic HEIC with EXIF (camera make/model, a fictional GPS position).
  The app's `pi-heif` only decodes HEIC, so it was encoded once with `pillow-heif 1.8.1` in a
  throwaway environment outside the project: `uv run --no-project --with pillow==13.0.0
  --with pillow-heif==1.8.1 python tests/fixtures/make_heic.py tests/fixtures/photo.heic`
  (from `backend/`). Read by `tests.image_fixtures.heic()`.
