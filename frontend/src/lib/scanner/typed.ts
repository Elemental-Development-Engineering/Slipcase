import type { ScanResult } from "./types";

export type TypedParse = { ok: true; result: ScanResult } | { ok: false; error: string };

/**
 * Typed entry: spaces, hyphens and dots are allowed as separators. We do not guess UPC-E vs EAN-8
 * from length, so `symbology` is null; the server classifies and validates the check digit.
 */
export function parseTypedCode(text: string): TypedParse {
  const code = text.replace(/[\s\-.]/g, "").toUpperCase();
  if (!code) return { ok: false, error: "Enter the digits printed under the barcode." };
  // An ISBN-10 check character may be X (10), only as the last of exactly 10 characters.
  const isIsbn10WithX = /^\d{9}X$/.test(code);
  if (!isIsbn10WithX && !/^\d+$/.test(code)) return { ok: false, error: "Use digits only (an ISBN-10 may end in X; spaces and hyphens are fine)." };
  if (code.length < 6 || code.length > 14) return { ok: false, error: "Barcodes have 6 to 14 digits." };
  return { ok: true, result: { raw_code: code, symbology: null, addon: null, source: "typed" } };
}
