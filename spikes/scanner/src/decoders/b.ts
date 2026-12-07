// Candidate B: @zxing/browser (on top of @zxing/library, which is in maintenance mode).
import { BrowserMultiFormatReader } from "@zxing/browser";
import { BarcodeFormat, DecodeHintType, NotFoundException } from "@zxing/library";
import type { Decoder, Hit } from "./types";

export async function createDecoderB(): Promise<Decoder> {
  const hints = new Map<DecodeHintType, unknown>([
    [DecodeHintType.POSSIBLE_FORMATS, [BarcodeFormat.EAN_13, BarcodeFormat.EAN_8, BarcodeFormat.UPC_A, BarcodeFormat.UPC_E]],
    [DecodeHintType.TRY_HARDER, true],
  ]);
  const reader = new BrowserMultiFormatReader(hints as Map<DecodeHintType, never>);
  return {
    label: "B: @zxing/browser",
    native: false,
    async decode(canvas): Promise<Hit[]> {
      try {
        const r = reader.decodeFromCanvas(canvas);
        return [{ rawValue: r.getText(), symbology: BarcodeFormat[r.getBarcodeFormat()]!.toLowerCase() }];
      } catch (e) {
        if (e instanceof NotFoundException) return [];
        // ChecksumException / FormatException also mean "no valid code in this frame".
        const name = (e as { name?: string }).name;
        if (name === "ChecksumException" || name === "FormatException") return [];
        throw e;
      }
    },
  };
}
