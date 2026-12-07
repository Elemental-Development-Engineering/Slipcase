import { useRef, useState } from "react";
import { ApiError, NETWORK_ERROR_MESSAGE, SubmissionKey } from "@/lib/api/client";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { issuesToMap } from "@/components/field";

export interface SaveFailure {
  conflict: boolean;
  fields: Record<string, string>;
  message: string | null;
}

export function toFailure(err: unknown): SaveFailure {
  if (!(err instanceof ApiError)) return { conflict: false, fields: {}, message: NETWORK_ERROR_MESSAGE };
  if (err.isConflict || err.isPreconditionRequired) return { conflict: true, fields: {}, message: null };
  if (err.code === "VALIDATION_FAILED") {
    const fields = issuesToMap(err.fieldIssues);
    return { conflict: false, fields, message: err.fieldIssues.length ? null : err.message };
  }
  return { conflict: false, fields: {}, message: err.hint ? `${err.message} ${err.hint}` : err.message };
}

export function ConflictAlert({ onReload }: { onReload: () => void }) {
  return (
    <Alert variant="warning">
      <p className="font-medium">This changed elsewhere.</p>
      <p className="mt-1">Someone else (or an agent) saved a newer version. Reload to see it, then reapply your edit.</p>
      <Button className="mt-2" variant="outline" size="sm" onClick={onReload}>
        Reload latest
      </Button>
    </Alert>
  );
}

/**
 * Shared save wrapper for edit forms: tracks busy state and the failure to display.
 * `run` receives the Idempotency-Key header for this logical submission (stable across retries of the
 * same `payload`) and should throw on failure; success runs `onDone` and retires the key.
 */
export function useSave(onDone: () => void) {
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<SaveFailure | null>(null);
  const keys = useRef(new SubmissionKey());
  async function save(payload: unknown, run: (idem: { "Idempotency-Key": string }) => Promise<unknown>) {
    setBusy(true);
    setFailure(null);
    const idem = keys.current.for(payload);
    try {
      await run(idem);
      keys.current.reset();
      onDone();
    } catch (e) {
      setFailure(toFailure(e));
    } finally {
      setBusy(false);
    }
  }
  return { busy, failure, save, clear: () => setFailure(null) };
}

/** Build a merge-patch with only the changed keys. `null` clears a nullable field. */
export function diffPatch<T extends Record<string, unknown>>(before: T, after: T): Partial<T> {
  const out: Partial<T> = {};
  for (const k of Object.keys(after) as (keyof T)[]) if (after[k] !== before[k]) out[k] = after[k];
  return out;
}

export function textOrNull(s: string): string | null {
  const t = s.trim();
  return t === "" ? null : t;
}

export const YEAR_ERROR = "Enter a whole year between 1 and 9999, or leave it empty.";

/** Parse a year field. Empty is `empty`; anything that is not an integer 1..9999 is `invalid` (never sent). */
export type YearParse = { kind: "empty" } | { kind: "ok"; value: number } | { kind: "invalid" };
export function parseYear(s: string): YearParse {
  const t = s.trim();
  if (t === "") return { kind: "empty" };
  if (!/^\d{1,4}$/.test(t)) return { kind: "invalid" };
  const n = Number(t);
  return n >= 1 && n <= 9999 ? { kind: "ok", value: n } : { kind: "invalid" };
}

/** Validated year or null; call only after `parseYear` did not report `invalid`. */
export function yearOrNull(s: string): number | null {
  const y = parseYear(s);
  return y.kind === "ok" ? y.value : null;
}
