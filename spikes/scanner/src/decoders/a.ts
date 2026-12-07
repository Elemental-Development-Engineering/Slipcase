// Candidate A: native BarcodeDetector, else the `barcode-detector` ponyfill over zxing-wasm.
// The ponyfill entry does not touch globals; we pick native vs wasm ourselves.
import { BarcodeDetector as WasmDetector, prepareZXingModule } from "barcode-detector/ponyfill";
// Vite copies the .wasm into dist/assets and gives us its local URL.
import wasmUrl from "zxing-wasm/reader/zxing_reader.wasm?url";
import { FORMATS, type Decoder, type Hit } from "./types";

interface DetectorLike {
  detect(image: ImageBitmapSource): Promise<Array<{ rawValue: string; format: string }>>;
}
type DetectorCtor = new (opts: { formats: string[] }) => DetectorLike;

let wasmConfigured = false;
/** Point zxing-wasm at the self-hosted .wasm. The default is a jsDelivr URL, so this MUST run first. */
function configureWasm(): void {
  if (wasmConfigured) return;
  wasmConfigured = true;
  prepareZXingModule({
    overrides: {
      locateFile: (path: string, prefix: string) =>
        path.endsWith(".wasm") ? wasmUrl : prefix + path,
    },
  });
}

export async function createDecoderA(forceWasm: boolean): Promise<Decoder> {
  const nativeCtor = (globalThis as { BarcodeDetector?: DetectorCtor & { getSupportedFormats?: () => Promise<string[]> } })
    .BarcodeDetector;
  let useNative = false;
  let nativeFormats: string[] = [];
  if (nativeCtor && !forceWasm) {
    const supported = (await nativeCtor.getSupportedFormats?.()) ?? [];
    nativeFormats = FORMATS.filter((f) => supported.includes(f));
    // Some native implementations (e.g. macOS Vision) list no `upc_a`: UPC-A symbols are then
    // reported as ean_13 with a leading 0. Accept native if ean_13/ean_8/upc_e are present.
    useNative = ["ean_13", "ean_8", "upc_e"].every((f) => nativeFormats.includes(f));
  }
  let detector: DetectorLike;
  if (useNative && nativeCtor) {
    detector = new nativeCtor({ formats: nativeFormats });
  } else {
    configureWasm();
    detector = new (WasmDetector as unknown as DetectorCtor)({ formats: [...FORMATS] });
  }
  return {
    label: useNative ? "A: native BarcodeDetector" : "A: barcode-detector polyfill (zxing-wasm, self-hosted)",
    native: useNative,
    async decode(canvas): Promise<Hit[]> {
      const found = await detector.detect(canvas);
      return found.map((r) => ({ rawValue: r.rawValue, symbology: r.format }));
    },
  };
}
