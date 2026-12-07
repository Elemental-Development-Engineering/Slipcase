import { queryKeys } from "@/lib/api/query-keys";
import { useQuery } from "@tanstack/react-query";
import { m2 } from "./api/m2";
import type { ReferenceData } from "./api/types";

/** `GET /reference-data`: formats, locations, providers and people in one household-sized call. */
export function useReferenceData() {
  return useQuery<ReferenceData>({ queryKey: queryKeys.reference, queryFn: () => m2.referenceData(), staleTime: 60_000, retry: false });
}

/** Admin screens change reference lists; call this after any write to them. */
export const REFERENCE_KEYS = [queryKeys.reference, queryKeys.locations, queryKeys.providers, queryKeys.formats, queryKeys.series] as const;

/** Fraction digits of a currency's minor unit (JPY 0, USD 2); falls back to 2 for unknown codes. */
export function minorDigits(currency: string): number {
  try {
    return new Intl.NumberFormat("en", { style: "currency", currency }).resolvedOptions().maximumFractionDigits ?? 2;
  } catch {
    return 2;
  }
}

/** "18.99" + USD -> 1899. Returns null when the text is not a plain non-negative amount. */
export function parseMinor(text: string, currency: string): number | null {
  const t = text.trim();
  const digits = minorDigits(currency);
  const m = /^(\d+)(?:\.(\d+))?$/.exec(t);
  if (!m) return null;
  const frac = m[2] ?? "";
  if (frac.length > digits) return null;
  const n = Number(m[1] + frac.padEnd(digits, "0"));
  return Number.isSafeInteger(n) ? n : null;
}

/** 1899 + USD -> "18.99". */
export function formatMinor(minor: number, currency: string): string {
  const digits = minorDigits(currency);
  if (digits === 0) return String(minor);
  const s = String(minor).padStart(digits + 1, "0");
  return `${s.slice(0, -digits)}.${s.slice(-digits)}`;
}
