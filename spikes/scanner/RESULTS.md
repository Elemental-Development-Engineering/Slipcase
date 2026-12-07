# M0-04 scanner spike: automated results

Generated from `pnpm test:decode` (raw data in `results.json`). Environment: headless Chromium 158
(Playwright) on macOS, production build served by `vite preview`, 5 timed decodes per image (median
reported, after one warm-up). Fixtures: `tests/fixtures/media/barcodes/` (19 images, synthetic bwip-js
renders plus Pillow degradations).

**What this does and does not prove.** These are clean, flat, synthetic images on a desktop CPU. They say
nothing about glossy or curved covers, motion blur, autofocus, or iOS Safari. The physical-device checklist
in `README.md` is still required before ADR-0012; treat the recommendation below as provisional.

## Setup checks

| Check | Result |
|---|---|
| Runtime requests off `127.0.0.1` during the full run | 0 (wasm served from `dist/assets/`, never jsDelivr) |
| Native `BarcodeDetector` in headless Chromium | Present. Formats: aztec, code_128, code_39, code_93, data_matrix, ean_13, ean_8, itf, pdf417, qr_code, upc_e. **No `upc_a`** (macOS Vision backend), so UPC-A symbols come back as `ean_13` with a leading 0. |
| Decoder A native path | Used when `ean_13`, `ean_8` and `upc_e` are all supported (requests only the supported subset). Forced-polyfill mode exercises zxing-wasm. |
| `getUserMedia` calls in plain-HTTP (insecure) context | 0. Banner shown, Start disabled, photo decode of `isbn13-978.png` returned `9780998877662` (`scripts/insecure-check.ts`) |

## Accuracy and speed

Strict = rawValue and symbology both equal the manifest. PASS-eq = a GTIN-equivalent value (UPC-A as
EAN-13 with leading 0; UPC-E expanded to UPC-A), which the backend canonicalizes anyway (spec §4.4, M2-04).

| Decoder | Strict pass | Pass incl. equivalent | Median decode | Slowest | First-use init |
|---|---|---|---|---|---|
| A, zxing-wasm polyfill (forced) | 8/19 | **19/19** | 1.6 ms | 2.5 ms | ~17 ms (after chunk load) |
| A, native BarcodeDetector | 13/19 | **19/19** | 7.6 ms | 11.6 ms | ~106 ms |
| B, @zxing/browser | 14/19 | 14/19 | 0.6 ms | 37.3 ms (failed UPC-E searches) | ~22 ms |

Per fixture (cell: verdict, first returned raw value, symbology, median ms):

| Fixture | A zxing-wasm | B @zxing/browser | A native |
|---|---|---|---|
| isbn13-978.png | PASS `9780998877662` ean_13 2.3 | PASS ean_13 0.6 | PASS 11.6 |
| isbn13-978-rotate10.png | PASS 2.5 | PASS 0.7 | PASS 9.7 |
| isbn13-978-lowcontrast.png | PASS 1.7 | PASS 0.6 | PASS 11.6 |
| isbn13-978-blur.png | PASS 1.2 | PASS 23 | PASS 9.9 |
| isbn13-978-small.png | PASS 0.5 | PASS 0.1 | PASS 8.3 |
| isbn13-979.png | PASS `9798887766553` 1.6 | PASS 0.4 | PASS 8.4 |
| isbn13-978-addon5.png | PASS `9781555666774` ean_13 2.5 | PASS 0.7 | PASS 7.9 |
| upca-disc.png | PASS-eq `0781234509872` ean_13 1.7 | PASS `781234509872` upc_a 0.5 | PASS-eq ean_13 8.6 |
| upca-disc-rotate10.png | PASS-eq 2.3 | PASS 0.6 | PASS-eq 6.6 |
| upca-disc-lowcontrast.png | PASS-eq 1.6 | PASS 0.5 | PASS-eq 7.5 |
| upca-disc-blur.png | PASS-eq 1.2 | PASS 21 | PASS-eq 7.6 |
| upca-disc-small.png | PASS-eq 0.5 | PASS 0.1 | PASS-eq 7.2 |
| upce.png | PASS-eq `0012345000058` upc_e 1.4 | **FAIL (no read)** 33.1 | PASS `01234558` upc_e 6.5 |
| upce-rotate10.png | PASS-eq 1.7 | **FAIL** 37.3 | PASS 6.6 |
| upce-lowcontrast.png | PASS-eq 1.4 | **FAIL** 31.5 | PASS 6.3 |
| upce-blur.png | PASS-eq 1.0 | **FAIL** 33.4 | PASS 6.4 |
| upce-small.png | PASS-eq 0.9 | **FAIL** 22.1 | PASS 6.1 |
| ean8.png | PASS `96385074` ean_8 1.3 | PASS 0.4 | PASS 7.6 |
| mass-market-cover-upca.png | PASS-eq `0072244668810` ean_13 1.8 | PASS `072244668810` upc_a 0.5 | PASS-eq 7.3 |

Notes:

- Blur (gaussian radius 1.5) and 200px-wide downscale were chosen to be survivable; an earlier harsher
  setting (radius 2.5, 140px) defeated both decoders and was relaxed so the table discriminates.
