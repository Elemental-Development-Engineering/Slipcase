# ADR-0008: Mobile HTTPS and scanner

Status: Accepted, 2026-11-07. The rejection of a self-signed automatic certificate below is
superseded by [ADR-0014](ADR-0014-automatic-https.md) (2026-12-05).

## Context

Live camera access through `getUserMedia()` requires a secure context: HTTPS, or loopback on the
same device. A phone opening `http://<lan-ip>:8080` is not a secure context (spec §8.2). Homelab
operators may lack trusted certificates. The maintainer decided on 2026-11-07 to support a
plain-HTTP degraded mode. Barcode decoders vary by browser, and the `zxing-js` libraries are in
maintenance mode (spec §15).

## Decision

### HTTPS options

The options are documented in this order of preference (spec §8.2, plan §13.2):

1. An existing reverse proxy with a certificate that the phones already trust.
2. Tailscale Serve in front of the loopback-published port.
3. Built-in TLS (D29). When both `TLS_CERT_FILE` and `TLS_KEY_FILE` are set, Uvicorn serves HTTPS
   on `PORT`. Spike M0-05 tested a container running as UID 4321 with a read-only root and an
   internal-CA leaf certificate; it passed with verified TLS. The app never obtains certificates
   itself; ACME is P1.
4. Plain HTTP (degraded):
   - Browsing, editing, typed codes and photo-capture scanning work.
   - Live camera scanning is disabled.
   - The UI explains why in one sentence and links to the HTTPS guide.

The `Secure` cookie flag follows the request scheme and the effective base URL (D22).

### Scanner abstraction (frontend)

- `BarcodeScanner` (`start/pause/resume/stop`, torch feature-detected) has three implementations,
  all producing the same `ScanResult {rawValue, symbology, capturedAt}` (plan §9.2):
  - `CameraScanner`;
  - `UploadedImageDecoder`, which uses `<input type="file" accept="image/*"
    capture="environment">` and works without a secure context;
  - `ManualCodeInput`.
- The UI checks `window.isSecureContext`. If it is false, the intake state machine starts in
  `PHOTO_CAPTURE` mode instead of `CAMERA_ACTIVE` (SC-12).
- Decoding happens on the device. The client sends only code text, symbology, an optional media
  hint and any add-on as evidence. Video frames are never uploaded. An optional server-side decode
  of a still photo is a last resort, and the photo is discarded unless the user attaches it.
- Supported symbologies: EAN-13 (including Bookland 978/979), UPC-A and UPC-E. ISBN-10 is typed
  text, not a camera barcode (SC-01). EAN-2/EAN-5 add-ons are reported separately and never merged
  into the code (ADR-0005).
- Duplicates are guarded at three levels:
  - pause after the first stable read and debounce;
  - de-duplicate lookups in flight;
  - one `Idempotency-Key` per confirmed add (D17).

  The batch tally counts Holdings added, not decode events.
- **Decoder library:** the choice is deferred to **ADR-0012** (D31). The candidates are:
  - native `BarcodeDetector` plus the `barcode-detector` polyfill over a self-hosted `zxing-wasm`;
  - `@zxing/browser`.

  Whichever is chosen, the WASM is self-hosted, CSP allows only `'self'` plus
  `'wasm-unsafe-eval'` (docs/security.md), and swapping decoders never changes backend contracts.

## Alternatives considered

| Alternative | Why rejected |
|---|---|
| HTTPS mandatory | Blocks operators without trusted certificates. The maintainer chose degraded plain HTTP. |
| Built-in ACME / self-signed auto cert | ACME adds DNS and provider complexity and is P1. Phones do not trust self-signed certificates, which would cause camera failures and confusing warnings. |
| Server-side decode of video frames | Uploads camera data, adds latency and has privacy cost. Spec says to decode on the phone by default. |
| Hardwire one decoder into forms | Library maintenance risk. Device results are not yet known (M0-04 pending). |

## Consequences

- Two HTTPS steps are human-only and must be verified by the maintainer
  (docs/verification-pending.md):
  - the reference deployment's choice between an existing proxy and Tailscale Serve;
  - phone trust of the certificate.
- Plain-HTTP installs remain fully usable. Acceptance scenario 17 is a release gate.
- `accession-admin doctor` warns when the effective base URL is not HTTPS: scanning will use photo-capture
  mode.

## Tests/evidence that would cause reconsideration

- On iOS Safari or Android Chrome/Firefox, photo capture or decode fails over plain HTTP (plan
  §9.1 item 7).
- Built-in TLS breaks camera access on a target phone even with a trusted CA. That would point to a
  certificate or SAN requirement the docs must cover.
- ADR-0012 device results show that no candidate decoder reads glossy or curved packaging reliably.
  That would be a stop condition in plan §16.
