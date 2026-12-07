/** Pure helpers for provider candidates: labels, value formatting, locks and accept bodies. */
import type { Candidate, CandidateAcceptRequest, Confidence, FieldProvenance } from "@/lib/api/metadata";
import type { ReleaseDetail, WorkDetail } from "@/lib/api/types";

export const FIELD_LABELS: Record<string, string> = {
  "work.title": "Title",
  "work.sort_title": "Sort title",
  "work.description": "Description",
  "work.original_year": "Year",
  "work.primary_language": "Language",
  "work.creators": "Creators",
  "release.display_name": "Release name",
  "release.edition_name": "Edition",
  "release.publisher_or_studio": "Publisher or studio",
  "release.release_year": "Edition year",
  "release.release_date": "Release date",
  "release.region_code": "Region",
  "release.language": "Edition language",
  "release.identifiers": "Identifiers",
};

export const fieldLabel = (f: string): string => FIELD_LABELS[f] ?? f;

export const CONFIDENCE_LABELS: Record<Confidence, string> = {
  EXACT_IDENTIFIER: "Matched by code",
  PROBABLE_WORK: "Probable title match",
  TITLE_ONLY: "Title match only",
  UNVERIFIED_RELEASE: "Edition not verified",
};

/** Provider display names; unknown providers show their raw key. */
const PROVIDER_NAMES: Record<string, string> = { openlibrary: "Open Library", tmdb: "TMDB", google_books: "Google Books", mock: "Mock provider", "ai:openai_compatible": "AI suggestion" };
export const providerName = (p: string): string => PROVIDER_NAMES[p] ?? p;

/** Provider text is untrusted: everything here renders as plain text. */
export function formatValue(v: unknown): string {
  if (v === null || v === undefined || v === "") return "";
  if (Array.isArray(v)) {
    return v
      .map((x) => {
        if (x && typeof x === "object") {
          const o = x as Record<string, unknown>;
          if ("name" in o) return `${String(o["name"])}${o["role"] ? ` (${String(o["role"]).toLowerCase()})` : ""}`;
          if ("scheme" in o) return `${String(o["scheme"])} ${String(o["value"])}`;
        }
        return String(x);
      })
      .join("; ");
  }
  return String(v);
}

/** The value a Work or Release holds now for a dotted target field. */
export function currentValue(field: string, work: WorkDetail | undefined, release: ReleaseDetail | undefined): unknown {
  const [scope, key] = field.split(".") as ["work" | "release", string];
  if (scope === "work") {
    if (!work) return undefined;
    if (key === "creators") return work.creators.map((c) => ({ name: c.name, role: c.role }));
    return (work as unknown as Record<string, unknown>)[key] ?? null;
  }
  if (!release) return undefined;
  if (key === "identifiers") return release.identifiers.map((i) => ({ scheme: i.scheme, value: i.normalized_value }));
  return (release as unknown as Record<string, unknown>)[key] ?? null;
}

export const hasValue = (v: unknown): boolean => v !== null && v !== undefined && v !== "" && !(Array.isArray(v) && v.length === 0);

export const sameValue = (a: unknown, b: unknown): boolean => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);

/**
 * A value is protected when it exists and a person entered or confirmed it. A field with no
 * provenance entry counts as entered by a person (contract 11.1).
 */
export function isProtected(field: string, current: unknown, prov: Record<string, FieldProvenance> | undefined): boolean {
  if (!hasValue(current)) return false;
  const key = field.split(".")[1]!;
  const entry = prov?.[key];
  return entry === undefined ? true : entry.user_confirmed;
}

/** Edition-level data is only trusted when the provider matched the code itself. */
export function isEditionLevel(c: Candidate): boolean {
  return c.candidate_kind !== "WORK" && c.confidence_category === "EXACT_IDENTIFIER";
}

export interface FieldChoice {
  field: string;
  selected: boolean;
  /** For protected fields: the explicit "overwrite my confirmed value" choice. */
  overwrite: boolean;
  /** The person's own value instead of the suggestion (`edited_values`), when they changed it. */
  edited?: unknown;
}

/** A suggestion a person can correct in place: a single text or number value. */
export const isEditableValue = (v: unknown): v is string | number => typeof v === "string" || typeof v === "number";

/**
 * The value to send for a field the person edited, or `undefined` when the text still says what was
 * suggested. A number suggestion (a year) is sent as a number when the text is a whole number; anything
 * else is sent as typed, so the server reports it exactly as a normal edit would.
 */
export function editedValue(suggested: unknown, text: string | undefined): unknown {
  if (text === undefined) return undefined;
  const t = text.trim();
  if (t === String(suggested ?? "")) return undefined;
  if (typeof suggested === "number" && /^-?\d+$/.test(t)) return Number(t);
  return t;
}

/** Build the accept request for the chosen fields, or the reason it cannot be sent. */
export function buildAccept(
  c: Candidate,
  choices: FieldChoice[],
  revisions: { work: number | undefined; release: number | undefined },
  target: { workId?: string | undefined; releaseId?: string | undefined },
): CandidateAcceptRequest | null {
  const chosen = choices.filter((x) => x.selected);
  if (chosen.length === 0) return null;
  const workFields = chosen.some((x) => x.field.startsWith("work."));
  const releaseFields = chosen.some((x) => x.field.startsWith("release."));
  const body: CandidateAcceptRequest = {
    fields: chosen.map((x) => x.field),
    overwrite_confirmed: chosen.some((x) => x.overwrite),
  };
  if (workFields && revisions.work !== undefined) body.expected_work_revision = revisions.work;
  if (releaseFields && revisions.release !== undefined) body.expected_release_revision = revisions.release;
  if (!c.matched_work_id && target.workId) body.work_id = target.workId;
  if (!c.matched_release_id && releaseFields && target.releaseId) body.release_id = target.releaseId;
  const edited = chosen.filter((x) => x.edited !== undefined);
  // Only when something was edited, so an unedited accept is the same request as before.
  if (edited.length > 0) body.edited_values = Object.fromEntries(edited.map((x) => [x.field, x.edited]));
  return body;
}
