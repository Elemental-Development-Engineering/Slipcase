# Scanner spike (M0-04)

Disposable. Compares two barcode decoders behind the planned `BarcodeScanner` interface
(implementation plan 9.1 to 9.3). Results so far: see `RESULTS.md`. Do not build M1 on this code; reuse
the ideas (`src/scanner.ts`, `src/decoders/`).

- Decoder A: `barcode-detector` (native `BarcodeDetector` if present, else the polyfill over `zxing-wasm`).
  The `.wasm` is self-hosted: `src/decoders/a.ts` imports it with `?url` and overrides `locateFile` via
  `prepareZXingModule`, so the library's default jsDelivr URL is never used.
- Decoder B: `@zxing/browser` (`@zxing/library` is in maintenance mode).
- Formats are restricted to EAN-13, EAN-8, UPC-A, UPC-E.
- No CDN, fonts or telemetry. Everything is served from the build.

## Run

Requires Node and pnpm.

```sh
cd spikes/scanner
pnpm install
pnpm dev --host        # http://<lan-ip>:5173 ; plain HTTP, so photo + typed entry only
pnpm build             # tsc --noEmit && vite build -> dist/
pnpm preview --host    # serve the production build
pnpm test:decode       # build + headless Chromium benchmark; writes results.json
```

First-time benchmark setup: `pnpm exec playwright install chromium`.

Regenerate fixtures (writes `tests/fixtures/media/barcodes/` incl. `manifest.json`):

```sh
cd backend && uv run python ../scripts/gen_barcode_fixtures.py   # needs `pnpm install` in spikes/scanner
```

## Testing on phones

Live camera needs a secure context. Photo capture and typed entry work over plain HTTP.

### A. Plain HTTP (photo mode), both platforms

1. `pnpm dev --host`, open the printed `Network` URL on the phone (same Wi-Fi).
2. The page shows the HTTPS sentence and disables Start. That is expected.
3. Tap "Take / upload barcode photo": the native camera should open. Photograph a barcode; the result should
   appear with the decoder time. Also try typed entry.

### B. HTTPS (live camera)

Use a certificate the phone trusts, otherwise iOS/Android will warn or refuse camera use.

1. Install mkcert (`brew install mkcert`), run `mkcert -install`.
2. Make a cert for the LAN IP/hostname: `mkcert -key-file certs/key.pem -cert-file certs/cert.pem <lan-ip> <hostname>.local localhost`
   (create `spikes/scanner/certs/` first; `*.pem` is gitignored). `vite.config.ts` enables HTTPS automatically when
   those two files exist, for both `dev` and `preview`.
3. Trust the mkcert root CA on the phone: copy `$(mkcert -CAROOT)/rootCA.pem` to it.
   - iOS: install the profile (Settings > General > VPN & Device Management), then enable full trust at
     Settings > General > About > Certificate Trust Settings.
   - Android: Settings > Security > Encryption & credentials > Install a certificate > CA certificate.
     Chrome honors user CAs; Firefox may need Settings > Secure Connections or "Use third party CA certificates".
4. `pnpm dev --host`, open `https://<lan-ip>:5173/` on the phone. Alternatively expose the dev server through
   a tunnel or your planned trusted HTTPS hostname.
5. Tap Start camera, grant permission, scan. Use the toggle to switch decoder (A/B); tick "force wasm" to
   test the polyfill on a phone that has a native detector.

Use each decoder on the same physical items, in the same lighting.

## Device checklist (plan 9.1)

Fill one table per device. Record device/OS/browser version and the decoder used (A native, A wasm, B).

Device: ______  OS/browser: ______  Date: ______

| # | Check | A native | A wasm | B | Notes |
|---|---|---|---|---|---|
| 1 | Rear-camera permission can be granted (iPhone Safari; Android Chrome/Firefox) | | | | |
| 2a | EAN-13 book barcode decodes correctly (raw value matches printed digits) | | | | |
| 2b | UPC-A DVD/disc decodes correctly | | | | |
| 2c | UPC-E decodes correctly (if available) | | | | |
| 2d | Glossy and curved items (shrink-wrapped, curved spine/cover) | | | | |
| 3 | Reports format + raw text; torch shown only if supported, never required | | | | |
| 4a | Camera stays active across successive scans (no re-prompt) | | | | |
| 4b | Pause/Continue reliable; tab backgrounding releases and reacquires camera (log lines) | | | | |
| 4c | Navigation away/back does not leave the camera on | | | | |
| 5 | Denied/unavailable camera: typed entry and photo upload still work | | | | |
| 6 | Holding a code in view yields one result until Continue (scan count +1 only) | | | | |
| 7 | Plain HTTP: `capture="environment"` opens the camera on iOS and Android; still decodes on device | | | | |
| 8 | EAN-5 add-on on a real book barcode: rawValue is the 13-digit ISBN only | | | | |
| - | Decode time (ms) from the page, typical | | | | |
| - | Time to first read from pointing the camera at the code (s) | | | | |

Observations to note: how UPC-A and UPC-E are labelled and how many digits come back (see `RESULTS.md`,
decoders disagree), any false reads, whether native `BarcodeDetector` is present (page row "Native
BarcodeDetector"; the "Decoder in use" row says which path ran).

Decision (ADR-0012): ______________________________________________
