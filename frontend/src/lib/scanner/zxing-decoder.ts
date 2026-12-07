// Native BarcodeDetector when it supports ean_13/ean_8/upc_e, else the `barcode-detector` ponyfill
// over a SELF-HOSTED zxing-wasm (ADR-0012). The ponyfill's default wasm location is a CDN, so
// `locateFile` must be configured before the first detector is created.
import { BarcodeDetector as WasmDetector, prepareZXingModule } from "barcode-detector/ponyfill";
import wasmUrl from "zxing-wasm/reader/zxing_reader.wasm?url";
import { FORMATS, type Decoder, type Hit } from "./types";

interface DetectorLike {
  detect(image: ImageBitmapSource): Promise<Array<{ rawValue: string; format: string }>>;
}
type NativeCtor = (new (opts: { formats: string[] }) => DetectorLike) & { getSupportedFormats?: () => Promise<string[]> };

let wasmConfigured = false;
function configureWasm(): void {
  if (wasmConfigured) return;
  wasmConfigured = true;
  prepareZXingModule({
    overrides: {
      // Never fall back to the library's default CDN prefix: only the self-hosted wasm may load.
      locateFile: (path: string) => {
        if (path.endsWith(".wasm")) return wasmUrl;
        throw new Error(`zxing-wasm requested an unexpected file: ${path}`);
      },
    },
  });
}

export async function createDecoder(): Promise<Decoder> {
  const nativeCtor = (globalThis as { BarcodeDetector?: NativeCtor }).BarcodeDetector;
  let native: DetectorLike | null = null;
  if (nativeCtor) {
    const supported = (await nativeCtor.getSupportedFormats?.()) ?? [];
    const formats = FORMATS.filter((f) => supported.includes(f));
    // Some native implementations omit upc_a (UPC-A is reported as ean_13 with a leading 0).
    const needed: string[] = ["ean_13", "ean_8", "upc_e"];
    if (needed.every((f) => (formats as readonly string[]).includes(f))) {
      native = new nativeCtor({ formats });
    }
  }
  let detector: DetectorLike;
  if (native) {
    detector = native;
  } else {
    configureWasm();
    detector = new (WasmDetector as unknown as new (o: { formats: string[] }) => DetectorLike)({ formats: [...FORMATS] });
  }
  return {
    label: native ? "native BarcodeDetector" : "zxing-wasm (self-hosted)",
    native: native !== null,
    async decode(source): Promise<Hit[]> {
      const found = await detector.detect(source);
      return found.map((r) => ({ rawValue: r.rawValue, format: r.format }));
    },
  };
}