- Native decode time includes the Vision round trip; all values are far below the ~120 ms frame interval
  used by `CameraScanner`, so speed is not a differentiator on desktop. Phone CPUs will be slower; re-measure.
- B returned no read for UPC-E even when restricted to `UPC_E` only (tested once by temporarily narrowing
  the hints, then reverted), so this is not a hint conflict. The same fixtures decode with A in both paths.
- Zxing-wasm hands back duplicate hits for the same symbol on blurred images (harmless; the scanner uses the first).

## Symbology and raw-value behavior (affects the backend contract)

| Symbol printed | A zxing-wasm | A native (macOS Vision) | B |
|---|---|---|---|
| EAN-13 / ISBN-13 | `ean_13`, 13 digits | same | same |
| UPC-A | `ean_13`, **0-prefixed 13 digits** | `ean_13`, 0-prefixed | `upc_a`, 12 digits |
| UPC-E | `upc_e`, **expanded to 13-digit** (`0012345000058`) | `upc_e`, **8 digits** (`01234558`) | not read |
| EAN-8 | `ean_8` | same | same |

Different decoders and platforms report the same physical symbol differently, so the server must keep
canonicalizing (UPC-A to/from leading-zero EAN-13, UPC-E expansion) rather than trusting `symbology`.
Raw 8-digit UPC-E is only available from some native implementations.

## EAN-5 add-on (plan 9.1 item 8)

Fixture `isbn13-978-addon5.png` is `9781555666774` with add-on `51995`.

| Decoder | Behavior |
|---|---|
| A, zxing-wasm | Returns `9781555666774`, `ean_13`. Add-on **ignored, not merged** (`barcode-detector` hardcodes zxing-wasm `eanAddOnSymbol: "Ignore"`). |
| A, native (Vision) | Returns `9781555666774`, `ean_13`. Add-on not merged. |
| B | Returns `9781555666774`, `ean_13`. Main text not merged with the add-on (observed). zxing-js contains `UPCEANExtensionSupport`, so add-on digits may be available via result metadata; not tested here. |

Consequence: through our adapters none of the decoders surfaces the add-on digits (price/currency code). That is fine for
identification, but note the limitation. Verify on a real book with an add-on on each device.

## Bundle size (production build)

| Piece | Raw | gzip | brotli |
|---|---|---|---|
| App shell (`index-*.js`, shared) | 9.2 kB | 3.6 kB | 3.2 kB |
| A JS chunk (`barcode-detector` + zxing glue) | 43.7 kB | 15.0 kB | 13.4 kB |
| A wasm (`zxing_reader.wasm`, self-hosted) | 946.9 kB | 411.6 kB | 321.3 kB |
| **A total** | **990.6 kB** | **426.6 kB** | **334.7 kB** |
| **B total** (`@zxing/browser` + `@zxing/library`, one chunk) | **477.7 kB** | **123.3 kB** | **91.3 kB** |

Each decoder is a lazy chunk, so the cost is only paid when that backend is used. A's wasm is fetched only
on the polyfill path (not when native `BarcodeDetector` is used) and is cacheable/immutable. Sizes are
for a self-hosted LAN app, where ~0.4 MB gzip once is not a practical concern, but B is about 3.5x smaller.

## Maintenance status

- `@zxing/library` README (v0.23.0, checked in `node_modules`): "Project in Maintenance Mode Only ...
  changes are driven by contributed patches ... no active development or roadmap". `@zxing/browser`
  0.2.1 is a thin layer over it.
- `barcode-detector` 3.2.3 pins `zxing-wasm` 3.1.6 (zxing-cpp compiled to wasm), a current and actively
  developed engine; `bwip-js` 4.11.4 (2026-08-19) is unrelated and only used for fixture generation.

## Recommendation: A (`barcode-detector` with self-hosted zxing-wasm, native first)

Provisional, pending the device checklist:

1. **Correctness gap in B.** B failed all 5 UPC-E fixtures (a P0 symbology in the spec feature table) while A
   read all of them in both the native and wasm paths. B's only advantages here are bundle size and
   returning a cleaner `upc_a` label.
2. **Maintenance.** B sits on a library in maintenance mode; A's engine is current and A uses the native
   API where the browser provides it (for example Android Chrome), which tends to be
   the fastest and most robust path on phones.
3. **Costs are tolerable.** A's ~0.43 MB gzip is paid once per device, self-hosted, no CDN. Speed on desktop
   is ~2 ms per frame for wasm, well inside the frame budget.
4. **Contract impact.** Both are behind `BarcodeScanner`, so the fallback (B) stays one dispatch away. Because
   A reports UPC-A as 0-prefixed `ean_13` and sometimes expands UPC-E, the frontend adapter or the backend
   must canonicalize; the backend plan already does.

Stop/go per plan 9.1: if A is unreliable on a target phone (glossy or curved covers, iOS), switch to B behind
the same interface, but B would then need a UPC-E workaround (not found in this spike) or a decision to
accept typed entry for UPC-E.
