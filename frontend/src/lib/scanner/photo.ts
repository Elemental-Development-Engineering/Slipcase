import { hitToResult, type Decoder, type ScanResult } from "./types";

/**
 * Decode a still image on-device with the same decoder as live scanning. The image is never
 * uploaded and nothing is retained: the bitmap is closed as soon as decoding finishes.
 * Returns null when no barcode was found.
 */
export async function decodePhoto(file: Blob, decoder: Decoder): Promise<ScanResult | null> {
  const bitmap = await createImageBitmap(file);
  try {
    const hits = await decoder.decode(bitmap);
    const hit = hits[0];
    return hit ? hitToResult(hit, "photo") : null;
  } finally {
    bitmap.close();
  }
}
