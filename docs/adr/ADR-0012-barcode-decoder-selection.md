# ADR-0012 — Barcode decoder selection

- **Status:** Accepted (provisional pending physical-device checklist V-01/V-02), 2026-11-07
- **Decision brief:** D31
- **Evidence:** `spikes/scanner/RESULTS.md`, `spikes/scanner/results.json`, fixtures in `tests/fixtures/media/barcodes/`

## Context

Spec §5.2 and plan §9.1 require in-browser decoding of EAN-13 (incl. ISBN-13 978/979), UPC-A and
UPC-E, with EAN-2/EAN-5 add-ons never merged into the identifier, no runtime CDN requests, a
plain-HTTP photo-capture path, and the decoder behind a `BarcodeScanner` interface. Two candidates:
**A** = native `BarcodeDetector` when available, else the `barcode-detector` ponyfill over
self-hosted `zxing-wasm`; **B** = `@zxing/browser` (on `@zxing/library`, which is in maintenance mode).

## Decision

Use **A**. Prefer native `BarcodeDetector` when it supports `ean_13`, `ean_8` and `upc_e`
(request only supported formats), else the `barcode-detector` ponyfill with the `zxing-wasm`
`.wasm` bundled into the SPA build and located via `prepareZXingModule({ overrides: { locateFile } })`.
Formats limited to EAN-13, EAN-8, UPC-A, UPC-E. Keep B available behind the same interface only as
the fallback if device testing disqualifies A.

**Backend contract consequence:** the client sends `raw_code` and `symbology` as reported, but the
server's identifier classifier is authoritative. It must canonicalize UPC-A ↔ 0-prefixed EAN-13
and accept UPC-E both as 8 digits and as the 13-digit expanded form, because decoders disagree
(table below). `symbology` is evidence, not truth.

## Evidence (automated, headless Chromium 158, macOS)

| Decoder | Strict | Incl. GTIN-equivalent | Median decode |
|---|---|---|---|
| A zxing-wasm (forced) | 8/19 | **19/19** | 1.6 ms |
| A native | 13/19 | **19/19** | 7.6 ms |
| B @zxing/browser | 14/19 | 14/19 (all 5 UPC-E fail) | 0.6 ms |

| Printed symbol | A zxing-wasm | A native (macOS) | B |
|---|---|---|---|
| UPC-A | `ean_13`, 0-prefixed | `ean_13`, 0-prefixed (no `upc_a` format) | `upc_a`, 12 digits |
| UPC-E | `upc_e`, expanded 13 digits | `upc_e`, 8 digits | no read |

- EAN-5 add-on: all paths returned the 13-digit ISBN with the add-on not merged
  (`barcode-detector` sets `eanAddOnSymbol: "Ignore"`). Add-on digits are therefore not available as
  raw evidence from A; that is acceptable (spec §4.4 says they *may* be kept).
- Zero off-host requests during the run; wasm served from build assets.
- Plain-HTTP: no `getUserMedia` call; photo decode succeeded.
- Size: A ≈ 427 kB gzip (wasm 947 kB raw, lazily loaded once per device); B ≈ 123 kB gzip.

**Add-ons on the wire:** the client never sends add-on digits inside `raw_code`; an add-on read (if a future decoder reports one) goes in the separate `addon` field. The server rejects add-on-declaring symbologies (`ADDON_SYMBOLOGY_UNSUPPORTED`) rather than guessing where the main code ends (review rounds 3–4).

## Alternatives considered

- **B `@zxing/browser`:** smaller, but fails UPC-E (a P0 symbology) and its core library is in
  maintenance mode.
- **Native only:** unavailable on iOS Safari and Firefox; insufficient alone.
- **Server-side decode as primary:** violates "decode on the phone by default"; kept only as an
  optional last resort for uploaded stills (spec §5.2).

## Consequences

- The decoder chunk and wasm are lazy-loaded on the Scan screen only; CSP must allow
  `wasm-unsafe-eval` for `script-src` (self-hosted wasm), nothing third-party.
- Manual typed entry must not infer UPC-E vs EAN-8 from length alone (spike limitation); the
  server classifier handles 8-digit ambiguity using the check digit and an optional hint.

## Reconsider if

- V-01 device checklist shows A unreliable on iOS Safari or Android Firefox/Chrome (glossy/curved
  items, low light), or the wasm load time is unacceptable on a mid-range phone → switch to B
  (or another WASM build) behind `BarcodeScanner`, without backend changes.
- `barcode-detector`/`zxing-wasm` become unmaintained.
