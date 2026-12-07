import type { Decoder } from "./types";

/**
 * Lazy-loads the decoder. The zxing-wasm chunk is only fetched on the Scan screen, and only when
 * the browser has no usable native BarcodeDetector (ADR-0012).
 */
export async function loadDecoder(): Promise<Decoder> {
  return (await import("./zxing-decoder")).createDecoder();
}
