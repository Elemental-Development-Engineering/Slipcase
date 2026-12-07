/** Formats the app cares about (BarcodeDetector naming). No QR etc. */
export const FORMATS = ["ean_13", "ean_8", "upc_a", "upc_e"] as const;

export interface Hit {
  rawValue: string;
  symbology: string;
}

/** A still-frame decoder. Both backends accept a canvas (video frame or image). */
export interface Decoder {
  /** Human-readable description of what is actually running. */
  readonly label: string;
  /** true when the browser's native BarcodeDetector is doing the work. */
  readonly native: boolean;
  decode(canvas: HTMLCanvasElement): Promise<Hit[]>;
}
